# syntax=docker/dockerfile:1.10
# One image for every Python component (ADR 0014): agent, controller, copilot, loadgen and
# stub-llm. The agent needs tc (iproute2) and nsenter (util-linux); the chaos noisy neighbour
# runs `nodemedic burn` (a CPU-bound tenant job) from the same image. CPython 3.13 is uv-managed (python-build-standalone).
#
# Behind a TLS-intercepting proxy: docker build --network host \
#   --build-arg HTTPS_PROXY=... --build-arg APT_MIRROR=https://archive.ubuntu.com/ubuntu \
#   --secret id=ca,src=/path/to/ca-bundle.crt .
FROM ubuntu:24.04 AS base
ARG APT_MIRROR=""
# $opts is split on purpose; Ubuntu package versions are pinned by the base image digest.
# hadolint ignore=DL3008,SC2086
RUN --mount=type=secret,id=ca,required=false,mode=0444 \
    set -eu; \
    opts=""; \
    if [ -f /run/secrets/ca ]; then opts="-o Acquire::https::CaInfo=/run/secrets/ca"; fi; \
    if [ -n "$APT_MIRROR" ]; then \
      sed -i "s#http://archive.ubuntu.com/ubuntu#${APT_MIRROR}#g; s#http://security.ubuntu.com/ubuntu#${APT_MIRROR}#g" \
        /etc/apt/sources.list.d/ubuntu.sources; \
    fi; \
    apt-get $opts update; \
    apt-get $opts install -y --no-install-recommends \
      ca-certificates iproute2 util-linux procps; \
    rm -rf /var/lib/apt/lists/*

FROM base AS build
ARG UV_VERSION=0.9.18
ARG TARGETARCH
ADD https://github.com/astral-sh/uv/releases/download/${UV_VERSION}/uv-x86_64-unknown-linux-gnu.tar.gz /tmp/uv-amd64.tgz
ADD https://github.com/astral-sh/uv/releases/download/${UV_VERSION}/uv-aarch64-unknown-linux-gnu.tar.gz /tmp/uv-arm64.tgz
RUN tar -xzf "/tmp/uv-${TARGETARCH:-amd64}.tgz" --strip-components=1 -C /usr/local/bin
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_INSTALL_DIR=/opt/python \
    UV_PYTHON_PREFERENCE=only-managed
WORKDIR /app
COPY pyproject.toml uv.lock README.md ./
RUN --mount=type=secret,id=ca,required=false \
    if [ -f /run/secrets/ca ]; then export SSL_CERT_FILE=/run/secrets/ca; fi; \
    uv python install 3.13 && uv sync --frozen --no-dev --no-install-project
COPY src ./src
RUN --mount=type=secret,id=ca,required=false \
    if [ -f /run/secrets/ca ]; then export SSL_CERT_FILE=/run/secrets/ca; fi; \
    uv sync --frozen --no-dev --no-editable

FROM base
COPY --from=build /opt/python /opt/python
COPY --from=build /app/.venv /app/.venv
ENV PATH="/app/.venv/bin:${PATH}" PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 \
    USER=nodemedic HOME=/tmp
WORKDIR /app
USER 65532:65532
ENTRYPOINT ["nodemedic"]
CMD ["--help"]
