"""The built-in LED circuit model."""

from pydantic import Field

from tracecad.engine import Record
from tracecad.lab_models import LED_FIELDS, LED_PART, CircuitModel

_LED_DROP_V = 2
_SERIES_OHM = 330
_SERIES_KOHM = 0.33


class LedSettings(Record):
    voltage: float = Field(default=3.3, ge=0, le=12)


def _led(voltage: float) -> dict:
    x = [voltage * index / 100 for index in range(101)] if voltage else [0.0]
    current = [max(0, v - _LED_DROP_V) * 1000 / _SERIES_OHM for v in x]
    return {
        "status": "partial", "engine": "Fixed-drop LED sweep", "axis": "V", "x": x,
        "traces": [
            {"name": "LED_A", "unit": "V", "values": [min(v, _LED_DROP_V) for v in x]},
            {"name": "D1 current", "unit": "mA", "values": current},
            {"name": "R1 power", "unit": "mW", "values": [i * i * _SERIES_KOHM for i in current]},
        ],
        "events": [], "checks": [{"name": "Part ratings", "status": "unknown",
                                  "detail": "No exact LED or resistor power rating specified."}],
        "limitations": [f"Assumes an ideal {_LED_DROP_V} V LED and {_SERIES_OHM} Ω resistor. No temperature or breakdown model."],
    }


def _run_led(design: dict, settings: dict) -> dict:
    return _led(settings["voltage"])


LED = CircuitModel(
    id="led", label="LED", example="led-circuit", settings=LedSettings, fields=LED_FIELDS, part=LED_PART,
    run=_run_led, qualification=({},),
)
