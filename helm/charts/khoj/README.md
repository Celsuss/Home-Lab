# Khoj AI second brain

> **Not deployed.** Removed from the cluster on 2026-12-26 (unused, and the
> node was near its pod limit). The chart is kept for reference only: there is
> no ArgoCD Application, Uptime Kuma monitor, Glance link or VolSync backup for
> it. To bring it back, restore `helm/charts/root-app/templates/khoj-app.yaml`
> and the `khoj-*` entries in `helm/charts/volsync-backups/values.yaml` from git
> history. Note that this chart creates the shared `vso-service-account` in
> `ai-workloads`, which open-webui also creates.

## Secrets

Secrets are managed via Vault and synced by the Vault Secrets Operator.

### Store secrets in Vault
```bash
vault kv put secret/homelab/khoj \
  POSTGRES_PASSWORD="$(openssl rand -base64 32)" \
  KHOJ_ADMIN_PASSWORD="$(openssl rand -base64 32)" \
  KHOJ_DJANGO_SECRET_KEY="$(openssl rand -base64 32)"
```

The `VaultStaticSecret` CR syncs the Vault path to a Kubernetes Secret named `khoj-secrets`.

**Note:** Changing `POSTGRES_PASSWORD` requires either resetting the postgres PVC or manually updating the password inside the postgres instance first.
