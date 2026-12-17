# Install Claude Voice

Claude Voice has two parts:

- the **add-on** `claude_voice/`: runs Claude Code, signed in with a Claude subscription, and keeps a session open so answers start in under a second;
- the **integration** `custom_components/claude_voice/`: makes the add-on a conversation agent you can pick in an Assist pipeline.

Speech-to-text and text-to-speech stay as they are; only the conversation agent changes.

Target: Home Assistant OS on x86_64 (amd64), Home Assistant 2026.12.2, with the HA-MCP integration
(`ha_mcp_tools` 9.5.0) and its **HA-MCP Server** entry running.

Steps are marked **Owner** (anything secret or typed into a form) or **Admin** (everything else).

## 1. Copy the files (Admin)

From the package `ha-claude-voice-0.1.0.tar.gz`:

1. Copy the folder `claude_voice/` to `/addons/claude_voice/` on the Home Assistant host.
2. Copy the folder `custom_components/claude_voice/` to `/config/custom_components/claude_voice/`.

Use the **Samba share** add-on (shares `addons` and `config`) or the **Terminal & SSH** add-on.
If the admin has no file access to `/addons`, the owner does this step.

## 2. Install the add-on (Admin)

1. **Settings > Add-ons > Add-on store**, menu (top right) > **Check for updates**.
2. Under **Local add-ons**, open **Claude Voice** and select **Install**.
   Home Assistant builds the image on the host. This takes a few minutes and downloads the Debian
   base image, Debian packages and the pinned Claude Code binary (checked against its SHA-256).
3. Do not start it yet.

## 3. Secrets and personal settings (Owner)

Open **Settings > Add-ons > Claude Voice > Configuration**.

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
   Leave HA-MCP's **Network access** at "this machine only": the add-on uses the host network and
   reaches it on 127.0.0.1.

3. **Deploy key for `home-knowledge`.** On any computer:

   ```
   ssh-keygen -t ed25519 -N "" -C "claude-voice" -f claude-voice-key
   ```

   - On the git server, open the `home-knowledge` repository > **Settings > Deploy keys** and add
     the contents of `claude-voice-key.pub` with **write access** enabled.
   - Paste the contents of `claude-voice-key` (the private key) into **Deploy key**. Pasting it as
     one line is fine; the add-on restores the line breaks. Then delete both files.
   - Paste the repository's SSH clone address (on the repository page, under **SSH**) into
     **Knowledge repository (SSH URL)**, in the form `ssh://git@<host>[:<port>]/<owner>/home-knowledge.git`.
     The add-on trusts the server's host key the first time it connects and refuses a changed key
     after that.

4. **Commit name** and **Commit email**: the identity for the assistant's commits to
   `home-knowledge` (your choice).

5. **Save**, then **Start** the add-on. Its log should show:

   ```
   Knowledge repository ready (read and write)
   Claude token configured; model haiku, effort low; Home Assistant tools connected; 24 confirmation patterns
   ```

## 4. Connect Home Assistant (Admin)

1. Restart Home Assistant (needed once, to load the new integration).
2. **Settings > Devices & services**: under **Discovered**, **Claude Voice** appears.
   Select **Add**, then **Submit**. No key needs typing: the add-on hands it over through the Supervisor.
3. **Settings > Voice assistants**: in the Echo's assistant (or a copy of it to test first), set
   **Conversation agent** to **Claude Voice**. Keep the speech-to-text and text-to-speech engines.
   Leave **Prefer handling commands locally** on, so lights and fans stay instant.

## 5. Tune it (Admin; no rebuild needed)

All of these are add-on options. Change them in the Configuration tab (or with ha-mcp's
`ha_manage_app`), save, and restart the add-on.

| Option | Default | What it does |
|---|---|---|
| `model` | `haiku` | Claude model or alias. |
| `effort` | `low` | `low`, `medium`, `high`, `xhigh` or `max`. |
| `instructions` | empty | Personality and house rules, appended to the built-in voice rules. Use **Edit in YAML** for several lines (`instructions: \|`). |
| `confirm_tools` | deletes, restarts, updates, apps, integrations, backups, file writes, locks, alarms, cameras | Patterns that need a spoken yes. Add the server and UPS plugs by entity, e.g. `switch.server_plug`. |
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

If the add-on is stopped, the pipeline speaks "El complemento Claude Voice no responde"; if Claude
fails before saying anything, it speaks `error_message`. Neither breaks the pipeline.

**Confirmations.** When a call matches `confirm_tools`, the add-on blocks it and Claude asks, e.g.
"Voy a activar el modo invitados. ¿Lo confirmas?". The pipeline keeps listening because the answer ends
with a question. Only a plain yes in the next message ("sí", "vale", "hazlo", "adelante"…) allows exactly
that call, once; anything containing a no ("sí, pero no") cancels it. The yes must come in the same
conversation (Assist keeps it for 5 minutes).

## 6. Check it (Admin)

1. In **Assist** (chat), with the Claude Voice pipeline, ask a question that needs a value from Home
   Assistant, e.g. "¿Qué temperatura marca el sensor del estudio?". The answer must match the
   entity's state.
2. Ask the same question a few times. Each answer adds a line to the add-on log:

   ```
   Turn finished; tools used: mcp__ha__ha_search
   Turn: first text after 0.84 s, reply closed after 0.90 s
   ```

   "first text after" is the time from the request reaching the add-on to the first words leaving it.
   For a question without tools it should stay under 1.5 s.
3. Say "Recuerda que …" and check that a commit `notes: update …` appears in `home-knowledge`.

## Remove

Uninstall the add-on, delete the **Claude Voice** integration entry, delete
`/config/custom_components/claude_voice/`, and remove the deploy key from the repository.
