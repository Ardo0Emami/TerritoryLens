FROM python:3.12-slim

ARG TARGETARCH
ARG NODE_VERSION=22.11.0
ARG PNPM_VERSION=9.15.0
ARG KIND_VERSION=v0.25.0

COPY --from=ghcr.io/astral-sh/uv:0.9.5 /uv /uvx /usr/local/bin/
COPY --from=docker:27-cli /usr/local/bin/docker /usr/local/bin/docker

RUN apt-get update \
 && apt-get install -y --no-install-recommends make git curl ca-certificates xz-utils \
 && rm -rf /var/lib/apt/lists/* \
 && case "$TARGETARCH" in arm64) NA=arm64 ;; *) NA=x64 ;; esac \
 && curl -fsSL "https://nodejs.org/dist/v${NODE_VERSION}/node-v${NODE_VERSION}-linux-${NA}.tar.xz" | tar -xJ -C /usr/local --strip-components=1 \
 && corepack enable && corepack prepare "pnpm@${PNPM_VERSION}" --activate \
 && curl -fsSL -o /usr/local/bin/kind "https://github.com/kubernetes-sigs/kind/releases/download/${KIND_VERSION}/kind-linux-${TARGETARCH:-amd64}" \
 && chmod +x /usr/local/bin/kind \
 && git config --system --add safe.directory /work

WORKDIR /work
