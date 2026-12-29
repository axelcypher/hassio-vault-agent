#!/usr/bin/env bash
# Shared paths and helpers for the Vault Agent add-on.
# Paths can be overridden for local tests; inside Home Assistant the defaults apply.

DATA_DIR="${VA_DATA_DIR:-/data}"
HA_CONFIG_DIR="${VA_HA_CONFIG_DIR:-/homeassistant}"
OPTIONS_FILE="${VA_OPTIONS_FILE:-${DATA_DIR}/options.json}"
SUPERVISOR_URL="${VA_SUPERVISOR_URL:-http://supervisor}"
RUN_DIR="${VA_RUN_DIR:-/run/vault-agent}"

RENDER_DIR="${DATA_DIR}/rendered"
META_DIR="${DATA_DIR}/meta"
BACKUP_DIR="${DATA_DIR}/backups"
PENDING_DIR="${DATA_DIR}/pending"
TEMPLATE_DIR="${RUN_DIR}/templates"

opt() {
    # opt <jq filter> [default]
    local value
    value="$(jq -r "$1 // empty" "${OPTIONS_FILE}")"
    if [[ -z "${value}" ]]; then
        printf '%s' "${2:-}"
    else
        printf '%s' "${value}"
    fi
}

log() {
    # log <level> <message...>; never pass secret values here.
    local level="$1"
    shift
    printf '%s [%s] %s\n' "$(date '+%Y-%m-%d %H:%M:%S')" "${level}" "$*"
}

supervisor_call() {
    # supervisor_call <method> <path> [json body]; fails on an HTTP error too
    local method="$1" path="$2" body="${3:-}"
    local args=(-sS --fail-with-body --connect-timeout 10 --max-time 900 -X "${method}" -H "Authorization: Bearer ${SUPERVISOR_TOKEN:-}" -H "Content-Type: application/json")
    if [[ -n "${body}" ]]; then
        args+=(-d "${body}")
    fi
    curl "${args[@]}" "${SUPERVISOR_URL}${path}"
}
