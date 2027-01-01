"""Convergence at the unloaded BQ24074 BAT current-mode transition."""

import random
import re
import shutil
import subprocess
from types import SimpleNamespace

import pytest

from tracecad.sim import models
from tracecad.sim.devices.charging import BQ24074

pytestmark = pytest.mark.skipif(not shutil.which("ngspice"), reason="requires ngspice")
V1_DIGEST = "6ce3d6ec7bd17f8d13154b84750997836b6998da3f5d45470b9524a80d24484a"


def _deck(version, method, tolerance, reverse, shuffled, *, live_usb=False, load_ma=0):
    part = SimpleNamespace(
        nodes=["ts", "bat", "bat", "0", "0", "0", "pg", "0", "chg", "out", "out",
               "ilim", "vin", "tmr", "term", "iset", "0"],
        parameters={}, manifest={"version": version},
    )
    lines = [
        "Vusb usb 0 " + ("5" if live_usb or reverse else "PWL(0 0 0.5m 0 0.6m 5)"), "Rsrc usb vin 0.2",
        "Cin vin 0 2.2u", "Cout out 0 20u", "Cbat bat 0 10u", "Rout out 0 1.2k",
        "Riset iset 0 3.57k", "Rilim ilim 0 3.65k", "Rterm term 0 3.01k",
        "Rtmr tmr 0 68.1k", "Mblock bat cell cell cell pmos", "Vcell cell 0 4",
        ".model pmos pmos(level=1 vto=-1 kp=0.01)",
        *BQ24074.emit(part, 1, None),
    ]
    if reverse:
        lines.append("Idischarge bat 0 PWL(0 0 10u 0 20u 0.06)")
    if load_ma:
        lines.append(f"Iload out 0 PWL(0 0 1m 0 1.01m {load_ma}m)")
    if shuffled:
        random.Random(203).shuffle(lines)
    initial = 1.9 if reverse else 0
    vin_initial, out_initial = (5, 4.4) if live_usb or reverse else (0, 0)
    return "\n".join([
        "BQ24074 startup", *lines, f".ic v(vin)={vin_initial} v(out)={out_initial} v(bat)={initial}",
        f".options method={method} reltol={tolerance}", ".tran 0.2u 4m 0 0.2u",
        ".width out=160", ".print tran v(bat) v(out) i(vbatteryz1) v(vin)", ".end", "",
    ])


def _solve(deck, tmp_path):
    path = tmp_path / "startup.cir"
    path.write_text(deck)
    result = subprocess.run(["ngspice", "-b", str(path)], text=True,
                            capture_output=True, check=False, timeout=120)
    output = result.stdout + result.stderr
    assert result.returncode == 0, output[-2000:]
    assert not re.search(r"(?im)^\s*(error:|fatal error|run simulation\(s\) aborted)", output), output[-2000:]
    rows = [tuple(map(float, match.groups())) for match in re.finditer(
        r"^[ \t]*\d+[ \t]+(\S+)[ \t]+(\S+)[ \t]+(\S+)[ \t]+(\S+)[ \t]+(\S+)[ \t]*$", output, re.MULTILINE)]
    return output, rows


def test_v1_prefix_is_consistent_with_reported_precharge(tmp_path):
    assert models.inspect_pinned("bq24074", digest=V1_DIGEST)["version"] == "1"
    deck = _deck("1", "gear", "0.001", False, False).replace("4m 0 0.2u", "3.8m 0 0.2u")
    output, rows = _solve(deck, tmp_path)
    assert "timestep too small" not in output.lower()
    assert rows[-1][0] == pytest.approx(0.0038)
    assert 1.65 < rows[-1][1] < 1.8
    assert 4.3 < rows[-1][2] < 4.5
    assert rows[-1][3] == pytest.approx(0.0075, rel=0.02)


@pytest.mark.parametrize("method,tolerance,shuffled", [
    ("gear", "0.001", False), ("trap", "0.001", True),
    ("gear", "0.0001", True), ("trap", "0.0001", False),
])
@pytest.mark.parametrize("reverse", [False, True], ids=["rising", "falling"])
def test_latest_charger_crosses_precharge_transition(method, tolerance, shuffled, reverse, tmp_path):
    manifest = models.inspect("bq24074")
    assert manifest["version"] != "1", "the fixed charger must have a new version"
    output, rows = _solve(_deck(manifest["version"], method, tolerance, reverse, shuffled), tmp_path)
    assert "timestep too small" not in output.lower(), output[-2000:]
    assert rows and rows[-1][0] == pytest.approx(0.004)
    bat = [row[1] for row in rows]
    assert min(bat) < 1.79 and max(bat) > 1.81
    below = [row for row in rows if 1.70 < row[1] < 1.78 and row[2] > 4.3]
    above = [row for row in rows if 1.82 < row[1] < 1.88 and row[2] > 4.3]
    assert below and above
    assert (below[0][0] > above[0][0]) == reverse
    assert all(4.3 < row[2] < 4.5 and row[3] == pytest.approx(0.0075, rel=0.03) for row in below)
    assert all(4.3 < row[2] < 4.5 and 0.02 < row[3] < 0.03 for row in above)
    assert all(4.8 < row[4] < 5.1 for row in below + above)


@pytest.mark.parametrize("live_usb,load_ma", [(True, 0), (True, 60)], ids=["live-usb", "60ma-load"])
def test_latest_startup_controls(live_usb, load_ma, tmp_path):
    version = models.inspect("bq24074")["version"]
    output, rows = _solve(_deck(version, "gear", "0.001", False, False,
                                live_usb=live_usb, load_ma=load_ma), tmp_path)
    assert "timestep too small" not in output.lower(), output[-2000:]
    assert rows[-1][0] == pytest.approx(0.004)
    assert 4.3 < rows[-1][2] < 4.5
    assert 4.8 < rows[-1][4] < 5.1
    assert rows[-1][1] > 1.81
    assert any(1.82 < row[1] < 1.88 and 0.02 < row[3] < 0.03 for row in rows)
