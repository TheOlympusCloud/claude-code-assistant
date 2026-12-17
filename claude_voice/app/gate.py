"""Spoken confirmation for risky tool calls.

A tool call that matches one of the add-on's ``confirm_tools`` patterns is
blocked until the user agrees: the hook blocks the first call and records it
as pending; Claude says what it wants to do and asks; if the user's next
message is a plain yes, the server allows exactly the pending calls for that
one turn and Claude repeats them.

A pattern (shell wildcards) matches any of: the tool name without the
``mcp__ha__`` prefix (``ha_restart``, ``ha_config_remove_*``, or a built-in
tool such as ``Write``), a service a call would run (``lock.unlock``,
``alarm_control_panel.*``) or an entity it targets (``switch.server_plug``).
ha-mcp's search proxies (``ha_call_write_tool`` and friends) are resolved to
the tool they call, so they cannot be used to get around the list.
"""

from __future__ import annotations

import fnmatch
import json
import re
import unicodedata
from typing import Any

HA_PREFIX = "mcp__ha__"
PROXIES = {"ha_call_read_tool", "ha_call_write_tool", "ha_call_delete_tool", "ha_call_tool"}

DEFAULT_CONFIRM = [
    # deleting
    "ha_config_remove_*",
    "ha_config_delete_*",
    "ha_remove_*",
    "ha_delete_file",
    # restarts, updates, integrations, apps, backups, files, security
    "ha_restart",
    "ha_reload_core",
    "homeassistant.restart",
    "homeassistant.stop",
    "ha_manage_updates",
    "update.install",
    "ha_manage_hacs",
    "ha_manage_app",
    "hassio.*",
    "ha_set_integration",
    "ha_manage_backup",
    "ha_write_file",
    "ha_config_set_yaml",
    "ha_manage_security_policy",
    "ha_dev_manage_*",
    "ha_manage_custom_tool",
    # locks, alarms, cameras
    "lock.*",
    "alarm_control_panel.*",
    "camera.*",
    "ha_get_camera_image",
]

_YES = re.compile(
    r"^\W*(si|claro|vale|venga|dale|hazlo|adelante|de acuerdo|confirmo|confirmado|correcto|"
    r"afirmativo|por supuesto|por favor|ok|okay|yes|yep|yeah|sure|do it|go ahead|confirm)\b"
)
_NO = re.compile(
    r"\b(no|nunca|cancela|cancelar|cancelalo|espera|detente|alto|mejor no|tampoco|todavia no|"
    r"not|don'?t|never|cancel|wait|stop)\b"
)


def _plain(text: str) -> str:
    folded = unicodedata.normalize("NFKD", text or "").encode("ascii", "ignore").decode()
    return folded.lower().strip()


def is_affirmative(text: str) -> bool:
    """A yes with no 'no' anywhere: 'sí, pero no' asks again rather than acts."""
    plain = _plain(text)
    return bool(_YES.match(plain)) and not _NO.search(plain)


def _obj(value: Any) -> Any:
    if isinstance(value, str) and value.strip()[:1] in "{[":
        try:
            return json.loads(value)
        except ValueError:
            return value
    return value


def effective_call(tool_name: str, tool_input: Any) -> tuple[str, dict[str, Any]]:
    """Bare tool name and arguments, looking through ha-mcp's proxy tools."""
    name = tool_name[len(HA_PREFIX) :] if tool_name.startswith(HA_PREFIX) else tool_name
    args = _obj(tool_input)
    args = args if isinstance(args, dict) else {}
    if name in PROXIES:
        inner = str(args.get("name") or args.get("tool_name") or "").strip()
        if inner:
            inner_args = _obj(args.get("arguments") or args.get("args") or {})
            return inner.removeprefix(HA_PREFIX), inner_args if isinstance(inner_args, dict) else {}
    return name, args


def _entities(value: Any) -> list[str]:
    value = _obj(value)
    if isinstance(value, str):
        return [e.strip() for e in value.split(",") if e.strip()]
    if isinstance(value, list):
        return [str(e) for e in value]
    return []


def targets(name: str, args: dict[str, Any]) -> list[str]:
    """Services (domain.service) and entities a call acts on."""
    out: list[str] = []
    ops = [args]
    if name == "ha_bulk_control":
        listed = _obj(args.get("operations"))
        ops = [o for o in map(_obj, listed if isinstance(listed, list) else []) if isinstance(o, dict)]
    for op in ops:
        entities = _entities(op.get("entity_id"))
        for key in ("target", "data", "service_data"):
            sub = _obj(op.get(key))
            if isinstance(sub, dict):
                entities += _entities(sub.get("entity_id"))
        out += entities
        domain, service = str(op.get("domain") or "").strip(), str(op.get("service") or "").strip()
        action = str(op.get("action") or args.get("action") or "").strip()
        if domain and service:
            out.append(f"{domain}.{service}")
        elif action:
            out += [f"{e.split('.', 1)[0]}.{action}" for e in entities]
    return out


def needs_confirmation(patterns: list[str], tool_name: str, tool_input: Any) -> str | None:
    """A key for the call (tool plus what it acts on) if a pattern matches it, else None.

    The same call repeated after a yes gives the same key; a different
    service or entity does not, so one yes never covers another action.
    """
    name, args = effective_call(tool_name, tool_input)
    acts_on = sorted(set(targets(name, args)))
    if any(fnmatch.fnmatchcase(c, p) for p in patterns for c in [name, *acts_on]):
        return " ".join([name, *acts_on])
    return None
