# Modelibr

Self-hosted game asset library for sprites, textures, PBR material sets, 3D models, environment maps, sounds, and scripts—with a WebDAV virtual drive and a built-in MCP agent server.

- **Web UI (LAN):** `https://modelibr.homelab.local`
- **Web UI (Tailnet):** `https://modelibr.<tailnet>.ts.net`
- **WebDAV:** `https://modelibr.homelab.local/modelibr` (or via Tailscale)
- **MCP (SSE):** `https://modelibr.homelab.local/mcp` (or via Tailscale)

## Architecture

- **`modelibr` (gateway/frontend):** Runs an `initContainer` to compile the upstream React frontend with `VITE_API_BASE_URL=/api`, then serves the static SPA via `nginx:1.27-alpine` and reverse-proxies `/api/`, `/mcp`, `/modelibr` (WebDAV), and `/files/` to `modelibr-webapi`.
- **`modelibr-backend` (`webapi` + `asset-processor`):** Co-located in a single pod so both containers safely share the `local-path` RWO `modelibr-data-pvc` (thumbnails, Blender runtime, backups) while `webapi` also mounts `modelibr-uploads-pvc` (`50Gi`) for authoritative asset files.
- **`modelibr-postgres`:** Dedicated PostgreSQL 16 instance (`5Gi` PVC).

## Secrets (Required Before First Sync)

Store secrets in Vault so the Vault Secrets Operator syncs them into `modelibr-secrets`:

```bash
vault kv put secret/homelab/modelibr \
  POSTGRES_PASSWORD="$(openssl rand -hex 24)" \
  WORKER_API_KEY="$(openssl rand -hex 32)" \
  MCP_TOKENS="agent:read,write:$(openssl rand -hex 32)"
```

Notes:
- `POSTGRES_PASSWORD` is only read by PostgreSQL on initial database creation.
- `MCP_TOKENS` format is `name:scopes:secret` (entries separated by `;`). Scopes are `read`, `write` (implies `read`), and `destructive`. Because `webapi.mcp.writeEnabled` is `true` by default, always set `MCP_TOKENS`. Updating `MCP_TOKENS` in Vault automatically rolls `deployment/modelibr-backend`.
- To allow destructive MCP tools (recycle/delete), set `webapi.mcp.destructiveEnabled: true` in `values.yaml` and include `destructive` in the token scope.

## Connecting an MCP Client

Modelibr serves its MCP endpoint over HTTP/SSE at `/mcp`. Example for Claude Code:

```bash
claude mcp add --transport sse modelibr https://modelibr.homelab.local/mcp \
  --header "Authorization: Bearer <your-mcp-token-secret>"
```

(Or use your Tailscale URL `https://modelibr.<tailnet>.ts.net/mcp` from off-LAN devices.)

## Syncing Assets Into a Game Repo (`justfile` + `rclone`)

Configure an `rclone` WebDAV remote once:

```bash
rclone config create modelibr webdav \
  url https://modelibr.homelab.local/modelibr \
  vendor other
```

Then in your game repo's `justfile`:

```just
pull-assets:
    rclone sync modelibr:Projects/MyGame ./assets
```
