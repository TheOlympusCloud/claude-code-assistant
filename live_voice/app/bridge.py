"""Live Voice: ChatGPT's live voice on an Echo, signed in with a ChatGPT account (no API key).

- A Wyoming service, found by Home Assistant through the Supervisor, gives the Assist pipeline of the Echo's
  second wake word its speech-to-text and conversation agent. Neither transcribes: the wake word starts a live
  call (live.py), then asks the Echo's plugin, through its Home Assistant action, to call this app.
- The plugin connects to TCP 16900 with the one-time key of that action and carries the call's audio both ways.
- The live voice hands what needs the house to a Codex turn whose only tools are home.py's.
- The download page (ingress) serves the plugin's package, signed with a key made on this host.
"""

from __future__ import annotations

import asyncio
import hashlib
import html
import json
import logging
import os
import re
import secrets
import subprocess
import sys
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import aiohttp
from aiohttp import web
from codex import Codex, CodexError, set_voice, sign_in
from home import TOOLS, Home, HomeError
from live import FRAME_BYTES, Call, CallError

_LOGGER = logging.getLogger("live_voice")
VERSION = "0.1.0"
DATA = Path(os.environ.get("LIVE_VOICE_DATA", "/data"))
PLUGIN = Path(os.environ.get("LIVE_VOICE_PLUGIN", "/app/plugin"))
CODEX_BIN = os.environ.get("LIVE_VOICE_CODEX", "/usr/local/bin/codex-app-server")
HA_WS = os.environ.get("LIVE_VOICE_HA_WS", "ws://supervisor/core/websocket")
WYOMING_PORT = 10720  # Home Assistant only, on 127.0.0.1 (host network)
ECHO_PORT = 16900  # the Echo's plugin connects here; the manifest names this port
INGRESS_PORT = 16901
INGRESS_PROXY = "172.30.32.2"  # the Supervisor's ingress proxy, the download page's only client
TALK_SERVICE = "_p10_live_voice_talk"  # esphome.<node>_p<length of the plugin's id>_<id>_<action>
NOTIFICATION = "live_voice"
CONNECT_SECONDS = 10

MESSAGES = {
    "es": {
        "no_access": "Tu cuenta de ChatGPT no tiene acceso a la voz en directo.",
        "failed": "No he podido abrir la voz en directo.",
        "signin": "Falta iniciar sesión en ChatGPT; mira las notificaciones de Home Assistant.",
        "plugin": "El Echo no tiene el complemento de voz en directo.",
    },
    "en": {
        "no_access": "Your ChatGPT account has no access to live voice.",
        "failed": "I could not start live voice.",
        "signin": "Sign in to ChatGPT first; see Home Assistant's notifications.",
        "plugin": "The Echo does not have the live voice plugin.",
    },
}

VOICE_RULES = """You are the voice of a home assistant, talking with the household through a speaker.
Always speak {language}. Keep replies short and natural, as in a spoken conversation; no lists, no markup.
For anything about the home (lights, plugs, covers, climate, sensors, whether something is on), hand the request
to the background agent with the user's own words and say only what it reports. Never guess a device's state."""

AGENT_RULES = """You act for a voice assistant in a home. Use the tools to read and control Home Assistant: first
list_entities to find the entity, then get_state or call_service. Only the listed entities exist for you. Reply with
one or two short sentences in {language} that say what you did or found; never claim an action a tool did not
confirm. If a tool refuses, say so plainly."""


@dataclass
class Options:
    instructions: str = ""
    language: str = "es-ES"
    voice: str = ""
    deny_tools: tuple[str, ...] = ("lock.*", "alarm_control_panel.*")

    @classmethod
    def load(cls, path: Path) -> Options:
        raw = json.loads(path.read_text()) if path.exists() else {}
        opts = cls(
            instructions=str(raw.get("instructions") or "").strip(),
            language=str(raw.get("language") or "es-ES").strip(),
            voice=str(raw.get("voice") or "").strip(),
            deny_tools=tuple(str(p).strip() for p in raw.get("deny_tools", cls.deny_tools) if str(p).strip()),
        )
        return opts

    def text(self, key: str) -> str:
        return MESSAGES.get(self.language.split("-")[0].lower(), MESSAGES["en"])[key]

    def prompt(self) -> str:
        rules = VOICE_RULES.format(language=self.language)
        return f"{rules}\n\n{self.instructions}" if self.instructions else rules


