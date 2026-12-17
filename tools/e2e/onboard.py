#!/usr/bin/env python3
"""Onboard a fresh Home Assistant dev instance and print a long-lived access token.

Usage: onboard.py http://127.0.0.1:8124 > token
"""

import asyncio
import sys

import aiohttp


async def main(base):
    client_id = base + "/"
    async with aiohttp.ClientSession() as http:
        async with http.post(
            f"{base}/api/onboarding/users",
            json={
                "client_id": client_id,
                "name": "Dev",
                "username": "dev",
                "password": "dev-password-1",
                "language": "es",
            },
        ) as resp:
            resp.raise_for_status()
            code = (await resp.json())["auth_code"]
        async with http.post(
            f"{base}/auth/token",
            data={
                "grant_type": "authorization_code",
                "code": code,
                "client_id": client_id,
            },
        ) as resp:
            resp.raise_for_status()
            access = (await resp.json())["access_token"]
        async with http.ws_connect(f"{base}/api/websocket") as ws:
            await ws.receive_json()
            await ws.send_json({"type": "auth", "access_token": access})
            assert (await ws.receive_json())["type"] == "auth_ok"
            await ws.send_json({"id": 1, "type": "auth/long_lived_access_token", "client_name": "e2e", "lifespan": 7})
            print((await ws.receive_json())["result"])


asyncio.run(main(sys.argv[1]))
