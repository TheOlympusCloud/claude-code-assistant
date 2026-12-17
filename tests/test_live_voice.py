"""The Live Voice app against stand-ins: Home Assistant's websocket API, the Echo's plugin and the Codex app server.

The end-to-end test drives the app as Home Assistant's Wyoming integration does, with the `wyoming` library Home
Assistant pins; the stand-in app server (fake_codex.py) answers the WebRTC offer with a real peer, so the audio
crosses Opus and WebRTC on this machine both ways.
"""

import asyncio
import json
import logging
import math
import os
import re
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest
import yaml
from aiohttp import web
from aiohttp.test_utils import TestServer
from wyoming.asr import Transcribe, Transcript
from wyoming.audio import AudioStart
from wyoming.client import AsyncTcpClient
from wyoming.handle import Handled, NotHandled
from wyoming.info import Describe, Info

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "live_voice"
sys.path.insert(0, str(APP / "app"))

import bridge  # noqa: E402
import codex  # noqa: E402
import home  # noqa: E402
import live  # noqa: E402

FAKE = Path(__file__).with_name("fake_codex.py")
FRAME = 640


def peak(frame: bytes) -> int:
    return max(abs(int.from_bytes(frame[i : i + 2], "little", signed=True)) for i in range(0, len(frame), 2))


def tone(n: int) -> bytes:
    return b"".join(
        int(8000 * math.sin(2 * math.pi * 440 * (n * 320 + i) / 16000)).to_bytes(2, "little", signed=True)
        for i in range(320)
    )


class FakeEcho:
    """The plugin's side of a call, as main.c does it: the key line, then 20 ms frames both ways."""

    def __init__(self) -> None:
        self.port = 0
        self.received: list[bytes] = []
        self.done = asyncio.Event()

    async def call(self, key: str, seconds: float = 3) -> None:
        reader, writer = await asyncio.open_connection("127.0.0.1", self.port)
        writer.write(f"LIVE1 {key}\n".encode())

        async def listen() -> None:
            while True:
                self.received.append(await reader.readexactly(FRAME))

        listening = asyncio.create_task(listen())
        for n in range(int(seconds * 50)):
            writer.write(tone(n))
            await writer.drain()
            await asyncio.sleep(0.02)
        writer.close()
        listening.cancel()
        self.done.set()


class FakeHA:
    """Home Assistant's websocket API as far as the app uses it. The Echo plugin's action makes the fake Echo call."""

    def __init__(self) -> None:
        self.states = {
            e: {"entity_id": e, "state": s, "attributes": {"friendly_name": n}}
            for e, s, n in [
                ("light.kitchen", "on", "Cocina"),
                ("switch.server_plug", "on", "Servidor"),
                ("lock.front", "locked", "Puerta"),
                ("sensor.hidden", "12", "Oculto"),
            ]
        }
        self.exposed = {
            "light.kitchen": {"conversation": True},
            "switch.server_plug": {"conversation": True},
            "lock.front": {"conversation": True},
            "sensor.hidden": {"cloud.alexa": True},
        }
        self.services = {"esphome": {"echo_dot_p10_live_voice_talk": {}, "echo_dot_drop_in": {}}, "light": {}}
        self.calls: list[dict] = []
        self.echo = FakeEcho()

    async def websocket(self, request: web.Request) -> web.WebSocketResponse:
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        await ws.send_json({"type": "auth_required"})
        if (await ws.receive_json()).get("access_token") != "token":
            await ws.send_json({"type": "auth_invalid"})
            await ws.close()
            return ws
        await ws.send_json({"type": "auth_ok"})
        async for message in ws:
            m = json.loads(message.data)
            result: object = None
            if m["type"] == "homeassistant/expose_entity/list":
                result = {"exposed_entities": self.exposed}
            elif m["type"] == "get_states":
                result = list(self.states.values())
            elif m["type"] == "get_services":
                result = self.services
            elif m["type"] == "call_service":
                self.calls.append(m)
                if m["domain"] == "esphome":
                    asyncio.create_task(self.echo.call(m["service_data"]["key"]))
                result = {"context": {"id": "c"}}
            await ws.send_json({"id": m["id"], "type": "result", "success": True, "result": result})
        return ws


