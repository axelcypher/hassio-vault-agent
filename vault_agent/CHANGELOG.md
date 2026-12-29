# Changelog

## 0.1.6

- A failed configuration check, restart or reload is tried again (after 5, 15 and
  then every 60 minutes; a refused restart or reload three times in total), also
  after a restart of the add-on. Before, one failure meant that Home Assistant
  kept running with the old secrets.
- A restart or reload refused by the Supervisor is logged as an error.
- A failed configuration check no longer writes the answer of Home Assistant to
  the log. It contains the affected configuration with the resolved `!secret`
  values.

## 0.1.5

- `extra_secrets` and `files`: a `path` with a leading `/` is read from the
  mount root instead of below `base_path`, for secrets another system issues
  (e.g. `/server/ntfy/api-homeassistant`). The Vault policy must allow it.

## 0.1.4

- Clear log message when the Vault hostname cannot be resolved, with a
  hint to the DNS servers of the Home Assistant network interfaces.

## 0.1.3

- New option `hosts` for static host entries, for when the Home Assistant
  DNS cannot resolve an internal Vault hostname.

## 0.1.2

- Vault address, role ID and secret ID are required fields, so the
  configuration tab shows them without "show unused optional options".

## 0.1.1

- Own AppArmor profile and read-only `/ssl` mapping (security rating 8).

## 0.1.0

- First release: AppRole login, `secrets.yaml` from a KV v2 secret plus
  `extra_secrets`, extra files, change detection with backup, config check
  and restart/reload, one-shot import of an existing `secrets.yaml`.
