# syntax=docker/dockerfile:1.7@sha256:a57df69d0ea827fb7266491f2813635de6f17269be881f696fbfdf2d83dda33e
# Firmware build for the garage-door-opener repository. build.py assembles the
# build context: pins/ (from the source directory's own lock and installer, plus
# locks/linux-arm64.json for arm64), container/ (this directory), and the source
# as the named build context "firmware". See README.md.
#
# fetch  the only stage with network: PlatformIO Core and its packages, and the
#        Python wheels, each checked against a pin before it is used.
# build  RUN --network=none: pio run on the source copy, then build.json.
# out    the artifacts only.

FROM python:3.12-slim-bookworm@sha256:632b142d1919e68b62ff253ce73cec78dc0ea7ae7809f096f50e36311ac3d0b2 AS fetch
ARG BUILD_ARCH
ENV PLATFORMIO_CORE_DIR=/opt/pio-core \
    PLATFORMIO_SETTING_ENABLE_TELEMETRY=no \
    PLATFORMIO_SETTING_CHECK_PLATFORMIO_INTERVAL=0 \
    PATH=/opt/pio/bin:$PATH
COPY pins/ /pins/
COPY container/ /tool/
RUN python -m venv /opt/pio \
    && mkdir /wheels \
    && /opt/pio/bin/pip download --only-binary=:all: --no-deps -d /wheels -r /pins/requirements-pio.txt
RUN /opt/pio/bin/python /tool/verify_wheels.py /wheels --arch "$BUILD_ARCH" --pins /pins/requirements-ci.txt --pins /pins/esptool-ci.txt --tool-lock /pins/linux-arm64.json --provenance-out /pins/wheel-provenance.json
RUN PIP_NO_INDEX=1 /opt/pio/bin/pip install --no-index --find-links /wheels -r /pins/requirements-pio.txt
RUN PIP_NO_INDEX=1 PIP_FIND_LINKS=/wheels /opt/pio/bin/python /pins/install_toolchain.py \
    && pio --version \
    && pio pkg list --global

FROM fetch AS build
ARG BUILD_ARCH
ARG PIO_ENV
ARG PIO_CONFIG
ARG PROFILE
ARG SOURCE_COMMIT
ARG SOURCE_VERIFIED
ARG TOOL_SHA256
ARG SOURCE_TREE_SHA256
ARG BASE_IMAGE
ARG SUBJECT
ARG TEST_KEY_SHA256
ARG SUBSTITUTED_HEADERS
ARG FIXTURE_COMMIT
ARG FIXTURE_VERIFIED
COPY --from=firmware . /work/
COPY profile/ /profile/
WORKDIR /work
RUN --network=none pio run -e "$PIO_ENV" ${PIO_CONFIG:+-c "$PIO_CONFIG"}
RUN --network=none python /tool/record_build.py --build-dir ".pio/build/$PIO_ENV" --lock /pins/platformio-ci.lock --source-file src/ota/image.cpp --out /work/build.json --profile "$PROFILE" --env "$PIO_ENV" --commit "$SOURCE_COMMIT" --verified "$SOURCE_VERIFIED" --arch "$BUILD_ARCH" --tool-sha256 "$TOOL_SHA256" --source-tree-sha256 "$SOURCE_TREE_SHA256" --base-image "$BASE_IMAGE" --subject "$SUBJECT" --test-key-sha256 "$TEST_KEY_SHA256" --substituted "$SUBSTITUTED_HEADERS" --fixture-commit "$FIXTURE_COMMIT" --fixture-verified "$FIXTURE_VERIFIED" --work /work

FROM scratch AS out
ARG PIO_ENV
COPY --from=build /work/.pio/build/${PIO_ENV}/firmware.bin /
COPY --from=build /work/.pio/build/${PIO_ENV}/firmware.elf /
COPY --from=build /work/.pio/build/${PIO_ENV}/bootloader.bin /
COPY --from=build /work/.pio/build/${PIO_ENV}/partitions.bin /
COPY --from=build /work/build.json /
COPY --from=build /work/export/ /
