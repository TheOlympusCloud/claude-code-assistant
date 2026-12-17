"""Client for the Claude Voice add-on."""

from __future__ import annotations

from typing import Any

import aiohttp

from .const import READ_TIMEOUT


class ClaudeVoiceError(Exception):
    """The add-on could not be used; the message is spoken to the user (in Spanish, the household's language)."""


class ClaudeVoiceClient:
    """Talks to the add-on over its small HTTP API."""

    def __init__(self, session: aiohttp.ClientSession, host: str, port: int, api_key: str) -> None:
        self._session = session
        self._base = f"http://{host}:{port}"
        self._headers = {"Authorization": f"Bearer {api_key}"}

    async def health(self) -> dict[str, Any]:
        """Check that the add-on answers and accepts the key."""
        try:
            async with self._session.get(
                f"{self._base}/health", headers=self._headers, timeout=aiohttp.ClientTimeout(total=10)
            ) as resp:
                resp.raise_for_status()
                return await resp.json()
        except (aiohttp.ClientError, TimeoutError) as err:
            raise ClaudeVoiceError(str(err)) from err

    async def converse(self, payload: dict[str, Any]) -> aiohttp.ClientResponse:
        """Send one message; return the open response whose body streams the reply text."""
        try:
            resp = await self._session.post(
                f"{self._base}/conversation",
                json=payload,
                headers=self._headers,
                timeout=aiohttp.ClientTimeout(total=None, sock_connect=10, sock_read=READ_TIMEOUT),
            )
        except (aiohttp.ClientError, TimeoutError) as err:
            raise ClaudeVoiceError("El complemento Claude Voice no responde.") from err
        if resp.status != 200:
            try:
                message = (await resp.json()).get("error")
            except (aiohttp.ClientError, ValueError):
                message = None
            resp.release()
            raise ClaudeVoiceError(message or f"El complemento Claude Voice ha fallado (error {resp.status}).")
        return resp
