"""Advisory transient stresses from already recorded voltage probes."""

import itertools
import math
import re

RECTANGULAR_RATIO = (0.7, 1.35)
EXPONENTIAL_DECAY_RATIO = (1.2, 2.2)


def _split(spec, ref, pad):
    return any(t["ref"] == ref and t["pad"] == pad and t["node"] != network["anchor"]
               for network in spec.get("interconnect") or [] for t in network["terminals"])


def _probe(probes, net, return_net, at, return_at):
    for probe in probes:
        if (probe.get("net") == net and probe.get("return_net") == return_net
                and (at is None or probe.get("at") == at)
                and (return_at is None or probe.get("return_at") == return_at)
                and (at is not None or not probe.get("at"))
                and (return_at is not None or not probe.get("return_at"))):
            return probe["id"]
    return None


def prepare_stress_targets(design: dict, bench: dict, corner: dict, resolved_models: dict) -> list[dict]:
    spec = design.get("simulation_spec") or {}
    parts = {part["ref"]: part for part in design.get("components", [])}
    faults = corner.get("faults") or {}
    ground = spec.get("ground")
    probes = [p for p in bench.get("probes", []) if p["kind"] == "voltage"]
    targets = []
    for ref, limit in (spec.get("stress_limits") or {}).items():
        pos, neg = limit["terminals"]
        target = {"ref": ref, "limit": limit, "corner": corner.get("id", "nominal"), "omitted_protection": []}
        targets.append(target)
        if fault := faults.get(ref):
            target["detail"] = (f"Component {ref} is faulted ({fault}) in this corner; "
                                "fitted-part stress limits do not apply.")
            continue
        part = parts.get(ref)
        if bench.get("analysis") != "tran":
            target["detail"] = "Stress advisories require a transient analysis."
            continue
        if not part or part.get("mpn") != limit["mpn"]:
            target["detail"] = "Component missing or MPN does not match the published limit."
            continue
        pins = part.get("pins") or {}
        if not pins.get(pos) or not pins.get(neg):
            target["detail"] = f"Connect both terminals {ref}.{pos} and {ref}.{neg}."
            continue
        net_pos, net_neg = pins[pos], pins[neg]
        for other, binding in (spec.get("bindings") or {}).items():
            if (other == ref or binding.get("model") != "port" or other in (spec.get("boundary_refs") or [])
                    or re.fullmatch(r"(?:J|CN|CON|X|TP)[0-9]+[A-Z]?", other)):
                continue
            candidate = parts.get(other, {})
            for net in sorted(set(candidate.get("pins", {}).values()) & ({net_pos, net_neg} - {ground})):
                target["omitted_protection"].append({"ref": other, "value": candidate.get("value", ""), "net": net})
        target["omitted_protection"].sort(key=lambda item: (item["ref"], item["net"], item["value"]))
        if limit["kind"] == "resistor":
            override = ((corner.get("parameters") or {}).get(ref) or {}).get("value")
            resistance = (override if override is not None
                          else (resolved_models.get(ref, {}).get("parameters") or {}).get("value"))
            low, high = limit["resistance_ohm_range"]
            temperature = corner.get("temperature_c")
            temperature = 27.0 if temperature is None else temperature
            temperatures = limit.get("temperature_c_range")
            if part.get("footprint") != limit["footprint"] or resistance is None or not low <= resistance <= high:
                target["detail"] = "Footprint or effective resistance does not match the published limit."
                continue
            if temperatures and not temperatures[0] <= temperature <= temperatures[1]:
                target["detail"] = "Corner temperature is outside the published range."
                continue
            target["resistance_ohm"] = resistance
            if not limit.get("pulse_power_curve_w") and not limit.get("pulse_energy_curve_j"):
                target["detail"] = "Continuous power rating is not a transient pulse limit."
                continue
        at_pos = {"ref": ref, "pad": pos} if _split(spec, ref, pos) else None
        at_neg = {"ref": ref, "pad": neg} if _split(spec, ref, neg) else None
        direct = _probe(probes, net_pos, net_neg, at_pos, at_neg)
        reverse = _probe(probes, net_neg, net_pos, at_neg, at_pos)
        if direct or reverse:
            target.update(probe_a=direct or reverse, probe_b=None, sign=1 if direct else -1)
            continue
        first = None if net_pos == ground and not at_pos else _probe(probes, net_pos, None, at_pos, None)
        second = None if net_neg == ground and not at_neg else _probe(probes, net_neg, None, at_neg, None)
        if (first is None and (net_pos != ground or at_pos)) or (second is None and (net_neg != ground or at_neg)):
            missing_net, missing_at = (net_pos, at_pos) if first is None and (net_pos != ground or at_pos) else (net_neg, at_neg)
            target["detail"] = f"Add a voltage probe on {missing_net}" + (f" at {missing_at['ref']}.{missing_at['pad']}." if missing_at else ".")
            continue
        target.update(probe_a=first, probe_b=second, sign=1)
    for target in targets:
        if "detail" in target:
            target["status"] = "insufficient_data"
    return targets


