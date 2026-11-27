#!/usr/bin/env bash
# One-shot import of the existing /config/secrets.yaml into Vault.
# Uses the import_token option (a short-lived token with create/update on the
# secrets path), never the AppRole. Values already in Vault win over the file.
# Afterwards the import_token option is removed from the add-on configuration.
# Only key names are logged, never values.
set -euo pipefail

# shellcheck source=/dev/null
source /usr/lib/vault-agent/common.sh

mount="$(opt '.kv_mount' kv)"
base="$(opt '.base_path' homeassistant)"
path="${base%/}/$(opt '.secrets_path' secrets)"
file="${HA_CONFIG_DIR}/secrets.yaml"
work="$(mktemp -d)"

clear_token() {
    local options
    options="$(jq -c 'del(.import_token)' "${OPTIONS_FILE}")"
    if supervisor_call POST /addons/self/options "{\"options\": ${options}}" | jq -e '.result == "ok"' > /dev/null 2>&1; then
        log INFO "import: import_token removed from the add-on configuration"
    else
        log WARN "import: could not remove import_token, please delete it in the add-on configuration"
    fi
}
trap 'rm -rf "${work}"; clear_token' EXIT

export VAULT_TOKEN
VAULT_TOKEN="$(opt '.import_token')"

if [[ ! -f "${file}" ]]; then
    log WARN "import: ${file} not found, nothing to import"
    exit 0
fi

if ! yq -o=json '.' "${file}" > "${work}/file.json" 2> /dev/null || ! jq -e 'type == "object"' "${work}/file.json" > /dev/null; then
    log ERROR "import: secrets.yaml could not be parsed as a YAML mapping"
    exit 1
fi

version=0
if vault kv get -format=json -mount="${mount}" "${path}" > "${work}/vault.json" 2> "${work}/err"; then
    version="$(jq -r '.data.metadata.version' "${work}/vault.json")"
    jq '.data.data' "${work}/vault.json" > "${work}/existing.json"
elif grep -qiE 'no value found|404' "${work}/err"; then
    echo '{}' > "${work}/existing.json"
else
    log ERROR "import: reading ${mount}/${path} failed: $(head -c 300 "${work}/err" | tr '\n' ' ' | sed 's/hvs\.[A-Za-z0-9._-]*/<token>/g')"
    exit 1
fi

new_keys="$(jq -r --slurpfile e "${work}/existing.json" 'keys - ($e[0] | keys) | join(", ")' "${work}/file.json")"
if [[ -z "${new_keys}" ]]; then
    log INFO "import: all keys of secrets.yaml already exist in ${mount}/${path}, nothing to do"
    exit 0
fi

jq -s '.[0] * .[1]' "${work}/file.json" "${work}/existing.json" > "${work}/merged.json"
if vault kv put -mount="${mount}" -cas="${version}" "${path}" @"${work}/merged.json" > /dev/null 2> "${work}/err"; then
    log INFO "import: added to ${mount}/${path}: ${new_keys}"
else
    log ERROR "import: writing ${mount}/${path} failed: $(head -c 300 "${work}/err" | tr '\n' ' ')"
    exit 1
fi
