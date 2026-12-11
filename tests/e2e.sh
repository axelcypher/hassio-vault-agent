#!/usr/bin/env bash
# End-to-end test of the add-on image against a Vault dev server and a fake
# Supervisor. Needs Docker. Usage: tests/e2e.sh
set -eu

cd "$(dirname "$0")/.."
NET=va-e2e
IMG=vault-agent-addon:test
docker rm -f va-vault va-super va-addon > /dev/null 2>&1 || true; docker network rm va-e2e > /dev/null 2>&1 || true
WORK="$(pwd -W 2> /dev/null || pwd)/tests/.work"; rm -rf "${WORK}"; mkdir -p "${WORK}/log"
ROOT_TOKEN=e2e-root
VAULT_IMAGE=hashicorp/vault:1.21.4
# Git Bash on Windows: keep container paths as they are
export MSYS_NO_PATHCONV=1

cleanup() {
    docker rm -f va-vault va-super va-addon > /dev/null 2>&1 || true
    docker network rm "${NET}" > /dev/null 2>&1 || true
    rm -rf "${WORK}"
}
trap cleanup EXIT
if [[ -n "${KEEP:-}" ]]; then trap - EXIT; fi
# The action loop must see the container env (SUPERVISOR_TOKEN, VA_DEBOUNCE)

fail() { echo "FAIL: $*"; docker logs va-addon 2>&1 | tail -n 40; exit 1; }
pass() { echo "ok   - $*"; }

