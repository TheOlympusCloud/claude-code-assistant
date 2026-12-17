"""Shared fixtures: the add-on server running against a fake Claude Code."""

import json
import os
import sys
from pathlib import Path

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "claude_voice" / "app"))

import server  # noqa: E402

FAKE = Path(__file__).with_name("fake_claude.py")
TOKEN = "sk-ant-oat01-" + "x" * 40


@pytest.fixture(autouse=True)
def hermetic_git(monkeypatch):
    """Ignore this machine's git configuration and hooks; the add-on image has none.

    The tests only push to bare repositories in temporary directories.
    """
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", "/dev/null")
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    for name in [n for n in os.environ if n.startswith(("GIT_CONFIG_COUNT", "GIT_CONFIG_KEY_", "GIT_CONFIG_VALUE_"))]:
        monkeypatch.delenv(name)


@pytest.fixture
def data(tmp_path, monkeypatch):
    monkeypatch.setattr(server, "DATA", tmp_path)
    monkeypatch.setattr(server, "CLAUDE", [sys.executable, str(FAKE)])
    monkeypatch.setenv("FAKE_CLAUDE_LOG", str(tmp_path / "fake.log"))
    monkeypatch.setenv("ANTHROPIC_API_KEY", "must-not-reach-claude")
    monkeypatch.delenv("SUPERVISOR_TOKEN", raising=False)
    return tmp_path


def fake_runs(data):
    """What each fake Claude process saw at start."""
    path = data / "fake.log"
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


@pytest.fixture
async def addon(data):
    """Start the add-on with the given options; returns (client, api headers)."""
    clients = []

    async def start(**options):
        app = server.create_app({**server.DEFAULTS, "claude_token": TOKEN, **options})
        client = TestClient(TestServer(app))
        await client.start_server()
        clients.append(client)
        return client, {"Authorization": f"Bearer {app[server.API_KEY]}"}

    yield start
    for client in clients:
        await client.close()


@pytest.fixture
async def supervisor(monkeypatch):
    """A stand-in Supervisor that records what the add-on posts to it."""
    posts = []

    async def record(request):
        posts.append((request.path, await request.json()))
        return web.json_response({"result": "ok"})

    app = web.Application()
    app.router.add_post("/{tail:.*}", record)
    test_server = TestServer(app)
    await test_server.start_server()
    monkeypatch.setattr(server, "SUPERVISOR", str(test_server.make_url("")).rstrip("/"))
    monkeypatch.setenv("SUPERVISOR_TOKEN", "supervisor-secret")
    yield posts
    await test_server.close()
