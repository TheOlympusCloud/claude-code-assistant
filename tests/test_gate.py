"""Spoken confirmation: which calls need a yes, and what counts as one."""

import json
import os
import subprocess
import sys

import pytest
from conftest import ROOT
from gate import DEFAULT_CONFIRM, is_affirmative, needs_confirmation

HOOK = ROOT / "claude_voice" / "app" / "hook.py"


@pytest.mark.parametrize(
    "text", ["Sí", "si", "sí, hazlo", "Vale.", "venga", "de acuerdo", "OK", "yes please", "Adelante"]
)
def test_yes(text):
    assert is_affirmative(text)


@pytest.mark.parametrize(
    "text",
    ["no", "sí, pero no ahora", "mejor no", "espera", "¿qué?", "apaga la luz", "vale, cancela", "yes, but wait", ""],
)
def test_not_yes(text):
    assert not is_affirmative(text)


def test_direct_tool_and_proxy_need_the_same_yes():
    direct = needs_confirmation(DEFAULT_CONFIRM, "mcp__ha__ha_config_remove_automation", {"identifier": "a1"})
    proxied = needs_confirmation(
        DEFAULT_CONFIRM,
        "mcp__ha__ha_call_delete_tool",
        {"name": "ha_config_remove_automation", "arguments": '{"identifier": "a1"}'},
    )
    assert direct == proxied == "ha_config_remove_automation"


def test_service_calls_match_on_service_and_entity():
    unlock = needs_confirmation(
        DEFAULT_CONFIRM, "mcp__ha__ha_call_service", {"domain": "lock", "service": "unlock", "entity_id": "lock.front"}
    )
    assert unlock == "ha_call_service lock.front lock.unlock"
    light = needs_confirmation(
        DEFAULT_CONFIRM,
        "mcp__ha__ha_call_service",
        {"domain": "light", "service": "turn_on", "entity_id": "light.desk"},
    )
    assert light is None
    plug = needs_confirmation(
        ["switch.server_*"],
        "mcp__ha__ha_call_service",
        {"domain": "switch", "service": "turn_off", "target": {"entity_id": ["switch.server_ups"]}},
    )
    assert plug == "ha_call_service switch.server_ups switch.turn_off"


def test_bulk_control_is_looked_through():
    key = needs_confirmation(
        DEFAULT_CONFIRM,
        "mcp__ha__ha_bulk_control",
        {"operations": [{"entity_id": "light.a", "action": "turn_on"}, {"entity_id": "lock.door", "action": "unlock"}]},
    )
    assert key == "ha_bulk_control light.a light.turn_on lock.door lock.unlock"


def test_a_yes_for_one_entity_does_not_cover_another():
    one = needs_confirmation(
        DEFAULT_CONFIRM, "mcp__ha__ha_call_service", {"domain": "lock", "service": "unlock", "entity_id": "lock.front"}
    )
    other = needs_confirmation(
        DEFAULT_CONFIRM, "mcp__ha__ha_call_service", {"domain": "lock", "service": "unlock", "entity_id": "lock.back"}
    )
    assert one != other


def test_read_tools_pass():
    assert needs_confirmation(DEFAULT_CONFIRM, "mcp__ha__ha_get_state", {"entity_id": "sensor.x"}) is None
    assert needs_confirmation(DEFAULT_CONFIRM, "Read", {"file_path": "HOME.md"}) is None


def run_hook(state_file, tool, tool_input):
    env = {**os.environ, "CLAUDE_VOICE_STATE": str(state_file)}
    env.pop("CLAUDE_VOICE_DATA", None)
    event = json.dumps({"tool_name": tool, "tool_input": tool_input})
    return subprocess.run([sys.executable, str(HOOK)], input=event, env=env, capture_output=True, text=True)


def test_hook_blocks_records_and_then_allows(tmp_path):
    state = tmp_path / "state.json"
    state.write_text(json.dumps({"confirm": DEFAULT_CONFIRM, "allowed": [], "pending": []}))
    result = run_hook(state, "mcp__ha__ha_restart", {})
    assert result.returncode == 2 and "Confirmation required" in result.stderr
    assert json.loads(state.read_text())["pending"] == ["ha_restart"]
    state.write_text(json.dumps({"confirm": DEFAULT_CONFIRM, "allowed": ["ha_restart"], "pending": []}))
    assert run_hook(state, "mcp__ha__ha_restart", {}).returncode == 0
    assert run_hook(state, "mcp__ha__ha_get_state", {"entity_id": "sensor.x"}).returncode == 0


def test_hook_without_state_blocks_everything(tmp_path):
    result = run_hook(tmp_path / "missing.json", "mcp__ha__ha_get_state", {})
    assert result.returncode == 2
