# Offline network simulator

This isolated Compose network provides a TLS-only EMQX broker and synthetic
credentials for firmware testing. Secrets are generated on startup in a tmpfs
volume; remove it after each run to regenerate them.

```sh
docker compose -f tools/esp32/netsim/compose.yml up -d --build --wait
docker compose -f tools/esp32/netsim/compose.yml down -v
```

EMQX 5.8.8 is used. The vendor states that the 5.8 open-source edition is
Apache 2.0 ([licensing FAQ](https://www.emqx.com/en/licensing)); the license
was not verified from the image itself.

## Driver and NTP

`python -m netsim ntp` serves SNTP on UDP 123. The `--silent` option accepts
requests without answering, for offline-clock tests. The `netsim.driver` module
provides a Home Assistant MQTT client, discovery validation and a pinned-TLS OTA
uploader with targeted fault cases. MQTT clients require the broker and synthetic
credentials; the driver and SNTP unit tests do not.

`SIZE_MISMATCH` signs a different size than the body length and is rejected at
signature verification. `OVERSIZE` leaves the request unchanged; supply an image
larger than `OTA_SLOT_BYTES` to exercise the slot-size rejection.

## Stand-in self-test

The stand-in is scaffolding for testing the driver, not the firmware and not
evidence about firmware. It simulates discovery, press echoes and OTA checks.
It does not produce update-state telemetry.

```sh
docker compose -f tools/esp32/netsim/compose.yml --profile selftest up --build --abort-on-container-exit --exit-code-from selftest
docker compose -f tools/esp32/netsim/compose.yml --profile selftest down -v
```