class Rig:
    def __init__(self, mode: str, tmp_path: Path) -> None:
        self.mode = mode
        self.log = tmp_path / "codex.log"
        self.ha = FakeHA()
        self.servers: list = []

    async def start(self) -> "Rig":
        app = web.Application()
        app.router.add_get("/ws", self.ha.websocket)
        self.http = TestServer(app)
        await self.http.start_server()
        self.home = home.Home(f"ws://127.0.0.1:{self.http.port}/ws", "token", ["lock.*", "switch.server_plug"])
        env = {**os.environ, "FAKE_CODEX_MODE": self.mode, "FAKE_CODEX_LOG": str(self.log)}
        self.codex = codex.Codex([sys.executable, str(FAKE)], env)
        self.echo = bridge.EchoLink()
        self.assistant = bridge.Assistant(bridge.Options(), self.codex, self.home, self.echo)
        echo_server = await asyncio.start_server(self.echo.accept, "127.0.0.1", 0)
        self.ha.echo.port = echo_server.sockets[0].getsockname()[1]
        wyoming = await asyncio.start_server(self.assistant.wyoming, "127.0.0.1", 0)
        self.wyoming_port = wyoming.sockets[0].getsockname()[1]
        self.servers = [echo_server, wyoming]
        await self.codex.start("test")
        self.assistant.account = await asyncio.wait_for(
            codex.sign_in(self.codex, self.assistant.show_login, self.assistant.signed_in), 10
        )
        return self

    async def stop(self) -> None:
        for server in self.servers:
            server.close()
        await self.codex.stop()
        await self.home.close()
        await self.http.close()

    def codex_log(self) -> list[dict]:
        return [json.loads(line) for line in self.log.read_text().splitlines()] if self.log.exists() else []

    def requests(self, method: str) -> list[dict]:
        return [item["params"] for item in self.codex_log() if item.get("method") == method]


@pytest.fixture
async def rig(tmp_path):
    rigs: list[Rig] = []

    async def make(mode: str) -> Rig:
        rigs.append(Rig(mode, tmp_path))
        return await rigs[-1].start()

    yield make
    for r in rigs:
        await r.stop()


async def ask(port: int, *events):
    async with AsyncTcpClient("127.0.0.1", port) as client:
        for event in events:
            await client.write_event(event.event())
        return await asyncio.wait_for(client.read_event(), 30)


async def until(check, seconds: float = 15) -> None:
    for _ in range(int(seconds * 20)):
        if check():
            return
        await asyncio.sleep(0.05)
    raise AssertionError("timed out")


async def test_the_wake_word_starts_a_live_call_whose_audio_crosses_both_ways(rig):
    r = await rig("ok")
    info = Info.from_event(await ask(r.wyoming_port, Describe()))
    assert {"es-ES", "es"} <= set(info.asr[0].models[0].languages) and info.handle[0].installed
    assert not info.asr[0].requires_external_vad

    # speech-to-text answers at once, before any audio: the wake word is the whole request
    transcript = await ask(r.wyoming_port, Transcribe(language="es"), AudioStart(rate=16000, width=2, channels=1))
    assert Transcript.from_event(transcript).text

    reply = await ask(r.wyoming_port, Transcript(text="live voice"))
    assert Handled.is_type(reply.type) and Handled.from_event(reply).text == ""  # nothing for the pipeline to say

    await asyncio.wait_for(r.ha.echo.done.wait(), 20)
    talk = [c for c in r.ha.calls if c["domain"] == "esphome"]
    assert [c["service"] for c in talk] == ["echo_dot_p10_live_voice_talk"]
    assert re.fullmatch(r"[0-9a-f]{32}", talk[0]["service_data"]["key"])

    loud = [f for f in r.ha.echo.received if peak(f) > 2000]
    assert len(loud) >= 50, f"the Echo got {len(loud)} loud frames of the reply out of {len(r.ha.echo.received)}"
    await until(lambda: any(i.get("heard_loud_frames") == 25 for i in r.codex_log()))  # OpenAI's side heard the Echo
    assert any(i.get("datachannel") == "oai-events" for i in r.codex_log())

    (thread,) = r.requests("thread/start")
    assert [t["name"] for t in thread["dynamicTools"]] == ["list_entities", "get_state", "call_service"]
    assert thread["environments"] == [] and thread["ephemeral"] and thread["approvalPolicy"] == "never"
    assert thread["config"]["features.shell_tool"] is False and thread["config"]["features.unified_exec"] is False
    (start,) = r.requests("thread/realtime/start")
    assert start["version"] == "v3" and start["transport"]["type"] == "webrtc" and start["outputModality"] == "audio"
    assert "Always speak es-ES" in start["prompt"] and start["initialItems"] == [
        {"role": "developer", "text": start["prompt"]}
    ]

    (tool,) = [i["tool_result"] for i in r.codex_log() if "tool_result" in i]
    assert tool["success"] is True and json.loads(tool["contentItems"][0]["text"])["state"] == "on"

    await until(lambda: r.requests("thread/realtime/stop") and not r.assistant.busy)  # the Echo hung up


