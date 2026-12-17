"""A stand-in for the Codex app server (rust-v0.175.0's message shapes), with OpenAI's side of the live call.

FAKE_CODEX_MODE:
  ok          signed in; thread/realtime/start answers the WebRTC offer with a real peer that sends a 880 Hz tone
              and counts the loud frames it hears; it also asks the client for one tool call (get_state)
  no_access   signed in; the realtime start fails as a refused account does (thread/realtime/error, HTTP 403)
  signed_out  no account until the device code sign-in completes (0.3 s after account/login/start)
FAKE_CODEX_LOG: a file that gets one JSON line per thing worth checking (requests, tool results, audio heard).
"""

import asyncio
import json
import math
import os
import sys
from fractions import Fraction

import av
from aiortc import RTCConfiguration, RTCPeerConnection, RTCSessionDescription
from aiortc.mediastreams import MediaStreamError, MediaStreamTrack

MODE = os.environ.get("FAKE_CODEX_MODE", "ok")
LOG = os.environ.get("FAKE_CODEX_LOG")


def log(**item):
    if LOG:
        with open(LOG, "a") as f:
            f.write(json.dumps(item) + "\n")


class Tone(MediaStreamTrack):
    kind = "audio"

    def __init__(self):
        super().__init__()
        self.n = 0
        self.start = None

    async def recv(self):
        loop = asyncio.get_running_loop()
        self.start = self.start or loop.time()
        await asyncio.sleep(max(0, self.start + self.n * 0.02 - loop.time()))
        samples = [int(8000 * math.sin(2 * math.pi * 880 * (self.n * 960 + i) / 48000)) for i in range(960)]
        frame = av.AudioFrame(format="s16", layout="mono", samples=960)
        frame.planes[0].update(b"".join(s.to_bytes(2, "little", signed=True) for s in samples))
        frame.sample_rate, frame.time_base, frame.pts = 48000, Fraction(1, 48000), self.n * 960
        self.n += 1
        return frame


class Server:
    def __init__(self):
        self.signed_in = MODE != "signed_out"
        self.out = sys.stdout.buffer
        self.peers = []
        self.next_id = 1000
        self.waiting = {}

    def send(self, message):
        self.out.write(json.dumps(message).encode() + b"\n")
        self.out.flush()

    def notify(self, method, params):
        self.send({"method": method, "params": params})

    async def request(self, method, params):
        self.next_id += 1
        future = asyncio.get_running_loop().create_future()
        self.waiting[self.next_id] = future
        self.send({"id": self.next_id, "method": method, "params": params})
        return await future

    async def listen(self, track):
        loud = 0
        resampler = av.AudioResampler(format="s16", layout="mono", rate=16000)
        try:
            while True:
                for frame in resampler.resample(await track.recv()):
                    pcm = bytes(frame.planes[0])[: frame.samples * 2]
                    peak = max(
                        abs(int.from_bytes(pcm[i : i + 2], "little", signed=True)) for i in range(0, len(pcm), 2)
                    )
                    if peak > 2000:
                        loud += 1
                        if loud in (1, 10, 25):
                            log(heard_loud_frames=loud)
        except MediaStreamError:
            pass

    async def call(self, thread, offer):
        pc = RTCPeerConnection(RTCConfiguration(iceServers=[]))
        self.peers.append(pc)
        pc.on("track", lambda track: asyncio.ensure_future(self.listen(track)))
        pc.on("datachannel", lambda channel: log(datachannel=channel.label))
        await pc.setRemoteDescription(RTCSessionDescription(offer, "offer"))
        pc.addTrack(Tone())
        await pc.setLocalDescription(await pc.createAnswer())
        self.notify("thread/realtime/sdp", {"threadId": thread, "sdp": pc.localDescription.sdp})
        self.notify("thread/realtime/started", {"threadId": thread, "realtimeSessionId": "rs-1", "version": "v3"})
        result = await self.request(
            "item/tool/call",
            {
                "threadId": thread,
                "turnId": "turn-1",
                "callId": "call-1",
                "namespace": None,
                "tool": "get_state",
                "arguments": {"entity_id": "light.kitchen"},
            },
        )
        log(tool_result=result)

    async def handle(self, message):
        method, params, mid = message.get("method"), message.get("params") or {}, message.get("id")
        if method is None:
            future = self.waiting.pop(mid, None)
            if future:
                future.set_result(message.get("result", message.get("error")))
            return
        log(method=method, params=params)
        if mid is None:
            return
        result = {}
        if method == "account/read":
            account = {"type": "chatgpt", "email": None, "planType": "plus", "workspaceName": None}
            result = {"account": account if self.signed_in else None, "userId": None, "requiresOpenaiAuth": True}
        elif method == "account/login/start":
            result = {
                "type": "chatgptDeviceCode",
                "loginId": "login-1",
                "verificationUrl": "https://auth.openai.com/codex/device",
                "userCode": "ABCD-1234",
            }

            async def complete():
                await asyncio.sleep(0.3)
                self.signed_in = True
                self.notify(
                    "account/login/completed",
                    {"loginId": "login-1", "success": True, "error": None, "onboardingEntrypoint": None},
                )

            asyncio.ensure_future(complete())
        elif method == "thread/start":
            result = {"thread": {"id": "thread-1", "ephemeral": True}, "model": "gpt-6.2-sol"}
        elif method == "thread/realtime/start":
            if MODE == "no_access":
                self.notify(
                    "thread/realtime/error",
                    {
                        "threadId": params["threadId"],
                        "message": "unexpected status 403 Forbidden: realtime is not available for this account",
                    },
                )
            else:
                asyncio.ensure_future(self.call(params["threadId"], params["transport"]["sdp"]))
        elif method == "thread/realtime/stop":
            for pc in self.peers:
                await pc.close()
            self.notify("thread/realtime/closed", {"threadId": params["threadId"], "reason": None})
        self.send({"id": mid, "result": result})


async def main():
    server = Server()
    loop = asyncio.get_running_loop()
    reader = asyncio.StreamReader(limit=1 << 22)
    await loop.connect_read_pipe(lambda: asyncio.StreamReaderProtocol(reader), sys.stdin)
    while line := await reader.readline():
        asyncio.ensure_future(server.handle(json.loads(line)))


asyncio.run(main())
