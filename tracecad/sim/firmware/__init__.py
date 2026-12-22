"""Replay recorded firmware output as finite-edge analog voltage sources."""

from copy import deepcopy
from math import isfinite

from ..digital_contracts import FirmwareSpec


def replay(design: dict, bench: dict) -> dict:
    """Return a copied transient bench with sources for recorded output events."""
    result = deepcopy(bench)
    spec = design.get("simulation_spec") or {}
    firmware = spec.get("firmware")
    if firmware is None:
        return result
    firmware = FirmwareSpec.model_validate(firmware)
    duration = bench.get("duration_s")
    step = bench.get("step_s")
    if (
        bench.get("analysis") != "tran"
        or isinstance(duration, bool)
        or not isinstance(duration, (int, float))
        or not isfinite(duration)
        or duration <= 0
        or isinstance(step, bool)
        or not isinstance(step, (int, float))
        or not isfinite(step)
        or step <= 0
        or step > duration
    ):
        raise ValueError("firmware replay requires a valid transient bench")
    ground = spec.get("ground")
    if not isinstance(ground, str) or not ground:
        raise ValueError("firmware replay requires ground")
    sources = result.setdefault("sources", [])
    if not isinstance(sources, list) or len(sources) + len(firmware.pins) > 128:
        raise ValueError("firmware replay exceeds source budget")
    if any(not isinstance(source, dict) for source in sources):
        raise ValueError("invalid bench sources")
    used_ids = {source.get("id") for source in sources}
    for index, (pin, net) in enumerate(sorted(firmware.pins.items())):
        source_id = f"firmware_{index}"
        if source_id in used_ids:
            raise ValueError("firmware replay source identifier collision")
        events = sorted(
            (event for event in firmware.events if event.pin == pin),
            key=lambda event: event.time_s,
        )
        if not events or events[0].time_s != 0:
            raise ValueError("firmware pin requires an initial state")
        voltage = events[0].level * firmware.voltage_v
        points = [[0.0, voltage]]
        last_time = 0.0
        for event in events[1:]:
            if event.time_s <= last_time or event.time_s > duration:
                raise ValueError("firmware event times must increase within the transient")
            next_voltage = event.level * firmware.voltage_v
            if next_voltage != voltage:
                edge_end = event.time_s + step / 1000
                if edge_end <= event.time_s or edge_end > duration:
                    raise ValueError("firmware edge cannot fit in transient")
                points.extend([[event.time_s, voltage], [edge_end, next_voltage]])
                last_time = edge_end
                voltage = next_voltage
            else:
                last_time = event.time_s
        if points[-1][0] < duration:
            points.append([duration, voltage])
        if len(points) > 4096:
            raise ValueError("firmware waveform exceeds point budget")
        sources.append({
            "id": source_id,
            "net": net,
            "return_net": ground,
            "kind": "pwl",
            "value": points[0][1],
            "points": points,
        })
    return result
