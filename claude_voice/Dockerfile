# Debian, not the Alpine base image: the Claude Code binary is built for glibc.
FROM debian:trixie-slim

ARG CLAUDE_CODE_VERSION=2.1.332
ARG CLAUDE_CODE_SHA256=1c89f2f1e0bee93742cff8de9181fc07c702ce0651f1492bb3b97487d3a84af1

SHELL ["/bin/bash", "-o", "pipefail", "-c"]

RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates curl git openssh-client python3 python3-aiohttp \
    && rm -rf /var/lib/apt/lists/*

# Pinned Claude Code binary from the npm registry, checked against its SHA-256; it never updates itself.
RUN curl -fsSL -o /tmp/claude.tgz \
        "https://registry.npmjs.org/@anthropic-ai/claude-code-linux-x64/-/claude-code-linux-x64-${CLAUDE_CODE_VERSION}.tgz" \
    && echo "${CLAUDE_CODE_SHA256}  /tmp/claude.tgz" | sha256sum -c - \
    && tar -xzf /tmp/claude.tgz -C /tmp package/claude \
    && install -m 0755 /tmp/package/claude /usr/local/bin/claude \
    && rm -rf /tmp/claude.tgz /tmp/package \
    && claude --version

ENV PYTHONUNBUFFERED=1 \
    DISABLE_AUTOUPDATER=1 \
    CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1

COPY app/ /app/

CMD ["python3", "/app/server.py"]
