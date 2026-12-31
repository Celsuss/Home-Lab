# Home Assistant

Home Assistant Container (`ghcr.io/home-assistant/home-assistant`) running on
K3s. Note this is the container flavour — the Supervisor/OS "add-ons" feature is
not available under Kubernetes.

## Networking

Runs with `hostNetwork: true` (+ `dnsPolicy: ClusterFirstWithHostNet`) so mDNS/
DHCP device auto-discovery works on the LAN. HA binds `8123` directly on the
node. Toggle via `hostNetwork` in `values.yaml`.

## Access

- **LAN (Traefik):** https://home-assistant.homelab.local
- **Remote (Tailscale):** `home-assistant.<tailnet>` via the Tailscale ingress.

Both go through a reverse proxy that sets `X-Forwarded-For`; without
`use_x_forwarded_for` + `trusted_proxies` HA returns `400 Bad Request` for
proxied requests. Since HA 2026.10 these live in the UI (**Settings > System >
Network**), not in `configuration.yaml` (the YAML `http:` block stops working
in 2027.2). The current install already has them (imported from the old YAML
block, which the init container then strips). On a **fresh install**, onboard
via `http://192.168.0.142:8123` (hostNetwork) and set: use X-Forwarded-For =
on, trusted proxies = `10.42.0.0/16` (k3s pod CIDR) and `127.0.0.1`.

## Storage

All state (config, SQLite recorder DB) lives on the `/config` PVC
(`persistence.configStorage`, default 10Gi, `local-path`).

## YAML in git: `packages/`

Every `packages/*.yaml` file in this chart is rendered into a ConfigMap and
mounted read-only at `/config/packages`; `configuration.yaml` loads the
directory with `homeassistant: packages: !include_dir_named packages`. This is
the mechanism for all HA YAML (automations, scripts, helpers, template
sensors…) — add a file, commit, ArgoCD syncs, the pod restarts (the
deployment carries a `checksum/packages` annotation) and HA loads it. Files
are copied verbatim, so HA's own Jinja templates are fine; there is no Helm
templating inside packages.

- Automations/scripts from packages show up in the UI but are **read-only**
  there; UI-created ones keep living in `automations.yaml` alongside them.
- Give every automation a stable `id:` so traces/enable state survive edits.
- The init container appends the `packages:` include to an existing
  `configuration.yaml` once if it's missing. If you already have your own
  `homeassistant:` block it refuses (duplicate key) and logs a warning — add
  `packages: !include_dir_named packages` under it by hand.
- A broken package fails HA's config check at startup (HA keeps the old
  config and shows a repair). Validate before pushing:
  Settings → System → Repairs, or `ha` logs.

Current packages: `announcements.yaml` (Phase 2 Google Home smoke test),
`telegram.yaml` (Phase 4 Telegram chat), `music.yaml` (`script.play_music`
tool for the agent — Navidrome via Music Assistant, see
`helm/charts/music-assistant/README.md`), `calendar.yaml` (morning briefing
and event reminders, see "Calendar (Proton)"), `dashboard.yaml` (registers
the YAML dashboards below, plus their template sensors).

## Dashboards in git: `dashboards/`

Plan: `docs/plans/2026-10-20-apartment-dashboard.md`. Every
`dashboards/*.yaml` file is a YAML-mode dashboard. It is rendered into a
ConfigMap, mounted read-only at `/config/dashboards`, and registered under
`lovelace: dashboards:` in `packages/dashboard.yaml`:

| File | URL | Who |
|---|---|---|
| `home.yaml` | `/dashboard-home` | Everyone. Rooms, scenes, cameras, energy. |
| `admin.yaml` | `/dashboard-admin` | Admins only (`require_admin`). Unavailable entities, updates, lab links. |

- **Editing a dashboard needs no restart.** The ConfigMap volume updates in
  place about a minute after the ArgoCD sync, and HA re-reads the file on the
  next page load. That's why the dashboards ConfigMap is deliberately not in
  the pod's checksum annotations.
- **Adding or renaming a dashboard** means editing `packages/dashboard.yaml`,
  which restarts the pod.
- The dashboards are read-only in the UI ("Edit dashboard" shows the YAML).
  Prototype a card in a scratch UI dashboard, then copy its YAML here.
- Entity ids follow the plan's naming convention. A card whose entity
  doesn't exist yet shows "Entity not available". This is expected for
  devices that haven't been paired.
