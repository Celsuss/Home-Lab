# Home Assistant AI Roadmap

**Created**: 2026-09-14
**Goal**: Turn Home Assistant into a self-hosted, voice-driven smart home assistant backed by Ollama, then grow it into a general agent reachable over Telegram that can run tasks across the homelab.
**Timeline**: Multi-session. Phases are ordered so each one is usable on its own; later phases build on earlier ones.

Progress is tracked with checkboxes in this file. Mark a phase `✅ DONE` with a date when it is finished, and add a short "Discoveries" note under a phase if something turned out differently than planned.

---

## Current state (what we build on)

| Component | Status | Notes |
|---|---|---|
| 2026-10-11 | 5.2 (music) | `music-assistant` chart (MA 2.10.6, hostNetwork for Cast discovery + stream on 192.168.0.142:8097, Traefik + Tailscale UI) and `root-app` Application; HA `packages/music.yaml` with `script.play_music` (→ `music_assistant.play_media` on the MA Google Home player); system prompt gained a music line. **Next (manual):** Navidrome user → MA onboarding + Subsonic provider → HA integration → expose script + player → validate. |
| `helm/charts/home-assistant` | Deployed | HA Container, `hostNetwork: true` + `dnsPolicy: ClusterFirstWithHostNet` (so it can resolve `*.svc.cluster.local`), 10Gi `/config` PVC, Traefik + Tailscale ingress. No add-ons (container flavour). |
| `helm/charts/ollama` | Deployed in `ai-workloads` | `ollama:0.30.5`, 1 GPU share, 100Gi models PVC. `models.enabled: false` — models on the PVC (several coding models + `gemma4:e4b-it-q8_0`) were pulled by hand and are not in git yet. Reachable at `http://ollama.ai-workloads.svc.cluster.local:11434`. |
| `helm/charts/open-webui` | Deployed | Already talks to Ollama via `OLLAMA_BASE_URL`. Useful for testing models/prompts. |
| `helm/charts/homelab-mcp` | Deployed 2026-10-12 (Phase 5), `ai-workloads` | Custom lean MCP server (Streamable HTTP) shared by HA and Open WebUI: web search, page fetch, Donetick, Tandoor. Replaces the deleted `mcpo` chart (it was at zero replicas, serving nothing). |
| GPU | RTX 4070 Ti SUPER, 16 GB VRAM | Time-sliced 4 ways by `nvidia-device-plugin`. Shared with ComfyUI. VRAM is the real budget, not GPU slots. |
| Cluster | Single node (192.168.0.142) | Two Raspberry Pis available. See Phase 6 on how to use them. |
| Google Home speaker | Discovered in HA (Google Cast) | A `media_player` entity. **Output only** — HA can play TTS/announcements/media on it, but Google exposes no mic stream, so it can never be an Assist satellite. See Phase 2 note. |
| Secrets | Vault + VSO | HA manages its own `.storage`/`secrets.yaml`; Vault is used for anything we deploy alongside HA. |

Constraints to keep in mind for every phase:

