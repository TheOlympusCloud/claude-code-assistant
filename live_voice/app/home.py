"""Home Assistant's websocket API, limited to the entities exposed to Assist, and the voice's house tools.

The tools see and act on an entity only while it is exposed to Assist (Settings > Voice assistants > Expose),
the same boundary as Home Assistant's own Assist API, and never on one that matches ``deny_tools``. A pattern
(shell wildcards, case ignored) matches a tool name (``call_service``), a service (``lock.unlock``,
``lock.*``) or an entity id (``switch.server_plug``). A service call names its entities; areas, devices and
``all`` are not accepted.
"""

from __future__ import annotations

import asyncio
import fnmatch
import itertools
import json
import logging
from typing import Any

import aiohttp

_LOGGER = logging.getLogger(__name__)
GENERIC = {"turn_on", "turn_off", "toggle"}  # homeassistant.<service> on an entity of any domain

TOOLS = [
    {
        "type": "function",
        "name": "list_entities",
        "description": "The home's devices and sensors the voice may use: entity_id, name and state of each.",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "type": "function",
        "name": "get_state",
        "description": "The state and attributes of one entity.",
        "inputSchema": {
            "type": "object",
            "properties": {"entity_id": {"type": "string"}},
            "required": ["entity_id"],
            "additionalProperties": False,
        },
    },
    {
        "type": "function",
        "name": "call_service",
        "description": (
            'Run a Home Assistant service on entities, e.g. light.turn_on with data {"brightness_pct": 40}, '
            "switch.turn_off, cover.open_cover, climate.set_temperature. The service's domain is the entities' "
            "domain, or homeassistant for turn_on, turn_off and toggle."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "domain": {"type": "string"},
                "service": {"type": "string"},
                "entity_ids": {"type": "array", "items": {"type": "string"}, "minItems": 1},
                "data": {"type": "object", "description": "Service fields other than the target, if any."},
            },
            "required": ["domain", "service", "entity_ids"],
            "additionalProperties": False,
        },
    },
]


class HomeError(Exception):
    """A request Home Assistant refused, or one the voice may not make."""