async def test_two_wake_words_at_once_start_one_call(rig):
    r = await rig("ok")
    replies = await asyncio.gather(*(ask(r.wyoming_port, Transcript(text="live voice")) for _ in range(2)))
    assert all(Handled.is_type(reply.type) for reply in replies)
    await asyncio.wait_for(r.ha.echo.done.wait(), 20)
    assert len([c for c in r.ha.calls if c["domain"] == "esphome"]) == 1
    assert len(r.requests("thread/start")) == 1


async def test_an_account_without_live_voice_says_so_once_in_the_log_aloud_and_in_home_assistant(rig, caplog):
    r = await rig("no_access")
    caplog.set_level(logging.INFO)
    reply = await ask(r.wyoming_port, Transcript(text="live voice"))
    assert NotHandled.is_type(reply.type)
    assert NotHandled.from_event(reply).text == bridge.Options().text("no_access")  # spoken by the pipeline's TTS
    errors = [rec.getMessage() for rec in caplog.records if rec.levelno >= logging.ERROR]
    assert len(errors) == 1 and errors[0].startswith("Live voice is not available for this ChatGPT account")
    assert "403" in errors[0]
    notes = [c for c in r.ha.calls if (c["domain"], c["service"]) == ("persistent_notification", "create")]
    assert len(notes) == 1 and "no access to live voice" in notes[0]["service_data"]["message"]
    assert not [c for c in r.ha.calls if c["domain"] == "esphome"]  # the Echo is not called
    assert not r.assistant.busy


async def test_sign_in_shows_the_device_code_and_clears_it_when_done(rig, caplog):
    caplog.set_level(logging.INFO)
    r = await rig("signed_out")
    assert r.assistant.account["type"] == "chatgpt"
    assert "Sign in to ChatGPT: open https://auth.openai.com/codex/device and enter the code ABCD-1234" in caplog.text
    services = [(c["service"], c["service_data"]) for c in r.ha.calls if c["domain"] == "persistent_notification"]
    assert services[0][0] == "create" and "ABCD-1234" in services[0][1]["message"]
    assert services[-1] == ("dismiss", {"notification_id": "live_voice"})
    assert r.assistant.login is None


async def test_before_sign_in_the_wake_word_asks_for_it(rig):
    r = await rig("ok")
    r.assistant.account = None
    reply = await ask(r.wyoming_port, Transcript(text="live voice"))
    assert NotHandled.from_event(reply).text == bridge.Options().text("signin")


