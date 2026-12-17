# Debian, as Claude Voice: Python 3.13 with aiohttp, aiortc and PyAV from Debian trixie, and a glibc base.

# ---- The Echo plugin's program: static 32-bit ARM (ARMv7, hard float) against musl. Never the Android NDK: the
# plugin sandbox does not start a static bionic program.
FROM debian:trixie-slim AS plugin

ARG ZIG_VERSION=0.13.0
ARG ZIG_SHA256=d45312e61ebcc48032b77bc4cf7fd6915c11fa16e4aad116b66c9468211230ea

SHELL ["/bin/bash", "-o", "pipefail", "-c"]

RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates curl python3 xz-utils \
    && rm -rf /var/lib/apt/lists/*

# Pinned Zig (the compiler hassmic's plugin template uses), checked against the SHA-256 ziglang.org publishes.
RUN curl -fsSL -o /tmp/zig.tar.xz "https://ziglang.org/download/${ZIG_VERSION}/zig-linux-x86_64-${ZIG_VERSION}.tar.xz" \
    && echo "${ZIG_SHA256}  /tmp/zig.tar.xz" | sha256sum -c - \
    && mkdir /zig \
    && tar -xJf /tmp/zig.tar.xz -C /zig --strip-components=1 \
    && rm /tmp/zig.tar.xz

COPY plugin/ /plugin/
RUN /zig/zig cc -target arm-linux-musleabihf -mcpu=cortex_a7 -O2 -Wall -Wextra -static -Wl,-z,noexecstack -s \
        -I/plugin/sdk /plugin/main.c /plugin/sdk/hmplugin.c -o /plugin/live-voice \
    && python3 /plugin/sdk/plugcheck.py elf /plugin/live-voice

# ---- The app
FROM debian:trixie-slim

ARG CODEX_VERSION=0.175.0
ARG CODEX_SHA256=254a2eaf34565c5eb0eabe235a0a190ac5e7e60d177350a2c9deb01ef474bb1b

SHELL ["/bin/bash", "-o", "pipefail", "-c"]

RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates curl python3 python3-aiohttp python3-aiortc python3-av \
    && rm -rf /var/lib/apt/lists/*

# Pinned Codex app server (openai/codex rust-v0.175.0, tag commit e238de1), checked against the SHA-256 GitHub
# publishes for the release asset; it never updates itself.
RUN curl -fsSL -o /tmp/codex.tgz \
        "https://github.com/openai/codex/releases/download/rust-v${CODEX_VERSION}/codex-app-server-x86_64-unknown-linux-musl.tar.gz" \
    && echo "${CODEX_SHA256}  /tmp/codex.tgz" | sha256sum -c - \
    && tar -xzf /tmp/codex.tgz -C /tmp \
    && install -m 0755 /tmp/codex-app-server-x86_64-unknown-linux-musl /usr/local/bin/codex-app-server \
    && rm -f /tmp/codex.tgz /tmp/codex-app-server-x86_64-unknown-linux-musl \
    && codex-app-server --version

COPY third_party/ /usr/share/doc/live_voice/
COPY --from=plugin /plugin/live-voice /plugin/manifest.json /app/plugin/
COPY --from=plugin /plugin/sdk/plugcheck.py /plugin/sdk/otatool.py /plugin/sdk/LICENSE /app/plugin/sdk/
COPY app/ /app/

ENV PYTHONUNBUFFERED=1

CMD ["python3", "/app/bridge.py"]