class Home:
    def __init__(self, url: str, token: str, deny: list[str]) -> None:
        self._url = url
        self._token = token
        self.deny = [p.lower() for p in deny]
        self._session: aiohttp.ClientSession | None = None
        self._ws: aiohttp.ClientWebSocketResponse | None = None
        self._ids = itertools.count(1)
        self._waiting: dict[int, asyncio.Future] = {}
        self._reader: asyncio.Task | None = None
        self._lock = asyncio.Lock()

    def denied(self, *names: str) -> bool:
        return any(fnmatch.fnmatchcase(n.lower(), p) for n in names for p in self.deny)

    async def _connect(self) -> aiohttp.ClientWebSocketResponse:
        async with self._lock:
            if self._ws is not None and not self._ws.closed:
                return self._ws
            if self._session is None:
                self._session = aiohttp.ClientSession()
            ws = await self._session.ws_connect(self._url, heartbeat=30, max_msg_size=0)
            if (await ws.receive_json(timeout=10)).get("type") != "auth_required":
                raise HomeError("unexpected greeting from Home Assistant")
            await ws.send_json({"type": "auth", "access_token": self._token})
            if (await ws.receive_json(timeout=10)).get("type") != "auth_ok":
                await ws.close()
                raise HomeError("Home Assistant refused the app's token")
            self._ws = ws
            self._reader = asyncio.create_task(self._read(ws))
            return ws

    async def _read(self, ws: aiohttp.ClientWebSocketResponse) -> None:
        try:
            async for message in ws:
                if message.type != aiohttp.WSMsgType.TEXT:
                    break
                data = json.loads(message.data)
                for item in data if isinstance(data, list) else [data]:
                    future = self._waiting.pop(item.get("id"), None)
                    if future and not future.done():
                        future.set_result(item)
        finally:
            for future in self._waiting.values():
                if not future.done():
                    future.set_exception(HomeError("connection to Home Assistant lost"))
            self._waiting.clear()

    async def request(self, message: dict[str, Any]) -> Any:
        ws = await self._connect()
        mid = next(self._ids)
        future = asyncio.get_running_loop().create_future()
        self._waiting[mid] = future
        try:
            await ws.send_json({**message, "id": mid})
            reply = await asyncio.wait_for(future, 20)
        finally:
            self._waiting.pop(mid, None)
        if not reply.get("success"):
            raise HomeError((reply.get("error") or {}).get("message", "request failed"))
        return reply.get("result")

    async def close(self) -> None:
        if self._ws is not None:
            await self._ws.close()
        if self._session is not None:
            await self._session.close()

    async def call_service(self, domain: str, service: str, data: dict | None = None, target: dict | None = None):
        message = {"type": "call_service", "domain": domain, "service": service, "service_data": data or {}}
        if target:
            message["target"] = target
        return await self.request(message)

    async def notify(self, notification_id: str, title: str, message: str) -> None:
        """A persistent notification; best effort, it never breaks what reported it."""
        try:
            await self.call_service(
                "persistent_notification",
                "create",
                {"notification_id": notification_id, "title": title, "message": message},
            )
        except Exception as err:  # noqa: BLE001
            _LOGGER.warning("Could not show a notification in Home Assistant: %s", err)

    async def dismiss(self, notification_id: str) -> None:
        try:
            await self.call_service("persistent_notification", "dismiss", {"notification_id": notification_id})
        except Exception:  # noqa: BLE001
            pass

    async def find_service(self, domain: str, suffix: str) -> str | None:
        names = sorted(n for n in (await self.request({"type": "get_services"})).get(domain, {}) if n.endswith(suffix))
        if len(names) > 1:
            # shortcut: one Echo with the plugin; with several, pick the satellite that woke (Wyoming does not say)
            _LOGGER.warning("Several Echos have the live voice plugin; using %s", names[0])
        return names[0] if names else None

    async def _visible(self) -> dict[str, dict]:
        """the exposed, not refused entities' states, by entity id"""
        exposed = (await self.request({"type": "homeassistant/expose_entity/list"}))["exposed_entities"]
        allowed = {e for e, to in exposed.items() if to.get("conversation") and not self.denied(e)}
        return {s["entity_id"]: s for s in await self.request({"type": "get_states"}) if s["entity_id"] in allowed}

    async def run_tool(self, name: str, args: dict[str, Any]) -> Any:
        """A tool call from the voice's agent: its JSON result, or HomeError with the reason"""
        if self.denied(name):
            raise HomeError(f"{name} is refused by the deny list")
        states = await self._visible()
        if name == "list_entities":
            return [
                {"entity_id": e, "name": s.get("attributes", {}).get("friendly_name", e), "state": s["state"]}
                for e, s in sorted(states.items())
            ]
        if name == "get_state":
            entity = str(args.get("entity_id", ""))
            if entity not in states:
                raise HomeError(f"{entity} is not available to the voice (not exposed to Assist, or refused)")
            s = states[entity]
            return {"entity_id": entity, "state": s["state"], "attributes": s.get("attributes", {})}
        if name == "call_service":
            domain, service = str(args.get("domain", "")), str(args.get("service", ""))
            entities = args.get("entity_ids")
            data = args.get("data") or {}
            if not isinstance(entities, list) or not entities or not all(isinstance(e, str) for e in entities):
                raise HomeError("entity_ids must name at least one entity")
            if not isinstance(data, dict) or {"entity_id", "area_id", "device_id", "floor_id", "label_id"} & set(data):
                raise HomeError("data may not hold a target: name the entities in entity_ids")
            if self.denied(f"{domain}.{service}"):
                raise HomeError(f"{domain}.{service} is refused by the deny list")
            for entity in entities:
                if entity not in states:
                    raise HomeError(f"{entity} is not available to the voice (not exposed to Assist, or refused)")
                runs = f"{entity.split('.')[0]}.{service}"  # homeassistant.<service> runs <its domain>.<service>
                if domain != entity.split(".")[0] and not (domain == "homeassistant" and service in GENERIC):
                    raise HomeError(f"{domain}.{service} does not act on {entity}")
                if self.denied(runs):
                    raise HomeError(f"{runs} is refused by the deny list")
            await self.call_service(domain, service, data, {"entity_id": entities})
            return {"done": f"{domain}.{service}", "entity_ids": entities}
        raise HomeError(f"no tool {name}")