async def test_tools_reach_only_exposed_entities_and_never_refused_ones(rig):
    r = await rig("ok")
    h = r.home
    listed = await h.run_tool("list_entities", {})
    assert listed == [{"entity_id": "light.kitchen", "name": "Cocina", "state": "on"}]  # not refused, exposed to Assist
    assert (await h.run_tool("get_state", {"entity_id": "light.kitchen"}))["state"] == "on"

    await h.run_tool("call_service", {"domain": "light", "service": "turn_off", "entity_ids": ["light.kitchen"]})
    await h.run_tool(
        "call_service", {"domain": "homeassistant", "service": "toggle", "entity_ids": ["light.kitchen"], "data": {}}
    )
    refused = [
        ("get_state", {"entity_id": "sensor.hidden"}),  # not exposed to Assist
        ("get_state", {"entity_id": "switch.server_plug"}),  # refused by entity
        ("call_service", {"domain": "lock", "service": "unlock", "entity_ids": ["lock.front"]}),  # refused by service
        ("call_service", {"domain": "switch", "service": "turn_off", "entity_ids": ["switch.server_plug"]}),
        ("call_service", {"domain": "LIGHT", "service": "turn_on", "entity_ids": ["sensor.hidden"]}),
        ("call_service", {"domain": "switch", "service": "turn_on", "entity_ids": ["light.kitchen"]}),  # wrong domain
        ("call_service", {"domain": "homeassistant", "service": "restart", "entity_ids": ["light.kitchen"]}),
        (
            "call_service",
            {"domain": "light", "service": "turn_on", "entity_ids": ["light.kitchen"], "data": {"area_id": "x"}},
        ),
        ("call_service", {"domain": "light", "service": "turn_on", "entity_ids": []}),
        ("set_state", {}),
    ]
    for name, args in refused:
        with pytest.raises(home.HomeError):
            await h.run_tool(name, args)
    h.deny = [*h.deny, "light.toggle"]  # homeassistant.toggle on a light runs light.toggle: refused too
    with pytest.raises(home.HomeError, match="light.toggle is refused"):
        await h.run_tool(
            "call_service", {"domain": "homeassistant", "service": "toggle", "entity_ids": ["light.kitchen"]}
        )
    done = [
        (c["domain"], c["service"], c["target"]) for c in r.ha.calls if c["domain"] not in ("persistent_notification",)
    ]
    assert done == [
        ("light", "turn_off", {"entity_id": ["light.kitchen"]}),
        ("homeassistant", "toggle", {"entity_id": ["light.kitchen"]}),
    ]

    # through the app server's request, as the delegated turn makes it
    result = await r.assistant.run_tool({"tool": "get_state", "arguments": json.dumps({"entity_id": "lock.front"})})
    assert result["success"] is False and "not available" in result["contentItems"][0]["text"]

    h.deny = ["call_service"]  # a tool's own name refuses the whole tool
    with pytest.raises(home.HomeError, match="refused"):
        await h.run_tool("call_service", {"domain": "light", "service": "turn_on", "entity_ids": ["light.kitchen"]})


async def test_speech_drops_the_reply_still_waiting_for_the_echo():
    received = bytearray()

    async def sink(reader, writer):
        while chunk := await reader.read(65536):
            received.extend(chunk)

    server = await asyncio.start_server(sink, "127.0.0.1", 0)
    _, writer = await asyncio.open_connection(*server.sockets[0].getsockname()[:2])
    speaker = bridge.Speaker(writer)
    for n in range(50):
        speaker.add(bytes([n + 1]) * FRAME)
    task = asyncio.create_task(speaker.run())
    await asyncio.sleep(0.1)
    speaker.drop()
    await asyncio.sleep(0.05)
    sent = len(received) // FRAME
    await asyncio.sleep(0.3)
    task.cancel()
    writer.close()
    server.close()
    assert 2 <= sent <= 8 and len(received) // FRAME == sent  # paced at 20 ms, and nothing after the cut


async def test_the_users_speech_is_the_cut_whatever_reports_it_first():
    cuts = []

    class Quiet:
        def listen(self, listener):
            return lambda: None

    call = live.Call(Quiet(), "p", "a", [], on_reply=lambda f: None, on_speech=lambda: cuts.append(1))
    call.thread = "t"
    call._notification("thread/realtime/transcript/delta", {"threadId": "t", "role": "user", "delta": "pa"})
    call._notification(
        "thread/realtime/itemAdded", {"threadId": "t", "item": {"type": "input_audio_buffer.speech_started"}}
    )
    call._event(json.dumps({"type": "input_audio_buffer.speech_started"}))
    assert len(cuts) == 3
    call._notification("thread/realtime/transcript/delta", {"threadId": "t", "role": "assistant", "delta": "Hola"})
    call._notification("thread/realtime/transcript/delta", {"threadId": "other", "role": "user", "delta": "x"})
    call._event(b"not json")
    assert len(cuts) == 3
    await call.pc.close()