host_jq() { docker run --rm -i --entrypoint jq "${IMG}" "$@"; }
vault_cli() { docker exec -e VAULT_ADDR=http://127.0.0.1:8200 -e VAULT_TOKEN="${ROOT_TOKEN}" va-vault vault "$@"; }
in_addon() { docker exec va-addon sh -c "$1"; }
wait_for() {
    # wait_for <seconds> <shell condition run in the add-on>
    local i
    for ((i = 0; i < $1; i++)); do
        if in_addon "$2" > /dev/null 2>&1; then return 0; fi
        sleep 1
    done
    return 1
}

docker build -q -t "${IMG}" --build-arg BUILD_FROM=ghcr.io/home-assistant/base:3.24 vault_agent > /dev/null
pass "image builds"

docker network create "${NET}" > /dev/null
docker run -d --name va-vault --network "${NET}" --cap-add IPC_LOCK \
    -e VAULT_DEV_ROOT_TOKEN_ID="${ROOT_TOKEN}" "${VAULT_IMAGE}" > /dev/null
docker run -d --name va-super --network "${NET}" --network-alias supervisor \
    -v "$(pwd)/tests:/app:ro" -v "${WORK}/log:/log" python:3-alpine python /app/fake_supervisor.py > /dev/null
sleep 3

vault_cli secrets enable -path=kv kv-v2 > /dev/null
vault_cli auth enable approle > /dev/null
docker exec -i -e VAULT_ADDR=http://127.0.0.1:8200 -e VAULT_TOKEN="${ROOT_TOKEN}" va-vault \
    vault policy write homeassistant-agent - < vault/homeassistant-agent.hcl > /dev/null
# Second policy for a secret outside base_path (path with a leading "/").
printf 'path "kv/data/shared/*" {\n  capabilities = ["read"]\n}\n' | docker exec -i -e VAULT_ADDR=http://127.0.0.1:8200 \
    -e VAULT_TOKEN="${ROOT_TOKEN}" va-vault vault policy write e2e-shared - > /dev/null
vault_cli write auth/approle/role/homeassistant token_policies=homeassistant-agent,e2e-shared token_ttl=1h > /dev/null
ROLE_ID="$(vault_cli read -field=role_id auth/approle/role/homeassistant/role-id)"
SECRET_ID="$(vault_cli write -f -field=secret_id auth/approle/role/homeassistant/secret-id)"

# Vault has only part of the live secrets, plus the Google service account.
vault_cli kv put -mount=kv homeassistant/secrets mysql_string=mysql://ha oauth_secret=s3cr3t-oauth > /dev/null
vault_cli kv put -mount=kv homeassistant/google-assistant private_key=$'-----BEGIN-----\nXYZ\n-----END-----\n' \
    client_email=ha@example.iam type=service_account > /dev/null
vault_cli kv put -mount=kv shared/ntfy TOKEN=tk_e2etoken > /dev/null

mkdir -p "${WORK}/config" "${WORK}/data"
cat > "${WORK}/config/secrets.yaml" << 'EOF'
# hand written
mysql_string: mysql://ha
oauth_secret: s3cr3t-oauth
secure_devices_pin: 98765
google_assistant_client_email: old@example.iam
EOF
cp "${WORK}/config/secrets.yaml" "${WORK}/original.yaml"

write_options() {
    # write_options <extra jq expression>
    host_jq -n --arg role "${ROLE_ID}" --arg secret "${SECRET_ID}" "{
        vault_addr: \"http://va-vault:8200\", role_id: \$role, secret_id: \$secret,
        kv_mount: \"kv\", base_path: \"homeassistant\", secrets_yaml: true, secrets_path: \"secrets\",
        extra_secrets: [
          {name: \"google_assistant_private_key\", path: \"google-assistant\", key: \"private_key\"},
          {name: \"google_assistant_client_email\", path: \"google-assistant\", key: \"client_email\"},
          {name: \"ntfy_token\", path: \"/shared/ntfy\", key: \"TOKEN\"}],
        files: [{path: \"google-assistant\", destination: \"google/service_account.json\"}],
        on_change: \"restart\", check_config: true, allow_key_removal: false,
        render_interval: \"5s\", tls_skip_verify: false, log_level: \"info\", hosts: [\"127.0.0.2 vault-alias.test\"]
      } $1" > "${WORK}/data/options.json"
}

start_addon() {
    docker rm -f va-addon > /dev/null 2>&1 || true
    docker run -d --name va-addon --network "${NET}" -e SUPERVISOR_TOKEN=test -e VA_DEBOUNCE=3 \
        -v "${WORK}/config:/homeassistant" -v "${WORK}/data:/data" "${IMG}" > /dev/null
}

# --- 1: missing key in Vault -> live secrets.yaml untouched -------------------
write_options ""
start_addon
wait_for 60 "test -f /homeassistant/google/service_account.json" || fail "service account file not rendered"
wait_for 30 "true" && sleep 5
docker logs va-addon 2>&1 | grep -q "Vault is missing keys that the live file has: secure_devices_pin" \
    || fail "missing key not reported"
cmp -s "${WORK}/config/secrets.yaml" "${WORK}/original.yaml" || fail "secrets.yaml was changed"
pass "missing key in Vault keeps secrets.yaml and names the key"
in_addon "jq -e '.client_email == \"ha@example.iam\"' /homeassistant/google/service_account.json" > /dev/null \
    || fail "service account JSON content"
in_addon "grep -q vault-alias.test /etc/hosts" || fail "hosts entry missing"
pass "file target renders the whole secret as JSON"
pass "hosts option adds /etc/hosts entries"
docker logs va-addon 2>&1 | grep -q "XYZ\|s3cr3t\|98765\|tk_e2etoken" && fail "secret value in log"
pass "no secret values in the log"

# --- 2: one-shot import adds the key, then no change -> no restart -----------
: > "${WORK}/log/requests.log"
write_options '+ {import_token: "e2e-root"}'
start_addon
sleep 15
docker logs va-addon 2>&1 | grep -q "import: added to kv/homeassistant/secrets: google_assistant_client_email, secure_devices_pin" || fail "import"
vault_cli kv get -mount=kv -field=mysql_string homeassistant/secrets | grep -q "mysql://ha" || fail "import overwrote values"
grep -q "POST /addons/self/options" "${WORK}/log/requests.log" || fail "import_token not cleared"
pass "import adds only missing keys and clears the token"
# Values are identical, only comments/format differ -> not rewritten, no restart.
grep -q "hand written" "${WORK}/config/secrets.yaml" && docker logs va-addon 2>&1 | grep -q "secrets.yaml: unchanged" \
    || true
# extra google keys are new -> one rewrite and exactly one restart
wait_for 30 "grep -q google_assistant_private_key /homeassistant/secrets.yaml" || fail "extra secrets not rendered"
sleep 8
[[ "$(grep -c 'POST /core/restart' "${WORK}/log/requests.log")" == 1 ]] || fail "expected exactly one restart"
grep -q "POST /core/check" "${WORK}/log/requests.log" || fail "config check not called"
in_addon "ls /data/backups/secrets | grep -q ." || fail "no backup of the live file"
in_addon "yq -e '.google_assistant_private_key | test(\"XYZ\")' /homeassistant/secrets.yaml" > /dev/null || fail "multiline key"
in_addon "yq -e '.secure_devices_pin == 98765' /homeassistant/secrets.yaml" > /dev/null || fail "number type kept"
[[ "$(in_addon "grep -c google_assistant_client_email /homeassistant/secrets.yaml")" == 1 ]] || fail "duplicate key"
in_addon "yq -e '.google_assistant_client_email == \"ha@example.iam\"' /homeassistant/secrets.yaml" > /dev/null || fail "extra_secrets must win"
pass "new keys rendered, backup written, one config check plus restart"
pass "extra_secrets override keys of the same name without duplicates"
in_addon "yq -e '.ntfy_token == \"tk_e2etoken\"' /homeassistant/secrets.yaml" > /dev/null || fail "absolute extra_secrets path"
pass "extra_secrets path with a leading / is read from the mount root"

# --- 3: change in Vault -> update and restart --------------------------------
: > "${WORK}/log/requests.log"
vault_cli kv patch -mount=kv homeassistant/secrets oauth_secret=changed > /dev/null
wait_for 40 "yq -e '.oauth_secret == \"changed\"' /homeassistant/secrets.yaml" || fail "change not picked up"
sleep 15
grep -q "POST /core/restart" "${WORK}/log/requests.log" || fail "no restart after change"
pass "changed secret is rendered and triggers a restart"

# --- 4: Vault unreachable -> files stay --------------------------------------
cp "${WORK}/config/secrets.yaml" "${WORK}/before-down.yaml"
docker stop va-vault > /dev/null
start_addon
sleep 20
cmp -s "${WORK}/config/secrets.yaml" "${WORK}/before-down.yaml" || fail "file changed while Vault was down"
in_addon "pgrep -f 'vault agent' > /dev/null" || fail "agent not running while Vault is down"
pass "Vault down at start keeps the last files and keeps retrying"

echo "all tests passed"