- YAML anchors (`&light_tile` / `<<: *light_tile`) are fine. HA's loader
  supports them, and they keep repeated cards short.
- **Default dashboard** (one-time UI step): Settings → Dashboards → Home →
  ⋮ → Set as default. In the Companion app it's per device: Settings →
  Companion app → the server → Default dashboard.

## HACS

HACS (custom integrations and cards, needed for the Frigate integration) is
installed by the `hacs-install` init container. It installs the release
pinned in `values.yaml` (`hacs.version` + `hacs.sha256`) only if
`/config/custom_components/hacs` is missing, and never touches an existing
install. After that, HACS updates itself from the UI. If the download fails,
the container logs a warning and HA starts without HACS.

One-time setup after the first install:

1. **Settings → Devices & services → Add integration → HACS**, tick the
   acknowledgements, and complete GitHub's device-code login.
2. Frontend cards from HACS are registered as dashboard resources in
   storage mode (the default), which is HACS's normal flow. The YAML
   dashboards can use them without any extra config.

To reinstall or downgrade: delete `/config/custom_components/hacs`, bump
`hacs.version` and `hacs.sha256` (`sha256sum hacs.zip` of the release
asset), push.

## Custom integrations from git

Custom integrations that should be pinned in git rather than managed by HACS
are listed under `customComponents.components` in `values.yaml`. The
`custom-components-install` init container installs each one from its GitHub
tag tarball (checksummed), and reinstalls it whenever the installed
`manifest.json` version differs from the pinned one. To upgrade, bump
`version` and `sha256` and push. Don't also install these through HACS.

Currently: **Adaptive Lighting**, configured in `packages/adaptive_lighting.yaml`.
It makes `light.bedroom_ceiling`, `light.hallway_lamp` and
`light.living_room_ceiling_sofa` follow the sun, and
creates `switch.adaptive_lighting_apartment` and
`switch.adaptive_lighting_apartment_sleep_mode` (both on the Bedroom view).

## Secrets

No Kubernetes-injected secrets are required — Home Assistant manages its own
`/config/secrets.yaml`. If a future integration needs a K8s secret, add Vault
scaffolding following the repo convention (see `AGENTS.md`).

Credentials that are entered through a UI config flow (e.g. the Telegram bot
token) live in HA's `.storage`, but are **also** kept in Vault as the source of
record so they can be re-entered after a `/config` rebuild:

```bash
vault kv get secret/homelab/home-assistant
```

## Assist: local LLM via llama-swap

The conversation agent is HA's core **llama.cpp** integration (HA ≥ 2026.8)
pointed at the in-cluster llama-swap (`helm/charts/llama-swap`, namespace
`ai-workloads`), which serves `qwen4-35b-a3b`, the same model Open WebUI and the
coding harnesses use. The system prompt is versioned in
`docs/home-assistant/system-prompt.md`. Migration plan and history:
`docs/plans/2026-12-31-ha-llama-swap.md`. Roadmap: `HOME-ASSISTANT-AI-PLAN.md`.

The integration itself is a config flow that writes to HA's `.storage`, so it
is set up once in the UI (repeat after a rebuild of the `/config` PVC):

1. **Load the model first.** llama-swap unloads Qwen4 after 5 min idle, and a
   cold load takes ~12 s. The integration's setup check can time out on a cold
   model, so send one message to `qwen4-35b-a3b` in Open WebUI just before.
2. **Settings → Devices & services → Add integration → llama.cpp**
   - URL: `http://llama-swap.ai-workloads.svc.cluster.local:8080/v1`
     (resolves because the pod runs with `dnsPolicy: ClusterFirstWithHostNet`).
     Not `https://llama-swap.homelab.local`: HA doesn't trust `homelab-ca`.
   - API key: leave empty
   - Model: `qwen4-35b-a3b`
3. **Configure the agent** (the model's conversation entry under the
   integration → ⚙):
   - Instructions: paste the prompt from `docs/home-assistant/system-prompt.md`
   - AI tools: **Assist** and **homelab** (see "Homelab tools (MCP)" below)
