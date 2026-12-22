# Garage controller network suite

A network suite for the garage controller firmware, run by the ESP32 network simulator (`tools/esp32/netsim`) against an
emulated copy of the firmware. The suite is trusted code of the person who runs it, like the firmware itself.

| File | What it is |
| --- | --- |
| `suite.json` | The manifest: the device host, the GPIO pins to trace, and the four scenarios with their limits and checks |
| `acl.conf` | The broker's access rules for this firmware's topics |
| `driver/script.py` | The scenarios, and the classification of the firmware's UART lines and topics |
| `driver/entities.py`, `driver/updater.py` | The Home Assistant entities and versions; the signed update upload |
| `driver/standin.py`, `driver/selftest.py` | A stand-in that imitates this firmware's network behaviour, and its socket self-test |
| `judge.py` | Judges the observation file of each scenario on the host |

## What the scenarios cover

- `provisioning`: the firmware answers the invalid provisioning lines, takes the configuration, restarts, joins the
  Wi-Fi network, and publishes its discovery configurations.
- `broker-restart`: the broker is stopped and started again; the firmware reconnects, republishes its discovery
  configurations and its state, and a press reported after the reconnect is not seen.
- `silent-time-server`: the time server does not answer; the firmware gets no session with the broker while it has no
  time.
- `update-refusals`: three uploads that the production image must refuse (a wrong token, missing headers, a signature
  from another key), and no reboot afterwards.

## What is judged, and what is not yet

The judge gives each check one of three results: `pass`, `fail`, or `unknown` when the evidence it needs is missing
or not shown. In this version the three republication checks of `broker-restart` (`discovery-republished`,
`online-republished`, `state-republished`) are always `unknown`: the broker's clean-restart profile is not verified for
a launch, so the judge does not judge them. Because the gate requires every check to pass, the garage suite's
`firmware-network` gate cannot pass until those checks are judged. The other checks are judged on the observed rows;
a check is `unknown` when a boundary it needs is missing from the rows.

## What is not covered

The suite does not test an accepted update, a release from the update source, rollback, retained state on a persistent
broker, a press before a broker stop, or any physical device. The observed Wi-Fi and time behaviour is the emulator's,
not a measurement of the hardware. The file `tests/data` holds the output of fixed fake peers, produced by
`tests/driver/producer.py`; it is test data, not evidence about the firmware.

## Running the tests

    PYTHONPATH=tools/esp32/netsim python -m pytest -q tools/esp32/netsim/tests examples/garage-controller/network-tests/driver

The tests of the suite and its judge live in `examples/garage-controller/network-tests/`, outside the suite: its digest
changes only when the suite changes. The stored observation files are in `network-tests/data/`.