# ---- Wyoming, as much of it as Home Assistant's speech-to-text and conversation agent use


async def read_event(reader: asyncio.StreamReader) -> tuple[str, dict] | None:
    line = await reader.readline()
    if not line:
        return None
    header = json.loads(line)
    data = dict(header.get("data") or {})
    if header.get("data_length"):
        data.update(json.loads(await reader.readexactly(header["data_length"])))
    if header.get("payload_length"):
        await reader.readexactly(header["payload_length"])  # audio: the request's words are not used
    return str(header.get("type")), data


async def write_event(writer: asyncio.StreamWriter, kind: str, data: dict | None = None) -> None:
    body = json.dumps(data or {}, ensure_ascii=False).encode()
    writer.write(json.dumps({"type": kind, "version": "1.11.0", "data_length": len(body)}).encode() + b"\n" + body)
    await writer.drain()


def info(language: str) -> dict:
    languages = sorted({language, language.split("-")[0]})
    about = {
        "attribution": {"name": "Live Voice", "url": "https://github.com/TheOlympusCloud/claude-code-assistant"},
        "installed": True,
        "version": VERSION,
    }
    model = {"name": "live", "description": "ChatGPT live voice on the Echo", "languages": languages, **about}
    program = {"name": "Live voice", "description": "Opens a live voice call on the Echo", "models": [model], **about}
    return {"asr": [{**program, "requires_external_vad": False}], "handle": [program]}


# ---- the Echo's side of a conversation