def _base(target, quantity):
    limit, ref = target["limit"], target["ref"]
    return {"id": f"{ref}:{quantity}:{target['corner']}", "ref": ref, "mpn": limit["mpn"], "kind": limit["kind"],
            "quantity": quantity, "terminals": [f"{ref}.{pad}" for pad in limit["terminals"]],
            "corner": target["corner"], "source": limit["source"],
            "omitted_protection": target["omitted_protection"], "basis": "nominal_simulation"}


def _quantities(limit):
    if limit["kind"] == "resistor":
        return [("pulse_power" if limit.get("pulse_power_curve_w") else "pulse_energy", None)]
    return [(quantity, limit[key]) for key, quantity in (("max_peak_v", "differential_voltage"),
            ("max_reverse_v", "reverse_voltage"), ("max_peak_to_peak_v", "peak_to_peak_voltage"))
            if limit.get(key) is not None]


def _duration(a, b, threshold, dt):
    if a > threshold and b > threshold:
        return dt
    if a <= threshold and b <= threshold:
        return 0.0
    fraction = (threshold - a) / (b - a)
    return dt * (1 - fraction if b > threshold else fraction)


def _interpolate(curve, duration):
    for (x0, y0), (x1, y1) in itertools.pairwise(curve):
        if x0 <= duration <= x1:
            return math.exp(math.log(y0) + math.log(duration / x0) / math.log(x1 / x0) * math.log(y1 / y0))
    raise ValueError("duration outside curve")


def _ratio_within(bounds, pulse_duration, fwhm):
    return fwhm > 0 and bounds[0] <= pulse_duration / fwhm <= bounds[1]


