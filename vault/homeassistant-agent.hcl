# Policy for the Home Assistant Vault Agent add-on (AppRole "homeassistant").
# Read-only access to everything below kv/homeassistant/.
path "kv/data/homeassistant/*" {
  capabilities = ["read"]
}
