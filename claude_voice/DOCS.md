# Claude Voice

Runs Claude Code, signed in with your Claude subscription, as the conversation agent of an Assist
pipeline. It keeps a Claude session open so answers start in under a second, controls Home Assistant
through the HA-MCP Server, and reads and updates your knowledge repository.

Pair it with the **Claude Voice** integration (`custom_components/claude_voice`): after the add-on
starts, Home Assistant offers the integration under **Settings > Devices & services > Discovered**.

## Options

- **Claude token**: output of `claude setup-token`. Required. No API key is used.
- **Model**, **Effort**: default `haiku` and `low`, the fastest.
- **Instructions**: personality and house rules, added to the built-in voice rules.
- **ha-mcp URL**: the HA-MCP Server's direct connect URL with host `127.0.0.1`. It is a credential.
- **Ask before**: tools (`ha_restart`, `ha_config_remove_*`), services (`lock.*`) or entities
  (`switch.server_plug`) that need a spoken yes in the next message.
- **Reply timeout**, **Still-working message**: when an answer takes longer, she says the message and
  the answer arrives later as the `claude_voice_reply` event (`text`, `conversation_id`, `device_id`).
- **Error message**: said when Claude cannot answer.
- **Knowledge repository**, **Branch**, **Deploy key**, **Commit name**, **Commit email**: the
  repository Claude reads and updates. Without a deploy key its notes stay in the add-on.

Restart the add-on after changing options.

## Log

Each answer logs the tools it used and its timing, never its content:

```
Turn finished; tools used: mcp__ha__ha_search
Turn: first text after 0.84 s, reply closed after 0.90 s
```
