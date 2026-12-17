"""Spoken confirmation for risky tool calls, and refusal of forbidden ones.

A tool call that matches one of the add-on's ``deny_tools`` patterns is
refused outright; no yes can allow it, and it wins over ``confirm_tools``.
A tool call that matches one of the ``confirm_tools`` patterns is
blocked until the user agrees: the hook blocks the first call and records it
as pending; Claude says what it wants to do and asks; if the user's next
message is a plain yes, the server allows exactly the pending calls for that
one turn and Claude repeats them.

A pattern (shell wildcards, case ignored) matches any of: the tool name
without the ``mcp__ha__`` prefix (``ha_restart``, ``ha_config_remove_*``, or a
built-in tool such as ``Write``), a service a call would run (``lock.unlock``,
``alarm_control_panel.*``), or anything shaped like an entity id or service
anywhere in an ha-mcp call's arguments, JSON and YAML text included
(``switch.server_plug``). A call that targets an area, device, floor or label,
or ``entity_id: all``, counts as targeting every entity of its domain (of
every domain for ``homeassistant.*`` services), so entity patterns catch it
too. ha-mcp's search proxies (``ha_call_write_tool`` and friends) are resolved
to the tool they call, so they cannot be used to get around the lists.

This guards against mistakes; it is not a wall. An existing script, scene,
group or template that reaches an entity without naming it is not seen.
"""

from __future__ import annotations

import fnmatch
import json
import re
import unicodedata
from typing import Any

HA_PREFIX = "mcp__ha__"
SCOPES = ("area_id", "device_id", "floor_id", "label_id")
_MENTION = re.compile(r"(?<![\w.])[a-z][a-z0-9_]*\.[a-z0-9_]+")  # an entity id or a service, lowercase
PROXIES = {"ha_call_read_tool", "ha_call_write_tool", "ha_call_delete_tool", "ha_call_tool"}

DEFAULT_CONFIRM = [
    # deleting
    "ha_config_remove_*",
    "ha_config_delete_*",
    "ha_remove_*",
    "ha_delete_file",
    # restarts, updates, integrations, apps, backups, files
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
    # locks, alarms, cameras
    "lock.*",
    "alarm_control_panel.*",
    "camera.*",
    "ha_get_camera_image",
]

# security settings, developer tools, tools Claude would write for itself
DEFAULT_DENY = ["ha_manage_security_policy", "ha_dev_*", "ha_manage_custom_tool"]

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
    """Bare tool name (lowercase) and arguments, looking through ha-mcp's proxy tools."""
    name = tool_name.removeprefix(HA_PREFIX).lower()
    args = _obj(tool_input)
    args = args if isinstance(args, dict) else {}
    if name in PROXIES:
        inner = str(args.get("name") or args.get("tool_name") or "").strip().lower()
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


def _walk(value: Any):
    """Every dict and every string in a value, at any depth, looking inside JSON strings."""
    value = _obj(value)
    if isinstance(value, dict):
        yield value
        for key, item in value.items():
            yield str(key)
            yield from _walk(item)
    elif isinstance(value, list):
        for item in value:
            yield from _walk(item)
    elif isinstance(value, str):
        yield value


def targets(name: str, args: dict[str, Any]) -> list[str]:
    """What a call acts on, lowercase: services, entity ids and services mentioned anywhere, and areas,
    devices, floors or labels (``area_id:studio``).

    A call that reaches entities it does not name also gets ``<domain>.*`` for each domain whose
    services it calls: every entity of that domain, or ``*.*`` for any domain.
    """
    out: list[str] = []
    domains: set[str] = set()
    wide = False
    for node in _walk(args):
        if isinstance(node, str):
            out += _MENTION.findall(node.lower())
            continue
        entities = [e.lower() for e in _entities(node.get("entity_id"))]
        scopes = [f"{k}:{v.lower()}" for k in SCOPES for v in _entities(node.get(k))]
        domain = str(node.get("domain") or "").strip().lower()
        service = str(node.get("service") or "").strip().lower()
        action = str(node.get("action") or args.get("action") or "").strip().lower()
        if domain and service:
            out.append(f"{domain}.{service}")
            domains.add(domain)
        elif "." in action:  # Home Assistant's own form: action: domain.service
            out.append(action)
            domains.add(action.split(".", 1)[0])
        elif action:
            out += [f"{e.split('.', 1)[0]}.{action}" for e in entities if e != "all"]
        wide = wide or "all" in entities or bool(scopes)
        out += scopes
    if wide:
        out += ["*.*"] if not domains or "homeassistant" in domains else [f"{d}.*" for d in domains]
    return out


def _hits(target: str, pattern: str) -> bool:
    if target.endswith(".*"):  # every entity of a domain: any entity pattern of that domain
        domain, dot, _ = pattern.partition(".")
        return bool(dot) and (target == "*.*" or fnmatch.fnmatchcase(target[:-2], domain))
    return fnmatch.fnmatchcase(target, pattern)


def matching_call(patterns: list[str], tool_name: str, tool_input: Any) -> str | None:
    """A key for the call (tool plus what it acts on) if a pattern matches it, else None.

    The same call repeated after a yes gives the same key; a different
    service or entity does not, so one yes never covers another action.
    """
    name, args = effective_call(tool_name, tool_input)
    # Only ha-mcp calls act on the home; a note called lock.md is not an entity.
    acts_on = sorted(set(targets(name, args))) if tool_name.startswith(HA_PREFIX) else []
    if any(_hits(c, p.lower()) for p in patterns for c in [name, *acts_on]):
        return " ".join([name, *acts_on])
    return None
