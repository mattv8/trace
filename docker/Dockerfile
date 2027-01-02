# syntax=docker/dockerfile:1.7@sha256:a57df69d0ea827fb7266491f2813635de6f17269be881f696fbfdf2d83dda33e
# Build from the repository root. Targets: emulator (patched QEMU alone), emulator-test
# (its device and unit tests), solver (ngspice 45.2 alone), solver-official (unpatched
# ngspice 45.2 for comparison), and the default release image (last stage).

FROM debian:bookworm-slim@sha256:8fc23199a66929a35c183c2592c022cd5a99f07fd512fc0e1b9cee4b7329fe2c AS emulator-base
# The dated archive also pins transitive package versions.
RUN printf '%s\n' 'deb [check-valid-until=no] http://snapshot.debian.org/archive/debian/20261201T000000Z bookworm main' 'deb [check-valid-until=no] http://snapshot.debian.org/archive/debian-security/20261201T000000Z bookworm-security main' > /etc/apt/sources.list \
    && rm -f /etc/apt/sources.list.d/* \
    && printf 'Package: *\nPin: release n=bookworm\nPin-Priority: 1001\n\nPackage: *\nPin: release n=bookworm-security\nPin-Priority: 1001\n' > /etc/apt/preferences \
    && apt-get update \
    && apt-get install -y --allow-downgrades --no-install-recommends libpixman-1-0 libgcrypt20 libfdt1 libglib2.0-0 libslirp0 zlib1g \
    && dpkg-query -W -f='${Package} ${Version}\n' > /usr/local/share/qemu-packages.txt \
    && rm -rf /var/lib/apt/lists/*

FROM emulator-base AS emulator-source
RUN apt-get update \
    && apt-get install -y --allow-downgrades --no-install-recommends build-essential ninja-build pkg-config python3 python3-venv libglib2.0-dev libpixman-1-dev libfdt-dev libslirp-dev libgcrypt20-dev ca-certificates curl patch \
    && rm -rf /var/lib/apt/lists/*
COPY tools/esp32/qemu/source.lock /source.lock
# QEMU_ARCHIVE, when given, replaces the URLs in source.lock. Otherwise the mirror is tried first and the original URL second; both must match the pinned SHA-256.
ARG QEMU_ARCHIVE
RUN set -e; mkdir /downloads; \
    if [ -n "${QEMU_ARCHIVE:-}" ]; then printf '%s\n' "$QEMU_ARCHIVE" > /downloads/qemu-urls; \
    else python3 -c 'import json; q=json.load(open("/source.lock"))["qemu"]; print(q["mirror"]); print(q["url"])' > /downloads/qemu-urls; fi; \
    fetched=0; while read -r url; do \
      if curl -fL "$url" -o /downloads/qemu.tar.gz; then fetched=1; break; fi; \
      echo "qemu archive is not available from $url; trying the next URL" >&2; \
    done < /downloads/qemu-urls; \
    [ "$fetched" = 1 ]; \
    python3 -c 'import hashlib,json,pathlib; p=pathlib.Path("/downloads/qemu.tar.gz"); assert hashlib.sha256(p.read_bytes()).hexdigest()==json.load(open("/source.lock"))["qemu"]["sha256"]' \
    && mkdir /qemu-source && tar -xf /downloads/qemu.tar.gz --strip-components=1 -C /qemu-source
RUN set -e; python3 -c 'import json; d=json.load(open("/source.lock")); [print(n, d[n]["url"], d[n]["sha256"]) for n in ("keycodemapdb", "berkeley-softfloat-3", "berkeley-testfloat-3")]' > /downloads/subprojects \
    && while read -r name url hash; do \
         curl -fL "$url" -o "/downloads/$name.tar.gz"; \
         echo "$hash  /downloads/$name.tar.gz" | sha256sum -c -; \
         mkdir "/qemu-source/subprojects/$name"; \
         tar -xf "/downloads/$name.tar.gz" --strip-components=1 -C "/qemu-source/subprojects/$name"; \
         if [ -d "/qemu-source/subprojects/packagefiles/$name" ]; then cp -a "/qemu-source/subprojects/packagefiles/$name/." "/qemu-source/subprojects/$name/"; fi; \
        done < /downloads/subprojects
RUN set -eu; \
    python3 -c 'import json; r=json.load(open("/source.lock"))["esp-rom-elfs"]; print(*(r[k] for k in ("url", "sha256", "member", "member_sha256", "license_url", "license_sha256")))' > /downloads/rom-lock; \
    read -r url archive_hash member member_hash license_url license_hash < /downloads/rom-lock; \
    mkdir /c6-rom; \
    curl -fsSL --retry 3 "$url" -o /downloads/esp-rom-elfs.tar.gz; \
    printf '%s  %s\n' "$archive_hash" /downloads/esp-rom-elfs.tar.gz | sha256sum -c -; \
    tar -xOf /downloads/esp-rom-elfs.tar.gz "$member" > "/c6-rom/$member"; \
    printf '%s  %s\n' "$member_hash" "/c6-rom/$member" | sha256sum -c -; \
    curl -fsSL --retry 3 "$license_url" -o /c6-rom/esp-rom-elfs.LICENSE; \
    printf '%s  %s\n' "$license_hash" /c6-rom/esp-rom-elfs.LICENSE | sha256sum -c -
COPY tools/esp32/qemu/esp-rom-elfs.NOTICE /c6-rom/
COPY tools/esp32/qemu/patches /patches
COPY tools/esp32/qemu/apply-series.sh /apply-series.sh
WORKDIR /qemu-source
RUN --network=none sh /apply-series.sh /patches

FROM emulator-source AS emulator-rom-notices
# The ELF release links to ESP-IDF's third-party ROM notices. Ship them,
# including the Newlib redistribution notices, alongside the ELF license.
RUN set -eu; \
    idf=https://raw.githubusercontent.com/espressif/esp-idf/fcae32885b0296b32044cb99ecbdc50d98dddb83; \
    curl -fsSL --retry 3 "$idf/docs/en/COPYRIGHT.rst" -o /c6-rom/esp-rom-elfs.COPYRIGHT.rst; \
    curl -fsSL --retry 3 "$idf/components/newlib/COPYING.NEWLIB" -o /c6-rom/esp-rom-elfs.COPYING.NEWLIB; \
    printf '%s\n' \
      '461b6a126c59fce1ea9182f35b0e4f33b42654acd337d5b83996340e1ad2b581  /c6-rom/esp-rom-elfs.COPYRIGHT.rst' \
      '0681089a556e93791da82718d68011ba452de245f7f59c3846936304756ac0c0  /c6-rom/esp-rom-elfs.COPYING.NEWLIB' | sha256sum -c -

FROM emulator-source AS emulator-build
WORKDIR /qemu-build
RUN --network=none /qemu-source/configure --target-list=xtensa-softmmu,riscv32-softmmu --enable-slirp --enable-gcrypt --disable-docs --disable-werror --disable-gtk --disable-sdl --disable-vnc \
    && ninja -j 6 qemu-system-xtensa qemu-system-riscv32 \
    && sha256sum qemu-system-riscv32 | cut -d ' ' -f 1 > qemu-system-riscv32.sha256

FROM emulator-build AS emulator-test
# unittests.txt is optional: a missing or empty file runs no unit tests
COPY tools/esp32/qemu/qtests.txt tools/esp32/qemu/unittests.txt* /
RUN --network=none set -e; limit=600; while read -r test; do \
      [ -z "$test" ] && continue; \
      ninja "tests/qtest/$test"; \
      case "$test" in \
        trace-esp32c6-test) binary=qemu-system-riscv32 ;; \
        *) binary=qemu-system-xtensa ;; \
      esac; \
      QTEST_QEMU_BINARY="/qemu-build/$binary" \
        timeout -k 10 "$limit" "tests/qtest/$test" || { \
          status=$?; \
          if [ "$status" -eq 124 ]; then \
            echo "qtest $test ran longer than $limit s (status $status)" >&2; \
          elif [ "$status" -eq 137 ]; then \
            echo "qtest $test was killed (status $status) after running longer than $limit s, or by the system" >&2; \
          else \
            echo "qtest $test failed (status $status)" >&2; \
          fi; \
          exit 1; \
        }; \
    done < /qtests.txt
# Unit tests run through the build's own meson, with no network: the build
# directory is already configured, and --no-rebuild runs what ninja built.
RUN --network=none set -e; if [ -f /unittests.txt ]; then \
      while read -r test; do \
        [ -z "$test" ] && continue; \
        ninja "tests/unit/$test"; \
        /qemu-build/pyvenv/bin/meson test -C /qemu-build --no-rebuild \
          --print-errorlogs "$test"; \
      done < /unittests.txt; \
    fi
# The tests above run no guest code; this one restarts the machine from small programs.
COPY tools/esp32/qemu/reset-loop.py /
RUN --network=none python3 /reset-loop.py /qemu-build/qemu-system-xtensa /qemu-source/pc-bios

FROM emulator-base AS emulator
COPY --from=emulator-build /qemu-build/qemu-system-xtensa /qemu-build/qemu-system-riscv32 /qemu-build/qemu-system-riscv32.sha256 /usr/local/bin/
COPY --from=emulator-build /qemu-source/pc-bios/esp32-v3-rom*.bin /usr/local/share/qemu/
COPY --from=emulator-build /c6-rom/esp32c6_rev0_rom.elf /usr/local/share/qemu/
COPY --from=emulator-build /qemu-source/COPYING* /source.lock /usr/local/share/licenses/qemu/
COPY --from=emulator-rom-notices /c6-rom/esp-rom-elfs.* /usr/local/share/licenses/qemu/
USER 65534:65534
ENV HOME=/tmp
CMD ["qemu-system-xtensa"]

FROM debian:bookworm-slim@sha256:8fc23199a66929a35c183c2592c022cd5a99f07fd512fc0e1b9cee4b7329fe2c AS solver-base
RUN set -eu; \
    printf '%s\n' \
      'deb [check-valid-until=no] http://snapshot.debian.org/archive/debian/20261201T000000Z bookworm main' \
      'deb [check-valid-until=no] http://snapshot.debian.org/archive/debian-security/20261201T000000Z bookworm-security main' \
      > /etc/apt/sources.list; \
    rm -f /etc/apt/sources.list.d/*; \
    printf 'Package: *\nPin: release n=bookworm\nPin-Priority: 1001\n\nPackage: *\nPin: release n=bookworm-security\nPin-Priority: 1001\n' > /etc/apt/preferences; \
    packages="libc6 libedit2 libgcc-s1 libgomp1 libstdc++6 libtinfo6 libbsd0 libmd0"; \
    apt-get -o Acquire::Retries=5 update; \
    apt-get -o Acquire::Retries=5 install -y --allow-downgrades --no-install-recommends $packages; \
    mkdir -p /opt/ngspice/lib /opt/ngspice-licenses/debian-copyright; \
    dpkg-query -W -f='${Package} ${Version}\n' $packages > /opt/ngspice-licenses/packages.txt; \
    cp /usr/share/common-licenses/GPL-2 /usr/share/common-licenses/GPL-3 /usr/share/common-licenses/LGPL-2.1 /opt/ngspice-licenses/; \
    for pkg in $packages; do \
      cp "/usr/share/doc/$pkg/copyright" "/opt/ngspice-licenses/debian-copyright/$pkg.copyright"; \
    done; \
    case "$(uname -m)" in \
      x86_64) multiarch=x86_64-linux-gnu; interp=ld-linux-x86-64.so.2 ;; \
      aarch64) multiarch=aarch64-linux-gnu; interp=ld-linux-aarch64.so.1 ;; \
      *) echo "unsupported machine: $(uname -m)" >&2; exit 1 ;; \
    esac; \
    for soname in "$interp" libc.so.6 libm.so.6 libgomp.so.1 libgcc_s.so.1 libstdc++.so.6 libedit.so.2 libtinfo.so.6 libbsd.so.0 libmd.so.0; do \
      if [ -e "/usr/lib/$multiarch/$soname" ]; then src="/usr/lib/$multiarch/$soname"; \
      elif [ -e "/lib/$multiarch/$soname" ]; then src="/lib/$multiarch/$soname"; \
      else echo "missing runtime library: $soname" >&2; exit 1; fi; \
      cp -L "$src" "/opt/ngspice/lib/$soname"; \
      chmod 0644 "/opt/ngspice/lib/$soname"; \
    done; \
    chmod 0755 "/opt/ngspice/lib/$interp"; \
    rm -rf /var/lib/apt/lists/*

FROM solver-base AS solver-source
RUN apt-get -o Acquire::Retries=5 update \
    && apt-get -o Acquire::Retries=5 install -y --allow-downgrades --no-install-recommends \
      autoconf automake build-essential bison flex ca-certificates curl libedit-dev libncurses-dev libtool patch python3 \
    && rm -rf /var/lib/apt/lists/*
COPY tools/ngspice/source.lock /source.lock
# NGSPICE_ARCHIVE, when given, replaces the URLs in source.lock. Otherwise each listed URL is tried in order; all must match the pinned SHA-256.
ARG NGSPICE_ARCHIVE
RUN set -e; mkdir /downloads; \
    if [ -n "${NGSPICE_ARCHIVE:-}" ]; then printf '%s\n' "$NGSPICE_ARCHIVE" > /downloads/ngspice-urls; \
    else python3 -c 'import json; s=json.load(open("/source.lock"))["ngspice"]; [print(u) for u in s["urls"]]' > /downloads/ngspice-urls; fi; \
    fetched=0; while read -r url; do \
      if curl -fsSL --retry 3 "$url" -o /downloads/ngspice.tar.gz; then fetched=1; break; fi; \
      echo "ngspice archive is not available from $url; trying the next URL" >&2; \
    done < /downloads/ngspice-urls; \
    [ "$fetched" = 1 ]; \
    python3 -c 'import hashlib,json,pathlib; p=pathlib.Path("/downloads/ngspice.tar.gz"); assert hashlib.sha256(p.read_bytes()).hexdigest()==json.load(open("/source.lock"))["ngspice"]["sha256"]' \
    && mkdir /ngspice-source && tar -xf /downloads/ngspice.tar.gz --strip-components=1 -C /ngspice-source \
    && rm -rf /downloads
COPY tools/ngspice/build.sh /build.sh

FROM solver-source AS solver-official-build
WORKDIR /ngspice-build
RUN --network=none sh /build.sh
COPY tools/ngspice/digests.lock /opt/ngspice-licenses/digests.lock
COPY tools/ngspice/check.sh /check.sh
RUN --network=none PATH="/opt/ngspice/bin:$PATH" sh /check.sh /opt/ngspice-licenses/digests.lock official

FROM solver-base AS solver-official
COPY --from=solver-official-build /opt/ngspice/ /opt/ngspice/
COPY --from=solver-official-build /opt/ngspice-licenses/ /opt/ngspice-licenses/
ENV PATH=/opt/ngspice/bin:$PATH \
    HOME=/tmp
USER 65534:65534
CMD ["ngspice", "-n", "--version"]

FROM solver-source AS solver-build
COPY tools/ngspice/patches /patches
COPY tools/ngspice/apply-patches.py /apply-patches.py
WORKDIR /ngspice-build
RUN --network=none python3 /apply-patches.py /source.lock /patches /ngspice-source \
    && cp -a /patches /opt/ngspice-licenses/patches \
    && sh /build.sh

FROM solver-build AS solver-checked
COPY tools/ngspice/digests.lock /opt/ngspice-licenses/digests.lock
COPY tools/ngspice/check.sh /check.sh
RUN --network=none PATH="/opt/ngspice/bin:$PATH" sh /check.sh /opt/ngspice-licenses/digests.lock installed

FROM solver-base AS solver
COPY --from=solver-checked /opt/ngspice/ /opt/ngspice/
COPY --from=solver-checked /opt/ngspice-licenses/ /opt/ngspice-licenses/
ENV PATH=/opt/ngspice/bin:$PATH \
    HOME=/tmp
USER 65534:65534
CMD ["ngspice", "-n", "--version"]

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
      amd64) renode=renode-1.16.1.linux-portable-dotnet.tar.gz; renode_sha=00e113cdbd0f5354cf2f64bbe3f5a070d8958409542fca66e45ac97d982938c0 ;; \
      arm64) renode=renode-1.16.1.linux-arm64-portable-dotnet.tar.gz; renode_sha=fff3a098c96ed0a4ffbdff3f028c9c5fde432db09587c7bd7c99406180f90007 ;; \
      *) echo "unsupported architecture: $TARGETARCH" >&2; exit 1 ;; \
    esac; \
    curl -fsSL --retry 3 "https://github.com/renode/renode/releases/download/v1.16.1/$renode" -o /tmp/renode.tar.gz; \
    echo "$renode_sha  /tmp/renode.tar.gz" | sha256sum -c -; \
    mkdir -p /opt/renode; \
    tar xzf /tmp/renode.tar.gz -C /opt/renode --strip-components=1; \
    rm /tmp/renode.tar.gz

# kisi, a separate GPL-3.0 program that Trace starts with files and reads JSON from. This repository's copy is tried first
# and kisi's own release second; both must match the SHA-256, which tracecad/firmware/kisi.py checks again before each use.
# Ubuntu ships the same GPL-3 text as kisi, so the licence needs no download.
FROM emulators AS kisi
RUN set -eu; mkdir /opt/kisi; fetched=0; \
    for url in \
      https://github.com/mattv8/trace/releases/download/kisi-source-1/kisi.mjs \
      https://github.com/riehlies/kisi/releases/download/v0.3.5/kisi.mjs; \
    do \
      if curl -fsSL --retry 3 "$url" -o /opt/kisi/kisi.mjs; then fetched=1; break; fi; \
      echo "kisi is not available from $url; trying the next URL" >&2; \
    done; \
    [ "$fetched" = 1 ]; \
    cp /usr/share/common-licenses/GPL-3 /opt/kisi/LICENSE; \
    printf '%s\n' \
      'eec369045c5183a123e2d51a86444e43376b8059c1483b1f0d7b247affea97cd  /opt/kisi/kisi.mjs' \
      '3972dc9744f6499f0f9b2dbf76696f2ae7ad8af9b23dde66d6af86c9dfb36986  /opt/kisi/LICENSE' | sha256sum -c -

FROM ubuntu:24.04
ENV DEBIAN_FRONTEND=noninteractive \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    TRACE_HOME=/data \
    HOME=/tmp \
    KICAD10_FOOTPRINT_DIR=/usr/share/kicad/footprints \
    KICAD10_3DMODEL_DIR=/usr/share/kicad/3dmodels \
    KICAD10_SYMBOL_DIR=/usr/share/kicad/symbols \
    PATH=/app/.venv/bin:/opt/ngspice/bin:/opt/renode:/opt/qemu/bin:$PATH
RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates software-properties-common \
    && add-apt-repository -y ppa:kicad/kicad-10.0-releases \
    && apt-get update && apt-get install -y --no-install-recommends \
    kicad kicad-footprints kicad-packages3d kicad-symbols python3 python3-venv \
    g++ libglib2.0-0 libpixman-1-0 libgcrypt20 libslirp0 libfdt1 \
    libicu74 \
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
COPY --from=emulators /opt/renode/ /opt/renode/
COPY --from=emulator-build /qemu-build/qemu-system-xtensa /qemu-build/qemu-system-riscv32 /qemu-build/qemu-system-riscv32.sha256 /opt/qemu/bin/
COPY --from=emulator-build /qemu-source/pc-bios/esp32-v3-rom*.bin /opt/qemu/share/qemu/
COPY --from=emulator-build /c6-rom/esp32c6_rev0_rom.elf /opt/qemu/share/qemu/
COPY --from=emulator-build /qemu-source/COPYING* /opt/qemu-licenses/
COPY --from=emulator-rom-notices /c6-rom/esp-rom-elfs.* /opt/qemu-licenses/
COPY --from=emulator-build /source.lock /opt/qemu-licenses/source.lock
COPY --from=emulator-build /patches /opt/qemu-licenses/patches
COPY --chown=0:0 --from=solver /opt/ngspice/ /opt/ngspice/
COPY --chown=0:0 --from=solver /opt/ngspice-licenses/ /opt/ngspice-licenses/
COPY --from=kisi /opt/kisi/ /opt/kisi/
COPY --chmod=0644 docker/kisi-source.txt /opt/kisi/SOURCE
WORKDIR /app
COPY pyproject.toml uv.lock ./
COPY tracecad/ tracecad/
COPY examples/ examples/
COPY firmware/rmt_host/ firmware/rmt_host/
COPY tools/renode/ tools/renode/
RUN --network=none <<'SH'
set -eu
cat > /tmp/capture.cpp <<'CPP'
#include <dlfcn.h>
#include <fcntl.h>
#include <unistd.h>
#include <cstring>
typedef void* (*Loader)(const char*, int);
static void* capture(const char* path, int flags) {
    static Loader load = (Loader)dlvsym(RTLD_NEXT, "dlopen", "GLIBC_2.34");
    if (path && strstr(path, "0-Antmicro.Renode.translate-arm-m-le.so")) {
        int in = open(path, O_RDONLY);
        int out = open("/opt/renode/tlib/Antmicro.Renode.translate-arm-m-le.so", O_WRONLY | O_CREAT | O_TRUNC, 0755);
        char buf[8192]; ssize_t n;
        if (in < 0 || out < 0) _exit(1);
        while ((n = read(in, buf, sizeof(buf))) > 0) {
            ssize_t written = 0;
            while (written < n) {
                ssize_t count = write(out, buf + written, n - written);
                if (count <= 0) _exit(1);
                written += count;
            }
        }
        if (n < 0 || close(in) || close(out)) _exit(1);
    }
    return load(path, flags);
}
extern "C" void* dlopen(const char* path, int flags) { return capture(path, flags); }
extern "C" void* dlsym(void* handle, const char* name) {
    if (name && !strcmp(name, "dlopen")) return (void*)&capture;
    typedef void* (*Lookup)(void*, const char*);
    return ((Lookup)dlvsym(RTLD_NEXT, "dlsym", "GLIBC_2.34"))(handle, name);
}
CPP
mkdir -p /opt/renode/bundle /opt/renode/tlib /tmp/build-home
g++ -shared -fPIC -O2 /tmp/capture.cpp -o /tmp/capture.so -ldl
# The upstream platform's SVD is downloaded from the network; register tags
# are unnecessary for extraction and the build runs offline.
sed '/ApplySVD @https:/d' /opt/renode/platforms/cpus/stm32f4.repl > /tmp/stm32f4-offline.repl
HOME=/tmp/build-home LD_PRELOAD=/tmp/capture.so DOTNET_BUNDLE_EXTRACT_BASE_DIR=/opt/renode/bundle DOTNET_EnableDiagnostics=0 \
  python3 -c 'import subprocess; p=subprocess.Popen(["/opt/renode/renode", "--disable-xwt", "--console", "-e", "mach create \"w\"; machine LoadPlatformDescription @/tmp/stm32f4-offline.repl; python \"import System; System.Environment.Exit(0)\""], stdin=subprocess.PIPE); p.wait(timeout=120); assert p.returncode == 0, p.returncode'
test -s /opt/renode/tlib/Antmicro.Renode.translate-arm-m-le.so
rm -rf /tmp/*
g++ -shared -fPIC -O2 tools/renode/noexec_shim.cpp -o /opt/renode/librenode_noexec.so -ldl
python3 -c 'import hashlib,json,pathlib
r=pathlib.Path("/opt/renode")
digest=lambda p: hashlib.sha256(p.read_bytes()).hexdigest()
files=sorted((p for p in (r/"bundle").rglob("*") if p.is_file()), key=lambda p: p.relative_to(r).as_posix())
data="".join(f"{p.relative_to(r).as_posix()} {digest(p)}\n" for p in files)
manifest={name:digest(r/name) for name in ("renode","librenode_noexec.so","tlib/Antmicro.Renode.translate-arm-m-le.so")}
manifest.update(bundle_files=len(files),bundle_sha256=hashlib.sha256(data.encode()).hexdigest())
(r/"renode-runtime.json").write_text(json.dumps(manifest,indent=2)+"\n")'
chown -R root:root /opt/renode/bundle /opt/renode/tlib /opt/renode/librenode_noexec.so /opt/renode/renode-runtime.json
chmod -R a+rX,a-w /opt/renode/bundle /opt/renode/tlib /opt/renode/librenode_noexec.so /opt/renode/renode-runtime.json
chmod 0444 /opt/renode/renode-runtime.json
SH
COPY tools/ngspice/check.sh tools/ngspice/check.sh
COPY --from=mcu /app/tools/mcu/ tools/mcu/
COPY docker/scripts/smoke.sh docker/scripts/smoke.sh
COPY LICENSE LICENSE
RUN uv sync --frozen --no-dev --no-cache
COPY --from=web /app/apps/web/dist apps/web/dist
ARG TRACE_RELEASE=""
ENV TRACE_RELEASE=$TRACE_RELEASE
# For the emulators' health check: their user can run this copy but not read it, so the kernel keeps firmware runs out of it.
RUN install -o root -g root -m 0711 "$(readlink -f /usr/bin/python3)" /usr/local/bin/closed-python
USER trace
CMD ["tracecad", "serve", "--host", "0.0.0.0", "--port", "8300"]
