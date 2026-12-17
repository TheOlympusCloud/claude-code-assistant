# Install Live Voice

Live Voice is an app (add-on) in this repository, `https://github.com/TheOlympusCloud/claude-code-assistant`,
plus a plugin for the Echo that the app makes and serves. The Echo stays in ESPHome mode: its first wake word keeps
its current assistant, and the second wake word starts a live conversation with ChatGPT.

Target: Home Assistant OS on x86_64 (amd64), Home Assistant 2026.12.2, an Echo Dot 5 running echo-dot-assist
(hassmic) 2026.12.11 or later in ESPHome mode, and a ChatGPT plan with Codex and access to the live voice preview.

Steps are marked **Owner** (sign-ins, and anything done at the Echo or on its settings page) or **Admin**
(everything else).

## 1. Install the app (Admin)

1. **Settings > Apps > App store**. If this repository is not listed yet: menu (top right) > **Repositories**,
   add `https://github.com/TheOlympusCloud/claude-code-assistant`, close the dialog.
2. Menu > **Check for updates**. Open **Live Voice** and select **Install**.
   Home Assistant builds the image on the host: a few minutes, with downloads of the Debian base image and
   packages, Zig 0.13.0 (to build the Echo plugin) and the Codex app server `rust-v0.175.0`, each checked against
   its published SHA-256.
3. Turn on **Watchdog** (it starts the app again if it stops), then **Start** it.

## 2. Sign in to ChatGPT (Owner)

1. Open the app's **Log** (or the notification "Live Voice: sign in to ChatGPT", or **Open web UI**). It says:
   `Sign in to ChatGPT: open https://auth.openai.com/codex/device and enter the code XXXX-XXXX`.
2. On a phone or computer, open that address, sign in with your ChatGPT account and enter the code. If the code
   expired, the app shows a new one.
3. The log then says `Signed in to ChatGPT (plan ...)` and `Ready: ...`, and the notification goes away.

## 3. Connect Home Assistant (Admin)

1. **Settings > Devices & services**: under **Discovered**, **Live voice** (Wyoming Protocol) appears. Select
   **Add**, then **Submit**.
2. **Settings > Voice assistants > Add assistant**:
   - Name: `Home Live`; Language: Spanish (Spain), or the app's `language`.
   - Conversation agent: **Live voice**. Speech-to-text: **Live voice**.
   - Text-to-speech: the one the Echo's current assistant uses. It only says the app's errors ("Tu cuenta de
     ChatGPT no tiene acceso a la voz en directo.").
3. **Settings > Voice assistants > Expose**: the entities listed there are the only ones the live voice sees and
   controls. Add or remove entities as you wish.

## 4. Install the plugin on the Echo (Owner)

1. In Home Assistant, open the app's page (**Settings > Apps > Live Voice > Open web UI**). Select **Download the
   Echo plugin** (`live-voice-1.hmp`) and note the key it shows, e.g. `214b 552e d764 e024`.
2. Open the Echo's settings page: its device page in Home Assistant > **Visit**, or `http://10.4.255.2:28931/`.
3. **Plugins** page:
   1. Switch on **Plugins**.
   2. Switch on **Community plugins** and confirm. (Every such plugin still needs the action button to install.)
   3. **Install from file…**, pick `live-voice-1.hmp`.
4. Check the dialog: it says **From a file, not reviewed**, shows the same key as the app's page, and lists:
   - "Makes and takes calls: a call coming in is answered only at the Echo, one goes out only when Home Assistant
     or the settings page asks. Hears the room during a call";
   - "Connects to the server you enter" (TCP 16900);
   - "Home Assistant can tell it to: "Talk" (and have it place a call)".
5. Press the **action button** on the Echo within a minute (three light-blue LEDs go round while it waits).
6. On the plugin's card, set **Home Assistant** to the address of your Home Assistant host, e.g. `192.168.1.10`
   (not `homeassistant.local`), and make sure its switch is on. Home Assistant reconnects to the Echo once.

## 5. Choose the wake word (Admin)

1. **Settings > Devices & services > ESPHome >** the Echo's device page.
2. **Assistant 2**: `Home Live`. **Wake word 2**: the word you want, e.g. `Computer` (others: Alexa, Amazon,
   Ziggy). Leave **Assistant** and **Wake word** ("Echo" with your current assistant) as they are.
3. Say the second wake word, wait for the call to come on (the light ring shows a call), then talk. Speak over
   the answer to interrupt it. Say "hang up" or press the action button to end; it also ends after 45 s of
   silence.

## 6. Tune it (Admin; restart the app after a change)

| Option | Default | What it does |
|---|---|---|
| `instructions` | empty | Personality and house rules, added to the built-in rules. **Edit in YAML** for several lines. |
| `language` | `es-ES` | The language the voice speaks and the Wyoming service offers. |
| `voice` | empty | Empty: the ChatGPT account's voice. A name sets the account's voice in every ChatGPT app. |
| `deny_tools` | `lock.*`, `alarm_control_panel.*` | Tools, services or entities the voice may never use. |

## What changes on the Echo

- **Nothing changes in ESPHome mode.** The first wake word, its assistant, the light ring and button entities,
  Music Assistant, timers, announcements and Drop In stay as they are.
- **Wake word 2 is taken** by the live voice.
- **Plugins and Community plugins are on.** Any other community plugin or plugin from a file could then be
  installed, still only with a press of the action button.
- **A conversation is a call.** While it is on, the ring shows a call, music pauses, a Drop In or another call
  is refused as busy, and the Echo hears the room for the app. With **Mute** on, no conversation starts.
- **The first words are not heard.** What you say in the same breath as the wake word is lost: wait for the call
  to come on.
- The Echo gets one more action in Home Assistant, `esphome.<echo>_p10_live_voice_talk`, and connects to TCP
  16900 on the Home Assistant host during a conversation.

## Put it back

1. **(Admin)** On the Echo's device page, set **Wake word 2** back to what it was (e.g. **No wake word**) and
   **Assistant 2** back to the preferred assistant.
2. **(Owner)** On the Echo's settings page, **Plugins**: **Remove** on the Live voice card, then switch off
   **Community plugins**, and **Plugins** if they were off before.
3. **(Admin)** **Settings > Voice assistants**: delete **Home Live**. **Settings > Devices & services > Wyoming
   Protocol**: delete **Live voice**.
4. **(Admin)** **Settings > Apps > Live Voice > Uninstall**. This deletes the ChatGPT sign-in and the plugin's
   signing key with the app's data. A plugin installed later must then be removed from the Echo first, as the new
   key cannot update the old one.