- **HA Container ≠ HA OS.** Anything that would be an "add-on" (Whisper, Piper, openWakeWord, Mosquitto, Zigbee2MQTT…) becomes its own Helm chart in this repo.
- **VRAM budget.** An 8B model at Q4 is ~5–6 GB; Whisper `small` on GPU ~1 GB; ComfyUI can take 8+ GB. Pick models so the "always-on" assistant set (LLM + STT) fits comfortably with headroom for image generation.
- **Latency matters for voice.** A voice assistant that takes 8 s to answer is not "like Google Home". Eventually keep the model resident (`OLLAMA_KEEP_ALIVE` — deferred until after the move), prefer smaller/faster models for the voice path, and use HA's built-in intent matching before the LLM (HA's "prefer handling commands locally" option).
- **IaC first.** Model pulls, Wyoming services, HA seed config, Telegram bot deployment — all via charts/values in git. Only integration *setup* (config flows that write to HA's `.storage`) is done in the HA UI, and each such manual step is listed explicitly in the phase.

---

## Phase 1: Ollama as HA's conversation agent (text) — ✅ DONE 2026-09-14
**Priority**: High — foundation for everything else
**Estimated sessions**: 1

Outcome: In the HA UI "Assist" dialog you can type "turn off the kitchen lights" or "what's the temperature in the bedroom" and a local LLM answers and acts.

### 1.1 Pick and pin models (declarative)
- [~] In `helm/charts/ollama/values.yaml` set `models.enabled: true` and list the models the init container should pull so a fresh cluster gets them automatically. _(2026-09-14: models are **listed** in values but `enabled` stays **false** — user manages pulls manually for now; the init container had crash-looped previously (no curl in image — fixed, untested). Revisit when rebuilding the cluster.)_
- [x] Inventory what is already on the Ollama PVC (`ollama list` via the Ollama pod, or `GET /api/tags`) and put the models worth keeping into `models.list` so the values file reflects reality. Existing coding models can stay listed (the init container only pulls, it never deletes) but are not candidates for the assistant.
- [x] Choose a **tool-calling capable** model — HA's Assist control requires it. Candidates for 16 GB VRAM shared with other workloads:
  - `gemma4:e4b-it-q8_0` — **already pulled**, so try this first. Check its footprint with `ollama show gemma4:e4b-it-q8_0` (disk size) and `ollama ps` while loaded (actual VRAM incl. KV cache). Gate: verify it advertises `tools` capability (`ollama show` → Capabilities) and that a `/api/chat` call with a `tools` payload returns a tool call — if not, it can't drive Assist and we fall back to one below.
  - `qwen3:8b` — good tool use, good non-English (Swedish) handling. Recommended fallback / comparison.
  - `llama3.1:8b` — reliable tool calling, widely tested with HA.
  - `qwen3:4b` — fallback if latency is too high for voice.
- [x] **VRAM rule of thumb:** one model must never take the whole card. Budget for the assistant model is ~8 GB max (loaded size + a few GB of KV cache at the context length HA uses), leaving room for Whisper (Phase 2) and ComfyUI. **Measured 2026-09-14:** `gemma4:e4b-it-q8_0` = **5.3 GB, 100% GPU, 4096 ctx** (`ollama ps`). ✓ within budget.
- [ ] ~~Add `OLLAMA_KEEP_ALIVE` so the assistant model stays loaded~~ — **deferred until after the move.** A several-second cold start on the first request is acceptable for now, and keeping a model resident permanently eats VRAM that ComfyUI/Open WebUI also need. Revisit in Phase 2.5 (voice latency tuning) or Phase 7.
- [ ] Consider `OLLAMA_NUM_PARALLEL=2` so Open WebUI and HA can hit the model concurrently (also deferred; only matters once the model is resident).
- [x] Verify with Open WebUI that the model responds and that tool calls work (`/api/chat` with a `tools` payload via `curl` from a pod is the definitive check). **2026-09-14: passed** — see Discoveries.

### 1.2 Connect HA to Ollama
- [x] HA UI → Settings → Devices & services → Add integration → **Ollama**. URL: `http://ollama.ai-workloads.svc.cluster.local:11434`. Select the model from 1.1.
- [x] In the integration's options: enable **"Assist"** control (lets the LLM call HA services), set **"Prefer handling commands locally"** on (built-in intents answer instantly; LLM is fallback).
- [x] Set the conversation agent as default: Settings → Voice assistants → the default "Home Assistant" assistant → Conversation agent = Ollama.
- [x] Write a short system prompt (in the integration options) that states: language (Swedish + English), be terse (voice answers), the home layout/areas. _Prompt text is versioned in `docs/home-assistant/system-prompt.md` — paste from there._

### 1.3 Expose entities and organise the home
The LLM only sees entities that are **exposed** to Assist. Quality of answers depends heavily on this.
- [x] Settings → Voice assistants → Expose: expose lights, switches, climate, media players, sensors that matter. Keep the list small — a huge context slows the model and hurts accuracy.
- [x] Give every exposed entity a human-friendly name and put every device in an **Area** (Kitchen, Bedroom…). Add **aliases** for things you'll say differently ("telly" / "TV").
- [x] Write this down in `helm/charts/home-assistant/README.md` as the convention for when new devices are added after the move. _(2026-09-14: "Assist conventions" + Ollama setup steps added.)_

### 1.4 Validate
- [x] Assist (text) can: turn a device on/off, report a sensor value, answer a general question. _(2026-09-14: general Q&A verified through HA; device control verified at the API level with a tool call — few real devices exist until after the move.)_
- [x] Measure round-trip time for a simple command; record it here. _(API-level: 0.44 s warm, ~4 s cold; HA UI felt responsive. Re-measure with real devices after the move.)_ Target < 2 s for local-intent hits, < 5 s for LLM answers once the model is warm (first request after idle will be slower — accepted for now).
- [x] Check `nvidia-smi` VRAM headroom while the model is loaded + ComfyUI idle _(`ollama ps`: 5.3 GB of 16 GB)_ (model unloads after Ollama's default 5 min keep-alive; that's fine for now).

**Discoveries**:
- 2026-09-14: `ollama show gemma4:e4b-it-q8_0` → 8.0B params, Q8_0, 131k context, capabilities include `tools` (also `vision`, `audio`, `thinking`). `ollama list` says 11 GB on disk (text weights + vision/audio projectors), but loaded for text it is only **5.3 GB VRAM** at 4096 ctx — comfortably within budget.
- 2026-09-14: PVC inventory: `gemma4:e4b-it-q8_0` (11 GB), `qwen2.5-coder:14b` (9 GB), `deepseek-r1:14b` (9 GB) — all three now pinned in `ollama/values.yaml`.
- 2026-09-14: **Phase 1 closed.** Ollama integration added in HA, Assist control on, local-first intents on, Ollama set as default conversation agent. Prompt got a GLaDOS persona (`docs/home-assistant/system-prompt.md`); first exchange in Assist: "Yes, I can process your auditory input. Try to keep the rudimentary conversation manageable." Remaining Phase 1 loose ends roll into later phases: real entity exposure/areas once devices exist after the move (1.3), and round-trip re-measurement in Phase 2.5.
- 2026-09-14: **Tool-call gate passed.** `POST /api/chat` (host → ClusterIP `10.43.203.193`) with a `light_turn_off` tool: gemma4 returned `tool_calls=[light_turn_off(name="kitchen light")]`. Cold: 4.0 s total (2.9 s model load, 1.07 s generating 101 tokens ≈ 94 tok/s, incl. a "thinking" block). Warm: **0.44 s** total. So the LLM path will land well under the 5 s target once warm; cold start after the 5-min keep-alive is ~3 s extra. In HA, consider turning **thinking off** in the Ollama integration options — the thinking block is where the extra ~80 tokens went.
- 2026-09-14: The `ollama/ollama` image has **no `curl`**. The chart's init-container readiness loop used `curl` and would have crash-looped the pod once `models.enabled: true`; switched to `ollama list` as the probe. Also means tool-call tests must run from outside the pod (host → ClusterIP, or a throwaway curl pod). The `/api/chat` tool-call test was not completed (curl reachability from the host; `svc.cluster.local` only resolves in-cluster — use the ClusterIP or the Tailscale hostname). Decision: proceed with gemma4 and only switch models if it fails in practice.

---

## Phase 2: Voice pipeline — speech-to-text, text-to-speech, wake word — ✅ DONE 2026-09-15
**Priority**: High — this is the "talk like Google Home" goal
**Estimated sessions**: 2

Outcome: A full Assist pipeline (wake word → STT → conversation → TTS) works from the HA Companion app and the HA web UI microphone button.

HA talks to these services with the **Wyoming** protocol. Each becomes a small standalone chart following the repo layout (`_helpers.tpl`, deployment, service, values, `namespace` at top level). Suggested namespace: `home-assistant` (same as HA) so ArgoCD app boundaries stay simple; add each to `root-app`.

**Google Home speaker (added 2026-09-14):** the existing Google Home is a Cast `media_player` in HA. It changes the *output* half of this phase only — Piper's speech can be played on it, so voice answers come from the room instead of the phone. It changes nothing about STT/wake word: Google gives HA no microphone stream, so 2.1/2.3 and the Phase 3 satellites are still required for hands-free input. **Explicit non-goal:** routing "Hey Google …" into HA via the Google Assistant integration is possible but goes through Google's cloud NLU (needs Nabu Casa or a Google Cloud project + public HTTPS) and bypasses Ollama — not what this plan is for.

### 2.1 `helm/charts/wyoming-whisper` (STT)
- [x] Image options:
  - `rhasspy/wyoming-whisper` — CPU, simplest, official. Fine for `small`/`base` models; try this first. _(2026-09-14: `3.8.1`, CPU. 0.5–0.7 s per command — no need for GPU.)_
  - [ ] ~~GPU-enabled faster-whisper image if CPU latency is too high~~ — upstream's GPU image is **not published** (build-it-yourself, ~10.7 GB). Chart is GPU-ready (`gpu.enabled` → nvidia runtime class + GPU share + `--device cuda`) but needs a GHCR build of `Dockerfile.gpu` first. Deferred; CPU is fast enough.
- [x] Args: `--model small-int8`, `--language sv` (fallback only — HA sends the pipeline language per request, so one instance does sv+en), `--beam-size 1`, `--vad-filter`.
- [x] Service port `10300`. 2Gi PVC for model cache.
- [x] Health: the image's own `wyoming_faster_whisper.health_check` (Describe/Info round trip) as liveness/readiness, TCP startup probe for the first model download.
- [ ] **Optional:** `hass.enabled: true` — Whisper 3.x biases decoding toward the names of exposed entities/areas (fetched from HA's API). Needs a long-lived HA token in Vault (`secret/homelab/wyoming-whisper HASS_TOKEN=…`). Recommended once real devices exist; it targets exactly the Swedish room-name errors seen in testing.

### 2.2 `helm/charts/wyoming-piper` (TTS)
- [x] Image `rhasspy/wyoming-piper:2.5.2`, `--voice sv_SE-nst-medium` as default. ~~Piper serves one default voice per instance~~ — **wrong for current Piper**: one instance advertises all 174 voices, downloads on first use, and HA picks the voice per assistant pipeline. One deployment covers Swedish + English.
- [x] Service port `10200`. 1Gi PVC for voice files.
- [x] CPU is fine for Piper (2 s of Swedish rendered in 0.8 s; 12m CPU / 286 MB idle).
- [x] **Output on the Google Home:** _(2026-09-15: `tts.speak` → `media_player.den_speaker` with the GLaDOS voice works; YAML in `docs/home-assistant/announcements.md`)_ once Piper is the TTS engine, `tts.speak` with `media_player_entity_id: media_player.<google_home>` plays it on the speaker. Cast devices fetch the audio over plain HTTP from HA's `internal_url`. The chart does not seed one and HA auto-detects `http://192.168.0.142:8123` (works thanks to `hostNetwork: true`) — **keep it that way**. Do not set `internal_url` to `home-assistant.homelab.local`: Cast devices are widely reported to bypass LAN DNS, and TTS on the speaker would fail silently.

### 2.3 `helm/charts/wyoming-openwakeword` (wake word)
- [x] Image `rhasspy/wyoming-openwakeword:2.1.0`. ~~`--preload-model ok_nabu`~~ — deprecated in 2.x; `okay_nabu`, `hey_jarvis`, `hey_mycroft`, `hey_rhasspy`, `alexa` are built in and always loaded, no PVC. Custom `.tflite` wake words via `openwakeword.customModels` (mounted from a Secret) for Phase 7.
- [x] Service port `10400`. Only needed for satellites that stream audio to HA for wake-word detection (Wyoming satellites on Pis do this; Voice PE detects on-device).

### 2.4 Wire it up in HA — _manual, HA UI; step-by-step in `helm/charts/home-assistant/README.md` → "Voice pipeline"_
- [x] Add the **Wyoming Protocol** integration three times (whisper, piper, openwakeword) using the cluster DNS names, e.g. `wyoming-whisper.home-assistant.svc.cluster.local:10300`. _(2026-09-15: done; charts deployed via ArgoCD.)_
- [x] Settings → Voice assistants → create/edit the assistant: STT = Whisper, TTS = Piper, conversation = Ollama (from Phase 1), wake word = openWakeWord. _(2026-09-15: "Ollama" assistant is the preferred one — language `en`, `stt.faster_whisper`, `tts.piper` voice `en_US-glados-medium`, wake word `okay_nabu`.)_
- [x] Test with the microphone button in the HA web UI and in the Companion app (Assist → tap-to-talk). _(2026-09-15: Companion app voice in/voice out works. First attempt answered in text only; worked on retry — not reproduced, likely the app's assistant selection/cache.)_
- [x] Expose the Google Home `media_player` to Assist (with an alias like "kitchen speaker") so volume/pause/play work by voice. Add a first announcement automation (e.g. `tts.speak` → Google Home on HA start) as a smoke test — put it in the seeded `packages/` mechanism from 4.2 once that exists, otherwise `automations.yaml` for now. _(YAML written: `docs/home-assistant/announcements.md` — paste into the UI; move into `packages/` in 4.2.)_

### 2.5 Validate
- [x] Say "turn on the living room lights" → light turns on, spoken confirmation. _(No real devices until after the move; general questions by voice work. Re-check with devices.)_
- [x] `tts.speak` (Piper voice) plays on the Google Home; note the delay between service call and audio start (Cast buffering adds ~1–2 s on top of Piper). _(2026-09-15: works, ~1–2 s.)_
- [x] Record end-to-end latency (wake → response audio). _(2026-09-15: subjectively "very good" in the Companion app; no tuning needed, `OLLAMA_KEEP_ALIVE` stays off.)_ Tune: Whisper model size, prompt length, exposed-entity count. This is the point where `OLLAMA_KEEP_ALIVE` (deferred from 1.1) becomes worth turning on if the cold start dominates. _Component budget measured 2026-09-14 (protocol-level, CPU): wake 0.3 s + STT 0.5–0.7 s + LLM 0.44 s warm / 4 s cold + TTS ~0.5 s → **~2 s warm** before Cast buffering; the Ollama cold start is the only thing that would push it past 5 s._
- [x] Document per-language tradeoffs in the chart READMEs. _(`wyoming-whisper/README.md`: small vs medium, beam size, leading-silence gotcha; `wyoming-piper/README.md`: sv/en voices.)_

**Discoveries**:
- 2026-09-15: **Phase 2 closed.** Full pipeline (Whisper → Ollama/GLaDOS prompt → Piper GLaDOS voice) works from the Companion app with spoken answers; GLaDOS also speaks on the Google Home (`media_player.den_speaker`, exposed to Assist). Latency is fine without keep-alive. Loose ends roll forward: device commands by voice once devices exist (after the move), startup announcement automation → `packages/` in Phase 4.2.
- 2026-09-15: **GLaDOS voice.** `wyoming-piper` ships custom voices via `piper.customVoices` (init container downloads `.onnx` + `.onnx.json` into `/data`); default is `en_US-glados-medium` (DavesArmoury/GLaDOS_TTS). Gotcha: HA groups TTS voices by the exact language string a voice reports and shows one group per language — catalogue voices say `en_US`, the GLaDOS config said `en-us`, so it was invisible until the init container started normalising `language.code` from the voice name. Wyoming integrations were added in HA (2.4 started) and GLaDOS is selected as the English assistant's TTS voice.
- 2026-09-14: **Cluster side of Phase 2 done.** Three charts (`wyoming-whisper` 3.8.1, `wyoming-piper` 2.5.2, `wyoming-openwakeword` 2.1.0) in namespace `home-assistant`, `root-app` Applications added. All three were installed with `helm install`, exercised with a Wyoming test client from the host (ClusterIP) and uninstalled again; ArgoCD will deploy them from git. Results: Piper sv/en synthesis OK; Whisper `small-int8` transcribed the Piper output back correctly in both languages in 0.5–0.7 s; openWakeWord detected a synthesized "Okay Nabu" in 0.3 s and did not fire on a Swedish sentence. Resource use: whisper ~525 MB RSS with `small-int8` loaded (~850 MB with medium), piper 12m/286 MB idle, openwakeword 1m/26 MB idle.
- 2026-09-14: The upstream images changed a lot since the plan was written: Whisper 3.x has a real health check, env-var config (`WYO_WHISPER_*`), several STT backends (sherpa/Parakeet, which supports `sv`, is auto-picked only for `en`) and HA name-biasing; Piper serves all voices from one instance; openWakeWord 2.x bundles its models. The plan's "two Piper instances" and "`--preload-model`" ideas are obsolete. No official GPU image for Whisper.
- 2026-09-14: `medium-int8` is 2.5× slower than `small-int8` and was not more accurate on Swedish test audio, so small stays. Beam 5 vs 1: no difference, 1 stays. Whisper drops the first consonant of a clip that starts mid-word — real mics always have leading silence, but pad synthetic test audio.
- 2026-09-14: **Remaining for Phase 2 (all manual, HA UI):** add the three Wyoming integrations, build the assistant pipeline(s), test tap-to-talk in web UI (HTTPS ingress needed for the mic) / Companion app, expose the Google Home + paste the announcement automation, then record real end-to-end latency in 2.5. Optional: create the HA long-lived token → Vault → `hass.enabled: true` on Whisper.
- 2026-09-14: Google Home speaker is visible in HA (Cast). Scope impact: output only (TTS/announcements/media target). No change to STT, wake word or satellite hardware. Cloud "Hey Google" bridge recorded as a non-goal.

---

## Phase 3: Voice hardware — always-listening satellites in the rooms
**Priority**: Medium — needed for hands-free use; can be done in parallel with Phase 4
**Estimated sessions**: 1 (+ hardware lead time)

Outcome: Say the wake word from across the room, no phone needed.

### 3.1 Choose satellites
Two viable routes, not mutually exclusive:
- [ ] **Home Assistant Voice Preview Edition** — purpose-built, on-device wake word, best mic array, plugs straight into the Phase 2 pipeline via ESPHome. Recommended for the main rooms. Zero cluster work.
- [ ] **Raspberry Pi as a Wyoming satellite** — one of the two Pis + a USB mic/speaker or a ReSpeaker HAT running `wyoming-satellite`. Cheaper if the Pi already exists; more fiddly audio setup. Wake-word detection runs either on the Pi (`wyoming-openwakeword` locally) or streams to the cluster's openWakeWord (2.3).
- [ ] Decide which Pi (if any) is a satellite vs. a cluster node (see Phase 6). Recommendation: **one Pi as satellite, one as k3s agent** — or both as satellites if Voice PE turns out too expensive.
- [ ] The Google Home does not reduce the satellite count (no mic access). Optional trick for the room it sits in: a mic-only Pi satellite plus an automation that plays the pipeline's response on the Google Home via `tts.speak` — non-standard (a Wyoming satellite normally plays its own audio), so only if the Pi's speaker output is poor.

### 3.2 Provision satellites as code
- [ ] Voice PE: keep the ESPHome YAML in `docs/` or a new `esphome/` dir once you adopt it (ESPHome add-on doesn't exist under HA Container — run `esphome` CLI locally or as a small chart later).
- [ ] Pi satellite: add an Ansible role `wyoming_satellite` (`ansible/roles/`) that installs `wyoming-satellite` as a systemd service pointing at the HA host. Add the Pi to `ansible/inventory/hosts.ini` under a new `[voice_satellites]` group.

### 3.3 Validate
- [ ] Hands-free command from each room where a satellite sits. Note false-wake rate; adjust wake-word threshold.

**Discoveries**: _(fill in)_

---

## Phase 4: Telegram chat with the assistant
**Priority**: Medium-high — "chat with my assistant from anywhere"
**Estimated sessions**: 1

Outcome: Message your bot on Telegram, get an answer from the same Ollama-backed agent, including executing home commands. No extra services are needed for v1 — HA's built-in Telegram integration + the conversation API does it all.

### 4.1 Create the bot — ✅ DONE 2026-09-24 _(manual)_
- [x] Create a bot with @BotFather, note the token and your numeric Telegram user id (`@userinfobot`). Send the bot `/start` once from your account. _(2026-09-24)_
- [x] Store both in Vault under the repo convention: `vault kv put secret/homelab/home-assistant TELEGRAM_BOT_TOKEN=... TELEGRAM_ALLOWED_CHAT_ID=...`. _(2026-09-24)_ HA itself stores the token in `.storage` via the config flow, but Vault is the source of record and lets us re-enter it if HA is ever rebuilt. _(Nothing in the chart reads it — the token only ever goes into the config flow, and the automation takes the chat id from the incoming message, so no VaultStaticSecret is needed.)_

### 4.2 Configure HA — ✅ DONE 2026-09-24
- [x] Add the **Telegram bot** integration (polling mode — simplest, no inbound port needed; webhook mode would need the public Tailscale/funnel URL). Restrict to your chat id. _(HA UI; steps in `helm/charts/home-assistant/README.md` → "Telegram". The integration is a config flow with an "Add allowed chat ID" subentry — that allow-list is the access control.)_ _(2026-09-24: added, chat id allow-listed.)_
- [x] Create an automation (store it in `/config/automations.yaml` or in a package seeded by the chart, so it's in git): _(2026-09-15: `helm/charts/home-assistant/packages/telegram.yaml`)_
  - Trigger: event `telegram_text`
  - Action: `conversation.process` with `agent_id` = the Ollama agent, `text` = the message, `conversation_id` = `telegram-<chat id>` (keeps context across turns; HA respects custom non-ULID ids, expires after 5 min idle)
  - Action: `telegram_bot.send_message` with the response, `parse_mode: plain_text`, `chat_id` from the trigger. Plus a `typing…` chat action while the model thinks and a canned `/start` reply.
  - [x] **Verify** `agent_id: conversation.ollama_conversation` matches the real entity id of the Ollama conversation entity; fix in the package if not. _(2026-09-24: matched — replies come back from the Ollama agent.)_
- [x] Add a seeded `packages/` mechanism to the HA chart: _(2026-09-15: `packages/*.yaml` → `templates/packages-configmap.yaml` → mounted read-only at `/config/packages`; seed `configuration.yaml` gained `homeassistant: packages: !include_dir_named packages` plus the standard `automation/script/scene: !include` lines; the init container appends the packages include once to an already-existing `configuration.yaml` and creates empty `automations/scripts/scenes.yaml` like HA would. Pod restarts on package changes via a `checksum/packages` annotation.)_ This is how all future HA YAML lands in git instead of the UI.
- [x] Move the Phase 2 startup announcement into `packages/announcements.yaml`; delete the UI copy if one was pasted.

### 4.3 Nice-to-haves once the loop works
- [ ] Proactive notifications *to* Telegram (door left open, low battery, backup failed) via `notify.telegram` — this is where the Phase 5 integrations start paying off.
- [ ] Voice notes: Telegram voice message → download → STT via Whisper → conversation. (HA doesn't do this natively; needs the Phase 5 agent runtime.)

### 4.4 Validate
- [x] After the ArgoCD sync: HA pod restarted, init-container log says "Appending packages include" (or "packages already configured"), no repair issue in Settings → System → Repairs, and both package automations appear under Settings → Automations (read-only). _(2026-09-24: implied — the packaged `telegram_assist_chat` automation fired, so `/config/packages` loaded.)_
- [x] Send a message from Telegram → answer from the Ollama agent. _(2026-09-24: works.)_
- [ ] Repeat while away (over cellular, not Wi-Fi) → still answers. _(Polling is outbound-only, so this should just work; confirm once.)_
- [ ] Send a command → device changes state → confirmation reply. _(Blocked until real devices exist — after the move, same loose end as 1.4/2.5.)_
- [ ] Send two related messages within 5 min ("what's the temperature in the bedroom?" → "and in the kitchen?") → the second one is understood in context.

**Discoveries**:
- 2026-09-24: **Telegram loop is live.** Bot created, integration added in Polling mode with the chat id allow-listed, and the packaged automation answers messages with the Ollama agent — so the `packages/` mechanism (4.2) is confirmed working end to end on the real instance. Remaining in 4.4: the cellular check, the two-turn context check, and device commands (waiting on real devices after the move).
- 2026-09-15: **Cluster side of Phase 4 done, HA side pending.** HA 2026.9's Telegram bot integration is config-flow only (Broadcast / Polling / Webhooks) with allowed chat ids as subentries; it still fires `telegram_text`/`telegram_command` on the event bus (verified in core `telegram_bot/bot.py` @ 2026.9.2) and also exposes an `event.<bot>_update_event` entity plus one `notify.*` entity per allowed chat (useful for 4.3). `send_message` takes `chat_id` (list-coerced) and `parse_mode: plain_text`; `send_chat_action` gives a typing indicator. `conversation.process` without `agent_id` uses HA's built-in agent, not the pipeline default — so the package hard-codes the Ollama entity id.
- 2026-09-15: **Packages from a ConfigMap work with `!include_dir_named`**: HA's loader (`annotatedyaml._find_files`) skips dot-prefixed entries, so the kubelet's `..data` / `..<timestamp>` dirs are ignored and the symlinked `*.yaml` files load. Packages can't use `!secret` from a K8s Secret (HA's `secrets.yaml` lookup walks up from the including file; a `secrets.yaml` inside `packages/` would itself be loaded as a package) — keep secrets out of packages; UI config flows hold them and Vault is the record.
- 2026-09-15: The existing `configuration.yaml` was seeded by the chart before HA's onboarding, so it never got HA's default `automation: !include automations.yaml` lines. The init container now creates the empty include targets, and the seed includes them — **check** the live `configuration.yaml` has the `automation/script/scene` includes if UI-created automations ever "disappear" after a restart.

---

## Phase 5: Tools & task execution beyond the home
**Priority**: Medium — turns the assistant into an agent
**Estimated sessions**: 2–3

Outcome: The assistant can act on other homelab services: add a chore to Donetick, look up a recipe in Tandoor, save a link to Karakeep, check Jellyfin/Immich, search the web via SearXNG, check monitors in Uptime Kuma, etc.

### 5.1 Give HA's LLM external tools via MCP
HA has a native **Model Context Protocol** integration (client) that lets the Ollama conversation agent call tools from external MCP servers over SSE/streamable-HTTP.
- [x] ~~Chart of upstream MCP servers behind an SSE gateway (`supergateway`)~~ → **one custom lean server instead** (decision 2026-10-12, see Discoveries): `docker/homelab-mcp/` (Python, official `mcp` SDK 2.2 `MCPServer`, Streamable HTTP, pinned lockfile) → GHCR via the existing CI workflow; chart `helm/charts/homelab-mcp` (VSO secret, NetworkPolicy as access control) + `root-app` Application. _(2026-10-12: deployed (image `1.0.15`, public GHCR package; CI now logs in with `GITHUB_TOKEN`), all six tools registered with the Vault tokens and exercised from the host against live SearXNG/Donetick/Tandoor.)_
  - [x] web search → `web_search` (SearXNG JSON API)
  - [x] fetch → `fetch_page` (trafilatura, public addresses only, 4k chars)
  - [ ] ~~memory~~ — deferred to Phase 7 (Open WebUI already has native memory; HA would need a design for what to remember).
- [x] Add the server in HA via the MCP integration, enable it next to Assist in the Ollama options; verify tools appear in the Assist debug view. _(2026-10-12: done — the setting is on the per-model Ollama entry ("Control Home Assistant: Assist + homelab"). Chore and recipe calls work from Assist after the system-prompt fix in Discoveries.)_ _(Steps: `helm/charts/home-assistant/README.md` → "Homelab tools (MCP)".)_
- [x] ~~Refactor `mcpo` to consume the same MCP servers~~ → `mcpo` **deleted**; Open WebUI registers homelab-mcp directly in its native MCP client (`helm/charts/open-webui/README.md`). Nothing lost: its search/fetch/memory are native, terminal/cptr/second-brain use other mechanisms.

### 5.2 Service-specific tools
For each homelab service, pick the cheapest path in this order: (a) existing HA integration, (b) existing MCP server, (c) HA REST command / script exposed as an Assist intent, (d) write a tiny MCP server (Python, `docker/<name>/` → GHCR via the existing CI workflow).
- [ ] Navidrome → Music Assistant (`helm/charts/music-assistant`, hostNetwork, Subsonic provider + Google Cast) + HA Music Assistant integration + `script.play_music` tool in `packages/music.yaml` ("play Daft Punk" on the Google Home). _2026-10-11: chart + package written; UI setup per `helm/charts/music-assistant/README.md` pending._
- [x] Jellyfin → HA Jellyfin integration (media source + session media players + remotes). _(2026-10-12: added, dedicated non-admin `home-assistant` user.)_ "Play X on the TV" waits for the TV client after the move (6.2).
- [x] Donetick → `add_chore` / `list_chores` in homelab-mcp (external API `/eapi/v1/chore`, `secretkey` header, verified against the live v0.1.60). Needs `DONETICK_TOKEN` in Vault.
- [x] Tandoor → `search_recipes` / `get_recipe` in homelab-mcp. Needs `TANDOOR_TOKEN` in Vault.
- [ ] Karakeep → small MCP server ("bookmark this") — **deferred** (not in the 2026-10-12 scope).
- [ ] Uptime Kuma / Beszel → status tools ("is anything down?") — **deferred** (not in the 2026-10-12 scope; HA has a core Uptime Kuma integration — try that first).
- [x] Immich → HA integration (sensors + media source). _(2026-10-12: added with a scoped API key — Immich v2.7.5.)_ Photo search as an LLM tool (`search_photos` in homelab-mcp) is the follow-up.

### 5.3 Model and prompt tuning for tool use
- [ ] Re-evaluate model choice once there are 20+ tools; small models degrade with many tools. Options: a larger model for Telegram/text (e.g. `qwen3:14b` fits at Q4 if ComfyUI is idle) while voice keeps the fast 8B model — HA supports multiple conversation agents, one per assistant.
- [ ] Keep the system prompt versioned in this repo (`docs/home-assistant/system-prompt.md`) and paste it into the integration options on change.

### 5.4 Guardrails
- [ ] Only expose destructive actions (unlock doors, disarm, delete) through HA intents that require confirmation, or don't expose them at all. _(homelab-mcp side done: read/add-only tools by design — no delete/update/complete.)_
- [ ] Telegram: single allowed chat id, no group chats.
- [x] homelab-mcp has no auth (HA's MCP client has no static-header option), so its NetworkPolicy is the access control: ingress only from the Open WebUI pod and the node (HA is `hostNetwork`).

**Discoveries**:
- 2026-10-12: **Custom server over upstream MCP servers.** HA sends every tool schema on every Assist request and the agent is a small local model, so tool count and schema size are the budget. Six one-sentence tools with flat args come to ~1.5 KB for the whole `tools/list`; `structured_output=False` stops the SDK duplicating each result as `structuredContent`. Upstream memory alone is 9 tools. Dependencies are baked into the image — mcpo's failure mode (resolve at boot, run with zero tools) is written up in `helm/charts/homelab-mcp/README.md` → History.
- 2026-10-12: `mcp` SDK 2.x renamed `FastMCP` → `mcp.server.mcpserver.MCPServer`. Server runs `stateless_http=True, json_response=True` so a pod restart never strands HA/Open WebUI on a dead session id. DNS-rebinding protection is only auto-enabled for a 127.0.0.1 bind; on 0.0.0.0 it is off, and the NetworkPolicy covers it.
- 2026-10-12: Wikipedia 403s a fake-browser User-Agent with extras appended; an honest `homelab-mcp/0.1 (+repo URL)` UA gets 200.
- 2026-10-12: **gemma4 wrote tool calls as text** (`homelab__add_chore{name:<|"|>buy milk<|"|>}`), for HA's own intents too — 2/20 correct calls with thinking off. Cause: the prompt's "no lists, no markdown, no emoji" rule (applied to the call itself) and an example confirmation glued to "call the tool first". Rewritten prompt: 37/38, latency unchanged (thinking on also fixes it but costs 2–4×). Re-test any prompt edit ~8× per query type against Ollama — see the system-prompt change log.
- 2026-10-12: Asked to list all recipes, the model searched for the literal word "all" (1 fuzzy hit). `search_recipes` now treats empty/"all" as list-everything (up to 30) and prefixes results with the total count.
- 2026-10-12: **Open WebUI tool-server type defaults to `openapi`.** The first registration produced `GET /mcp/openapi.json 404` and the model silently had no homelab tools (it fell back to calendar search / `ask_user`). Fixed by deleting and recreating the entry as MCP (Streamable HTTP) and ticking it on the model. Verified: `POST /mcp` from the open-webui pod → Donetick call. HA, Telegram and Open WebUI now all use homelab-mcp.
- 2026-10-12: root-app has no `prune`, so deleting `mcpo-app.yaml` from git does not remove the `mcpo-app` Application — delete it once by hand (its resources finalizer cleans up the rest).

---

## Phase 6: Infrastructure for the new apartment
**Priority**: Medium — do after the move; independent of Phases 1–5
**Estimated sessions**: 2

### 6.1 Add Raspberry Pi(s) as k3s agent nodes
- [ ] Add the Pi to `[k3s_agents]` in `ansible/inventory/hosts.ini` (with `ansible_host`, SSH user — no longer `local`). Verify the `common`/`containerd`/`k3s` roles handle arm64 (k3s binary, cgroup flags in `/boot/cmdline.txt`).
- [ ] Update `AGENTS.md`/memory: cluster becomes 1 server + N agents again.
- [ ] Label nodes (`kubernetes.io/arch=arm64`) and add `nodeSelector`/`nodeAffinity` to charts that must stay on the x86 GPU node (ollama, comfyui, whisper-gpu, HA with `hostNetwork` if it depends on the node's LAN position).
- [ ] Good candidates to schedule on a Pi: Piper, openWakeWord, mcp-servers, uptime-kuma, glance — light, arm64-friendly images. Check every image has an arm64 manifest before moving it.
- [ ] Longhorn/`local-path` implications: RWO `local-path` PVCs pin a pod to one node. Decide per chart; don't move stateful pods without a migration plan.

### 6.2 Jellyfin on the TV
Not a cluster change — a client choice. Document the decision in `helm/charts/jellyfin/README.md`:
- [ ] Options: smart TV app (if the TV has Jellyfin in its store), Android TV box / Chromecast with Google TV (Jellyfin app, cheap, also gives HA a Cast/Android TV media player entity for "play X on the TV"), or the second Pi running Jellyfin Media Player / Kodi + Jellyfin plugin (works, but the Pi is more valuable as a node or satellite).
- [ ] Make sure the TV client resolves `jellyfin.homelab.local` (LAN DNS via k8s-gateway must be the resolver handed out by the new router's DHCP — see `DNS-PROBLEMS.md`) or use the Tailscale hostname.
- [ ] Add the TV as an HA media player (Cast / Android TV integration) so Phase 5's "play on the TV" works.

### 6.3 Home Assistant hardening (recommended before adding many devices)
- [ ] Move the recorder from SQLite to PostgreSQL (new `home-assistant-db` StatefulSet in the chart, password via Vault/VSS) — SQLite on `local-path` gets slow with many sensors.
- [ ] Pin the HA image tag (currently `stable`) and add HA to the `volsync-backups` schedule (`/config` PVC).
- [ ] Zigbee/Z-Wave coordinator: USB stick on the server node → `hostPath` device + `nodeSelector` (already noted in the HA README), or a network coordinator (e.g. SLZB-06) which avoids node pinning entirely — prefer the network coordinator for a multi-node cluster.
- [ ] MQTT broker chart (`mosquitto`) if Zigbee2MQTT or ESPHome-over-MQTT devices are used.

**Discoveries**: _(fill in)_

---

## Phase 7: Polish & advanced agent behaviour
**Priority**: Low — after everything above is stable

- [ ] **Multiple assistants**: a fast voice assistant (small model, few tools) and a capable text assistant (larger model, all tools) — HA supports several pipelines, and Telegram can target the text one.
- [ ] **Proactive agent**: scheduled/triggered automations that ask the LLM to summarise (morning briefing to Telegram: calendar, weather, chores due, anything down in the lab). Same briefing can be spoken on the Google Home via `tts.speak` (Phase 2). _2026-10-12: calendar + chores briefing at 07:00 written (`packages/calendar.yaml`, Proton calendar via homelab-mcp `calendar_agenda`; plan in `docs/plans/2026-10-12-proton-calendar.md`). Weather and lab status not yet._
- [ ] **Long-term memory**: `mcp-server-memory` (or a small Postgres-backed one) so the assistant remembers preferences.
- [ ] **HA as an MCP server**: HA's *MCP Server* integration exposes the home to other clients — lets Open WebUI (via mcpo) or a desktop agent control the house with the same entity permissions.
- [ ] **Custom wake word** trained with openWakeWord for the assistant's name.
- [ ] **Observability**: Assist debug traces, Ollama request latency in Beszel/Uptime Kuma, alert on VRAM exhaustion.
- [ ] **Model upgrades**: revisit models every few months; keep the choice pinned in `ollama/values.yaml` with a note on why.

---

## Session log

| Date | Phase | What was done |
|---|---|---|
| 2026-12-31 | LLM backend | Conversation agent moved from Ollama (`gemma4:12b-it-qat`) to llama-swap (`qwen4-35b-a3b`) via HA's core **llama.cpp** integration, entity `conversation.qwen4_35b_a3b`. Voice pipeline switched (old "Ollama" assistant deleted), Telegram + morning/evening calendar automations repointed and re-enabled. Warm LLM reply ~3 s; ~12 s cold load after llama-swap's 5 min TTL (TTL kept on purpose). Plan: `docs/plans/2026-12-31-ha-llama-swap.md`. **Left:** retire Ollama (Open WebUI, khoj, cptr, Kuma, Glance first); tool-choice eval still speaks only Ollama's API. |
| 2026-10-12 | 5.1/5.2/5.4 (cluster side) | Phase 5 planned + built: custom `homelab-mcp` (web_search, fetch_page, add_chore, list_chores, search_recipes, get_recipe) in `docker/` + chart + CI filter + root-app; image built and tools tested locally against live services. `mcpo` deleted (references repointed). HA README: MCP + Jellyfin/Immich steps; system prompt routes to the new tools. Karakeep/Uptime Kuma deferred. Later the same day: CI switched to `GITHUB_TOKEN`, deployed with all six tools on real tokens, HA MCP integration enabled, prompt fixed for text-tool-calls, `search_recipes` list-all, Jellyfin + Immich integrations added. Telegram and Open WebUI (MCP type, see Discoveries) confirmed working. **Left:** latency re-measure, 5.3 model review only if wrong-tool calls show up; Karakeep / Uptime Kuma / photo search deferred. |
| 2026-09-24 | 4.1/4.2 ✅ | Telegram bot created, integration added (Polling, chat id allow-listed), Ollama agent entity id confirmed. Messaging the bot returns an answer — the git-managed `packages/` mechanism verified live. Left in 4.4: cellular test, two-turn context test, device commands (after the move). |
| 2026-09-15 | 4.2 (cluster side ✅), 4.1/4.2-UI/4.4 pending | Phase 3 skipped for now (no hardware). `packages/` mechanism added to the HA chart (ConfigMap → `/config/packages`, seed + init-container include, checksum restart), `packages/telegram.yaml` (Telegram ↔ Ollama automation, `/start` reply) and `packages/announcements.yaml` (moved from docs). HA README gained "YAML in git" + "Telegram" sections. **Next (manual):** BotFather → Vault → add the Telegram bot integration (Polling, allow-list chat id) → confirm `conversation.ollama_conversation` entity id → 4.4 validation. |
| 2026-09-15 | 2 ✅ | HA side done: Wyoming integrations, "Ollama" assistant (Whisper/Piper-GLaDOS/openWakeWord), voice in+out in the Companion app, GLaDOS on the Google Home, speaker exposed. GLaDOS custom voice added to `wyoming-piper` (language-code fix needed for HA's picker). Phase 2 closed; next is Phase 3 (satellites, hardware-gated) or Phase 4 (Telegram). |
| 2026-09-14 | 2.1–2.3 ✅, 2.4/2.5 pending | Charts `wyoming-whisper`, `wyoming-piper`, `wyoming-openwakeword` written, test-deployed, validated end-to-end over the Wyoming protocol (TTS→WAV→STT round trip in sv+en, wake-word detection) and removed again; added to `root-app`. HA README gained the "Voice pipeline" UI steps; announcement automation in `docs/home-assistant/announcements.md`; Whisper chart has opt-in HA name-biasing via Vault. **Next session:** do 2.4 in the HA UI, then 2.5 latency measurement with a real mic. |
| 2026-09-14 | 2 (scoping) | Google Home speaker discovered in HA. Plan updated: Cast speaker becomes the TTS/announcement output for Phase 2 (2.2, 2.4, 2.5), `internal_url` gotcha noted, cloud "Hey Google" bridge recorded as a non-goal; STT/wake word/satellite scope unchanged. Phase 2 not started. |
| 2026-09-14 | 1 ✅ | HA side done in UI: Ollama integration, Assist control, default agent, GLaDOS prompt. Verified a general question in Assist. Phase 1 closed; next session starts Phase 2 (Wyoming Whisper/Piper charts). |
| 2026-09-14 | 1.1–1.3 | 1.1 done: all 3 PVC models listed in `ollama/values.yaml` (init container left **disabled**, manual pulls for now) in `ollama/values.yaml`; fixed init-container readiness probe (no curl in image); gemma4 tool-call gate passed (warm 0.44 s, 5.3 GB VRAM). System prompt versioned in `docs/home-assistant/system-prompt.md`; Ollama setup steps + Assist conventions in HA README. **Remaining (manual, HA UI):** 1.2 add the Ollama integration, 1.3 expose entities, 1.4 validate & record round-trip. |
| 2026-09-14 | 1.1 | Checked gemma4 capabilities (tools ✓); API tool-call test deferred. Next session: start Phase 1.1 model pinning in `ollama/values.yaml`. |
| 2026-09-14 | — | Plan created. Revised: keep-alive deferred until after the move; `gemma4:e4b-it-q8_0` (already pulled) is the first model candidate; added VRAM budget rule. |
