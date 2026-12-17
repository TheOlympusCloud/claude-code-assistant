"""One live conversation: a Codex thread whose realtime session (GPT-Live, realtime v3) runs over WebRTC.

Under a ChatGPT sign-in the app server refuses to carry the audio itself, so this side is the WebRTC peer: it
makes the SDP offer (one audio track and the ``oai-events`` data channel), the app server creates the call and
returns the answer, and the audio then flows straight between this peer and OpenAI. The Echo's frames go up as
20 ms of 16 kHz mono; the reply comes down as Opus and goes to the Echo as the same frames.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from collections import deque
from collections.abc import Callable
from fractions import Fraction

import av
from aiortc import RTCConfiguration, RTCPeerConnection, RTCSessionDescription
from aiortc.mediastreams import MediaStreamError, MediaStreamTrack
from codex import Codex, CodexError

_LOGGER = logging.getLogger(__name__)
RATE = 16000
FRAME_SAMPLES = 320
FRAME_BYTES = FRAME_SAMPLES * 2
SILENCE = bytes(FRAME_BYTES)
IDLE_SECONDS = 45  # shortcut: a fixed silence after which the call ends; make it an option if 45 s is wrong
_NO_ACCESS = re.compile(r"status (401|403|404)\b|not entitled|not available|no access|upgrade", re.IGNORECASE)


class CallError(Exception):
    """The live call did not start. NO_ACCESS: the account was refused (not signed in, or no live voice)."""

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.no_access = bool(_NO_ACCESS.search(message))


class MicTrack(MediaStreamTrack):
    """The Echo's microphone as an audio track, paced by its own 20 ms clock: silence while no frame waits"""

    kind = "audio"

    def __init__(self) -> None:
        super().__init__()
        self.frames: deque[bytes] = deque(maxlen=10)  # 200 ms at most; older frames go first
        self._count = 0
        self._start: float | None = None

    async def recv(self) -> av.AudioFrame:
        if self.readyState != "live":
            raise MediaStreamError
        loop = asyncio.get_running_loop()
        if self._start is None:
            self._start = loop.time()
        wait = self._start + self._count * FRAME_SAMPLES / RATE - loop.time()
        if wait > 0:
            await asyncio.sleep(wait)
        frame = av.AudioFrame(format="s16", layout="mono", samples=FRAME_SAMPLES)
        frame.planes[0].update(self.frames.popleft() if self.frames else SILENCE)
        frame.sample_rate = RATE
        frame.time_base = Fraction(1, RATE)
        frame.pts = self._count * FRAME_SAMPLES
        self._count += 1
        return frame


def thread_params(instructions: str, tools: list[dict]) -> dict:
    """the delegated agent's thread: ephemeral, no shell, no files, no environments; only our tools act"""
    return {
        "ephemeral": True,
        "environments": [],
        "dynamicTools": tools,
        "baseInstructions": instructions,
        "approvalPolicy": "never",
        "sandbox": "read-only",
        "config": {
            "features.shell_tool": False,
            "features.unified_exec": False,
            "features.view_image": False,
            # our tools as direct calls: the code-mode host that would run them otherwise is not installed
            "features.code_mode.direct_only_tool_namespaces": ["web", "functions"],
            "model_reasoning_effort": "low",
        },
    }


