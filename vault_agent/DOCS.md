# Vault Agent

This add-on runs [HashiCorp Vault Agent](https://developer.hashicorp.com/vault/docs/agent-and-proxy/agent)
inside Home Assistant. It logs in to Vault with AppRole, reads secrets below
one KV v2 path (default `kv/homeassistant/*`) and renders them into the
Home Assistant configuration directory:

- `secrets.yaml`: every key of one Vault secret (default `kv/homeassistant/secrets`),
  plus single keys from other secrets (`extra_secrets`).
- Any number of extra files (`files`), for example a service account JSON.

When a rendered file really changes, the add-on runs a configuration check and
then restarts (or reloads) Home Assistant Core once. If Vault is not reachable,
the last rendered files simply stay in place and Home Assistant keeps running.

## How it protects your existing configuration

- Nothing is written before you enable `secrets_yaml` or add `files`.
- Every file is rendered into the add-on's private storage first. The live
  file in `/config` is only replaced when the content differs. Formatting,
  comments and key order are ignored for this comparison, so a hand-written
  `secrets.yaml` with the same values is not rewritten.
- If Vault does not contain every key that the live `secrets.yaml` has, the
  file is **not** replaced. The log names the missing keys (never values).
  Set `allow_key_removal: true` only if you really want to drop keys.
- A rendered `secrets.yaml` that is empty, or misses an `extra_secrets` key, is
  never deployed.
- Before a live file is replaced, a copy goes to the add-on data
  (`/data/backups/<target>/`, ten copies kept). The copies are part of the
  add-on backup, they never land in `/config`.
- Home Assistant is only restarted when the configuration check passes. A failed
  check, restart or reload is tried again after 5, 15 and then every 60 minutes
  (a refused restart or reload three times in total).
- Secret values are never written to the log.
- The add-on runs under its own AppArmor profile, has no ports, no host network and only the `homeassistant` API role (security rating 8). `/ssl` is mapped read-only for a custom CA certificate.

## Vault preparation

Policy (`vault/homeassistant-agent.hcl` in the repository):

```hcl
path "kv/data/homeassistant/*" {
  capabilities = ["read"]
}
```

AppRole, for example in the Vault UI console (`>_`) or the CLI:

```text
vault policy write homeassistant-agent homeassistant-agent.hcl
vault write auth/approle/role/homeassistant token_policies=homeassistant-agent token_ttl=1h token_max_ttl=4h
vault read auth/approle/role/homeassistant/role-id
vault write -f auth/approle/role/homeassistant/secret-id
```

Enter the role ID and secret ID in the add-on configuration.

## Migrating an existing secrets.yaml

1. Create a Home Assistant backup (or a git checkpoint of `/config`).
2. Either enter the keys of `secrets.yaml` in Vault at
   `kv/homeassistant/secrets` by hand, or use the one-shot import:
   create a short-lived token that may write the secret, for example
   `vault token create -ttl=15m -use-limit=5 -policy=<policy with create/update on kv/data/homeassistant/secrets and read on kv/data/homeassistant/secrets>`,
   put it into `import_token` and start the add-on. Only keys that are missing
   in Vault are added, existing Vault values win. The add-on removes the token
   from its configuration afterwards.
3. Enable `secrets_yaml` and restart the add-on. The log tells you whether
   `secrets.yaml` is `unchanged`, was `updated from Vault`, or which keys are
   still missing in Vault.

## Options

| Option | Description |
| --- | --- |
| `vault_addr` | Vault URL, e.g. `https://vault.example.org` |
| `role_id`, `secret_id` | AppRole credentials |
| `kv_mount` | Mount of the KV v2 engine (default `kv`) |
| `base_path` | Path below the mount that holds all Home Assistant secrets (default `homeassistant`) |
| `secrets_yaml` | Manage `/config/secrets.yaml` (default `false`) |
| `secrets_path` | Secret below `base_path` whose keys become `secrets.yaml` (default `secrets`) |
| `extra_secrets` | Additional `secrets.yaml` entries: `name` (key in secrets.yaml), `path` (secret below `base_path`; with a leading `/` below the mount root), `key` (field in that secret). They win over a key of the same name in the main secret |
| `files` | Extra files: `path` (secret below `base_path`; with a leading `/` below the mount root), `destination` (relative to `/config`), optional `key` (only this field) and `format` (`json` or `raw`). Without `key` the whole secret is written as JSON |
| `on_change` | `restart` (default), `reload` (YAML reload) or `none` |
| `check_config` | Run the Home Assistant config check before restart/reload (default `true`) |
| `allow_key_removal` | Allow a new `secrets.yaml` with fewer keys than the live file (default `false`) |
| `render_interval` | How often KV secrets are re-read, e.g. `5m` |
| `ca_cert`, `tls_skip_verify` | TLS settings for Vault |
| `import_token` | One-shot token for the secrets.yaml import, removed after use |
| `log_level` | Vault Agent log level |
| `hosts` | Static `/etc/hosts` entries like `10.0.0.1 vault.example.lan`, for when the Home Assistant DNS cannot resolve the Vault hostname |

### Example: Google Assistant service account

Store the service account JSON as fields in `kv/homeassistant/google-assistant`
(paste the JSON in the Vault UI JSON editor). Then either map single fields
into `secrets.yaml`:

```yaml
extra_secrets:
  - name: google_assistant_private_key
    path: google-assistant
    key: private_key
  - name: google_assistant_client_email
    path: google-assistant
    key: client_email
```

or write the complete file:

```yaml
files:
  - path: google-assistant
    destination: google_service_account.json
```
