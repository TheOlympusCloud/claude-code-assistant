"""The pinned Codex app server, a child process speaking newline-delimited JSON-RPC (without "jsonrpc") on stdio.

It owns the ChatGPT sign-in (``$CODEX_HOME/auth.json``, refreshed by itself), creates each live call and runs the
turns the live voice hands off, whose tool calls come back here as ``item/tool/call`` requests.
"""

from __future__ import annotations

import asyncio
import itertools
import json
import logging
import re
from collections.abc import Awaitable, Callable
from typing import Any

_LOGGER = logging.getLogger(__name__)
# what could be a credential in a line the app server prints: a JWT, an OpenAI key, a bearer header
_SECRET = re.compile(r"eyJ[\w-]+\.[\w-]+\.[\w-]*|sk-[\w-]{8,}|(?i:bearer\s+)\S+")

Listener = Callable[[str, dict], None]
ToolHandler = Callable[[dict], Awaitable[dict]]


class CodexError(Exception):
    """An error answer of the app server, or the app server gone."""


def redact(text: str) -> str:
    return _SECRET.sub("<redacted>", text)


class Codex:
    def __init__(self, argv: list[str], env: dict[str, str]) -> None:
        self._argv = argv
        self._env = env
        self._ids = itertools.count(1)
        self._waiting: dict[int, asyncio.Future] = {}
        self._listeners: set[Listener] = set()
        self.tool_handler: ToolHandler | None = None
        self._proc: asyncio.subprocess.Process | None = None
        self._tasks: list[asyncio.Task] = []
        self._answers: set[asyncio.Task] = set()  # the loop keeps only weak references to tasks
        self.closed = asyncio.Event()

    async def start(self, version: str) -> None:
        self._proc = await asyncio.create_subprocess_exec(
            *self._argv,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=self._env,
            limit=16 << 20,
        )
        self._tasks = [asyncio.create_task(self._read()), asyncio.create_task(self._log_stderr())]
        await self.request(
            "initialize",
            {
                "clientInfo": {"name": "live_voice", "title": "Live Voice", "version": version},
                # every realtime method is experimental and refused without it
                "capabilities": {"experimentalApi": True, "requestAttestation": False},
            },
        )
        await self._send({"method": "initialized"})

    async def stop(self) -> None:
        if self._proc and self._proc.returncode is None:
            self._proc.terminate()
            try:
                await asyncio.wait_for(self._proc.wait(), 5)
            except TimeoutError:
                self._proc.kill()
        for task in self._tasks:
            task.cancel()

    def listen(self, listener: Listener) -> Callable[[], None]:
        """call LISTENER(method, params) for each notification; returns the function that stops it"""
        self._listeners.add(listener)
        return lambda: self._listeners.discard(listener)

    async def _send(self, message: dict) -> None:
        if self._proc is None or self._proc.stdin is None or self.closed.is_set():
            raise CodexError("the Codex app server is not running")
        self._proc.stdin.write(json.dumps(message, separators=(",", ":")).encode() + b"\n")
        await self._proc.stdin.drain()

    async def request(self, method: str, params: dict | None = None, timeout: float = 30) -> Any:
        mid = next(self._ids)
        future = asyncio.get_running_loop().create_future()
        self._waiting[mid] = future
        message = {"id": mid, "method": method}
        if params is not None:
            message["params"] = params
        try:
            await self._send(message)
            reply = await asyncio.wait_for(future, timeout)
        finally:
            self._waiting.pop(mid, None)
        if "error" in reply:
            raise CodexError(str((reply["error"] or {}).get("message", "error")))
        return reply.get("result")

    async def wait_for(self, method: str, match: Callable[[dict], bool], timeout: float) -> dict:
        """the params of the first METHOD notification that MATCH accepts"""
        future = asyncio.get_running_loop().create_future()

        def listener(m: str, params: dict) -> None:
            if m == method and not future.done() and match(params):
                future.set_result(params)

        stop = self.listen(listener)
        try:
            return await asyncio.wait_for(future, timeout)
        finally:
            stop()

    async def _read(self) -> None:
        assert self._proc and self._proc.stdout
        try:
            while line := await self._proc.stdout.readline():
                try:
                    message = json.loads(line)
                except ValueError:
                    continue
                if "method" in message and "id" in message:
                    task = asyncio.create_task(self._answer(message))
                    self._answers.add(task)
                    task.add_done_callback(self._answers.discard)
                elif "method" in message:
                    for listener in list(self._listeners):
                        try:
                            listener(message["method"], message.get("params") or {})
                        except Exception:
                            _LOGGER.exception("Listener failed on %s", message["method"])
                elif (future := self._waiting.get(message.get("id"))) and not future.done():
                    future.set_result(message)
        finally:
            self.closed.set()
            for future in self._waiting.values():
                if not future.done():
                    future.set_exception(CodexError("the Codex app server ended"))
            _LOGGER.error("The Codex app server ended")

    async def _answer(self, message: dict) -> None:
        """a request of the app server's: tool calls go to the tool handler, the rest are refused"""
        reply: dict[str, Any] = {"id": message["id"]}
        if message["method"] == "item/tool/call" and self.tool_handler:
            reply["result"] = await self.tool_handler(message.get("params") or {})
        else:
            reply["error"] = {"code": -32601, "message": f"{message['method']} is not supported by this client"}
        try:
            await self._send(reply)
        except CodexError:
            pass

    async def _log_stderr(self) -> None:
        assert self._proc and self._proc.stderr
        while line := await self._proc.stderr.readline():
            if text := line.decode(errors="replace").strip():
                _LOGGER.info("codex: %s", redact(text)[:500])


async def sign_in(
    codex: Codex, show: Callable[[str, str], Awaitable[None]], done: Callable[[], Awaitable[None]]
) -> dict:
    """the signed-in ChatGPT account; until there is one, a device code after another (SHOW(url, code))"""
    while True:
        account = (await codex.request("account/read", {}))["account"]
        if account and account.get("type") == "chatgpt":
            await done()
            return account
        login = await codex.request("account/login/start", {"type": "chatgptDeviceCode"})
        url, code, login_id = login["verificationUrl"], login["userCode"], login["loginId"]
        _LOGGER.info("Sign in to ChatGPT: open %s and enter the code %s", url, code)
        await show(url, code)
        try:
            result = await codex.wait_for("account/login/completed", lambda p, i=login_id: p.get("loginId") == i, 900)
        except TimeoutError:  # device codes last about 15 minutes
            await codex.request("account/login/cancel", {"loginId": login_id})
            result = {"success": False, "error": "the code expired"}
        if not result.get("success"):
            _LOGGER.warning("Sign-in not completed (%s); here is a new code", result.get("error") or "no reason")


async def set_voice(codex: Codex, voice: str) -> None:
    """make VOICE the account's voice (it is ChatGPT's voice everywhere): GPT-Live takes no voice per call"""
    settings = await codex.request("account/voiceSettings/read")
    names = [v["voice"] for v in settings.get("voices", [])]
    if voice not in names:
        _LOGGER.warning(
            "Voice %r is not one of this account's voices (%s); the account's voice stays", voice, ", ".join(names)
        )
    elif settings.get("selected") != voice:
        await codex.request("account/voiceSettings/write", {"voice": voice})
        _LOGGER.info("The ChatGPT account's voice is now %s", voice)
