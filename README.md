# Claude Voice

Claude Code as the conversation agent of a Home Assistant voice assistant, signed in with a Claude
subscription (no API key), with the full ha-mcp tool set and a knowledge repository it can read and
update. Installation: [INSTALL.md](INSTALL.md).

The repository also holds **Live Voice** (`live_voice/`): ChatGPT's live voice on an Echo running
echo-dot-assist, signed in with a ChatGPT account, that you interrupt by speaking. How it works:
[live_voice/DOCS.md](live_voice/DOCS.md); installation: [live_voice/INSTALL.md](live_voice/INSTALL.md).

## How it works

```
Assist pipeline ──► integration custom_components/claude_voice (conversation entity, streaming)
                        │  POST /conversation, text streamed back      127.0.0.1:8765, bearer key
                        ▼
                    add-on claude_voice (app/server.py)
                        │  one open `claude -p --input-format stream-json` per conversation, plus a warm spare
                        ├──► api.anthropic.com                         Claude, subscription token
                        ├──► ha-mcp in-process server                  127.0.0.1:9584/<secret path>
                        └──► knowledge repository over SSH             clone, pull, commit, push
```

- **Speed.** Starting `claude -p` per question costs about 3 s. The add-on keeps a Claude Code
  process open for each Assist conversation, and one spare process warm for the next conversation,
  so a question costs one model round trip. Replies are streamed, so speech can start before the
  answer is complete.
- **Permissions.** Claude Code runs with `--restricted --permission-mode dontAsk` and an explicit
  allow-list: the ha-mcp tools (`mcp__ha`) and the file tools `Read, Glob, Grep, Edit, Write`,
  confined to the knowledge repository. There is no shell, no web access and no
  `--dangerously-skip-permissions`.
- **Spoken confirmation and refusal.** A PreToolUse hook (`app/hook.py`, rules in `app/gate.py`)
  refuses calls that match `deny_tools`, whatever the user says, and blocks calls that match
  `confirm_tools` until the user says yes in the next message. ha-mcp's search proxies
  (`ha_call_write_tool` and friends) are resolved to the tool they call.
- **Knowledge repository.** Cloned into `/data/knowledge` at start and pulled before Claude reads or
  edits it (at most once a minute). After each turn that changed it, the add-on commits
  (`notes: update <files>`) with the configured identity and pushes with the deploy key.
- **Long requests.** After `reply_timeout` seconds the reply ends with a still-working sentence; the
  turn finishes in the background and its answer is fired as the `claude_voice_reply` event.
- **Secrets.** The subscription token reaches only the Claude Code process, as
  `CLAUDE_CODE_OAUTH_TOKEN`; `ANTHROPIC_API_KEY` and the Supervisor token are removed from its
  environment. The add-on never logs secret option values, and what Claude Code prints on stderr is redacted
  before it is logged.

## Outbound connections

| Destination | When | Why |
|---|---|---|
| `api.anthropic.com:443` | every question | Claude (the only DNS name looked up at runtime) |
| `127.0.0.1:9584` | tool calls | ha-mcp in-process server inside Home Assistant |
| the git server in `repo_url`, over SSH | start, before use (max once a minute), after a change | knowledge repository |
| `supervisor` (internal) | start, late replies | discovery for the integration; `claude_voice_reply` event |
| `deb.debian.org`, Docker Hub, `registry.npmjs.org` | image build only | base image, Debian packages, the pinned Claude Code binary |

Live Voice connects to `chatgpt.com`, `auth.openai.com` and `api.openai.com` (the Codex app server: sign-in, live calls and the
agent's turns), to OpenAI's media servers over WebRTC (UDP, no STUN server), to `supervisor` (Home Assistant's
API, discovery), and accepts the Echo plugin on TCP 16900. Its image build downloads from `ziglang.org` and
`github.com` (Zig and the Codex release).

Claude Code runs with `CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1` and `DISABLE_AUTOUPDATER=1`
(no telemetry, error reporting or update checks) and `--strict-mcp-config` (no other MCP servers).

## Layout

```
claude_voice/                    add-on (config.yaml, Dockerfile, DOCS.md, translations)
  app/server.py                  HTTP API, sessions, timeouts
  app/gate.py, app/hook.py       spoken confirmation and refusal
  app/knowledge.py               knowledge repository
custom_components/claude_voice/  integration
repository.yaml, hacs.json       app store and Marketplace entries for this repository
tests/                           add-on tests against a fake Claude Code (tests/fake_claude.py)
tools/measure_latency.py         time to first text at the add-on endpoint
tools/e2e/                       helpers for a Home Assistant dev instance
live_voice/                      Live Voice app (config.yaml, Dockerfile, DOCS.md, INSTALL.md)
  app/bridge.py                  Wyoming service, the Echo's connection, conversations, download page
  app/live.py, app/codex.py      the live call (WebRTC peer) and the Codex app server client
  app/home.py                    Home Assistant tools, limited to entities exposed to Assist
  plugin/                        the Echo plugin (C, hassmic's plugin SDK in plugin/sdk, MIT)
tests/test_live_*.py             Live Voice against fake Home Assistant, Echo, plugin broker and app server
```

## Tests

```
uv sync
uv run pytest
uv run ruff check . && uv run ruff format --check .
```

Live Voice's tests need a C compiler (the plugin's PC build) and build the Echo program too when `zig`
0.13.0 is on `PATH`. Python is 3.13 with aiortc 1.11.0, PyAV 14.2.0 and pyOpenSSL 25.0.0, as in the app image.

The tests run the add-on server against `tests/fake_claude.py`, which speaks Claude Code's
stream-json protocol and runs the real hook, so they need no network and no Claude account.

### Latency, with a real Claude Code

```
CLAUDE_VOICE_DATA=/tmp/cv python claude_voice/app/server.py     # /tmp/cv/options.json holds claude_token
python tools/measure_latency.py --key-file /tmp/cv/api_key --runs 5
```

On the add-on itself, every answer logs `Turn: first text after X s`.

### End to end with a Home Assistant dev instance

1. Install `homeassistant==2026.12.2` in a Python 3.14 virtualenv, copy `custom_components/ha_mcp_tools`
   (ha-mcp v9.5.0) and `custom_components/claude_voice` into its config, start `hass -c <config>`.
2. `tools/e2e/onboard.py http://127.0.0.1:8123` creates the owner and prints a long-lived token.
3. Add the **HA-MCP Server** entry with that token (Network access: this machine only).
4. Start the add-on server with `ha_mcp_url` pointing at `http://127.0.0.1:9584/<secret_path>`.
5. Without a Supervisor there is no discovery: add the `claude_voice` config entry (host
   `127.0.0.1`, port `8765`, `api_key` from the add-on's data folder) to `.storage/core.config_entries`
   while Home Assistant is stopped.
6. Ask through `POST /api/conversation/process` with `agent_id: conversation.claude_voice`, or stream
   through a pipeline with `tools/e2e/pipeline_stream.py`.
