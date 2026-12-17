# Install Claude Voice

Claude Voice has two parts, both installed from this repository,
`https://github.com/TheOlympusCloud/claude-code-assistant`:

- the **app** (add-on) `claude_voice/`: runs Claude Code, signed in with a Claude subscription, and keeps a session open so answers start in under a second;
- the **integration** `custom_components/claude_voice/`: makes the app a conversation agent you can pick in an Assist pipeline.

Speech-to-text and text-to-speech stay as they are; only the conversation agent changes.

Target: Home Assistant OS on x86_64 (amd64), Home Assistant 2026.12.2, with the HA-MCP integration
(`ha_mcp_tools` 9.5.0) and its **HA-MCP Server** entry running.

Steps are marked **Owner** (anything secret or typed into a form) or **Admin** (everything else).

## 1. Install the app (Admin)

1. **Settings > Apps > App store**, menu (top right) > **Repositories**.
2. Add `https://github.com/TheOlympusCloud/claude-code-assistant` and close the dialog.
3. Menu > **Check for updates**. The store now has a **Claude Voice** section.
4. Open **Claude Voice** and select **Install**.
   Home Assistant builds the image on the host. This takes a few minutes and downloads the Debian
   base image, Debian packages and the pinned Claude Code binary (checked against its SHA-256).
5. Do not start it yet.

## 2. Install the integration (Admin)

1. **Settings > Marketplace**, menu (top right) > **Custom repositories**, and add
   `https://github.com/TheOlympusCloud/claude-code-assistant`. The repository also holds the app,
   so the Marketplace asks what to add: pick **Integration**.
   If the Marketplace asks to connect GitHub first, that sign-in is the owner's.
2. Open **Claude Voice** in the Marketplace and install the latest version.
3. Do not restart yet; step 4 does it once.

## 3. Secrets and personal settings (Owner)

Open **Settings > Apps > Claude Voice > Configuration**.

1. **Claude token.** On any computer where Claude Code is installed and signed in to your Claude
   subscription, run:

   ```
   claude setup-token
   ```

   Follow the browser sign-in, then paste the token it prints into **Claude token**. No API key is
   needed anywhere. The token is valid for one year; repeat this step when it expires.

2. **ha-mcp URL.** Open **Settings > Devices & services > HA-MCP > HA-MCP Server > Configure** and
   copy the direct connect URL (`http://<address>:9584/private_...`). Paste it into **ha-mcp URL**
   with the host replaced by `127.0.0.1`, for example `http://127.0.0.1:9584/private_abc123`.
   Leave HA-MCP's **Network access** at "this machine only": the app uses the host network and
   reaches it on 127.0.0.1.

3. **Deploy key for `home-knowledge`.** On any computer:

   ```
   ssh-keygen -t ed25519 -N "" -C "claude-voice" -f claude-voice-key
   ```

   - On the git server, open the `home-knowledge` repository > **Settings > Deploy keys** and add
     the contents of `claude-voice-key.pub` with **write access** enabled.
   - Paste the contents of `claude-voice-key` (the private key) into **Deploy key**. Pasting it as
     one line is fine; the app restores the line breaks. Then delete both files.
   - Paste the repository's SSH clone address (on the repository page, under **SSH**) into
     **Knowledge repository (SSH URL)**, in the form `ssh://git@<host>[:<port>]/<owner>/home-knowledge.git`.
     The app trusts the server's host key the first time it connects and refuses a changed key
     after that.

4. **Commit name** and **Commit email**: the identity for the assistant's commits to
   `home-knowledge` (your choice).

5. **Save**, then **Start** the app. Its log should show:

   ```
   Knowledge repository ready (read and write)
   Claude token configured; model haiku, effort low; Home Assistant tools connected; 3 refusal and 21 confirmation patterns
   ```

## 4. Connect Home Assistant (Admin)

1. Restart Home Assistant (needed once, to load the new integration).
2. **Settings > Devices & services**: under **Discovered**, **Claude Voice** appears.
   Select **Add**, then **Submit**. No key needs typing: the app hands it over through the Supervisor.
3. **Settings > Voice assistants**: in the Echo's assistant (or a copy of it to test first), set
   **Conversation agent** to **Claude Voice**. Keep the speech-to-text and text-to-speech engines.
   Leave **Prefer handling commands locally** on, so lights and fans stay instant.

## 5. Tune it (Admin; no rebuild needed)

