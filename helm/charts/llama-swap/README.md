# llama-swap (`llama.cpp` CUDA)

On-demand local LLM inference proxy running `llama-swap` + `llama-server`
(`ghcr.io/mostlygeek/llama-swap:unified-cuda13`) in `ai-workloads`.

Models are loaded on first request and automatically unloaded after `ttl`
seconds of inactivity (default `300` s / 5 min), freeing VRAM back to the
shared RTX 4070 Ti SUPER.

## Endpoints

- **In-cluster (Open WebUI, etc.):** `http://llama-swap.ai-workloads.svc.cluster.local:8080/v1`
- **LAN (Traefik + homelab-ca TLS):** `https://llama-swap.homelab.local/v1` (web UI at `https://llama-swap.homelab.local/ui/`)
- **Tailnet:** `https://llama-swap.<tailnet>.ts.net/v1`
- **Anthropic Messages API:** same base URL without `/v1` (`/v1/messages` is served natively by `llama-server`)
- **ComfyUI (on-demand, scale-to-zero):**
  - LAN: `https://llama-swap.homelab.local/comfyui/`
  - Tailnet: `https://llama-swap.<tailnet>.ts.net/comfyui/`
  - In-cluster: `http://llama-swap.ai-workloads.svc.cluster.local:8080/comfyui`

## First-time setup (after ArgoCD sync)

### 1. Pre-download Qwen4-35B-A3B onto the PVC

`qwen4-35b-a3b` (`UD-Q3_K_XL`) downloads ~30 GB (~18.5 GB trunk + ~11.5 GB
Engram). Triggering the first download through a coding client will usually
hit client HTTP timeouts before the download finishes, so pre-fetch it once in
the pod:

```bash
kubectl -n ai-workloads exec -it deploy/llama-swap -- \
  llama-cli -hf unsloth/Qwen4-35B-A3B-GGUF:UD-Q3_K_XL -p "hi" -n 1 --no-display-prompt
```

Downloads persist under `/models/cache` (`LLAMA_CACHE`) on `llama-swap-pvc`.
Subsequent cold loads from NVMe take ~10–25 s.

### 2. Verify load + idle unload

```bash
# Trigger a load and check token speed / VRAM split in logs
curl -sk https://llama-swap.homelab.local/v1/chat/completions \
  -H "Content-Type: application/json" \
  -d '{"model":"qwen4-35b-a3b","messages":[{"role":"user","content":"Say ok."}],"max_tokens":16}'

kubectl -n ai-workloads logs deploy/llama-swap --tail=80
```

Wait 5 minutes (`ttl: 300`) and check `nvidia-smi` (or `https://llama-swap.homelab.local/ui/`)
to confirm VRAM drops back to desktop baseline.

### 3. Wire into Open WebUI (existing SQLite DB)

`OPENAI_API_BASE_URLS` in `helm/charts/open-webui/values.yaml` is a
PersistentConfig setting — it seeds fresh installs, while an existing Open
WebUI database keeps whatever is saved in its UI settings. On the running
instance, verify or add it once in:

**Admin Panel → Settings → Connections → OpenAI API:**
- URL: `http://llama-swap.ai-workloads.svc.cluster.local:8080/v1`
- API Key: `not-needed`

After saving, `qwen4-35b-a3b` and `qwen4-35b-a3b-iq2` appear alongside Ollama's
models in the picker.

### 4. Configure coding harnesses

