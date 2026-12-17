#!/usr/bin/env python3
"""Claude Code PreToolUse hook: spoken confirmation, and a pull before Claude uses the knowledge repo.

The server gives each Claude session a state file (CLAUDE_VOICE_STATE) with
the confirmation patterns, the calls the user allowed for this turn and the
calls waiting for a yes. Exit code 2 blocks the call and shows the reason to
Claude. Without a readable state file every call is blocked.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from gate import needs_confirmation
from knowledge import Knowledge

FILE_TOOLS = {"Read", "Glob", "Grep", "Edit", "Write"}

ASK = (
    "Confirmation required: do not do this yet. Tell the user in one short spoken sentence "
    "what you are about to do and ask whether to go ahead. If their next message agrees, "
    "call exactly this tool again with the same arguments."
)


def block(reason: str) -> int:
    print(reason, file=sys.stderr)
    return 2


def main() -> int:
    try:
        event = json.load(sys.stdin)
        state_file = Path(os.environ["CLAUDE_VOICE_STATE"])
        state = json.loads(state_file.read_text(encoding="utf-8"))
    except (KeyError, OSError, ValueError):
        return block("Blocked: the voice add-on has no permission state for this session.")

    tool = str(event.get("tool_name") or "")
    key = needs_confirmation(state.get("confirm") or [], tool, event.get("tool_input"))
    if key and key not in (state.get("allowed") or []):
        state["pending"] = sorted({*(state.get("pending") or []), key})
        state_file.write_text(json.dumps(state), encoding="utf-8")
        return block(ASK)

    if tool in FILE_TOOLS and "CLAUDE_VOICE_BRANCH" in os.environ:  # set when the repository is in use
        try:
            Knowledge(
                Path(os.environ["CLAUDE_VOICE_DATA"]),
                "",
                os.environ["CLAUDE_VOICE_BRANCH"],
                os.environ["GIT_AUTHOR_NAME"],
                os.environ["GIT_AUTHOR_EMAIL"],
            ).pull_if_stale()
        except Exception:
            pass  # a failed pull leaves the clone as it was; never block a read over it
    return 0


if __name__ == "__main__":
    sys.exit(main())
