#!/usr/bin/env bash
# Collects change markers from deploy.sh and restarts or reloads Home Assistant
# once per batch of changes. Waits until no new change arrived for DEBOUNCE
# seconds, so several files changing together cause a single restart.
# A failed check, restart or reload is tried again after 5, 15 and then every
# 60 minutes, or as soon as another change arrives.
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
    # The answer contains the configuration with resolved !secret values, never log it.
    log ERROR "Home Assistant config check failed, no restart/reload. Details: Developer tools > YAML > Check configuration"
    return 1
}

failures=0
refused=0
failed_at=0
retry_at=0

retry_later() {
    # retry_later <restart|reload>: keep the change pending
    local minutes=60
    failures=$((failures + 1))
    (( failures == 1 )) && minutes=5
    (( failures == 2 )) && minutes=15
    touch "${PENDING_DIR}/$1"
    failed_at="$(date +%s)"
    retry_at=$((failed_at + minutes * 60))
    log WARN "The change is not active in Home Assistant yet, next attempt in ${minutes} minutes"
}

while true; do
    sleep 5
    age="$(newest_marker_age)"
    if (( age < 0 || age < DEBOUNCE )); then
        continue
    fi
    now="$(date +%s)"
    if (( now - age > failed_at )); then
        failures=0
        refused=0
    elif (( now < retry_at )); then
        continue
    fi
    if [[ -f "${PENDING_DIR}/restart" ]]; then
        action=restart
    else
        action=reload
    fi
    rm -f "${PENDING_DIR}"/*
    if ! config_ok; then
        retry_later "${action}"
        continue
    fi
    if [[ "${action}" == "restart" ]]; then
        log INFO "Restarting Home Assistant Core after secret change"
        supervisor_call POST /core/restart > /dev/null && continue
        log ERROR "Restart request failed"
    else
        log INFO "Reloading Home Assistant YAML configuration after secret change"
        supervisor_call POST /core/api/services/homeassistant/reload_all '{}' > /dev/null && continue
        log ERROR "Reload request failed"
    fi
    # The Supervisor also reports an error when Home Assistant restarted but came up too slowly: no endless restarts
    refused=$((refused + 1))
    if (( refused >= 3 )); then
        log ERROR "Giving up, please ${action} Home Assistant by hand"
    else
        retry_later "${action}"
    fi
done