def _measure(target, x, traces):
    limit = target["limit"]
    quantities = _quantities(limit)
    a = traces.get(target["probe_a"])
    b = traces.get(target["probe_b"])

    def voltage(i, sign=target["sign"], va=a, vb=b):
        return sign * ((va[i] if va is not None else 0.0) - (vb[i] if vb is not None else 0.0))

    minimum = maximum = voltage(0)
    min_at = max_at = x[0]
    peak_power = energy = 0.0
    peak_at, local_step = x[0], x[1] - x[0]
    previous_power = 0.0
    resistance = target.get("resistance_ohm", 1.0)
    for i in range(len(x)):
        v = voltage(i)
        if v < minimum:
            minimum, min_at = v, x[i]
        if v > maximum:
            maximum, max_at = v, x[i]
        power = v * v / resistance
        if power > peak_power:
            peak_power, peak_at = power, x[i]
            local_step = max(x[i] - x[i - 1] if i else 0, x[i + 1] - x[i] if i + 1 < len(x) else 0)
        if i:
            energy += (previous_power + power) * (x[i] - x[i - 1]) / 2
        previous_power = power
    results = []
    if limit["kind"] == "capacitor":
        for quantity, allowed in quantities:
            peak, at = ((maximum, max_at) if quantity == "differential_voltage" else
                        (max(0.0, -minimum), min_at) if quantity == "reverse_voltage" else
                        (maximum - minimum, max_at))
            duration = 0.0
            for i in range(1, len(x)):
                v0, v1 = voltage(i - 1), voltage(i)
                if quantity == "reverse_voltage":
                    v0, v1 = -v0, -v1
                elif quantity == "peak_to_peak_voltage":
                    v0, v1 = v0 - minimum, v1 - minimum
                duration += _duration(v0, v1, allowed, x[i] - x[i - 1])
            margin = allowed - peak
            results.append({**_base(target, quantity), "status": "exceeded" if margin < 0 else "within_limit",
                            "peak": peak, "unit": "V", "peak_at_s": at, "duration_s": duration,
                            "allowed": allowed, "allowed_text": f"{allowed:g} V", "margin": margin})
        return results
    pulse_duration = energy / peak_power if peak_power else 0.0
    count, active, fwhm = 0, False, 0.0
    for i in range(len(x)):
        power = voltage(i) ** 2 / resistance
        if not active and peak_power > 0 and power >= peak_power * 0.1:
            count, active = count + 1, True
        elif active and power <= peak_power * 0.05:
            active = False
        if i:
            previous = voltage(i - 1) ** 2 / resistance
            fwhm += _duration(previous, power, peak_power * 0.5, x[i] - x[i - 1])
    first_power = voltage(0) ** 2 / resistance
    last_power = voltage(len(x) - 1) ** 2 / resistance
    quantity = quantities[0][0]
    measured = peak_power if quantity == "pulse_power" else energy
    unit = "W" if quantity == "pulse_power" else "J"
    max_v = limit.get("max_pulse_voltage_v")
    peak_diff_v = max(abs(minimum), abs(maximum))
    voltage_exceeded = max_v is not None and peak_diff_v > max_v
    result = {**_base(target, quantity), "peak": measured, "unit": unit,
              "peak_diff_v": peak_diff_v,
              "peak_current_a": math.sqrt(peak_power / resistance), "peak_power_w": peak_power,
              "peak_at_s": peak_at, "duration_s": pulse_duration,
              "energy_j": energy, "pulse_count": count}
    curve = limit.get("pulse_power_curve_w") or limit.get("pulse_energy_curve_j")
    waveform = limit.get("waveform")
    detail = None
    if pulse_duration < 2 * local_step:
        detail = "Transient time resolution is insufficient for this pulse."
    elif count > limit.get("max_pulses", 1):
        detail = "Pulse count exceeds the published envelope."
    elif first_power > 0.1 * peak_power or last_power > 0.1 * peak_power:
        detail = "Recorded transient window does not bound a complete pulse."
    elif waveform == "rectangular" and not _ratio_within(RECTANGULAR_RATIO, pulse_duration, fwhm):
        detail = "Pulse shape does not match the rectangular envelope."
    elif waveform == "exponential_decay" and not _ratio_within(EXPONENTIAL_DECAY_RATIO, pulse_duration, fwhm):
        detail = "Pulse shape does not match the exponential-decay envelope."
    elif not curve[0][0] <= pulse_duration <= curve[-1][0]:
        detail = "Trace does not extrapolate beyond published curves."
    if detail:
        result.update(status="insufficient_data", detail=detail)
    else:
        allowed = _interpolate(curve, pulse_duration)
        notes = ["Log-log interpolation within the published curve."]
        if quantity == "pulse_power" and max_v is not None:
            try:
                v_power_cap = (max_v * max_v) / resistance
            except OverflowError:
                v_power_cap = math.inf
            if math.isfinite(v_power_cap) and v_power_cap < allowed:
                allowed = v_power_cap
                notes.append("Power is capped by the maximum pulse voltage.")
        if voltage_exceeded:
            notes.append(f"Peak voltage exceeds the {max_v:g} V maximum pulse voltage.")
        margin = allowed - measured
        if not all(math.isfinite(value) for value in (peak_power, energy, margin)):
            raise OverflowError("Derived stress values are not finite.")
        status = "exceeded" if margin < 0 or voltage_exceeded else "within_limit"
        result.update(status=status, allowed=allowed, allowed_text=f"{allowed:g} {unit}", margin=margin,
                      envelope_notes=notes)
    results.append(result)
    return results


def evaluate_stress(targets: list[dict], wave: dict, bench: dict) -> list[dict]:
    traces = {trace["name"]: trace["values"] for trace in wave.get("traces", [])}
    x = wave.get("x", [])
    results = []
    for target in targets:
        quantities = _quantities(target["limit"])
        detail = target.get("detail")
        if (bench.get("solver") or {}).get("record_from_s", 0) > 0:
            detail = "The beginning of the transient was not recorded (record_from_s > 0)."
        if not detail and (len(x) < 2 or any(name is not None and (name not in traces or len(traces[name]) != len(x))
                                             for name in (target["probe_a"], target["probe_b"]))):
            detail = "The required transient probe samples are unavailable."
        if detail:
            results.extend({**_base(target, quantity), "status": "insufficient_data", "detail": detail}
                           for quantity, _ in quantities)
            continue
        try:
            results.extend(_measure(target, x, traces))
        except (OverflowError, ValueError):
            results.extend({**_base(target, quantity), "status": "insufficient_data",
                            "detail": "Derived stress calculation overflowed finite bounds."}
                           for quantity, _ in quantities)
    return results
