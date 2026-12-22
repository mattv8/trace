"""Tap writer for the fixture producer only: it never serves a live run.

The initial pad lines are the 40 `P 0` lines of a real provisioning join of this firmware on the emulator image
`trace-esp32-qemu:l1a5b-run`, copied verbatim from its tap (run `j1-l1a5b`, emu/tap.txt). The reset records follow
that same run's shape: the origin `R 0 f 1 1`; the APP reset of the start (mask 2, cause 12, 451 ms after the origin);
then the configure group of three records (mask 1 cause 12 twice, then mask 2 cause 12, 325 us and 326 us after the
first). Only the times are the writer's: the start and the configure group are placed on the fake world's boot
episode times. The window is half-open: no record is stamped at or after end_ns.
"""

PAD_LINES = (
    'P 0 0 X X iomux0 c',
    'P 0 1 X U iomux0 c',
    'P 0 2 X D iomux0 c',
    'P 0 3 X U iomux0 c',
    'P 0 4 X D iomux0 c',
    'P 0 5 X U iomux0 c',
    'P 0 6 X U iomux0 c',
    'P 0 7 X U iomux0 c',
    'P 0 8 X U iomux0 c',
    'P 0 9 X U iomux0 c',
    'P 0 10 X U iomux0 c',
    'P 0 11 X U iomux0 c',
    'P 0 12 X D iomux0 c',
    'P 0 13 X D iomux0 c',
    'P 0 14 X X iomux0 c',
    'P 0 15 X X iomux0 c',
    'P 0 16 X N iomux0 c',
    'P 0 17 X N iomux0 c',
    'P 0 18 X N iomux0 c',
    'P 0 19 X N iomux0 c',
    'P 0 20 X X pkg c',
    'P 0 21 X N iomux0 c',
    'P 0 22 X N iomux0 c',
    'P 0 23 X N iomux0 c',
    'P 0 24 Z N none c',
    'P 0 25 X N iomux0 c',
    'P 0 26 X N iomux0 c',
    'P 0 27 X X iomux0 c',
    'P 0 28 Z N none c',
    'P 0 29 Z N none c',
    'P 0 30 Z N none c',
    'P 0 31 Z N none c',
    'P 0 32 X N iomux0 c',
    'P 0 33 X N iomux0 c',
    'P 0 34 Z N input-only c',
    'P 0 35 Z N input-only c',
    'P 0 36 Z N input-only c',
    'P 0 37 Z N input-only c',
    'P 0 38 Z N input-only c',
    'P 0 39 Z N input-only c',
)
START_OFFSET_NS = 451_023_571  # the real run's APP reset relative to the origin
CONFIGURE_OFFSETS_NS = (0, 325_389, 326_021)  # the real run's configure group relative to its first record


def tap_text(*, boot_start_ns: int, boot_configure_ns: int, end_ns: int) -> str:
    """The tap of a scripted provisioning run: format line, the 40 initial pads at time zero, origin, start and configure groups."""
    start = boot_start_ns + START_OFFSET_NS
    # the configure restart comes at least one second after the start reset: a configure is only taken once the
    # firmware is up (the provisioning run's configure is seconds later already, so its times are unchanged)
    configure_base = max(boot_configure_ns, start + 1_000_000_000)
    configure = [configure_base + offset for offset in CONFIGURE_OFFSETS_NS]
    records = [f"R {start} 2 1 12", f"R {configure[0]} 1 12 12", f"R {configure[1]} 1 12 12",
               f"R {configure[2]} 2 12 12"]
    stamps = [start, *configure]
    if any(stamp >= end_ns for stamp in stamps) or stamps != sorted(set(stamps)):
        raise ValueError("a reset record is outside the window or out of order")
    lines = ["trace-tap 1", *PAD_LINES, "R 0 f 1 1", *records]
    return "\n".join(lines) + "\n"
