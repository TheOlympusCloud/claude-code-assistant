"""Spoken confirmation and refusal: which calls need a yes, which are refused, and what counts as a yes."""

import json
import os
import subprocess
import sys

import pytest
from conftest import ROOT
from gate import DEFAULT_CONFIRM, DEFAULT_DENY, is_affirmative, matching_call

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
    direct = matching_call(DEFAULT_CONFIRM, "mcp__ha__ha_config_remove_automation", {"identifier": "a1"})
    proxied = matching_call(
        DEFAULT_CONFIRM,
        "mcp__ha__ha_call_delete_tool",
        {"name": "ha_config_remove_automation", "arguments": '{"identifier": "a1"}'},
    )
    assert direct == proxied == "ha_config_remove_automation"


def test_service_calls_match_on_service_and_entity():
    unlock = matching_call(
        DEFAULT_CONFIRM, "mcp__ha__ha_call_service", {"domain": "lock", "service": "unlock", "entity_id": "lock.front"}
    )
    assert unlock == "ha_call_service lock.front lock.unlock"
    light = matching_call(
        DEFAULT_CONFIRM,
        "mcp__ha__ha_call_service",
        {"domain": "light", "service": "turn_on", "entity_id": "light.desk"},
    )
    assert light is None
    plug = matching_call(
        ["switch.server_*"],
        "mcp__ha__ha_call_service",
        {"domain": "switch", "service": "turn_off", "target": {"entity_id": ["switch.server_ups"]}},
    )
    assert plug == "ha_call_service switch.server_ups switch.turn_off"


def test_bulk_control_is_looked_through():
    key = matching_call(
        DEFAULT_CONFIRM,
        "mcp__ha__ha_bulk_control",
        {"operations": [{"entity_id": "light.a", "action": "turn_on"}, {"entity_id": "lock.door", "action": "unlock"}]},
    )
    assert key == "ha_bulk_control light.a light.turn_on lock.door lock.unlock"


def test_a_yes_for_one_entity_does_not_cover_another():
    one = matching_call(
        DEFAULT_CONFIRM, "mcp__ha__ha_call_service", {"domain": "lock", "service": "unlock", "entity_id": "lock.front"}
    )
    other = matching_call(
        DEFAULT_CONFIRM, "mcp__ha__ha_call_service", {"domain": "lock", "service": "unlock", "entity_id": "lock.back"}
    )
    assert one != other


def test_read_tools_pass():
    assert matching_call(DEFAULT_CONFIRM, "mcp__ha__ha_get_state", {"entity_id": "sensor.x"}) is None
    assert matching_call(DEFAULT_CONFIRM, "Read", {"file_path": "HOME.md"}) is None
    assert matching_call(["lock.*"], "Read", {"file_path": "lock.md"}) is None  # a note, not an entity


PLUG = "switch.sonoff_10027ba65e"


@pytest.mark.parametrize(
    "call",
    [
        {"domain": "switch", "service": "turn_off", "target": {"area_id": "studio"}},
        {"domain": "switch", "service": "turn_off", "target": {"device_id": ["d1", "d2"]}},
        {"domain": "switch", "service": "turn_off", "target": {"floor_id": "ground"}},
        {"domain": "switch", "service": "turn_off", "label_id": "rack"},
        {"domain": "switch", "service": "turn_off", "entity_id": "all"},
        {"domain": "homeassistant", "service": "turn_off", "entity_id": "all"},
        {"domain": "homeassistant", "service": "turn_off", "target": {"area_id": "studio"}},
    ],
)
def test_calls_that_do_not_name_their_entities_reach_every_entity_of_their_domain(call):
    assert matching_call([PLUG], "mcp__ha__ha_call_service", call)


def test_wide_targets_stay_in_their_domain_and_each_needs_its_own_yes():
    light = {"domain": "light", "service": "turn_off", "target": {"area_id": "studio"}}
    assert matching_call([PLUG], "mcp__ha__ha_call_service", light) is None
    studio = matching_call(
        [PLUG], "mcp__ha__ha_call_service", {"domain": "switch", "service": "turn_off", "area_id": "studio"}
    )
    bedroom = matching_call(
        [PLUG], "mcp__ha__ha_call_service", {"domain": "switch", "service": "turn_off", "area_id": "bedroom"}
    )
    assert studio and bedroom and studio != bedroom


