#!/usr/bin/env python3
"""Stand-in for `claude -p --input-format stream-json --output-format stream-json`.

Answers each user message according to its text:
  "slow:<seconds> ..."   wait before answering
  "tool:<name> <json>"   run the PreToolUse hook from --settings like Claude Code does
  "write:<file>"         create a file in the working directory (a knowledge edit)
  "error"                answer with an error result
  "die"                  exit without answering
  "stderr-token"         print the OAuth token on stderr (the server must redact it)
  "whoami"               answer with this process id
  anything else          echo it back in two text blocks, as around a tool call
Writes its arguments and which secrets it can see to $FAKE_CLAUDE_LOG.
"""

import json
import os
import subprocess
import sys
import time


def emit(obj):
    sys.stdout.write(json.dumps(obj) + "\n")
    sys.stdout.flush()


def text_block(text, index):
    emit(
        {
            "type": "stream_event",
            "event": {"type": "content_block_start", "index": index, "content_block": {"type": "text", "text": ""}},
        }
    )
    for part in (text[: len(text) // 2], text[len(text) // 2 :]):
        emit(
            {
                "type": "stream_event",
                "event": {"type": "content_block_delta", "index": index, "delta": {"type": "text_delta", "text": part}},
            }
        )


def run_hook(name, tool_input):
    settings = json.load(open(sys.argv[sys.argv.index("--settings") + 1]))
    command = settings["hooks"]["PreToolUse"][0]["hooks"][0]["command"]
    event = {"hook_event_name": "PreToolUse", "tool_name": name, "tool_input": tool_input}
    proc = subprocess.run(command, shell=True, input=json.dumps(event), capture_output=True, text=True)
    return proc.returncode, proc.stderr.strip()


def main():
    if log := os.environ.get("FAKE_CLAUDE_LOG"):
        with open(log, "a") as fh:
            fh.write(
                json.dumps(
                    {
                        "argv": sys.argv[1:],
                        "oauth": os.environ.get("CLAUDE_CODE_OAUTH_TOKEN"),
                        "api_key": "ANTHROPIC_API_KEY" in os.environ,
                        "supervisor_token": "SUPERVISOR_TOKEN" in os.environ,
                        "home": os.environ.get("HOME"),
                        "cwd": os.getcwd(),
                    }
                )
                + "\n"
            )
    for line in sys.stdin:
        text = json.loads(line)["message"]["content"]
        emit({"type": "system", "subtype": "init"})
        if text.startswith("slow:"):
            seconds, _, text = text[5:].partition(" ")
            time.sleep(float(seconds))
        if text == "die":
            sys.exit(3)
        if text == "error":
            emit({"type": "result", "subtype": "success", "is_error": True, "result": "Invalid API key"})
            continue
        if text == "stderr-token":
            print("debug token=" + os.environ.get("CLAUDE_CODE_OAUTH_TOKEN", ""), file=sys.stderr, flush=True)
        if "tool:" in text:
            spec = text[text.index("tool:") + 5 :]
            name, _, raw = spec.partition(" ")
            code, reason = run_hook(name, json.loads(raw) if raw else {})
            reply = f"BLOCKED {reason[:40]}" if code == 2 else f"RAN {name}"
        elif text.startswith("write:"):
            with open(text[6:], "w") as fh:
                fh.write("remembered\n")
            reply = "Noted."
        elif text == "whoami":
            reply = str(os.getpid())
        else:
            reply = "echo: " + text
        if " " in reply and not reply.startswith(("BLOCKED", "RAN")):
            first, _, second = reply.partition(" ")
            text_block(first, 0)
            text_block(second, 1)
        else:
            text_block(reply, 0)
        emit({"type": "result", "subtype": "success", "is_error": False, "result": reply})


if __name__ == "__main__":
    main()