4. **Settings → Voice assistants** → open the preferred assistant →
   Conversation agent: the llama.cpp agent (entity
   `conversation.qwen4_35b_a3b`, used by `packages/telegram.yaml` and
   `packages/calendar.yaml`).
   - **Prefer handling commands locally**: on. Built-in intents ("turn off the
     den TV") answer instantly without the LLM, which is only the fallback.

Latency (measured 2026-12-31): a request that reaches the LLM takes ~3 s warm
(~6.6k prompt tokens in 2.6 s, then ~94 tok/s). The first LLM request after
5 min idle adds the ~12 s model load. `ttl: 300` is kept deliberately, because
a loaded Qwen4 holds ~10 GiB VRAM that the desktop shares. The integration
can't send thinking or context-size options, so set those in the llama-swap
`cmd` if they're ever needed. Qwen4 currently answers without thinking.

### Assist conventions (do this for every new device)

The LLM only sees entities that are **exposed** to Assist, and it identifies
them by name, area and aliases. Answer quality depends on keeping this tidy:

- **Expose sparingly.** Settings → Voice assistants → Expose. Expose the
  lights, switches, climate, media players and the handful of sensors you
  actually ask about. Every exposed entity is sent in the prompt on every
  request; a big list slows the model down and makes it pick wrong entities.
  Do not expose diagnostic/config entities, or anything destructive
  (locks, alarm disarm) — see Phase 5.4 of the plan.
- **Friendly names.** Rename entities to what you would say out loud
  ("Kitchen ceiling light", not "Shelly 1PM 3F2A"). Keep the area name out
  of the entity name if the device is in an Area — HA adds it.
- **Every device in an Area.** Kitchen, Living room, Bedroom, … — the LLM
  uses areas to resolve "the lights in here" and "bedroom temperature". Keep
  the list in `docs/home-assistant/system-prompt.md` in sync.
- **Aliases** for alternate wording (Settings → Voice assistants → Expose →
  entity → Aliases): "TV" / "telly" / "tv:n", Swedish and English forms.
- **Test in Assist after changes** (the chat bubble top-right, or Settings →
  Voice assistants → Assist debug) — the debug view shows whether a command
  hit a local intent or fell through to the LLM.

## Voice pipeline (Wyoming)

Speech-to-text, text-to-speech and wake word run as their own charts in this
namespace (HA Container has no add-ons): `wyoming-whisper`, `wyoming-piper`,
`wyoming-openwakeword`. Each README documents its options; this is the HA
side, again a UI config flow (repeat after a `/config` rebuild):

1. **Settings → Devices & services → Add integration → Wyoming Protocol**,
   three times:
   | Host                                                    | Port    | Provides                |
   |---------------------------------------------------------|---------|-------------------------|
   | `wyoming-whisper.home-assistant.svc.cluster.local`      | `10300` | STT (faster-whisper)    |
   | `wyoming-piper.home-assistant.svc.cluster.local`        | `10200` | TTS (Piper, all voices) |
   | `wyoming-openwakeword.home-assistant.svc.cluster.local` | `10400` | Wake word               |
2. **Settings → Voice assistants → Home Assistant** (or add a second
   assistant for the other language — HA sends the assistant's language to
   Whisper and the chosen voice to Piper, so one deployment of each serves
   both):
   - Language: Swedish (or English)
   - Conversation agent: the llama.cpp agent (see "Assist" above)
   - Speech-to-text: **faster-whisper**
   - Text-to-speech: **piper**, voice `sv_SE-nst-medium` (`en_US-lessac-medium`
     for English)
   - Wake word: **openWakeWord** → `okay_nabu` (only used by streaming
     satellites / the "always listening" browser mode)
3. Test: the microphone icon in the Assist dialog (web UI, needs HTTPS — use
   the Traefik or Tailscale URL, not plain `http://192.168.0.142:8123`) and
   the Companion app (Assist → tap-to-talk). Settings → Voice assistants →
   ⋮ → **Debug** shows each stage's timing (STT / intent / TTS).
4. Optional accuracy boost: create a long-lived token for Whisper's
   name-biasing (`helm/charts/wyoming-whisper/README.md`).
5. Google Home as output: expose the Cast `media_player` to Assist with an
   alias ("kitchen speaker") so volume/play/pause work by voice, and add the
   smoke-test announcement from `docs/home-assistant/announcements.md`.

## Telegram: chat with the assistant

Phase 4 of the plan. Messages to a Telegram bot go to the same llama-swap
conversation agent as Assist, and the answer is sent back — including device
commands. HA's built-in **Telegram bot** integration does the transport; the
glue is `packages/telegram.yaml` (automation `telegram_assist_chat`). No extra
services.

One-time setup:

1. **Create the bot**: message `@BotFather` → `/newbot`, keep the token. Get
   your numeric user id from `@userinfobot`. Send your new bot `/start` once
   (Telegram bots cannot message a user who hasn't started them).
2. **Vault** (source of record):
   ```bash
   vault kv put secret/homelab/home-assistant \
     TELEGRAM_BOT_TOKEN=123456:ABC... TELEGRAM_ALLOWED_CHAT_ID=123456789
   ```
3. **HA UI → Settings → Devices & services → Add integration → Telegram bot**
   - Platform: **Polling** (outbound only; webhooks would need a public URL)
   - API key: the token. Leave API endpoint / proxy at defaults.
   - After it's created: entry ⋮ → **Add allowed chat ID** → your user id.
     Only allow-listed chats are ever processed — this *is* the access
     control (plan 5.4: one chat id, no groups).
   - Cogwheel → Options → Parse mode `plain_text` (the package sets it per
     message anyway).
4. **Check the agent entity id** in `packages/telegram.yaml` and
   `packages/calendar.yaml` (`agent_id: conversation.qwen4_35b_a3b`):
   Settings → Entities → search "conversation" → the llama.cpp entity. If
   yours differs (it's named after the model), change both packages and push.
5. Send the bot a message. Reply should come from GLaDOS. Traces:
   Settings → Automations → "Telegram: chat with the assistant" → Traces.

How it works: `telegram_text` event → `telegram_bot.send_chat_action`
(typing…) → `conversation.process` with `conversation_id: telegram-<chat id>`
(HA keeps the chat history per id, expires after 5 min idle) →
`telegram_bot.send_message` with `parse_mode: plain_text` (LLM text is not
valid Telegram Markdown; Markdown would 400 on a stray `*`). `/start` gets a
canned greeting; other `/commands` are ignored.

Not covered yet (plan 4.3): proactive notifications (`notify.telegram_bot_*`
entities are created per allowed chat — use `notify.send_message`), voice
notes.

## Homelab tools (MCP)

Phase 5.1 of the plan. The `homelab-mcp` chart gives the assistant tools
outside the home: `web_search`, `fetch_page`, `add_chore`, `list_chores`,
`search_recipes`, `get_recipe` and `calendar_agenda`. Tool details and access control are in
`helm/charts/homelab-mcp/README.md`.

One-time setup:

1. **Tokens → Vault.** These are only needed for the chore and recipe tools.
   Search and fetch work without them:
   ```bash
   vault kv put secret/homelab/homelab-mcp DONETICK_TOKEN=<donetick-token> TANDOOR_TOKEN=<tandoor-token>
   ```
   VSO restarts the pod after the sync. `/healthz` should then list six tools
   (seven with the calendar link, see "Calendar" below).
2. **HA UI → Settings → Devices & services → Add integration → Model Context
   Protocol.** URL:
   `http://homelab-mcp.ai-workloads.svc.cluster.local:8000/mcp`. HA runs with
   `ClusterFirstWithHostNet`, so cluster DNS resolves.
3. **Settings → Devices & services → llama.cpp → the model's conversation-agent
   entry → ⚙ (Configure).** The setting is on that per-model entry, not on the
   integration's own Configure. Under *AI tools*, tick **homelab** (the MCP
   server's name) **as well as** "Assist". With only one ticked, the agent
   loses either the home or the tools.
4. **System prompt.** Paste the updated prompt from
   `docs/home-assistant/system-prompt.md`. It tells the model which requests
   go to which tool.
5. **Check in Settings → Voice assistants → (your assistant) → ⋮ → Debug.** Ask "search
   the web for …" and the trace should show a `web_search` call.

Every tool schema is sent to the model on every request, so keep the server
lean. Add a tool there only if it can't be an HA integration or script (plan
5.2's order of preference).

## Calendar (Proton)

Plan: `docs/plans/2026-10-12-proton-calendar.md`. The assistant **reads** the
Proton calendar through homelab-mcp's `calendar_agenda` (set-up in
`helm/charts/homelab-mcp/README.md`, "Calendar"). It can't add events.
`packages/calendar.yaml` adds a morning briefing and event reminders.

One-time setup, after `PROTON_ICS_URL` is in Vault:

1. **System prompt.** Paste the updated prompt from
   `docs/home-assistant/system-prompt.md` (it routes calendar questions to
   `calendar_agenda`). Test: "what do I have tomorrow?"
2. **Remote Calendar** (only for the reminders). Settings → Devices &
   services → Add integration → **Remote Calendar**. Name: `Proton` (this
   gives `calendar.proton`, which the package expects). URL: the same Proton
   share link (`vault kv get -field=PROTON_ICS_URL secret/homelab/homelab-mcp`).
3. **Unexpose it.** Settings → Voice assistants → Expose → `calendar.proton`
   → off. Exposed, it gives the model a second calendar tool next to
   `calendar_agenda`, and the model picks the wrong one.
4. **Spoken briefing (optional).** Turn on
   `input_boolean.morning_briefing_speak` to also hear the 07:00 briefing on the
   den speaker. It's off by default, so nothing talks at 07:00 unasked.
5. **Test the briefing now.** Settings → Automations → "Morning briefing:
   calendar and chores" → ⋮ → Run actions. A Telegram message should arrive.

**If the calendar arrived after HA started**, reload the MCP integration
(Settings → Devices & services → Model Context Protocol → ⋮ → Reload) and the
automations (Developer tools → YAML → Automations). Without the first, the
model doesn't see `calendar_agenda`, because HA caches the MCP tool list. Without
the second, the reminder automation logs `Error setting up trigger … KeyError:
'calendar'`: a calendar trigger can't attach before a calendar integration
exists, and it doesn't retry.

Remote Calendar only polls every 24 hours on its own, so the package refreshes
it hourly. Proton's share link lags by up to 8 hours anyway, so an event added
minutes before it starts may get no reminder.

## Media: Jellyfin and Immich

Phase 5.2. Both are core HA integrations. They're set up in the UI and their
credentials are recorded in Vault, the same way as the Telegram token. Use
`kv patch`, not `kv put`, so the Telegram keys stay:

```bash
vault kv patch secret/homelab/home-assistant JELLYFIN_USER=<jellyfin-user> JELLYFIN_PASSWORD=<jellyfin-password> IMMICH_API_KEY=<immich-api-key>
```

**Jellyfin.** Create a dedicated, non-admin Jellyfin user `home-assistant`
in the Jellyfin dashboard first. Then HA → Add integration → **Jellyfin** →
URL `http://jellyfin.media.svc.cluster.local:8096`, with that user. This
creates a media source (browse and play Jellyfin media on any HA media
player, e.g. the Google Home), a media player entity for each active
Jellyfin playback session, and a `remote` entity per client that supports
remote control. "Play X on the TV" needs a TV client, which comes after the
move (plan 6.2). Expose the TV's media player to Assist once it exists.

**Immich** (v2.7.5, so API keys have scoped permissions). Log in to Immich as
the user whose library HA should see → Account settings → API keys → New API
key, name `home-assistant`. Tick the permissions HA's integration uses:
`asset.read`, `asset.view`, `asset.download`, `album.read`, `person.read`,
`tag.read`, `user.read`, `server.about`, `server.storage`,
`server.versionCheck`. Optional extras:
- `server.statistics` gives the library-size sensors. It's admin-only, so it
  needs a key from the admin account.
- `asset.upload` and `albumAsset.create` are only for HA's "upload file to
  Immich" action. Leave them off unless you want that.

Then HA → Add integration → **Immich** → URL
`http://immich-server.media.svc.cluster.local:2283`, the API key, and
*Verify SSL certificate* off (plain HTTP inside the cluster). This creates
server/storage sensors and an Immich media source (albums and people in the
HA media browser). There's no LLM tool for photo search yet. A
`search_photos` tool in homelab-mcp is the planned follow-up.

## Smart-home devices: Matter over Thread

The apartment's IKEA plugs and lamps are Matter over Thread. HA itself needs
no USB device. The radio and the protocol stacks run as their own charts in
this namespace, all on the host network:

| Chart | Role | HA integration (URL) |
|---|---|---|
| `matter-server` | Matter controller (fabric, pairing) | **Matter** (`ws://127.0.0.1:5580/ws`) |
| `otbr` | Thread border router on a ZBT-2 stick | **OpenThread Border Router** (`http://127.0.0.1:8081`), then **Thread** |

Bring-up order and pairing steps are in `helm/charts/otbr/README.md`. Name
devices by the convention in "Assist conventions" right after pairing each
one.

A Zigbee or Z-Wave stick would still need a `hostPath` device volume and
device access on this pod (the cluster is a single node, so no
`nodeSelector`). Not planned: the IKEA devices are Thread.