class EchoLink:
    """The plugin's connections: each must start with the key of a conversation that waits for it"""

    def __init__(self) -> None:
        self._expected: dict[str, asyncio.Future] = {}

    def expect(self, key: str) -> asyncio.Future:
        future = asyncio.get_running_loop().create_future()
        self._expected[key] = future
        return future

    def forget(self, key: str) -> None:
        self._expected.pop(key, None)

    async def accept(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        peer = writer.get_extra_info("peername")
        try:
            line = await asyncio.wait_for(reader.readline(), 5)
        except (TimeoutError, OSError, ValueError):
            line = b""
        match = re.fullmatch(rb"LIVE1 ([0-9a-f]{32})\n", line)
        future = self._expected.pop(match[1].decode(), None) if match else None
        if future is None or future.done():
            _LOGGER.warning("Refused a connection from %s: not the Echo of a waiting conversation", peer and peer[0])
            writer.close()
            return
        future.set_result((reader, writer))


class Speaker:
    """The reply's frames to the Echo, one every 20 ms; what waits is dropped as soon as the user speaks"""

    def __init__(self, writer: asyncio.StreamWriter) -> None:
        self.writer = writer
        self.frames: deque[bytes] = deque(maxlen=50)  # 1 s at most; a slow Echo loses the oldest

    def add(self, frame: bytes) -> None:
        self.frames.append(frame)

    def drop(self) -> None:
        if self.frames:
            _LOGGER.debug("Speech: %d reply frames dropped", len(self.frames))
            self.frames.clear()

    async def run(self) -> None:
        loop = asyncio.get_running_loop()
        start, n = loop.time(), 0
        while True:
            n += 1
            wait = start + n * 0.02 - loop.time()
            if wait < -0.1:  # fell behind (a busy loop): keep the pace from now on rather than catch up in a burst
                start, n, wait = loop.time(), 0, 0
            await asyncio.sleep(max(0.0, wait))
            if self.frames:
                self.writer.write(self.frames.popleft())
                await self.writer.drain()


class Assistant:
    def __init__(self, opts: Options, codex: Codex, home: Home, echo: EchoLink) -> None:
        self.opts = opts
        self.codex = codex
        self.home = home
        self.echo = echo
        self.account: dict | None = None
        self.busy = False
        self.login: tuple[str, str] | None = None  # the device code's URL and code while a sign-in waits
        self.package: tuple[Path, str] | None = None  # the plugin's package and its key's fingerprint
        self.tasks: set[asyncio.Task] = set()  # the loop keeps only weak references to tasks
        codex.tool_handler = self.run_tool

    async def run_tool(self, params: dict) -> dict:
        name, args = str(params.get("tool")), params.get("arguments") or {}
        try:
            args = json.loads(args) if isinstance(args, str) else args
            result = await self.home.run_tool(name, args if isinstance(args, dict) else {})
            _LOGGER.info("Tool %s: done", name)
            return {
                "contentItems": [{"type": "inputText", "text": json.dumps(result, ensure_ascii=False)}],
                "success": True,
            }
        except HomeError as err:
            _LOGGER.info("Tool %s: refused (%s)", name, err)
            text = str(err)
        except Exception as err:  # noqa: BLE001
            _LOGGER.warning("Tool %s: failed (%s)", name, type(err).__name__)
            text = "Home Assistant did not answer"
        return {"contentItems": [{"type": "inputText", "text": text}], "success": False}

    async def show_login(self, url: str, code: str) -> None:
        self.login = (url, code)
        await self.home.notify(
            NOTIFICATION,
            "Live Voice: sign in to ChatGPT",
            f"Open {url} and enter the code **{code}**. It is valid for a few minutes.",
        )

    async def signed_in(self) -> None:
        self.login = None
        await self.home.dismiss(NOTIFICATION)

    async def problem(self, log: str, note: str) -> None:
        """one clear log line, and the same in Home Assistant's notifications"""
        _LOGGER.error(log)
        await self.home.notify(NOTIFICATION, "Live Voice", note)

    async def talk(self) -> str | None:
        """Start a conversation on the Echo, or return the sentence to say when it cannot start."""
        if self.busy:
            return None
        if not self.account:
            return self.opts.text("signin")
        self.busy = True  # before the first await: a second wake word meanwhile starts no second call
        try:
            sentence = await self._start()
        except BaseException:
            self.busy = False
            raise
        if sentence:
            self.busy = False
        return sentence

    async def _start(self) -> str | None:
        try:
            service = await self.home.find_service("esphome", TALK_SERVICE)
        except (HomeError, OSError, TimeoutError) as err:
            await self.problem(
                f"Home Assistant did not list its services: {err}", "Home Assistant did not answer the app."
            )
            return self.opts.text("failed")
        if not service:
            await self.problem(
                "No Echo has the live voice plugin: install it from this app's page and switch it on (see INSTALL.md)",
                "No Echo has the live voice plugin yet. Install it from the Live Voice app's page.",
            )
            return self.opts.text("plugin")
        speaker: list[Speaker] = []
        call = Call(
            self.codex,
            self.opts.prompt(),
            AGENT_RULES.format(language=self.opts.language),
            TOOLS,
            on_reply=lambda frame: speaker and speaker[0].add(frame),
            on_speech=lambda: speaker and speaker[0].drop(),
        )
        try:
            await call.start()
        except CallError as err:
            reason = str(err)[:300]
            if err.no_access:
                await self.problem(
                    "Live voice is not available for this ChatGPT account (no access to the live voice preview,"
                    f" or the sign-in expired): {reason}",
                    "Your ChatGPT account has no access to live voice, or its sign-in expired. See the app's log.",
                )
                return self.opts.text("no_access")
            await self.problem(f"The live call did not start: {reason}", f"The live call did not start: {reason}")
            return self.opts.text("failed")
        key = secrets.token_hex(16)
        link = self.echo.expect(key)
        try:
            await self.home.call_service("esphome", service, {"key": key})
        except (HomeError, OSError, TimeoutError) as err:
            self.echo.forget(key)
            await call.stop()
            await self.problem(f"The Echo's plugin did not take the call ({err})", "The Echo did not take the call.")
            return self.opts.text("failed")
        task = asyncio.create_task(self.converse(call, link, key, speaker))
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)
        return None

    async def converse(self, call: Call, link: asyncio.Future, key: str, speaker: list[Speaker]) -> None:
        loop = asyncio.get_running_loop()
        writer = None
        tasks: list[asyncio.Task] = []
        try:
            try:
                reader, writer = await asyncio.wait_for(link, CONNECT_SECONDS)
            except TimeoutError:
                await self.problem(
                    f"The Echo did not connect within {CONNECT_SECONDS} s:"
                    f" check the plugin's server (port {ECHO_PORT}) and the Echo's log",
                    "The Echo did not connect to the app. Check the plugin's server on the Echo's settings page.",
                )
                return
            speaker.append(Speaker(writer))
            started = loop.time()
            _LOGGER.info("Conversation on")

            async def hear() -> None:
                while True:
                    call.heard(await reader.readexactly(FRAME_BYTES))

            tasks = [
                asyncio.create_task(speaker[0].run()),
                asyncio.create_task(hear()),
                asyncio.create_task(call.ended.wait()),
            ]
            await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            _LOGGER.info("Conversation ended after %.0f s", loop.time() - started)
        except Exception:
            _LOGGER.exception("The conversation failed")
        finally:
            self.echo.forget(key)
            for task in tasks:
                task.cancel()
            if writer is not None:
                writer.close()
            await call.stop()
            self.busy = False

    async def wyoming(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            while event := await read_event(reader):
                kind, data = event
                if kind == "describe":
                    await write_event(writer, "info", info(self.opts.language))
                elif kind == "transcribe":
                    # the wake word is all it takes: the conversation agent below starts the call
                    await write_event(writer, "transcript", {"text": "live voice"})
                elif kind == "transcript":
                    sentence = await self.talk()
                    if sentence:
                        await write_event(writer, "not-handled", {"text": sentence})
                    else:
                        await write_event(writer, "handled", {"text": ""})
        except (OSError, ValueError, asyncio.IncompleteReadError):
            pass
        finally:
            writer.close()


# ---- the plugin's package, signed on this host


def plugin_package(data: Path, plugin: Path) -> tuple[Path, str]:
    """the signed package (made again at each start, as the program may be new) and its key's fingerprint"""
    folder = data / "plugin"
    folder.mkdir(parents=True, exist_ok=True)
    secret, public = folder / "author.key", folder / "author.pub"
    tool = [sys.executable, str(plugin / "sdk" / "plugcheck.py")]
    if not secret.exists():
        # the key stays in /data: a later version signed with it installs as an update of this one
        subprocess.run([*tool, "keygen", str(secret), str(public)], check=True, capture_output=True)
    version = json.loads((plugin / "manifest.json").read_text())["version"]
    out, tmp = folder / f"live-voice-{version}.hmp", folder / "new.hmp"
    tmp.unlink(missing_ok=True)
    subprocess.run(
        [
            *tool,
            "pack",
            str(plugin / "manifest.json"),
            str(plugin / "live-voice"),
            str(secret),
            str(tmp),
            "--license",
            str(plugin / "sdk" / "LICENSE"),
        ],
        check=True,
        capture_output=True,
    )
    tmp.replace(out)
    digest = hashlib.blake2b(secret.read_bytes()[32:], digest_size=32).hexdigest()
    return out, " ".join(digest[i : i + 4] for i in range(0, 16, 4))


def page(assistant: Assistant) -> web.Application:
    def only_ingress(handler: Callable) -> Callable:
        async def guarded(request: web.Request) -> web.StreamResponse:
            if request.remote != INGRESS_PROXY:
                raise web.HTTPForbidden()
            return await handler(request)

        return guarded

    @only_ingress
    async def index(request: web.Request) -> web.Response:
        if assistant.login:
            url, code = (html.escape(v) for v in assistant.login)
            link = f'<a href="{url}" target="_blank" rel="noreferrer">{url}</a>'
            account = f"Not signed in. Open {link} and enter <b>{code}</b>."
        elif assistant.account:
            account = "Signed in to ChatGPT."
        else:
            account = "Starting…"
        body = f"<p>{account}</p>"
        if assistant.package:
            path, fingerprint = assistant.package
            body += (
                f'<p><a href="plugin.hmp" download="{html.escape(path.name)}">Download the Echo plugin</a> '
                f"({html.escape(path.name)}). The Echo's install dialog must show the key <b>{fingerprint}</b>.</p>"
            )
        return web.Response(
            text=f"<!doctype html><title>Live Voice</title><body>{body}</body>", content_type="text/html"
        )

    @only_ingress
    async def package(request: web.Request) -> web.StreamResponse:
        if not assistant.package:
            raise web.HTTPNotFound()
        path = assistant.package[0]
        return web.FileResponse(path, headers={"Content-Disposition": f'attachment; filename="{path.name}"'})

    app = web.Application()
    app.router.add_get("/", index)
    app.router.add_get("/plugin.hmp", package)
    return app


async def supervisor_discovery(port: int) -> None:
    """offer the Wyoming service to Home Assistant (Settings > Devices & services > Discovered)"""
    token = os.environ.get("SUPERVISOR_TOKEN")
    if not token:
        return
    try:
        async with (
            aiohttp.ClientSession() as session,
            session.post(
                "http://supervisor/discovery",
                json={"service": "wyoming", "config": {"uri": f"tcp://127.0.0.1:{port}"}},
                headers={"Authorization": f"Bearer {token}"},
                timeout=aiohttp.ClientTimeout(total=10),
            ) as resp,
        ):
            if resp.status >= 400:
                _LOGGER.warning("Supervisor discovery answered %s", resp.status)
    except Exception as err:  # noqa: BLE001
        _LOGGER.warning("Supervisor discovery failed: %s", type(err).__name__)


async def main() -> None:
    opts = Options.load(DATA / "options.json")
    home = Home(HA_WS, os.environ.get("SUPERVISOR_TOKEN", ""), list(opts.deny_tools))
    codex_home = DATA / "codex"
    codex_home.mkdir(parents=True, exist_ok=True)
    env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": str(codex_home), "CODEX_HOME": str(codex_home)}
    codex = Codex([CODEX_BIN, "--listen", "stdio://"], env)
    echo = EchoLink()
    assistant = Assistant(opts, codex, home, echo)

    try:
        assistant.package = await asyncio.to_thread(plugin_package, DATA, PLUGIN)
        _LOGGER.info("Echo plugin %s ready on this app's page; its key's fingerprint is %s", *assistant.package)
    except (OSError, subprocess.CalledProcessError) as err:
        _LOGGER.error("Could not make the Echo plugin's package: %s", err)

    runner = web.AppRunner(page(assistant))
    await runner.setup()
    await web.TCPSite(runner, "0.0.0.0", INGRESS_PORT).start()  # noqa: S104 (only the ingress proxy is served)
    await asyncio.start_server(assistant.wyoming, "127.0.0.1", WYOMING_PORT)
    await asyncio.start_server(echo.accept, "0.0.0.0", ECHO_PORT)  # noqa: S104 (the Echo is on the LAN)

    await supervisor_discovery(WYOMING_PORT)
    await codex.start(VERSION)
    assistant.account = await sign_in(codex, assistant.show_login, assistant.signed_in)
    _LOGGER.info("Signed in to ChatGPT (plan %s)", assistant.account.get("planType", "unknown"))
    if opts.voice:
        try:
            await set_voice(codex, opts.voice)
        except CodexError as err:
            _LOGGER.warning("Could not set the voice: %s", err)
    _LOGGER.info(
        "Ready: language %s, %d refusal patterns, instructions %s",
        opts.language,
        len(opts.deny_tools),
        "set" if opts.instructions else "not set",
    )
    await codex.closed.wait()  # the app server ended: so does the app, and the Supervisor starts it again
    raise SystemExit(1)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s", datefmt="%H:%M:%S")
    logging.getLogger("aioice").setLevel(logging.WARNING)
    asyncio.run(main())
