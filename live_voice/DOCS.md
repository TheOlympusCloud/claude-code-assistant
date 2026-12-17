# Live Voice

ChatGPT's live voice on an Echo running echo-dot-assist (hassmic) in ESPHome mode, signed in with your
ChatGPT account: no API key, no separate speech-to-text or text-to-speech. Say the Echo's second wake word and
talk; speak while it answers to interrupt it. Installation: `live_voice/INSTALL.md` in the repository.

## How it works

- The second wake word runs an Assist pipeline whose speech-to-text and conversation agent are this app (a
  Wyoming service). They transcribe nothing: the app starts a live call with ChatGPT and asks the Echo's
  **Live voice** plugin, through its Home Assistant action, to call the app.
- The plugin opens a "call" from the Echo to the app (TCP 16900, with a one-time key). During a call the Echo
  keeps its microphone open behind its echo suppressor while the answer plays, so speaking interrupts it.
- The live voice (GPT-Live, through the pinned Codex app server) hands what needs the house to a background
  agent whose only tools are the app's: list the entities exposed to Assist, read one, run a service on them.
- The conversation ends when you say "hang up" or press the action button, or after 45 s in which nobody
  speaks.

## Options

- **Instructions**: personality and house rules, added to the built-in rules. Use **Edit in YAML** for several
  lines (`instructions: |`).
- **Language**: what the voice speaks, default `es-ES`. Also the language the Wyoming service offers to Assist.
- **Voice**: empty keeps your ChatGPT account's voice. A name (`marin`, `cove`, ...; the log lists your
  account's voices when a name is wrong) becomes the account's voice, in every ChatGPT app: GPT-Live takes no
  voice per call.
- **Refuse** (`deny_tools`): tools (`call_service`), services (`lock.unlock`, `lock.*`) or entities
  (`switch.server_plug`), shell wildcards, case ignored, that the voice may never use. Default: locks and
  alarm panels.

Restart the app after changing options.

The voice sees and acts on an entity only while it is exposed to Assist (**Settings > Voice assistants >
Expose**) and not refused. A service call must name its entities; areas, devices and `all` are refused, and the
service's domain must be the entity's (or `homeassistant` for turn on, turn off and toggle).

## Sign-in

At the first start the log and a Home Assistant notification say:

```
Sign in to ChatGPT: open https://auth.openai.com/codex/device and enter the code XXXX-XXXX
```

The app's page (**Open web UI**) shows the same. The sign-in is kept in the app's data and refreshed by the app
server; uninstalling the app deletes it. Live voice through a ChatGPT sign-in is a preview: if the account has
no access, the log says `Live voice is not available for this ChatGPT account ...`, a notification says so, and
the Echo says it aloud through the pipeline's text-to-speech.

## Log

```
Echo plugin /data/plugin/live-voice-1.hmp ready on this app's page; its key's fingerprint is 214b 552e d764 e024
Signed in to ChatGPT (plan plus)
Ready: language es-ES, 2 refusal patterns, instructions set
Conversation on
Tool list_entities: done
Tool call_service: done
Conversation ended after 42 s
```

What was said is never logged; tool calls are logged by name only.
