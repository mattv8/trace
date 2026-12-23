FROM node:22-bookworm-slim AS web
WORKDIR /app/apps/web
COPY apps/web/package*.json ./
RUN npm ci
COPY apps/web/ ./
RUN npm run build

FROM node:22-bookworm-slim AS mcu
WORKDIR /app/tools/mcu
COPY tools/mcu/package*.json ./
RUN npm ci --omit=dev
COPY tools/mcu/ ./

FROM ghcr.io/astral-sh/uv:0.9.18 AS uv

FROM ubuntu:24.04 AS emulators
ARG TARGETARCH
RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates curl xz-utils \
    && rm -rf /var/lib/apt/lists/*
RUN set -eu; \
    case "$TARGETARCH" in \
      amd64) renode=renode-1.16.1.linux-portable-dotnet.tar.gz; renode_sha=00e113cdbd0f5354cf2f64bbe3f5a070d8958409542fca66e45ac97d982938c0; qemu_arch=x86_64; qemu_sha=fbc3bffa9fa71192847969a627a584aabe2e86d85bed4902a096ff06c2b8a815 ;; \
      arm64) renode=renode-1.16.1.linux-arm64-portable-dotnet.tar.gz; renode_sha=fff3a098c96ed0a4ffbdff3f028c9c5fde432db09587c7bd7c99406180f90007; qemu_arch=aarch64; qemu_sha=dad4a8f44b5649b1f110963d479a77edb0ad2484cde79403e3a19c50efdd5281 ;; \
      *) echo "unsupported architecture: $TARGETARCH" >&2; exit 1 ;; \
    esac; \
    qemu="qemu-xtensa-softmmu-esp_develop_9.2.2_20261109-${qemu_arch}-linux-gnu.tar.xz"; \
    curl -fsSL --retry 3 "https://github.com/renode/renode/releases/download/v1.16.1/$renode" -o /tmp/renode.tar.gz; \
    echo "$renode_sha  /tmp/renode.tar.gz" | sha256sum -c -; \
    curl -fsSL --retry 3 "https://github.com/espressif/qemu/releases/download/esp-develop-9.2.2-20261109/$qemu" -o /tmp/qemu.tar.xz; \
    echo "$qemu_sha  /tmp/qemu.tar.xz" | sha256sum -c -; \
    mkdir -p /opt/renode /opt/qemu /opt/qemu-licenses; \
    tar xzf /tmp/renode.tar.gz -C /opt/renode --strip-components=1; \
    tar xJf /tmp/qemu.tar.xz -C /opt/qemu --strip-components=1; \
    for file in COPYING COPYING.LIB; do \
      curl -fsSL --retry 3 "https://raw.githubusercontent.com/espressif/qemu/esp-develop-9.2.2-20261109/$file" -o "/opt/qemu-licenses/$file"; \
    done; \
    echo '6f04ae8364d0079a192b14635f4b1da294ce18724c034c39a6a41d1b09df6100  /opt/qemu-licenses/COPYING' | sha256sum -c -; \
    echo 'dc626520dcd53a22f727af3ee42c770e56c97a64fe3adb063799d8ab032fe551  /opt/qemu-licenses/COPYING.LIB' | sha256sum -c -; \
    rm /tmp/renode.tar.gz /tmp/qemu.tar.xz

FROM ubuntu:24.04
ENV DEBIAN_FRONTEND=noninteractive \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    TRACE_HOME=/data \
    HOME=/tmp \
    KICAD10_FOOTPRINT_DIR=/usr/share/kicad/footprints \
    KICAD10_3DMODEL_DIR=/usr/share/kicad/3dmodels \
    KICAD10_SYMBOL_DIR=/usr/share/kicad/symbols \
    PATH=/app/.venv/bin:/opt/renode:/opt/qemu/bin:$PATH
RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates software-properties-common \
    && add-apt-repository -y ppa:kicad/kicad-10.0-releases \
    && apt-get update && apt-get install -y --no-install-recommends \
    kicad kicad-footprints kicad-packages3d kicad-symbols ngspice python3 python3-venv \
    g++ libglib2.0-0 libpixman-1-0 libgcrypt20 libslirp0 libfdt1 \
    libsdl2-2.0-0 libicu74 \
    && v="$(dpkg-query -W -f '${Version}' kicad-symbols)" \
    && v="${v#*:}" && v="${v%%\~*}" && v="${v%%-*}" \
    && printf '%s\n' "$v" | grep -Eq '^[0-9]+\.[0-9]+\.[0-9]+$' \
    && d="$(date -u -r "$KICAD10_SYMBOL_DIR/Device.kicad_sym" +%F)" \
    && printf '{"version": "%s", "date": "%s"}\n' "$v" "$d" > "$KICAD10_SYMBOL_DIR/trace-library.json" \
    && chmod 0644 "$KICAD10_SYMBOL_DIR/trace-library.json" \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd --gid 10001 trace \
    && useradd --uid 10001 --gid trace --no-create-home trace \
    && mkdir /data && chown trace:trace /data
COPY --from=uv /uv /usr/local/bin/uv
COPY --from=web /usr/local/bin/node /usr/local/bin/node
COPY --from=emulators /opt/ /opt/
WORKDIR /app
COPY pyproject.toml uv.lock ./
COPY tracecad/ tracecad/
COPY examples/ examples/
COPY firmware/rmt_host/ firmware/rmt_host/
COPY tools/renode/ tools/renode/
COPY --from=mcu /app/tools/mcu/ tools/mcu/
COPY docker/scripts/smoke.sh docker/scripts/smoke.sh
COPY LICENSE LICENSE
RUN uv sync --frozen --no-dev --no-cache
COPY --from=web /app/apps/web/dist apps/web/dist
ARG TRACE_RELEASE=""
ENV TRACE_RELEASE=$TRACE_RELEASE
USER trace
CMD ["tracecad", "serve", "--host", "0.0.0.0", "--port", "8300"]