All of these are app options. Change them in the Configuration tab (or with ha-mcp's
`ha_manage_app`), save, and restart the app.

| Option | Default | What it does |
|---|---|---|
| `model` | `haiku` | Claude model or alias. |
| `effort` | `low` | `low`, `medium`, `high`, `xhigh` or `max`. |
| `instructions` | empty | Personality and house rules, appended to the built-in voice rules. Use **Edit in YAML** for several lines (`instructions: \|`). |
| `confirm_tools` | deletes, restarts, updates, apps, integrations, backups, file writes, locks, alarms, cameras | Patterns that need a spoken yes. |
| `deny_tools` | security settings, developer tools, tools Claude would write for itself | Patterns refused outright; they win over `confirm_tools`. Add plugs by entity, e.g. `switch.server_plug` (see **Refusals** below). |
| `reply_timeout` | `25` | Seconds before the still-working message (see below). |
| `still_working_message`, `error_message` | Spanish sentences | What she says in those cases. |
| `repo_url`, `repo_branch`, `git_name`, `git_email` | see step 3 | Knowledge repository. |

**Long requests.** If Claude has not finished after `reply_timeout` seconds, the reply ends with the
still-working message, so the Assist pipeline finishes normally. Claude keeps working (up to 10
minutes) and then fires the event `claude_voice_reply` with `text`, `conversation_id` and
`device_id`. A new question in the same conversation waits for that work to finish; if the wait
passes `reply_timeout`, it also gets the still-working message and its answer comes through the
same event. To have these answers spoken, add an automation such as:

```yaml
alias: Speak late Claude Voice replies
triggers:
  - trigger: event
    event_type: claude_voice_reply
actions:
  - action: assist_satellite.announce
    target:
      entity_id: assist_satellite.echo_dot   # the Echo's satellite entity
    data:
      message: "{{ trigger.event.data.text }}"
```

If the app is stopped, the pipeline speaks "El complemento Claude Voice no responde"; if Claude
fails before saying anything, it speaks `error_message`. Neither breaks the pipeline.

**Confirmations.** When a call matches `confirm_tools`, the app blocks it and Claude asks, e.g.
"Voy a activar el modo invitados. ¿Lo confirmas?". The pipeline keeps listening because the answer ends
with a question. Only a plain yes in the next message ("sí", "vale", "hazlo", "adelante"…) allows exactly
that call, once; anything containing a no ("sí, pero no") cancels it. The yes must come in the same
conversation (Assist keeps it for 5 minutes).

**Refusals.** When a call matches `deny_tools`, the app refuses it and Claude says it cannot do
that. There is nothing to confirm: a yes changes nothing.

Both lists guard against mistakes; they are not a wall. Their patterns ignore case and match the
tool, the services a call runs, any entity id or service named anywhere in its arguments (a script
being written that switches the plug included), and its areas, devices, floors and labels. A call by
area, device, floor, label or `all` counts as reaching every entity of its domain (of every domain
for `homeassistant.*`), so `switch.server_plug` also refuses "switch off everything in the studio".
An existing script, scene, group or template that reaches the plug without naming it is not seen:
add `script.*` or `scene.*` to a list if those must not run by voice either.

## 6. Check it (Admin)

1. In **Assist** (chat), with the Claude Voice pipeline, ask a question that needs a value from Home
   Assistant, e.g. "¿Qué temperatura marca el sensor del estudio?". The answer must match the
   entity's state.
2. Ask the same question a few times. Each answer adds a line to the app log:

   ```
   Turn finished; tools used: mcp__ha__ha_search
   Turn: first text after 0.84 s, reply closed after 0.90 s
   ```

   "first text after" is the time from the request reaching the app to the first words leaving it.
   For a question without tools it should stay under 1.5 s.
3. Say "Recuerda que …" and check that a commit `notes: update …` appears in `home-knowledge`.
4. Ask for something on the refuse list, e.g. to switch off a plug you added to `deny_tools`. She
   says she cannot; answering "sí" changes nothing and the plug stays as it was.

## Update

New versions of this repository show up in **Settings > Apps** for the app and in the Marketplace
for the integration. Update both, then restart the app and Home Assistant.

## Remove

Uninstall the app and remove the repository under **Settings > Apps > App store > Repositories**.
Delete the **Claude Voice** integration entry, uninstall it in the Marketplace and remove it from
**Custom repositories**. Remove the deploy key from `home-knowledge`.
