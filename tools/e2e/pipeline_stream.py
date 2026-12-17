#!/usr/bin/env python3
"""Run text through an Assist pipeline that uses Claude Voice and time the streamed reply.

Usage: pipeline_stream.py http://homeassistant.local:8123 TOKEN "question" [pipeline_id]

Without a pipeline id it creates a text-only pipeline named "Claude Voice test"
whose conversation agent is conversation.claude_voice. Prints when each piece of
text reaches Home Assistant (intent-progress events) and when the intent ends.
"""

import asyncio
import sys
import time

import aiohttp


async def main(base, token, question, pipeline_id=None):
    async with aiohttp.ClientSession() as http, http.ws_connect(f"{base}/api/websocket") as ws:
        await ws.receive_json()
        await ws.send_json({"type": "auth", "access_token": token})
        assert (await ws.receive_json())["type"] == "auth_ok"
        if pipeline_id is None:
            await ws.send_json(
                {
                    "id": 1,
                    "type": "assist_pipeline/pipeline/create",
                    "name": "Claude Voice test",
                    "conversation_engine": "conversation.claude_voice",
                    "conversation_language": "es",
                    "language": "es",
                    "stt_engine": None,
                    "stt_language": None,
                    "tts_engine": None,
                    "tts_language": None,
                    "tts_voice": None,
                    "wake_word_entity": None,
                    "wake_word_id": None,
                    "prefer_local_intents": False,
                }
            )
            pipeline_id = (await ws.receive_json())["result"]["id"]
            print("created pipeline", pipeline_id)
        started = time.monotonic()
        await ws.send_json(
            {
                "id": 2,
                "type": "assist_pipeline/run",
                "start_stage": "intent",
                "end_stage": "intent",
                "input": {"text": question},
                "pipeline": pipeline_id,
            }
        )
        while True:
            msg = await ws.receive_json()
            event = msg.get("event") or {}
            kind, data = event.get("type"), event.get("data") or {}
            at = time.monotonic() - started
            if kind == "intent-progress" and (delta := (data.get("chat_log_delta") or {}).get("content")):
                print(f"{at:5.2f} s  delta {delta!r}")
            elif kind == "intent-end":
                speech = data["intent_output"]["response"]["speech"]["plain"]["speech"]
                print(f"{at:5.2f} s  intent-end: {speech!r}")
            elif kind in ("error", "run-end"):
                print(f"{at:5.2f} s  {kind} {data or ''}")
                if kind == "run-end" or kind == "error":
                    break


asyncio.run(main(*sys.argv[1:]))
