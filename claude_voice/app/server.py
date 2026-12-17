#!/usr/bin/env python3
"""Claude Voice add-on: Claude Code as a fast conversation agent for Home Assistant Assist.

Keeps Claude Code sessions open (stream-json in and out), one per Assist
conversation plus one warm spare, so a question costs one model round trip
instead of a process start. Replies are streamed to the Claude Voice
integration as plain text so speech can start before the answer is complete.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import secrets
import shlex
import sys
import time
import uuid
from pathlib import Path
from typing import Any

from aiohttp import ClientSession, ClientTimeout, web
from gate import DEFAULT_CONFIRM, DEFAULT_DENY, is_affirmative
from knowledge import Knowledge

VERSION = "0.2.0"
DATA = Path(os.environ.get("CLAUDE_VOICE_DATA", "/data"))
HOST = os.environ.get("CLAUDE_VOICE_HOST", "127.0.0.1")
PORT = int(os.environ.get("CLAUDE_VOICE_PORT", "8765"))
CLAUDE = shlex.split(os.environ.get("CLAUDE_BIN", "claude"))
SUPERVISOR = os.environ.get("SUPERVISOR_URL", "http://supervisor")
HOOK = Path(__file__).with_name("hook.py")

IDLE_SECONDS = 300  # Assist keeps a conversation id for 5 minutes; so do we
MAX_SESSIONS = 3  # open conversations besides the warm spare
MAX_TURN_SECONDS = 600  # a turn still running after this is killed
MAX_TEXT = 4000
FILE_TOOLS = ["Read", "Glob", "Grep", "Edit", "Write"]

DEFAULTS: dict[str, Any] = {
    "claude_token": "",
    "model": "haiku",
    "effort": "low",
    "instructions": "",
    "ha_mcp_url": "",
    "confirm_tools": DEFAULT_CONFIRM,
    "deny_tools": DEFAULT_DENY,
    "reply_timeout": 25,
    "still_working_message": "Sigo con ello; te aviso cuando termine.",
    "error_message": "Lo siento, ahora mismo no puedo responder.",
    "repo_url": "",
    "repo_branch": "main",
    "repo_deploy_key": "",
    "git_name": "",
    "git_email": "",
}

BASE_PROMPT = """You are the voice assistant of this home, running inside Home Assistant.
Your replies are spoken aloud: answer in the language of the user's message, in one or two short \
sentences of plain text, without markdown, lists, code or emoji. Say numbers and units the way a person would.
Never guess the state of the home: read it with the tools. After an action, say in a few words what you did."""

HA_PROMPT = """The "ha" tools read and control Home Assistant (states, history, devices, automations, \
scripts, scenes, dashboards, logs). If a tool you need is not listed, find it with ha_search_tools."""

REPO_PROMPT = """The current directory is the home's knowledge repository: notes about the home, its \
people, rooms, devices, routines and preferences. Read it when a question depends on that context. \
When the user asks you to remember something, or you learn a lasting fact, edit the matching note; \
your changes are committed and pushed after your reply."""

CONFIRM_PROMPT = """Some tool calls need the user's spoken yes. When one is blocked with "Confirmation \
required", ask in one short sentence; if the user's next message agrees, call the same tool again with \
the same arguments."""

DENY_PROMPT = """Calls blocked with "Refused" cannot be confirmed: do not ask, say you cannot do that."""

_LOGGER = logging.getLogger("claude_voice")
_TOKEN_LIKE = re.compile(r"sk-ant-[A-Za-z0-9_\-]+")


class ClaudeError(Exception):
    """Claude Code could not answer."""


# Options the schema lets be empty but that need a value.
NOT_EMPTY = ("model", "still_working_message", "error_message", "repo_branch")


def load_options() -> dict[str, Any]:
    """The Supervisor's validated options, with the defaults filled in. The only place defaults apply."""
    try:
        raw = json.loads((DATA / "options.json").read_text(encoding="utf-8"))
    except FileNotFoundError:
        raw = {}
    options = {**DEFAULTS, **raw}
    for key in NOT_EMPTY:
        options[key] = options[key].strip() or DEFAULTS[key]
    return options


def redact(text: str, secret_values: list[str]) -> str:
    for value in secret_values:
        if value:
            text = text.replace(value, "<redacted>")
    return _TOKEN_LIKE.sub("<redacted>", text)


