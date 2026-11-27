#!/usr/bin/env bash
# Collects change markers from deploy.sh and restarts or reloads Home Assistant
# once per batch of changes. Waits until no new change arrived for DEBOUNCE
# seconds, so several files changing together cause a single restart.
set -uo pipefail

# shellcheck source=/dev/null
source /usr/lib/vault-agent/common.sh

DEBOUNCE="${VA_DEBOUNCE:-15}"

newest_marker_age() {
    local newest
    local files=("${PENDING_DIR}"/*)
    [[ -e "${files[0]}" ]] || { echo -1; return; }
    newest="$(stat -c %Y "${files[@]}" | sort -n | tail -n 1)"
    echo $(( $(date +%s) - newest ))
}

config_ok() {
    [[ "$(opt '.check_config' true)" != "true" ]] && return 0
    local result
    result="$(supervisor_call POST /core/check)"
    if [[ "$(jq -r '.result // empty' <<< "${result}" 2> /dev/null)" == "ok" ]]; then
        return 0
    fi
    log ERROR "Home Assistant config check failed, no restart/reload: $(jq -r '.message // .' <<< "${result}" 2> /dev/null)"
    return 1
}

while true; do
    sleep 5
    age="$(newest_marker_age)"
    if (( age < 0 || age < DEBOUNCE )); then
        continue
    fi
    if [[ -f "${PENDING_DIR}/restart" ]]; then
        action=restart
    else
        action=reload
    fi
    rm -f "${PENDING_DIR}"/*
    config_ok || continue
    if [[ "${action}" == "restart" ]]; then
        log INFO "Restarting Home Assistant Core after secret change"
        supervisor_call POST /core/restart > /dev/null || log ERROR "Restart request failed"
    else
        log INFO "Reloading Home Assistant YAML configuration after secret change"
        supervisor_call POST /core/api/services/homeassistant/reload_all '{}' > /dev/null \
            || log ERROR "Reload request failed"
    fi
done
