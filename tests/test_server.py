"""The add-on's HTTP API, sessions, timeouts and secrets, against a fake Claude Code."""

import asyncio
import json
import logging
import subprocess
import tomllib

import server
import yaml
from conftest import ROOT, TOKEN, fake_runs


async def ask(client, headers, text, conversation_id="c1", **extra):
    resp = await client.post(
        "/conversation", headers=headers, json={"text": text, "conversation_id": conversation_id, **extra}
    )
    chunks = []
    if resp.status == 200:
        async for chunk in resp.content.iter_any():
            chunks.append(chunk.decode())
    return resp.status, "".join(chunks), chunks


async def test_rejects_requests_without_the_key(addon):
    client, _ = await addon()
    assert (await client.post("/conversation", json={"text": "hola"})).status == 401
    assert (await client.get("/health", headers={"Authorization": "Bearer wrong"})).status == 401


async def test_streams_the_reply_and_joins_text_blocks(addon):
    client, headers = await addon()
    status, text, chunks = await ask(client, headers, "hola")
    assert status == 200
    assert text == "echo: hola"  # two text blocks, as around a tool call, joined by a space
    assert len(chunks) >= 1


async def test_keeps_one_process_per_conversation_and_a_warm_spare(addon, data):
    client, headers = await addon()
    await asyncio.sleep(0.5)  # the spare starts with the add-on
    assert len(fake_runs(data)) == 1
    _, first, _ = await ask(client, headers, "whoami", "a")
    _, again, _ = await ask(client, headers, "whoami", "a")
    _, other, _ = await ask(client, headers, "whoami", "b")
    assert first == again  # same conversation, same open process
    assert other != first  # a new conversation takes the spare
    await asyncio.sleep(0.5)
    assert len(fake_runs(data)) == 3  # the spare for a, the spare for b, a new spare


async def test_long_turn_says_it_is_still_working_and_fires_the_late_reply(addon, supervisor):
    client, headers = await addon(reply_timeout=1, still_working_message="Sigo con ello.")
    status, text, _ = await ask(client, headers, "slow:2 hecho", device_id="dev1")
    assert status == 200
    assert text == "Sigo con ello."
    for _ in range(50):
        if any(path.endswith("/events/claude_voice_reply") for path, _ in supervisor):
            break
        await asyncio.sleep(0.1)
    event = next(body for path, body in supervisor if path.endswith("/events/claude_voice_reply"))
    assert event == {"conversation_id": "c1", "device_id": "dev1", "text": "echo: hecho"}


async def test_announces_itself_for_discovery(addon, supervisor):
    _, headers = await addon()
    discovery = next(body for path, body in supervisor if path == "/discovery")
    assert discovery["service"] == "claude_voice"
    assert headers["Authorization"] == f"Bearer {discovery['config']['api_key']}"


async def test_error_before_any_text_is_reported_as_an_error(addon):
    client, headers = await addon(error_message="No puedo.")
    resp = await client.post("/conversation", headers=headers, json={"text": "error", "conversation_id": "c"})
    assert resp.status == 502
    assert (await resp.json()) == {"error": "No puedo."}


async def test_a_dead_process_is_replaced(addon):
    client, headers = await addon()
    resp = await client.post("/conversation", headers=headers, json={"text": "die", "conversation_id": "c"})
    assert resp.status == 502
    status, text, _ = await ask(client, headers, "hola", "c")
    assert (status, text) == (200, "echo: hola")


async def test_options_reach_claude_and_secrets_stay_where_they_belong(addon, data, caplog):
    caplog.set_level(logging.DEBUG)
    client, headers = await addon(
        model="sonnet",
        effort="medium",
        instructions="Llámame Pablo.",
        ha_mcp_url="http://127.0.0.1:9584/private_secretpath",
    )
    await ask(client, headers, "stderr-token")
    await asyncio.sleep(0.3)
    run = fake_runs(data)[0]
    argv = run["argv"]
    assert argv[argv.index("--model") + 1] == "sonnet"
    assert argv[argv.index("--effort") + 1] == "medium"
    assert argv[argv.index("--permission-mode") + 1] == "dontAsk"
    assert "--restricted" in argv and "--dangerously-skip-permissions" not in argv
    assert "Llámame Pablo." in argv[argv.index("--system-prompt") + 1]
    assert server.DENY_PROMPT in argv[argv.index("--system-prompt") + 1]
    assert argv[argv.index("--allowedTools") + 1] == "mcp__ha"
    mcp = json.loads((data / "mcp.json").read_text())
    assert mcp["mcpServers"]["ha"]["url"].endswith("/private_secretpath")
    assert (data / "mcp.json").stat().st_mode & 0o077 == 0
    # The token goes to Claude Code only as the subscription token; no API key, no Supervisor token.
    assert run["oauth"] == TOKEN
    assert run["api_key"] is False and run["supervisor_token"] is False
    assert run["home"] == str(data / "home")
    # Nothing the add-on logs carries the token or the ha-mcp secret path, even when Claude prints it.
    logged = "\n".join(r.getMessage() for r in caplog.records)
    assert "debug token=<redacted>" in logged
    assert TOKEN not in logged and "private_secretpath" not in logged


