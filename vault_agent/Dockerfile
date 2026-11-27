ARG BUILD_FROM=ghcr.io/home-assistant/base:3.24
ARG VAULT_VERSION=1.21.4

FROM hashicorp/vault:${VAULT_VERSION} AS vault

FROM ${BUILD_FROM}

RUN apk add --no-cache jq yq-go curl

COPY --from=vault /bin/vault /usr/local/bin/vault
COPY rootfs /

RUN chmod 0755 /usr/bin/vault-agent-run /usr/lib/vault-agent/*.sh \
    && vault version

CMD ["/usr/bin/vault-agent-run"]