class Config:
    """Everything a Claude session is started with, derived from the add-on options."""

    def __init__(self, options: dict[str, Any], knowledge: Knowledge | None) -> None:
        self.token = "".join(options["claude_token"].split())
        self.secrets = [self.token, options["ha_mcp_url"], options["repo_deploy_key"]]
        self.reply_timeout = options["reply_timeout"]
        self.still_working = options["still_working_message"]
        self.error_message = options["error_message"]
        self.confirm = options["confirm_tools"]
        self.deny = options["deny_tools"]
        repo = knowledge is not None and knowledge.ready
        ha_url = options["ha_mcp_url"].strip()

        prompt = [BASE_PROMPT]
        allowed: list[str] = []
        args = [
            *CLAUDE,
            "-p",
            "--input-format",
            "stream-json",
            "--output-format",
            "stream-json",
            "--include-partial-messages",
            "--verbose",
            "--no-session-persistence",
            "--model",
            options["model"],
            "--effort",
            options["effort"],
            # Restricted: no shell or web tools, file tools confined to the working directory,
            # no settings but ours; dontAsk denies anything the allow-list does not name.
            "--restricted",
            "--permission-mode",
            "dontAsk",
            "--strict-mcp-config",
            "--settings",
            str(self._write_settings()),
            "--tools",
            ",".join(FILE_TOOLS) if repo else "",
        ]
        if ha_url:
            mcp = DATA / "mcp.json"
            mcp.write_text(json.dumps({"mcpServers": {"ha": {"type": "http", "url": ha_url}}}), encoding="utf-8")
            mcp.chmod(0o600)
            args += ["--mcp-config", str(mcp)]
            allowed.append("mcp__ha")
            prompt.append(HA_PROMPT)
        else:
            (DATA / "mcp.json").unlink(missing_ok=True)
        if repo:
            allowed += FILE_TOOLS
            prompt.append(REPO_PROMPT)
        if self.confirm:
            prompt.append(CONFIRM_PROMPT)
        if self.deny:
            prompt.append(DENY_PROMPT)
        if allowed:
            args += ["--allowedTools", " ".join(allowed)]
        if options["instructions"].strip():
            prompt.append("Instructions from the owner:\n" + options["instructions"].strip())
        self.args = args + ["--system-prompt", "\n\n".join(prompt)]
        self.cwd = knowledge.path if repo else DATA / "workspace"
        self.cwd.mkdir(parents=True, exist_ok=True)

        blocked = {"SUPERVISOR_TOKEN", "HASSIO_TOKEN", "ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN"}
        self.env = {k: v for k, v in os.environ.items() if k not in blocked}
        self.env.update(
            HOME=str(DATA / "home"),
            DISABLE_AUTOUPDATER="1",
            CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC="1",
            CLAUDE_VOICE_DATA=str(DATA),
        )
        if self.token:
            self.env["CLAUDE_CODE_OAUTH_TOKEN"] = self.token
        if repo:
            self.env.update(knowledge.env, CLAUDE_VOICE_BRANCH=knowledge.branch)
        (DATA / "home").mkdir(parents=True, exist_ok=True)

    @staticmethod
    def _write_settings() -> Path:
        command = shlex.join([sys.executable, str(HOOK)])
        settings = {
            "hooks": {
                "PreToolUse": [{"matcher": ".*", "hooks": [{"type": "command", "command": command, "timeout": 30}]}]
            }
        }
        path = DATA / "settings.json"
        path.write_text(json.dumps(settings), encoding="utf-8")
        return path