If Node/Bun clients reject the self-signed `homelab-ca` cert on
`https://llama-swap.homelab.local`, either export `NODE_EXTRA_CA_CERTS`
pointing at your installed homelab CA cert, or use the Tailscale URL
(`https://llama-swap.<tailnet>.ts.net/v1`, which has a valid Let's Encrypt cert).

#### OpenCode (`~/.config/opencode/opencode.jsonc`)

```jsonc
{
  "$schema": "https://opencode.ai/config.json",
  "provider": {
    "llama-swap": {
      "name": "Homelab llama-swap",
      "package": "@opencode/ai/providers/openai-compatible",
      "options": {
        "baseURL": "https://llama-swap.homelab.local/v1",
        "apiKey": "not-needed"
      },
      "models": {
        "qwen4-35b-a3b": {
          "name": "Qwen4 35B-A3B (UD-Q3_K_XL)",
          "limit": {
            "context": 65536,
            "output": 16384
          }
        }
      }
    }
  }
}
```

#### Pi (`~/.pi/agent/models.json`)

```json
{
  "providers": {
    "llama-swap": {
      "name": "Homelab llama-swap",
      "api": "openai-completions",
      "baseUrl": "https://llama-swap.homelab.local/v1",
      "apiKey": "not-needed",
      "models": [
        {
          "id": "qwen4-35b-a3b",
          "name": "Qwen4 35B-A3B (UD-Q3_K_XL)",
          "contextWindow": 65536,
          "maxOutputTokens": 16384,
          "input": ["text"]
        }
      ]
    }
  }
}
```

## Tuning notes

- `--moe-cache-fit` combined with `--fit on --fit-target 1536 --fit-ctx 65536`
  auto-splits Qwen4's MoE layers between GPU hot-expert cache and CPU RAM on
  each load while leaving ~1.5 GiB free VRAM for the Arch desktop. Do **not**
  add `-ngl 99` alongside `--fit on` (setting `n_gpu_layers` explicitly causes
  `--fit` to abort and OOM the 16 GiB card).
- `--spec-type draft-mtp` enables Qwen4's embedded Multi-Token Prediction
  layer (`blk.40.nextn.*`) for faster code generation (~64 tok/s measured on
  this node with `UD-Q3_K_XL` at 64k context).
- If you want a fixed manual split instead, replace `--moe-cache-fit --fit on --fit-target 1536 --fit-ctx 65536`
  in `values.yaml` with `--fit off -ngl 99 --n-cpu-moe 22` (lower the number to
  put more MoE layers on GPU; raise it if you hit CUDA OOM).
- If `UD-Q3_K_XL` feels slow or tight on RAM, test `qwen4-35b-a3b-iq2`
  (`UD-IQ2_XXS`, ~15.1 GB trunk), which keeps more MoE layers on the GPU.

## ComfyUI on-demand (`comfyui_auto`)

ComfyUI is part of the exclusive `gpu` group via `llama-swap`'s reserved
`comfyui_auto` model ID (`/comfyui/`):

- **Wake on demand:** Visiting `https://llama-swap.homelab.local/comfyui/` (or
  sending a `POST /comfyui/prompt`) evicts any loaded LLM, scales
  `deployment/comfyui` in `ai-workloads` from `0` to `1`, waits for ComfyUI to
  answer `/`, and proxies the request (~20–45 s warm boot from `comfyui-pvc`).
- **Auto-unload to 0 VRAM / 0 RAM:** After `ttl: 600` seconds (10 min) of
  inactivity — or immediately when a request hits Qwen4 — `cmdStop` scales
  `deployment/comfyui` back to `0` and waits until the pod is completely gone
  before returning, reclaiming 100% of VRAM and host RAM.
- **Open browser tabs don't keep it pinned:** `comfyui_auto` automatically
  ignores ComfyUI's persistent `/ws` WebSocket, static assets, and `/api/jobs`
  polling. Note that watching a >10 min render over WebSocket counts as idle;
  raise `ttl` if you run very long batches.
- **Manual unload:** Click unload next to `comfyui_auto` in
  `https://llama-swap.homelab.local/ui/` or call
  `curl -sk -X POST https://llama-swap.homelab.local/api/models/unload/comfyui_auto`.
- **Open WebUI note:** `COMFYUI_BASE_URL` in `helm/charts/open-webui/values.yaml`
  is a PersistentConfig setting; also update **Admin Panel → Settings → Images**
  to `http://llama-swap.ai-workloads.svc.cluster.local:8080/comfyui` on the
  running instance. Note that Open WebUI connects to `/ws` before posting a
  prompt, so if ComfyUI is cold (scaled to `0`), load `/comfyui/` once first.

## Home Assistant

Since 2026-12-31 Home Assistant's conversation agent (voice, Telegram and the
morning/evening calendar automations) is HA's core **llama.cpp** integration
pointed at `http://llama-swap.ai-workloads.svc.cluster.local:8080/v1` with
model `qwen4-35b-a3b`. Setup steps are in `helm/charts/home-assistant/README.md`
("Assist: local LLM via llama-swap"); plan and history in
`docs/plans/2026-12-31-ha-llama-swap.md`.

- HA's local intents (lights, media) never reach llama-swap. Only LLM fallbacks
  do: ~3 s warm, plus the ~12 s cold load after `ttl: 300` has unloaded Qwen4.
- HA sends no thinking or context options. Change behaviour in the model `cmd`.
- Ollama is still deployed for Open WebUI, khoj and cptr until it's retired
  (Phase 4 of the plan).
