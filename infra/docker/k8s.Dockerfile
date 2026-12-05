# Host-side k8s tools for scripts/k8s_smoke.*: kubectl + kind + docker CLI (drives the host daemon).
FROM alpine:3.20
ARG TARGETARCH=amd64
ARG KUBECTL_VERSION=v1.31.4
ARG KIND_VERSION=v0.25.0
COPY --from=docker:27-cli /usr/local/bin/docker /usr/local/bin/docker
COPY --from=docker:27-cli /usr/local/libexec/docker/cli-plugins/docker-buildx /usr/local/libexec/docker/cli-plugins/docker-buildx
RUN apk add --no-cache curl jq bash git \
 && curl -fsSL -o /usr/local/bin/kubectl "https://dl.k8s.io/release/${KUBECTL_VERSION}/bin/linux/${TARGETARCH}/kubectl" \
 && curl -fsSL -o /usr/local/bin/kind "https://github.com/kubernetes-sigs/kind/releases/download/${KIND_VERSION}/kind-linux-${TARGETARCH}" \
 && chmod +x /usr/local/bin/kubectl /usr/local/bin/kind
WORKDIR /work
ENV DOCKER_BUILDKIT=1