class Session:
    """One open Claude Code process; one turn at a time."""

    def __init__(self, proc: asyncio.subprocess.Process, state: Path, config: Config) -> None:
        self.proc = proc
        self.state = state
        self.config = config
        self.lock = asyncio.Lock()
        self.last_used = time.monotonic()
        self._stderr = asyncio.create_task(self._drain_stderr())

    @classmethod
    async def start(cls, config: Config) -> Session:
        state_dir = DATA / "state"
        state_dir.mkdir(exist_ok=True)
        state = state_dir / f"{uuid.uuid4().hex}.json"
        state.write_text(
            json.dumps({"deny": config.deny, "confirm": config.confirm, "allowed": [], "pending": []}), encoding="utf-8"
        )
        proc = await asyncio.create_subprocess_exec(
            *config.args,
            cwd=str(config.cwd),
            env={**config.env, "CLAUDE_VOICE_STATE": str(state)},
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            limit=32 * 1024 * 1024,  # one stream-json line can carry a large tool result
            start_new_session=True,
        )
        return cls(proc, state, config)

    @property
    def alive(self) -> bool:
        return self.proc.returncode is None

    @property
    def busy(self) -> bool:
        return self.lock.locked()

    async def close(self) -> None:
        if self.alive:
            self.proc.kill()
            await self.proc.wait()
        self.state.unlink(missing_ok=True)

    async def _drain_stderr(self) -> None:
        while line := await self.proc.stderr.readline():
            _LOGGER.warning("claude: %s", redact(line.decode(errors="replace").rstrip(), self.config.secrets)[:500])

    def _prepare_confirmations(self, text: str) -> None:
        """Allow, for this turn only, the calls Claude asked about, if this message is a yes."""
        state = json.loads(self.state.read_text(encoding="utf-8"))
        waiting = state.get("pending") or []
        state["allowed"] = waiting if waiting and is_affirmative(text) else []
        state["pending"] = []
        self.state.write_text(json.dumps(state), encoding="utf-8")
        if waiting:
            _LOGGER.info("Confirmation %s for: %s", "given" if state["allowed"] else "not given", ", ".join(waiting))

    async def turn(self, text: str, out: asyncio.Queue) -> str:
        """Send one message; put reply chunks (str, or a ClaudeError) on ``out``, then None."""
        reply: list[str] = []
        tools: list[str] = []
        try:
            async with self.lock:
                if not self.alive:
                    raise ClaudeError("Claude Code is not running")
                self._prepare_confirmations(text)
                message = {"type": "user", "message": {"role": "user", "content": text}}
                self.proc.stdin.write((json.dumps(message) + "\n").encode())
                await self.proc.stdin.drain()
                async with asyncio.timeout(MAX_TURN_SECONDS):
                    async for chunk in self._read_reply(tools):
                        reply.append(chunk)
                        out.put_nowait(chunk)
        except (ClaudeError, TimeoutError, OSError) as err:
            if isinstance(err, TimeoutError):
                if self.alive:
                    self.proc.kill()
                err = ClaudeError(f"turn still running after {MAX_TURN_SECONDS} s")
            elif not isinstance(err, ClaudeError):
                err = ClaudeError(f"lost the Claude Code process ({type(err).__name__})")
            _LOGGER.error("Claude could not answer: %s", redact(str(err), self.config.secrets)[:500])
            out.put_nowait(err)
        finally:
            self.last_used = time.monotonic()
            out.put_nowait(None)
            _LOGGER.info("Turn finished; tools used: %s", ", ".join(tools) or "none")
        return "".join(reply)

    async def _read_reply(self, tools: list[str]):
        """Text deltas of one turn, from stream-json events, until the result event; tool names go to ``tools``."""
        streamed = False
        new_block = False
        while True:
            line = await self.proc.stdout.readline()
            if not line:
                raise ClaudeError(f"Claude Code exited (code {await self.proc.wait()})")
            try:
                event = json.loads(line)
            except ValueError:
                continue
            kind = event.get("type")
            if kind == "stream_event":
                inner = event.get("event") or {}
                if inner.get("type") == "content_block_start":
                    new_block = (inner.get("content_block") or {}).get("type") == "text"
                elif (
                    inner.get("type") == "content_block_delta"
                    and (inner.get("delta") or {}).get("type") == "text_delta"
                ):
                    text = inner["delta"].get("text") or ""
                    if new_block and streamed and text and not text[0].isspace():
                        text = " " + text  # text before and after a tool call
                    new_block = False
                    if text:
                        streamed = True
                        yield text
            elif kind == "assistant":
                content = (event.get("message") or {}).get("content") or []
                tools += [str(c.get("name")) for c in content if isinstance(c, dict) and c.get("type") == "tool_use"]
            elif kind == "result":
                if event.get("is_error"):
                    raise ClaudeError(f"{event.get('subtype')}: {str(event.get('result'))[:300]}")
                if not streamed and event.get("result"):
                    yield str(event["result"])
                return