class Call:
    def __init__(
        self,
        codex: Codex,
        prompt: str,
        agent_instructions: str,
        tools: list[dict],
        on_reply: Callable[[bytes], None],
        on_speech: Callable[[], None],
    ) -> None:
        self._codex = codex
        self._prompt = prompt
        self._agent_instructions = agent_instructions
        self._tools = tools
        self._on_reply = on_reply
        self._on_speech = on_speech
        self.mic = MicTrack()
        self.pc = RTCPeerConnection(RTCConfiguration(iceServers=[]))  # no STUN: OpenAI finds this side as browsers'
        self.thread: str | None = None
        self.ended = asyncio.Event()
        self._answer: asyncio.Future[str] | None = None
        self._tasks: list[asyncio.Task] = []
        self._unlisten: Callable[[], None] = lambda: None
        self._active = 0.0

    async def start(self, timeout: float = 20) -> None:
        """create the call; CallError when it does not come up"""
        loop = asyncio.get_running_loop()
        self.pc.addTrack(self.mic)
        self.pc.createDataChannel("oai-events").on("message", self._event)
        self.pc.on("track", lambda track: self._tasks.append(asyncio.create_task(self._play(track))))
        self.pc.on("connectionstatechange", self._state)
        await self.pc.setLocalDescription(await self.pc.createOffer())
        try:
            thread = await self._codex.request("thread/start", thread_params(self._agent_instructions, self._tools))
            self.thread = thread["thread"]["id"]
            self._answer = loop.create_future()
            self._unlisten = self._codex.listen(self._notification)
            await self._codex.request(
                "thread/realtime/start",
                {
                    "threadId": self.thread,
                    "outputModality": "audio",
                    "transport": {"type": "webrtc", "sdp": self.pc.localDescription.sdp},
                    "version": "v3",  # webrtc would default to v1
                    "includeStartupContext": False,
                    "clientManagedHandoffs": False,
                    "prompt": self._prompt,
                    # the prompt alone has been seen not to reach GPT-Live; the history item does as well
                    "initialItems": [{"role": "developer", "text": self._prompt}],
                },
            )
            answer = await asyncio.wait_for(self._answer, timeout)
        except CodexError as err:
            await self.stop()
            raise CallError(str(err)) from err
        except TimeoutError as err:
            await self.stop()
            raise CallError("no answer from OpenAI in time") from err
        except CallError:
            await self.stop()
            raise
        await self.pc.setRemoteDescription(RTCSessionDescription(answer, "answer"))
        self._active = loop.time()
        self._tasks.append(asyncio.create_task(self._watch_idle()))

    def heard(self, pcm: bytes) -> None:
        """one frame of the Echo's microphone"""
        self.mic.frames.append(pcm)

    def _speech(self) -> None:
        self._active = asyncio.get_running_loop().time()
        self._on_speech()

    def _notification(self, method: str, params: dict) -> None:
        if params.get("threadId") != self.thread:
            return
        if method == "thread/realtime/sdp" and self._answer and not self._answer.done():
            self._answer.set_result(params["sdp"])
        elif method in ("thread/realtime/error", "thread/realtime/closed"):
            reason = str(params.get("message") or params.get("reason") or "closed")
            if self._answer and not self._answer.done():
                self._answer.set_exception(CallError(reason))
            elif not self.ended.is_set():
                _LOGGER.warning("The live call ended: %s", reason[:300])
                self.ended.set()
        elif method == "thread/realtime/itemAdded":
            item = params.get("item")
            if isinstance(item, dict) and "speech_started" in str(item.get("type", "")):
                self._speech()
        elif method == "thread/realtime/transcript/delta":
            if params.get("role") == "user":
                self._speech()  # GPT-Live's first sign that the user talks over a reply
            else:
                self._active = asyncio.get_running_loop().time()

    def _event(self, message: str | bytes) -> None:
        try:
            kind = json.loads(message).get("type", "")
        except (ValueError, AttributeError):
            return
        if kind == "input_audio_buffer.speech_started":
            self._speech()

    async def _state(self) -> None:
        if self.pc.connectionState in ("failed", "closed") and not self.ended.is_set():
            _LOGGER.warning("The live call's connection is %s", self.pc.connectionState)
            self.ended.set()

    async def _play(self, track: MediaStreamTrack) -> None:
        """the reply's audio, as 640-byte frames of 16 kHz mono, to the Echo"""
        resampler = av.AudioResampler(format="s16", layout="mono", rate=RATE)
        pending = bytearray()
        try:
            while True:
                for frame in resampler.resample(await track.recv()):
                    pending += bytes(frame.planes[0])[: frame.samples * 2]
                while len(pending) >= FRAME_BYTES:
                    self._on_reply(bytes(pending[:FRAME_BYTES]))
                    del pending[:FRAME_BYTES]
        except MediaStreamError:
            pass

    async def _watch_idle(self) -> None:
        loop = asyncio.get_running_loop()
        while not self.ended.is_set():
            await asyncio.sleep(1)
            if loop.time() - self._active > IDLE_SECONDS:
                _LOGGER.info("Nobody spoke for %d s; the conversation ends", IDLE_SECONDS)
                self.ended.set()

    async def stop(self) -> None:
        self.ended.set()
        self._unlisten()
        if self.thread:
            try:
                await self._codex.request("thread/realtime/stop", {"threadId": self.thread}, timeout=5)
            except (CodexError, TimeoutError):
                pass
        for task in self._tasks:
            task.cancel()
        await self.pc.close()
