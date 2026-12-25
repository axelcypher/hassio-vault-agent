# Home Assistant add-on: Vault Agent

Keeps Home Assistant secrets in [HashiCorp Vault](https://www.vaultproject.io/)
instead of a hand-maintained `secrets.yaml`.

The add-on runs Vault Agent with AppRole login, renders `secrets.yaml` and
other files (for example a Google service account JSON) from KV v2 secrets
into `/config`, and restarts or reloads Home Assistant when a value changes.
If Vault is unreachable, the last rendered files stay in place.

## Installation

[![Add repository](https://my.home-assistant.io/badges/supervisor_add_addon_repository.svg)](https://my.home-assistant.io/redirect/supervisor_add_addon_repository/?repository_url=https%3A%2F%2Fgithub.com%2Faxelcypher%2Fhassio-vault-agent)

1. Settings → Add-ons → Add-on store → ⋮ → Repositories → add
   `https://github.com/axelcypher/hassio-vault-agent`.
2. Install **Vault Agent** (it is built locally on the Home Assistant host).
3. Prepare the Vault policy and AppRole, enter role ID and secret ID, start
   the add-on. Details in [vault_agent/DOCS.md](vault_agent/DOCS.md).

## Repository layout

| Path | Content |
| --- | --- |
| [`vault_agent/`](vault_agent) | The add-on (config, Dockerfile, scripts, docs) |
| [`vault/homeassistant-agent.hcl`](vault/homeassistant-agent.hcl) | Read-only Vault policy for the AppRole |
| [`tests/test_scripts.py`](tests/test_scripts.py) | Tests of the scripts without Docker: failures, broken input, restarts, the import |
| [`tests/e2e.sh`](tests/e2e.sh) | End-to-end test against a Vault dev server and a fake Supervisor (needs Docker) |

## Development

```bash
sudo python3 -m unittest discover -s tests
bash tests/e2e.sh
```

The first command runs the scripts in a sandbox (Linux, 20 seconds, needs `jq`,
`curl` and [yq v4](https://github.com/mikefarah/yq)). Known bugs are marked as
expected failures and named `BUG HA-<n>`.

The second one builds the image, starts a Vault dev server, and checks: missing keys
keep the live file, the one-shot import, change detection with backup and a
single restart, and that Vault being down leaves the files untouched.

## License

MIT
