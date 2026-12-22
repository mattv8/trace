# syntax=docker/dockerfile:1.7@sha256:a57df69d0ea827fb7266491f2813635de6f17269be881f696fbfdf2d83dda33e
FROM debian:bookworm-slim@sha256:8fc23199a66929a35c183c2592c022cd5a99f07fd512fc0e1b9cee4b7329fe2c AS runtime-base
# The dated archive also pins transitive package versions.
RUN printf '%s\n' 'deb [check-valid-until=no] http://snapshot.debian.org/archive/debian/20261201T000000Z bookworm main' 'deb [check-valid-until=no] http://snapshot.debian.org/archive/debian-security/20261201T000000Z bookworm-security main' > /etc/apt/sources.list \
    && rm -f /etc/apt/sources.list.d/* \
    && printf 'Package: *\nPin: release n=bookworm\nPin-Priority: 1001\n\nPackage: *\nPin: release n=bookworm-security\nPin-Priority: 1001\n' > /etc/apt/preferences \
    && apt-get update \
    && apt-get install -y --allow-downgrades --no-install-recommends libpixman-1-0 libgcrypt20 libfdt1 libglib2.0-0 libslirp0 zlib1g \
    && dpkg-query -W -f='${Package} ${Version}\n' > /usr/local/share/qemu-packages.txt \
    && rm -rf /var/lib/apt/lists/*

FROM runtime-base AS source
RUN apt-get update \
    && apt-get install -y --allow-downgrades --no-install-recommends build-essential ninja-build pkg-config python3 python3-venv libglib2.0-dev libpixman-1-dev libfdt-dev libslirp-dev libgcrypt20-dev ca-certificates curl patch \
    && rm -rf /var/lib/apt/lists/*
COPY source.lock /source.lock
ARG QEMU_ARCHIVE
RUN mkdir /downloads \
    && url="${QEMU_ARCHIVE:-$(python3 -c 'import json; print(json.load(open("/source.lock"))["qemu"]["url"])')}" \
    && curl -fL "$url" -o /downloads/qemu.tar.gz \
    && python3 -c 'import hashlib,json,pathlib; p=pathlib.Path("/downloads/qemu.tar.gz"); assert hashlib.sha256(p.read_bytes()).hexdigest()==json.load(open("/source.lock"))["qemu"]["sha256"]' \
    && mkdir /qemu-source && tar -xf /downloads/qemu.tar.gz --strip-components=1 -C /qemu-source
RUN set -e; python3 -c 'import json; d=json.load(open("/source.lock")); [print(n, v["url"], v["sha256"]) for n,v in d.items() if n!="qemu"]' > /downloads/subprojects \
    && while read -r name url hash; do \
         curl -fL "$url" -o "/downloads/$name.tar.gz"; \
         echo "$hash  /downloads/$name.tar.gz" | sha256sum -c -; \
         mkdir "/qemu-source/subprojects/$name"; \
         tar -xf "/downloads/$name.tar.gz" --strip-components=1 -C "/qemu-source/subprojects/$name"; \
         if [ -d "/qemu-source/subprojects/packagefiles/$name" ]; then cp -a "/qemu-source/subprojects/packagefiles/$name/." "/qemu-source/subprojects/$name/"; fi; \
       done < /downloads/subprojects
COPY patches /patches
COPY apply-series.sh /apply-series.sh
WORKDIR /qemu-source
RUN --network=none sh /apply-series.sh /patches

FROM source AS build
WORKDIR /qemu-build
RUN --network=none /qemu-source/configure --target-list=xtensa-softmmu --enable-slirp --enable-gcrypt --disable-docs --disable-werror --disable-gtk --disable-sdl --disable-vnc \
    && ninja -j 10 qemu-system-xtensa

FROM build AS test
# unittests.txt is optional: a missing or empty file runs no unit tests
COPY qtests.txt unittests.txt* /
RUN --network=none set -e; limit=600; while read -r test; do \
      [ -z "$test" ] && continue; \
      ninja "tests/qtest/$test"; \
      QTEST_QEMU_BINARY=/qemu-build/qemu-system-xtensa \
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

FROM runtime-base AS runtime
COPY --from=build /qemu-build/qemu-system-xtensa /usr/local/bin/
COPY --from=source /qemu-source/pc-bios/esp32-v3-rom*.bin /usr/local/share/qemu/
COPY --from=source /qemu-source/COPYING* /usr/local/share/licenses/qemu/
USER 65534:65534
ENV HOME=/tmp
CMD ["qemu-system-xtensa"]