class Pool:
    """Sessions by Assist conversation id, plus one warm spare for the next new conversation."""

    def __init__(self, config: Config) -> None:
        self.config = config
        self.sessions: dict[str, Session] = {}
        self.spare: Session | None = None
        self._filling: asyncio.Task | None = None

    async def get(self, conversation_id: str) -> Session:
        session = self.sessions.get(conversation_id)
        if session and session.alive:
            return session
        if self.spare and self.spare.alive:
            session, self.spare = self.spare, None
        else:
            session = await Session.start(self.config)
        self.sessions[conversation_id] = session
        await self._evict()
        self.refill()
        return session

    def refill(self) -> None:
        if self.spare is None and (self._filling is None or self._filling.done()):
            self._filling = asyncio.create_task(self._fill())

    async def _fill(self) -> None:
        self.spare = await Session.start(self.config)

    async def _evict(self) -> None:
        idle = sorted((s.last_used, cid) for cid, s in self.sessions.items() if not s.busy)
        while len(self.sessions) > MAX_SESSIONS and idle:
            await self.sessions.pop(idle.pop(0)[1]).close()

    async def reap(self) -> None:
        now = time.monotonic()
        for cid, session in list(self.sessions.items()):
            if not session.alive or (not session.busy and now - session.last_used > IDLE_SECONDS):
                await self.sessions.pop(cid).close()
        if self.spare and not self.spare.alive:
            await self.spare.close()
            self.spare = None
        self.refill()

    async def close(self) -> None:
        if self._filling:
            self._filling.cancel()
        for session in [*self.sessions.values(), *([self.spare] if self.spare else [])]:
            await session.close()


OPTIONS = web.AppKey("options", dict)
API_KEY = web.AppKey("api_key", str)
CONFIG = web.AppKey("config", Config)
KNOWLEDGE = web.AppKey("knowledge", Knowledge | None)
POOL = web.AppKey("pool", Pool)
REAPER = web.AppKey("reaper", asyncio.Task)
TASKS = web.AppKey("tasks", set)  # turns and background work, kept referenced until done


# --------------------------------------------------------------------------
# HTTP API used by the integration
# --------------------------------------------------------------------------


@web.middleware
async def auth(request: web.Request, handler):
    supplied = request.headers.get("Authorization", "").removeprefix("Bearer ")
    if not secrets.compare_digest(supplied.encode(), request.app[API_KEY].encode()):
        return web.json_response({"error": "unauthorized"}, status=401)
    return await handler(request)


async def handle_health(request: web.Request) -> web.Response:
    app = request.app
    return web.json_response(
        {
            "version": VERSION,
            "token_configured": bool(app[CONFIG].token),
            "ha_mcp_configured": bool(app[OPTIONS]["ha_mcp_url"].strip()),
            "repo_ready": bool(app[KNOWLEDGE] and app[KNOWLEDGE].ready),
        }
    )


async def handle_conversation(request: web.Request) -> web.StreamResponse:
    try:
        body = await request.json()
    except ValueError:
        return web.json_response({"error": "invalid json"}, status=400)
    text = str(body.get("text") or "").strip()
    if not text:
        return web.json_response({"error": "text required"}, status=400)
    if len(text) > MAX_TEXT:
        return web.json_response({"error": "text too long"}, status=413)
    if extra := str(body.get("extra_system_prompt") or "").strip():
        text = f"[Context from Home Assistant: {extra}]\n{text}"
    conversation_id = str(body.get("conversation_id") or "") or uuid.uuid4().hex

    app = request.app
    config: Config = app[CONFIG]
    started = time.monotonic()
    session = await app[POOL].get(conversation_id)
    out: asyncio.Queue = asyncio.Queue()
    turn = track(app, session.turn(text, out))
    turn.add_done_callback(lambda _: after_turn(app))

    response: web.StreamResponse | None = None
    first: float | None = None
    deadline = started + config.reply_timeout
    late = False
    try:
        while True:
            try:
                chunk = await asyncio.wait_for(out.get(), max(0.0, deadline - time.monotonic()))
            except TimeoutError:
                # Keep the pipeline alive: say we are still on it, finish in the background,
                # and fire the reply as an event when it is ready.
                late, chunk = True, config.still_working
            if chunk is None:
                break
            notice = late or isinstance(chunk, ClaudeError)
            if isinstance(chunk, ClaudeError):
                if response is None:
                    return web.json_response({"error": config.error_message}, status=502)
                chunk = config.error_message
            if response is None:
                response = web.StreamResponse(headers={"Content-Type": "text/plain; charset=utf-8"})
                await response.prepare(request)
                first = time.monotonic() - started
            elif notice:
                chunk = " " + chunk
            await response.write(chunk.encode())
            if late:
                turn.add_done_callback(
                    lambda t: track(app, announce_late(app, conversation_id, body.get("device_id"), t))
                )
                break
        if response is None:  # the turn ended without any text
            response = web.StreamResponse(headers={"Content-Type": "text/plain; charset=utf-8"})
            await response.prepare(request)
        await response.write_eof()
    except ConnectionResetError:
        _LOGGER.info("Home Assistant closed the connection; the turn goes on")
    _LOGGER.info(
        "Turn: first text after %.2f s, reply closed after %.2f s%s",
        first if first is not None else -1,
        time.monotonic() - started,
        " (finishing in the background)" if late else "",
    )
    return response