@pytest.mark.parametrize(
    ("message", "no_access"),
    [
        ("unexpected status 403 Forbidden: realtime is not available for this account", True),
        ("unexpected status 401 Unauthorized: You didn't provide an API key.", True),
        ("unexpected status 500 Internal Server Error", False),
        ("no answer from OpenAI in time", False),
    ],
)
def test_refused_accounts_are_told_from_other_failures(message, no_access):
    assert live.CallError(message).no_access is no_access


def test_codex_output_never_logs_a_credential():
    line = "refresh failed: Bearer abc.def sk-proj-1234567890abc eyJhbGciOi.eyJzdWIiOi.sig"
    assert codex.redact(line) == "refresh failed: <redacted> <redacted> <redacted>"


@pytest.mark.skipif(not shutil.which(os.environ.get("ZIG", "zig")), reason="needs zig to build the Echo program")
def test_the_plugin_package_is_signed_with_a_key_kept_on_the_host(tmp_path):
    plugin = tmp_path / "plugin"
    shutil.copytree(APP / "plugin", plugin)
    zig = shutil.which(os.environ.get("ZIG", "zig"))
    subprocess.run(
        [
            zig,
            "cc",
            "-target",
            "arm-linux-musleabihf",
            "-mcpu=cortex_a7",
            "-O2",
            "-static",
            "-Wl,-z,noexecstack",
            "-s",
            f"-I{plugin / 'sdk'}",
            str(plugin / "main.c"),
            str(plugin / "sdk" / "hmplugin.c"),
            "-o",
            str(plugin / "live-voice"),
        ],
        check=True,
    )
    data = tmp_path / "data"
    path, fingerprint = bridge.plugin_package(data, plugin)
    assert path.name == "live-voice-1.hmp" and re.fullmatch(r"([0-9a-f]{4} ){3}[0-9a-f]{4}", fingerprint)
    shown = subprocess.run(
        [sys.executable, str(plugin / "sdk" / "plugcheck.py"), "show", str(path)],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    assert "author's signature: good" in shown and fingerprint in shown and "digest right" in shown
    assert (data / "plugin" / "author.key").stat().st_mode & 0o077 == 0
    assert bridge.plugin_package(data, plugin)[1] == fingerprint  # the same key at every start: updates install


def test_options_documented_and_consistent():
    config = yaml.safe_load((APP / "config.yaml").read_text())
    options, schema = config["options"], config["schema"]
    defaults = bridge.Options()
    assert options == {"instructions": "", "language": "es-ES", "voice": "", "deny_tools": list(defaults.deny_tools)}
    assert set(schema) == set(options)
    assert defaults.language == options["language"]
    names = yaml.safe_load((APP / "translations" / "en.yaml").read_text())["configuration"]
    assert set(names) == set(options)
    assert config["version"] == bridge.VERSION and config["ingress_port"] == bridge.INGRESS_PORT
    manifest = json.loads((APP / "plugin" / "manifest.json").read_text())
    assert manifest["capabilities"]["net.server"][0]["ports"] == [bridge.ECHO_PORT]
    plugin_id, action = manifest["id"], manifest["capabilities"]["ha.actions"][0]["name"]
    assert bridge.TALK_SERVICE == f"_p{len(plugin_id)}_{plugin_id.replace('-', '_')}_{action}"
    assert tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["version"]  # one project, two apps


def test_options_load_trims_and_keeps_defaults(tmp_path):
    (tmp_path / "options.json").write_text(
        json.dumps({"instructions": "  Eres la voz de la casa.  ", "language": "", "deny_tools": [" lock.* ", ""]})
    )
    opts = bridge.Options.load(tmp_path / "options.json")
    assert (opts.instructions, opts.language, opts.voice, opts.deny_tools) == (
        "Eres la voz de la casa.",
        "es-ES",
        "",
        ("lock.*",),
    )
    assert opts.prompt().endswith("\n\nEres la voz de la casa.") and opts.text("failed").startswith("No he podido")
    assert bridge.Options(language="en-GB").text("failed") == "I could not start live voice."
