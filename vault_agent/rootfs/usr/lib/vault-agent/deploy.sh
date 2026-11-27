#!/usr/bin/env bash
# deploy.sh <id>
# Called by Vault Agent after a template has been rendered into /data/rendered.
# Validates the result, compares it with the live file in /config and only
# replaces the live file when the content really changed. Never logs values.
set -euo pipefail

# shellcheck source=/dev/null
source /usr/lib/vault-agent/common.sh

id="$1"
meta="${META_DIR}/${id}.json"
src="${RENDER_DIR}/${id}"
[[ -f "${meta}" && -f "${src}" ]] || { log ERROR "deploy ${id}: rendered file or metadata missing"; exit 0; }

dest_rel="$(jq -r '.destination' "${meta}")"
format="$(jq -r '.format' "${meta}")"
dest="${HA_CONFIG_DIR}/${dest_rel}"
allow_removal="$(opt '.allow_key_removal' false)"

normalize() {
    # normalize <file>: canonical form used for the change comparison
    case "${format}" in
        yaml) yq -o=json -I=0 'sort_keys(..)' "$1" ;;
        json) jq -S -c . "$1" ;;
        *) cat "$1" ;;
    esac
}

# 1. Validate the rendered file.
case "${format}" in
    yaml)
        if ! yq -e 'type == "!!map"' "${src}" > /dev/null 2>&1; then
            log ERROR "${dest_rel}: rendered file is empty or not a YAML mapping, live file kept"
            exit 0
        fi
        ;;
    json)
        if ! jq -e . "${src}" > /dev/null 2>&1; then
            log ERROR "${dest_rel}: rendered file is not valid JSON, live file kept"
            exit 0
        fi
        ;;
esac

if [[ "${format}" == "yaml" ]]; then
    missing="$(jq -r --slurpfile have <(yq -o=json '[to_entries[] | select(.value != null) | .key]' "${src}") \
        '.required - $have[0] | join(", ")' "${meta}")"
    if [[ -n "${missing}" ]]; then
        log ERROR "${dest_rel}: extra_secrets without value in Vault: ${missing}. Live file kept."
        exit 0
    fi
fi

# 2. Compare with the live file.
if [[ -f "${dest}" ]]; then
    if [[ "$(normalize "${src}")" == "$(normalize "${dest}" 2> /dev/null || echo '__invalid__')" ]]; then
        log INFO "${dest_rel}: unchanged"
        exit 0
    fi
    if [[ "${format}" == "yaml" && "${allow_removal}" != "true" ]]; then
        removed="$(yq -o=json 'keys' "${dest}" 2> /dev/null | jq -r --slurpfile new <(yq -o=json 'keys' "${src}") \
            '. - $new[0] | join(", ")' || true)"
        if [[ -n "${removed}" ]]; then
            log ERROR "${dest_rel}: Vault is missing keys that the live file has: ${removed}"
            log ERROR "${dest_rel}: add them to Vault (or enable allow_key_removal). Live file kept."
            exit 0
        fi
    fi
    # 3. Back up the live file inside the add-on data (never into /config).
    mkdir -p "${BACKUP_DIR}/${id}"
    cp -p "${dest}" "${BACKUP_DIR}/${id}/$(date '+%Y%m%d-%H%M%S')"
    chmod 0600 "${BACKUP_DIR}/${id}"/*
    # keep the 10 newest backups
    ls -1t "${BACKUP_DIR}/${id}" | tail -n +11 | while read -r old; do rm -f "${BACKUP_DIR}/${id}/${old}"; done
fi

# 4. Atomic replace.
mkdir -p "$(dirname "${dest}")"
tmp="$(dirname "${dest}")/.$(basename "${dest}").vault-agent.tmp"
cp "${src}" "${tmp}"
chmod 0600 "${tmp}"
mv -f "${tmp}" "${dest}"
log INFO "${dest_rel}: updated from Vault"

action="$(opt '.on_change' restart)"
if [[ "${action}" != "none" ]]; then
    mkdir -p "${PENDING_DIR}"
    touch "${PENDING_DIR}/${action}"
fi
exit 0