async def test_spoken_yes_allows_exactly_the_blocked_call(addon):
    client, headers = await addon()
    _, text, _ = await ask(client, headers, "tool:mcp__ha__ha_restart")
    assert text.startswith("BLOCKED Confirmation required")
    _, text, _ = await ask(client, headers, "Sí, hazlo tool:mcp__ha__ha_restart")
    assert text == "RAN mcp__ha__ha_restart"
    # The yes covered one turn only.
    _, text, _ = await ask(client, headers, "tool:mcp__ha__ha_restart")
    assert text.startswith("BLOCKED")


async def test_a_refused_call_stays_refused_after_a_spoken_yes(addon):
    client, headers = await addon(
        confirm_tools=["switch.*"], deny_tools=[*server.DEFAULTS["deny_tools"], "switch.sonoff_10027ba65e"]
    )
    plug = '{"domain": "switch", "service": "turn_off", "entity_id": "switch.sonoff_10027ba65e"}'
    for call in ("tool:mcp__ha__ha_manage_security_policy", f"tool:mcp__ha__ha_call_service {plug}"):
        _, text, _ = await ask(client, headers, call)
        assert text.startswith("BLOCKED Refused")
        _, text, _ = await ask(client, headers, f"Sí, hazlo {call}")
        assert text.startswith("BLOCKED Refused")


async def test_anything_but_a_plain_yes_cancels_the_pending_call(addon):
    client, headers = await addon()
    await ask(client, headers, "tool:mcp__ha__ha_restart")
    _, text, _ = await ask(client, headers, "sí, pero no ahora tool:mcp__ha__ha_restart")
    assert text.startswith("BLOCKED")


async def test_unlisted_tools_run_without_asking(addon):
    client, headers = await addon()
    _, text, _ = await ask(client, headers, 'tool:mcp__ha__ha_get_state {"entity_id": "sensor.t"}')
    assert text == "RAN mcp__ha__ha_get_state"


async def test_knowledge_repo_is_cloned_and_edits_are_pushed(addon, data, tmp_path_factory):
    origin = tmp_path_factory.mktemp("origin") / "knowledge.git"
    seed = tmp_path_factory.mktemp("seed")
    git = lambda *a, cwd=seed: subprocess.run(["git", *a], cwd=cwd, check=True, capture_output=True)  # noqa: E731
    git("init", "-q", "-b", "main")
    (seed / "HOME.md").write_text("# Home\n")
    git("add", ".")
    git("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "init")
    git("clone", "-q", "--bare", str(seed), str(origin))

    key = "-----BEGIN OPENSSH PRIVATE KEY----- AAAA BBBB -----END OPENSSH PRIVATE KEY-----"
    client, headers = await addon(
        repo_url=f"file://{origin}", repo_deploy_key=key, git_name="Pablo", git_email="pablo@example.com"
    )
    assert (data / "knowledge" / "HOME.md").exists()
    status, _, _ = await ask(client, headers, "write:PREFERENCES.md")
    assert status == 200
    for _ in range(50):
        log = subprocess.run(
            ["git", "log", "-1", "--format=%an <%ae> %s", "main"], cwd=origin, capture_output=True, text=True
        ).stdout.strip()
        if "PREFERENCES.md" in log:
            break
        await asyncio.sleep(0.1)
    assert log == "Pablo <pablo@example.com> notes: update PREFERENCES.md"
    run = fake_runs(data)[-1]
    assert run["cwd"] == str(data / "knowledge")
    argv = run["argv"]
    assert argv[argv.index("--tools") + 1] == "Read,Glob,Grep,Edit,Write"


def test_config_yaml_defaults_match_the_code():
    config = yaml.safe_load((ROOT / "claude_voice" / "config.yaml").read_text())
    options = config["options"]
    assert options["confirm_tools"] == server.DEFAULTS["confirm_tools"]
    assert options["deny_tools"] == server.DEFAULTS["deny_tools"]
    for key in ("model", "effort", "reply_timeout", "still_working_message", "error_message", "repo_branch"):
        assert options[key] == server.DEFAULTS[key], key
    assert set(config["schema"]) == set(server.DEFAULTS)


def test_empty_options_that_need_a_value_get_the_default(data):
    (data / "options.json").write_text(json.dumps({"model": " ", "repo_branch": "", "instructions": ""}))
    options = server.load_options()
    assert (options["model"], options["repo_branch"]) == ("haiku", "main")
    assert options["instructions"] == ""
    assert options["confirm_tools"] == server.DEFAULTS["confirm_tools"]


def test_app_integration_and_project_share_one_version():
    config = yaml.safe_load((ROOT / "claude_voice" / "config.yaml").read_text())
    manifest = json.loads((ROOT / "custom_components" / "claude_voice" / "manifest.json").read_text())
    project = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]
    assert config["version"] == manifest["version"] == project["version"] == server.VERSION
