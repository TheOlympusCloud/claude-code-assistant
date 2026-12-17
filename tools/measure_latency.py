#!/usr/bin/env python3
"""Time to first text and to the full reply at the add-on's /conversation endpoint.

Usage: measure_latency.py [--url http://127.0.0.1:8765] [--key-file /data/api_key] [--runs 5] [question]

Each run asks the question twice: once as a new conversation (served by the warm
spare session) and once as a follow-up in the same conversation.
"""

import argparse
import asyncio
import statistics
import time
import uuid

import aiohttp


async def ask(http, url, key, text, conversation_id):
    started = time.monotonic()
    first = None
    reply = b""
    async with http.post(
        f"{url}/conversation",
        json={"text": text, "conversation_id": conversation_id},
        headers={"Authorization": f"Bearer {key}"},
    ) as resp:
        resp.raise_for_status()
        async for chunk in resp.content.iter_any():
            if first is None:
                first = time.monotonic() - started
            reply += chunk
    return first, time.monotonic() - started, reply.decode()


async def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", default="http://127.0.0.1:8765")
    parser.add_argument("--key-file", default="/data/api_key")
    parser.add_argument("--runs", type=int, default=5)
    parser.add_argument("--pause", type=float, default=3.0, help="seconds between runs, so a new spare can warm up")
    parser.add_argument("question", nargs="?", default="¿Cuánto es siete por ocho? Responde solo el número.")
    args = parser.parse_args()
    key = open(args.key_file).read().strip()
    results = {"new conversation": [], "follow-up": []}
    async with aiohttp.ClientSession() as http:
        for run in range(1, args.runs + 1):
            conversation_id = uuid.uuid4().hex
            for kind in results:
                first, total, reply = await ask(http, args.url, key, args.question, conversation_id)
                results[kind].append(first)
                print(f"run {run} {kind:16} first text {first:.2f} s, complete {total:.2f} s: {reply!r}")
            await asyncio.sleep(args.pause)
    for kind, values in results.items():
        print(f"{kind:16} first text: median {statistics.median(values):.2f} s, max {max(values):.2f} s")


if __name__ == "__main__":
    asyncio.run(main())
