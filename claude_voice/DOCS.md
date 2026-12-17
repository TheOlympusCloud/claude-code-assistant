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
- **Refuse**: same patterns, but refused outright: no yes allows them, and they win over **Ask
  before**. Default: security settings (`ha_manage_security_policy`), developer tools (`ha_dev_*`)
  and tools Claude would write for itself (`ha_manage_custom_tool`).
- **Reply timeout**, **Still-working message**: when an answer takes longer, she says the message and
  the answer arrives later as the `claude_voice_reply` event (`text`, `conversation_id`, `device_id`).
- **Error message**: said when Claude cannot answer.
- **Knowledge repository**, **Branch**, **Deploy key**, **Commit name**, **Commit email**: the
  repository Claude reads and updates. Without a deploy key its notes stay in the add-on.

Restart the add-on after changing options.

**Ask before** and **Refuse** guard against mistakes; they are not a wall. Their patterns ignore
case and match the tool, the services a call runs, any entity id or service named anywhere in its
arguments, and its areas, devices, floors and labels. A call by area, device, floor, label or `all`
counts as reaching every entity of its domain (of every domain for `homeassistant.*`). An existing
script, scene, group or template that reaches an entity without naming it is not seen: add
`script.*` or `scene.*` to a list if those must not run by voice.

## Log

Each answer logs the tools it used and its timing, never its content:

```
Turn finished; tools used: mcp__ha__ha_search
Turn: first text after 0.84 s, reply closed after 0.90 s
```