def track(app: web.Application, coro) -> asyncio.Task:
    """Run a task the app keeps a reference to until it ends."""
    task = asyncio.create_task(coro)
    app[TASKS].add(task)
    task.add_done_callback(app[TASKS].discard)
    return task


def after_turn(app: web.Application) -> None:
    knowledge: Knowledge | None = app[KNOWLEDGE]
    if knowledge and knowledge.ready:
        track(app, asyncio.to_thread(knowledge.commit_and_push))


async def supervisor_post(path: str, payload: dict[str, Any]) -> None:
    token = os.environ.get("SUPERVISOR_TOKEN")
    if not token:
        return
    try:
        async with (
            ClientSession(timeout=ClientTimeout(total=15)) as http,
            http.post(f"{SUPERVISOR}{path}", json=payload, headers={"Authorization": f"Bearer {token}"}) as resp,
        ):
            if resp.status >= 300:
                _LOGGER.warning("Supervisor %s answered %s", path, resp.status)
    except Exception as err:
        # Best effort: discovery and late-reply events must never break a turn.
        _LOGGER.warning("Supervisor %s failed: %s", path, type(err).__name__)


async def announce_late(app: web.Application, conversation_id: str, device_id: Any, turn: asyncio.Task) -> None:
    """Fire claude_voice_reply with the reply the pipeline did not wait for."""
    text = "" if turn.cancelled() or turn.exception() else turn.result()
    await supervisor_post(
        "/core/api/events/claude_voice_reply",
        {
            "conversation_id": conversation_id,
            "device_id": device_id,
            "text": text or app[CONFIG].error_message,
        },
    )


async def reaper(app: web.Application) -> None:
    while True:
        await asyncio.sleep(30)
        await app[POOL].reap()


def api_key() -> str:
    path = DATA / "api_key"
    if path.exists() and (key := path.read_text(encoding="utf-8").strip()):
        return key
    key = secrets.token_urlsafe(32)
    path.write_text(key, encoding="utf-8")
    path.chmod(0o600)
    return key


def create_app(options: dict[str, Any]) -> web.Application:
    app = web.Application(middlewares=[auth], client_max_size=64 * 1024)
    app[OPTIONS] = options
    app[API_KEY] = api_key()
    app[TASKS] = set()

    async def startup(app: web.Application) -> None:
        for stale in (DATA / "state").glob("*.json"):  # sessions of a previous run
            stale.unlink()
        knowledge = None
        if options["repo_url"].strip():
            knowledge = Knowledge(
                DATA, options["repo_url"], options["repo_branch"], options["git_name"], options["git_email"]
            )
            knowledge.install_key(options["repo_deploy_key"])
            if await asyncio.to_thread(knowledge.prepare):
                _LOGGER.info("Knowledge repository ready (%s)", "read and write" if knowledge.can_push else "read only")
        app[KNOWLEDGE] = knowledge
        app[CONFIG] = config = Config(options, knowledge)
        _LOGGER.info(
            "Claude token %s; model %s, effort %s; Home Assistant tools %s; %s refusal and %s confirmation patterns",
            "configured" if config.token else "MISSING (run 'claude setup-token')",
            options["model"],
            options["effort"],
            "connected" if options["ha_mcp_url"].strip() else "not configured",
            len(config.deny),
            len(config.confirm),
        )
        app[POOL] = Pool(config)
        app[POOL].refill()
        app[REAPER] = asyncio.create_task(reaper(app))
        await supervisor_post(
            "/discovery", {"service": "claude_voice", "config": {"host": HOST, "port": PORT, "api_key": app[API_KEY]}}
        )

    async def cleanup(app: web.Application) -> None:
        app[REAPER].cancel()
        await app[POOL].close()

    app.on_startup.append(startup)
    app.on_cleanup.append(cleanup)
    app.router.add_get("/health", handle_health)
    app.router.add_post("/conversation", handle_conversation)
    return app


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s", datefmt="%H:%M:%S")
    web.run_app(create_app(load_options()), host=HOST, port=PORT, print=None)


if __name__ == "__main__":
    main()
