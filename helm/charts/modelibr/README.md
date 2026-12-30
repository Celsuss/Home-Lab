# Modelibr

Self-hosted game asset library for sprites, textures, PBR material sets, 3D models, environment maps, sounds, and scripts—with a WebDAV virtual drive, Kanidm SSO on the LAN gateway, and a built-in MCP agent server.

- **Web UI (LAN):** `https://modelibr.homelab.local` (protected by Kanidm SSO via `oauth2-proxy`)
- **Web UI (Tailnet):** `https://modelibr.<tailnet>.ts.net` (protected by Tailscale device auth while Kanidm is on `.local`)
- **WebDAV:** `https://modelibr.homelab.local/modelibr`
- **MCP (Streamable HTTP):** `https://modelibr.homelab.local/mcp`

## Architecture

- **`modelibr` (gateway/frontend):** Runs `initContainers` to extract bearer tokens from `MCP_TOKENS` into an nginx `map` and compile the upstream React SPA with `VITE_API_BASE_URL=/api`. Port `80` serves the authenticated LAN gateway (`auth_request` → `modelibr-auth` for Kanidm cookies or `MCP_TOKENS` bearer auth for machine clients, plus `/mcp` pass-through to `webapi`). Port `8081` (`modelibr-internal`) serves cluster-internal `asset-processor` scene render-backs (and Tailscale when `auth.protectTailnet: false`).
- **`modelibr-auth` (`oauth2-proxy`):** Validates Kanidm OIDC (PKCE S256) session cookies for the nginx `auth_request` gate and handles `/oauth2/*` login/callback/refresh.
- **`modelibr-backend` (`webapi` + `asset-processor`):** Co-located in a single pod so both containers safely share the `local-path` RWO `modelibr-data-pvc` (thumbnails, Blender runtime, backups) while `webapi` mounts `modelibr-uploads-pvc` (`50Gi`) for authoritative asset files.
- **`modelibr-postgres`:** Dedicated PostgreSQL 16 instance (`5Gi` PVC).

## Secrets & Kanidm Setup

### 1. App secrets (`secret/homelab/modelibr`)

```bash
vault kv put secret/homelab/modelibr \
  POSTGRES_PASSWORD="$(openssl rand -hex 24)" \
  WORKER_API_KEY="$(openssl rand -hex 32)" \
  MCP_TOKENS="agent:read,write:$(openssl rand -hex 32)"
```

- `MCP_TOKENS` format is `name:scopes:secret` (entries separated by `;`).
- Updating `MCP_TOKENS` in Vault automatically rolls both `modelibr-backend` and `modelibr` (nginx).

### 2. Kanidm OAuth2 client & SSO secret (`secret/homelab/modelibr-auth`)

Run as `idm_admin` (see [`helm/charts/kanidm/README.md`](../kanidm/README.md)):

```bash
kanidm login -D idm_admin

kanidm group create modelibr_users
kanidm group add-members modelibr_users celsuss

kanidm system oauth2 create modelibr "Modelibr" https://modelibr.homelab.local
kanidm system oauth2 add-redirect-url modelibr https://modelibr.homelab.local/oauth2/callback
kanidm system oauth2 update-scope-map modelibr modelibr_users openid profile email groups
kanidm system oauth2 prefer-short-username modelibr

kanidm system oauth2 show-basic-secret modelibr
```

Store the OAuth2 client secret and cookie-signing key in Vault:

```bash
vault kv put secret/homelab/modelibr-auth \
  client-id="modelibr" \
  client-secret="<basic secret printed above>" \
  cookie-secret="$(openssl rand -base64 32 | tr -- '+/' '-_')"
```

## Authentication for Agents & WebDAV

- **Browser UI (`/`):** Redirects to Kanidm SSO automatically; cookies refresh every 5 minutes.
- **MCP (`/mcp`):** Send `Authorization: Bearer <secret>` (the `<secret>` portion from `MCP_TOKENS`).
- **Agent HTTP uploads (`POST /api/models`, `/api/models/multifile`, `/api/models/zip`, `/api/{sounds,sprites,environment-maps,texture-sets}/with-file`, `/api/texture-sets/{id}/textures/with-file`):** Send the single-use `X-Modelibr-Upload-Ticket` header returned by MCP `request_upload_ticket` (no separate bearer token required; nginx forwards ticketed uploads to `webapi`, which validates and consumes the ticket).
- **Agent HTTP downloads / API reads (`/api/...`, `/files/...`):** Send `Authorization: Bearer <secret>` (or `X-Modelibr-Mcp-Token: <secret>`). Unauthenticated requests return `401`.
- **WebDAV (`rclone` on `/modelibr`):** Configure `rclone` with the same bearer header:
  ```bash
  rclone config create modelibr webdav \
    url https://modelibr.homelab.local/modelibr \
    vendor other \
    headers "Authorization,Bearer <secret>"
  ```
  Then in your game repo's `justfile`:
  ```just
  pull-assets:
      rclone sync modelibr:Projects/MyGame ./assets
  ```