def test_bulk_control_by_area_reaches_every_domain():
    call = {"operations": [{"area_id": "studio", "action": "turn_off"}]}
    assert matching_call([PLUG], "mcp__ha__ha_bulk_control", call)


SCRIPT_YAML = """sequence:
  - action: switch.turn_off
    target:
      entity_id: Switch.Sonoff_10027BA65E
"""


@pytest.mark.parametrize(
    "inner",
    [
        {"domain": "switch", "service": "turn_off", "entity_id": "Switch.Sonoff_10027BA65E"},
        {"domain": "Switch", "service": "turn_off", "entity_id": "ALL"},
        {
            "ws_command": "call_service",
            "data": {"domain": "switch", "service": "turn_off", "service_data": {"entity_id": PLUG}},
        },
        json.dumps({"script_id": "night", "config": SCRIPT_YAML}),
    ],
)
def test_a_listed_entity_is_found_anywhere_in_a_call_whatever_its_case(inner):
    name = "ha_config_set_script" if isinstance(inner, str) else "ha_call_service"
    assert matching_call([PLUG], "mcp__ha__ha_call_write_tool", {"name": name, "arguments": inner})


def test_patterns_and_tool_names_ignore_case():
    assert matching_call(["SWITCH.sonoff_*"], "mcp__ha__ha_get_state", {"entity_id": PLUG})
    assert matching_call(["ha_restart"], "mcp__ha__ha_call_write_tool", {"name": "HA_Restart"}) == "ha_restart"


def test_refused_by_default_instead_of_asked():
    for tool in ("ha_manage_security_policy", "ha_dev_manage_tools", "ha_manage_custom_tool"):
        assert matching_call(DEFAULT_DENY, f"mcp__ha__{tool}", {})
        assert matching_call(DEFAULT_CONFIRM, f"mcp__ha__{tool}", {}) is None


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


def test_hook_refusal_wins_over_confirmation_and_a_given_yes(tmp_path):
    plug = {"domain": "switch", "service": "turn_off", "entity_id": "switch.sonoff_10027ba65e"}
    key = "ha_call_service switch.sonoff_10027ba65e switch.turn_off"
    state = tmp_path / "state.json"
    state.write_text(
        json.dumps({"confirm": ["switch.*"], "deny": ["switch.sonoff_10027ba65e"], "allowed": [key], "pending": []})
    )
    result = run_hook(state, "mcp__ha__ha_call_service", plug)
    assert result.returncode == 2 and "Refused" in result.stderr
    assert json.loads(state.read_text())["pending"] == []  # nothing to say yes to


@pytest.mark.parametrize(
    "call",
    [
        {"domain": "switch", "service": "turn_off", "target": {"area_id": "studio"}},
        {"domain": "homeassistant", "service": "turn_off", "entity_id": "all"},
    ],
)
def test_hook_refuses_calls_that_reach_a_refused_entity_without_naming_it(tmp_path, call):
    state = tmp_path / "state.json"
    state.write_text(json.dumps({"confirm": [], "deny": [PLUG], "allowed": [], "pending": []}))
    result = run_hook(state, "mcp__ha__ha_call_service", call)
    assert result.returncode == 2 and "Refused" in result.stderr


@pytest.mark.parametrize("depth", [5_000, 200_000])  # too deep to walk, too deep to parse
def test_hook_blocks_a_call_it_cannot_check(tmp_path, depth):
    state = tmp_path / "state.json"
    state.write_text(json.dumps({"confirm": [], "deny": [PLUG], "allowed": [], "pending": []}))
    nested = "[" * depth + "]" * depth
    result = run_hook(state, "mcp__ha__ha_call_service", {"domain": "switch", "service": "turn_off", "data": nested})
    assert result.returncode == 2 and "could not check" in result.stderr
