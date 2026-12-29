"""Joint studies of the supply transfer with physical storage capacitors, extracted copper and pinned models.

Print the design, then run its study `every-range`, `rated-converter` or `recovering-limit` with
`python -m tracecad.sim.study`. See docs/variability.md.
"""

import json
from pathlib import Path

from loader import accessory_startup, power_bench
from loader import load_design as core_design

from tracecad.circuits.garage.parts import ASSUMPTIONS, BULK_STORAGE, PARTS
from tracecad.sim import models
from tracecad.sim.contracts import SimulationSpec

MODELS = {"lmr36510a": "5", "tps2116": "3", "fuse0466": "2", "smaj33a": "2", "tps3808g01": "2", "tlv803ea29": "2", "aqy212sx": "2"}
LOSS_S, STOP_S = 0.1, 0.13
ACCESSORY_V, MCU_A = 12.0, 0.5
RATED_OUTPUT_A = 1.0
USB_TAKEOVER_MIN_A = 0.05
RECOVERING_LIMIT = {"slope_recovery": 200.0, "slope_after_period": 0.225}  # TI's simulation model SNVMBX9 Rev. A, see docs/buck-model.md.
COPPER = Path(__file__).with_name("copper.json")
SMALL_CERAMICS = ("C14", "C15", "C19", "C20", "C21", "C22", "C23", "C26")
INPUT_CERAMICS = ("C10", "C18")
LARGEST_DRIFT_K = 55  # From 25 °C to the end of the Lab's temperature range that is further away.

# Inputs that take the range of the converter's record as it is, with the name of the value there.
CONVERTER_RECORD = {
    "buck-high-side": "high_resistance", "buck-low-side": "low_resistance", "buck-clock": "switching_frequency",
    "buck-peak-limit": "peak_limit", "buck-valley-limit": "valley_limit", "buck-smallest-peak": "minimum_peak",
    "buck-off-time": "minimum_off", "buck-on-time": "maximum_on", "buck-soft-start": "soft_start", "buck-start": "uvlo_rising",
    "buck-quiescent": "quiescent", "buck-gain": "amplifier_gm", "buck-dc-gain": "amplifier_resistance"}

# Typical share of the marked value that is left at a bias, at 25 °C and 0.5 Vrms, from the charts on Murata's public product
# pages (pim.murata.com, read 2026-12-24). Straight lines between these points stay within 0.2 % of the marked value.
GRM31CR60J227ME11 = [
    [0.0, 1.0], [0.2, 1.0], [0.3, 0.9968], [0.4, 0.9883], [0.6, 0.962], [0.7, 0.945], [1.0, 0.8823], [1.9, 0.6574], [2.3, 0.5658],
    [2.6, 0.5054], [2.8, 0.4694], [3.1, 0.4217], [3.3, 0.3939], [3.7, 0.3468], [4.0, 0.3179], [4.4, 0.2864], [5.0, 0.25]]
GRM31CR61A107MEA8 = [
    [0.0, 1.0], [0.4, 0.9997], [0.6, 0.986], [0.7, 0.9764], [1.0, 0.9384], [1.2, 0.9071], [1.5, 0.8543], [2.3, 0.7013],
    [2.7, 0.628], [3.3, 0.5297], [3.7, 0.4731], [4.1, 0.4236], [4.5, 0.3807], [5.0, 0.3353]]
# The X5R limit of 15 % without bias, reached at both ends of the Lab's temperature range. The straight way there is assumed.
X5R_LIMIT = [[-55.0, 0.85], [-20.0, 0.85], [25.0, 1.0], [80.0, 0.85], [85.0, 0.85]]


def storage(ref: str) -> dict:
    curve = GRM31CR61A107MEA8 if ref == "C17" else GRM31CR60J227ME11
    return {"bias": curve, "temperature": X5R_LIMIT, "esr_ohm": 0.002, "esl_h": 5e-10}


def parameter(name: str, unit: str, values: tuple[float, float, float], targets: list[dict], provenance: str,
              origin: str, **extra) -> dict:
    nominal, low, high = values
    return {"id": name, "unit": unit, "nominal": nominal, "low": low, "high": high, "targets": targets,
            "provenance": provenance, "source": origin, **extra}


def variation(refs: tuple[str, ...] | list[str], name: str) -> list[dict]:
    return [{"kind": "variation", "ref": ref, "name": name} for ref in refs]


def device(ref: str, name: str) -> list[dict]:
    return [{"kind": "parameter", "ref": ref, "name": name}]


def copper(network: str, name: str) -> list[dict]:
    return [{"kind": "interconnect_scale", "id": network, "name": name}]


def typical_to_maximum(limit) -> tuple[float, float, float]:
    return limit.typ, limit.typ, limit.max


def published(limit) -> tuple[float, float, float]:
    return limit.typ, limit.min, limit.max


def assumed(limit) -> tuple[float, float, float]:
    return limit.nominal, limit.low, limit.high


def fitted(item: dict) -> tuple[float, float, float]:
    return item["nominal"], item["low"], item["high"]


def either_way(size: float) -> tuple[float, float, float]:
    return 0.0, -size, size


def recorded(name: str, ref: str, value: str, record: dict) -> dict:
    """An input with the range that a model's record gives for one of its values."""
    if value in record["assumptions"]:
        item = record["assumptions"][value]
        return parameter(name, item["unit"], fitted(item), device(ref, value), "calculation",
                         "Range of the converter model. " + item["rationale"])
    fact = record["facts"][value]
    low, high = (fact["typ"] if fact[end] is None else fact[end] for end in ("min", "max"))
    return parameter(name, fact["unit"], (fact["typ"], low, high), device(ref, value), "datasheet", fact["source"])


def storage_parameters() -> list[dict]:
    bulk = tuple(BULK_STORAGE)
    same_part = tuple(ref for ref in bulk if ref != "C17")
    return [
        parameter("storage-220uf", "%", either_way(20.0), variation(same_part, "tolerance_pct"), "datasheet",
                  "Murata GRM31CR60J227ME11: 20 %, 24 h after a heat treatment. One value for C16, C25 and C28, which are the same part."),
        parameter("storage-100uf", "%", either_way(20.0), variation(("C17",), "tolerance_pct"), "datasheet",
                  "Murata GRM31CR61A107MEA8: 20 %."),
        parameter("bias-loss", "", (1.0, 0.9, 1.1), variation(bulk, "bias_change"), "assumption",
                  "Murata's bias curves are typical and state no spread; 10 % of the loss is assumed."),
        parameter("storage-temperature", "", either_way(1.0), variation(bulk, "temperature_change"), "datasheet",
                  "Murata, X5R: within 15 % of the value at 25 degC from -55 to 85 degC, without bias. 1 means 15 % less at both ends "
                  "of the ambient range, -1 means 15 % more."),
        parameter("ageing", "", (1.0, 0.82, 1.0), [], "typical_curve",
                  "5 % per decade of hours: Murata's example for X5R (FAQ on ageing), and KEMET's limit for its own X5R parts. It runs "
                  "over 3.6 decades from the 24 h to which the tolerance refers to ten years, an assumed life."),
        parameter("test-condition", "", (1.0, 0.81, 1.0), [], "assumption",
                  "Marked value and bias curve hold at 0.5 Vrms and 120 Hz. The transfer moves the voltage once by some 0.3 V, like "
                  "0.1 Vrms, within some 50 us. Murata's charts without bias show 16 % less at 0.1 Vrms (220 uF part) and 3.6 % less at "
                  "10 kHz than at 100 Hz (both parts). How much of that remains at 3.3 V is not published."),
        parameter("esr", "ohm", (0.002, 0.001, 0.01), variation(bulk, "esr_ohm"), "typical_curve",
                  "Murata's charts of both parts: 1.0 and 1.4 mohm at 100 kHz, 1.7 and 3.2 mohm at 10 kHz, 10 mohm at 10 MHz.",
                  scale="log"),
        parameter("esl", "H", (5e-10, 4e-10, 1.5e-9), variation(bulk, "esl_h"), "assumption",
                  "Murata's impedance charts give 0.49 and 0.51 nH at 20 MHz, 0.42 and 0.45 nH at 100 MHz. The upper end allows for "
                  "the mounted height, which the extracted copper leaves out.", scale="log"),
        parameter("small-ceramics", "", (0.45, 0.23, 1.0), variation(SMALL_CERAMICS, "derating"), "assumption",
                  "Samsung's typical curve of the largest one, C22 (CL10A475KP8NNNC): 45 % left at 3.3 V. The lower end adds its "
                  "tolerance of 10 %, the X5R limit, ageing and the test condition. One value for all."),
        parameter("input-ceramics", "", assumed(ASSUMPTIONS["input_ceramic_bias_derating"]), variation(INPUT_CERAMICS, "derating"),
                  "assumption", ASSUMPTIONS["input_ceramic_bias_derating"].rationale)]


def converter_parameters() -> list[dict]:
    buck, winding = PARTS["LMR36510A"], PARTS["SRP7028A-220M"]["dc_resistance"]
    feedback, regulation = buck["feedback_voltage"], buck["output_regulation"]
    divider = 100 * (0.001 + PARTS["RT0402"]["temperature_coefficient"].max * LARGEST_DRIFT_K)
    stop, drop = buck["uvlo_falling"], buck["input_voltage"].min - buck["uvlo_rising"].max
    record = models.inspect("lmr36510a")["characterization"]
    rise, slope, zero = (record["assumptions"][name] for name in ("light_load_rise", "slope_compensation", "compensation_capacitance"))
    ramp = tuple(ampere_per_s / record["facts"]["switching_frequency"]["typ"] for ampere_per_s in fitted(slope))
    from_record = [recorded(name, "U2", value, record) for name, value in CONVERTER_RECORD.items()]
    # The derived `start-threshold` carries this one into the circuit.
    next(item for item in from_record if item["id"] == "buck-start")["targets"] = []
    return [
        *from_record,
        parameter("buck-reference", "V", published(feedback), device("U2", "reference"), "datasheet",
                  f"{feedback.source}. The output regulation of section 6.8 contains it: footnote 1 states it against the nominal "
                  "output, and sister parts with the same reference list 1.5 % both ways in forced PWM."),
        parameter("light-load-rise", "", (rise["nominal"], rise["low"], regulation.max - (feedback.max - feedback.typ)),
                  device("U2", "light_load_rise"), "datasheet",
                  f"{regulation.source}: up to 2.5 % above nominal in PFM, 1 % more than the reference allows. The other values are "
                  f"those of the converter model. {rise['rationale']}"),
        parameter("feedback-divider", "%", either_way(divider), variation(("R10",), "tolerance_pct"), "datasheet",
                  f"{PARTS['RT0402']['temperature_coefficient'].source}: 0.1 % and 25 ppm/K over 55 K, R10 and R11 in opposite "
                  "directions."),
        # The derived `buck-slope-set` carries it into the circuit.
        parameter("buck-ramp", "A", ramp, [], "calculation", "Range of the converter model, per clock period. " + slope["rationale"]),
        parameter("buck-zero", "F", fitted(zero), device("U2", "compensation_capacitance"), "calculation",
                  "Range of the converter model. " + zero["rationale"]),
        parameter("buck-shutdown", "V", (stop.typ, stop.min, stop.max + drop), device("U2", "uvlo_falling"), "calculation",
                  f"{stop.source}, stated for VCC. The input lies higher by the drop of the internal regulator, assumed to be up to "
                  f"{drop:.1f} V: the part has to start at 4.2 V (section 6.3) with a threshold of up to 4.0 V."),
        parameter("feedforward", "%", (0.0, -23.5, 26.5), variation(("C27",), "tolerance_pct"), "datasheet",
                  "Murata GRM155R71H822KA88: 10 %, and X7R: within 15 % of the value at 25 degC."),
        parameter("inductor", "%", either_way(20.0), variation(("L1",), "tolerance_pct"), "datasheet", winding.source),
        parameter("winding-at-25", "ohm", typical_to_maximum(winding), [], "datasheet", winding.source)]


def transfer_parameters() -> list[dict]:
    mux, monitor, regulator = (PARTS[name] for name in ("TPS2116", "TPS3808G01", "AP2112K-3.3"))
    delay, response = mux["switchover_time"], monitor["assert_delay"]
    blocking, response_to_reverse = mux["reverse_blocking_threshold"], 2e-6
    dropout, dropout_a = regulator["dropout_600ma"], 0.6
    release, volts = 0.017, regulator["output_voltage"].typ
    regulation = 0.015 + 0.01 * 0.52 + 0.001 * 0.6 + 100e-6 * LARGEST_DRIFT_K
    divider = 100 * (0.01 + PARTS["RC0402"]["temperature_coefficient"].max * LARGEST_DRIFT_K)
    return [
        parameter("monitor-threshold", "V", published(monitor["threshold"]), device("U7", "threshold"), "datasheet",
                  monitor["threshold"].source),
        parameter("monitor-divider", "%", either_way(divider), variation(("R12",), "tolerance_pct"), "datasheet",
                  f"{PARTS['RC0402']['temperature_coefficient'].source}: 1 % and 100 ppm/K over 55 K, R12 against R13 and R15."),
        parameter("monitor-delay", "s", (response.typ, 5e-6, response.typ * 2), device("U7", "assertion_delay"),
                  "assumption", f"{response.source}: no limit, and two typical values at 5 % overdrive, 20 us in table 6.6 and 9.9 us in "
                  "figure 6-5. Half of the smaller to twice the larger is assumed. The model shortens it at larger overdrive as in "
                  "the figure."),
        parameter("monitor-hysteresis", "", typical_to_maximum(monitor["hysteresis"]), device("U7", "hysteresis"), "datasheet",
                  monitor["hysteresis"].source),
        parameter("monitor-release", "s", published(monitor["release_delay"]), device("U7", "release_delay"), "datasheet",
                  monitor["release_delay"].source),
        parameter("priority-pull-up", "%", either_way(divider), variation(("R14",), "tolerance_pct"), "datasheet",
                  f"{PARTS['RC0402']['temperature_coefficient'].source}: 1 % and 100 ppm/K over 55 K."),
        parameter("priority-transistor", "V", published(PARTS["PMZ290UNE"]["threshold"]), device("Q3", "vto"), "datasheet",
                  PARTS["PMZ290UNE"]["threshold"].source),
        parameter("mux-delay", "", (1.0, 1.0, 2.0), [], "assumption",
                  f"{delay.source}: typical values only. Twice them is assumed, as in the transfer gate."),
        parameter("mux-resistance", "ohm", typical_to_maximum(mux["on_resistance"]), device("U3", "on_resistance"), "datasheet",
                  mux["on_resistance"].source),
        parameter("mux-priority", "V", published(mux["priority_reference"]), device("U3", "priority_reference"), "datasheet",
                  mux["priority_reference"].source),
        parameter("mux-release", "V", (release, release, 0.040), device("U3", "reverse_release"), "datasheet",
                  blocking.source + ", RCB release threshold: 17 mV typical, 40 mV maximum."),
        parameter("mux-blocking", "V", typical_to_maximum(blocking), device("U3", "reverse_blocking"), "datasheet", blocking.source),
        parameter("mux-response", "s", (response_to_reverse, response_to_reverse, 2 * response_to_reverse),
                  device("U3", "reverse_response"), "assumption",
                  f"{blocking.source}, RCB response time: 2 us typical, no limit. Twice that is assumed."),
        parameter("usb-regulator", "V", (volts, volts * (1 - regulation), volts * (1 + regulation)), device("U5", "output_voltage"),
                  "datasheet", f"{regulator['output_voltage'].source}: 1.5 % up to 30 mA at 25 degC, and on top 1 %/A over 0.52 A, "
                  "0.1 %/V over 0.6 V and the typical 100 ppm/K over 55 K."),
        parameter("usb-regulator-dropout", "ohm", (dropout.typ / dropout_a, dropout.typ / dropout_a, dropout.max / dropout_a),
                  device("U5", "dropout_resistance"), "datasheet", dropout.source + ", at 600 mA.")]


def supply_parameters() -> list[dict]:
    fuse, source = PARTS["0466.750NR"]["cold_resistance"], ASSUMPTIONS["accessory_source_resistance"]
    return [
        parameter("fuse", "ohm", (fuse.typ, 0.8 * fuse.typ, 1.2 * fuse.typ), device("F1", "cold_resistance"), "assumption",
                  f"{fuse.source}: typical value only. 20 % either way is assumed."),
        parameter("accessory-source", "ohm", (source.nominal, *sorted((source.low, source.high))),
                  [{"kind": "source_resistance_ohm", "id": "accessory"}], "assumption", source.rationale, scale="log"),
        parameter("usb-voltage", "", (1.0, 0.9, 1.05), [{"kind": "source_scale", "id": "usb"}], "assumption",
                  "4.5 to 5.25 V. The upper end is the limit of USB, the lower one is assumed for a weak port."),
        parameter("usb-source", "ohm", (0.25, 0.05, 0.5), [{"kind": "source_resistance_ohm", "id": "usb"}], "assumption",
                  "The Lab takes 0.25 ohm for a cable with its connectors. A fifth and twice of it are assumed.")]


def board_parameters(networks: list[dict]) -> list[dict]:
    extracted = {network["id"]: network["provenance"] for network in networks}

    def span(network: str, name: str) -> tuple[float, float, float]:
        return 1.0, extracted[network][name]["low"], extracted[network][name]["high"]

    bridge = PARTS["CP2102N"]["supply_current"]
    origin = ("Declared range of the extraction in copper.json, for direct current. It holds the 20 % that the fabricator states for "
              "the width of a track (PCBWay capabilities, row \"width tolerance\"). The low end belongs to the short paths between "
              "capacitors: the extraction counts a track up to the centre of its pad, and the pad itself shortens that path. One factor "
              "moves the whole network, so at the low end the long paths to the module and the multiplexer have less resistance than "
              "they can have.")
    return [
        parameter("feed-resistance", "", span("3v3", "resistance"), copper("3v3", "resistance"), "calculation", origin),
        parameter("feed-inductance", "", span("3v3", "inductance"), copper("3v3", "inductance"), "calculation",
                  "Declared range of the extraction in copper.json. An estimate, because the extraction had to open its limits for copper "
                  "beside the route."),
        parameter("buck-copper", "", span("buck-3v3", "resistance"), copper("buck-3v3", "resistance"), "calculation", origin),
        parameter("usb-copper", "", span("usb-3v3", "resistance"), copper("usb-3v3", "resistance"), "calculation",
                  "Declared range of the extraction in copper.json, for direct current, from the USB regulator to the multiplexer."),
        parameter("mcu-load", "", (1.0, 0.2, 1.0), [{"kind": "load_scale", "id": "mcu"}], "assumption",
                  "100 to 500 mA, the loads of the transfer gate; the board has not been measured."),
        parameter("bridge-load", "", (1.0, 1.0, bridge.max / bridge.typ), [{"kind": "load_scale", "id": "bridge"}], "assumption",
                  bridge.source),
        parameter("ambient", "degC", (25.0, -20.0, 80.0), [{"kind": "temperature_c"}], "assumption",
                  "Temperature range of the Lab. It moves the storage within its X5R limit, the copper and the winding.")]


def derived(name: str, unit: str, of: str, curve: list[list[float]], targets: list[dict], origin: str, **extra) -> dict:
    return {"id": name, "unit": unit, "of": of, "curve": curve, "targets": targets, "provenance": "calculation", "source": origin,
            **extra}


def ramp_values(clock: dict) -> list[dict]:
    """The slope compensation follows the clock, because it takes the same current off the peak limit in every period."""
    return [derived("buck-slope-set", "A/s", "buck-clock", [[hertz, hertz] for hertz in (clock["low"], clock["high"])],
                    device("U2", "slope_compensation"), "The ramp of one period at this clock.", times="buck-ramp")]


def derived_values(parameters: list[dict]) -> list[dict]:
    inputs = {item["id"]: item for item in parameters}
    highs = {name: item["high"] for name, item in inputs.items()}
    stop, highest_stop = inputs["buck-shutdown"], PARTS["LMR36510A"]["uvlo_falling"].max
    lower_arms = {"feedback-divider": ("R11",), "monitor-divider": ("R13", "R15")}
    typical_delays = {"switchover_delay_1v8": 17.7e-6, "switchover_delay": 6.2e-6, "switchover_delay_5v": 8e-6}
    return [
        *ramp_values(inputs["buck-clock"]),
        derived("start-threshold", "V", "buck-shutdown",
                [[stop["low"], 0.0], [highest_stop, 0.0], [stop["high"], stop["high"] - highest_stop]], device("U2", "uvlo_rising"),
                "Both thresholds belong to VCC. A drop of the internal regulator that raises the stop level raises the start level too.",
                plus="buck-start"),
        derived("storage-left", "", "ageing", [[0.82, 0.82], [1.0, 1.0]], variation(tuple(BULK_STORAGE), "derating"),
                "Ageing and test condition act independently.", times="test-condition"),
        *(derived(f"{divider}-lower", "%", divider, [[-highs[divider], highs[divider]], [highs[divider], -highs[divider]]],
                  variation(arms, "tolerance_pct"), "The error of a divider is largest when its arms move apart.")
          for divider, arms in lower_arms.items()),
        *(derived(name.replace("_", "-"), "s", "mux-delay", [[1.0, seconds], [2.0, 2 * seconds]], device("U3", name),
                  PARTS["TPS2116"]["switchover_time"].source + ", at 1.8, 3.3 and 5 V.")
          for name, seconds in typical_delays.items()),
        derived("winding", "ohm", "ambient", [[-20.0, 0.8266], [80.0, 1.2120]], variation(("L1",), "esr_ohm"),
                "Annealed copper, 3.93e-3 per K at 20 degC, relative to 25 degC (NBS Handbook 100, 1966, section 1.2).",
                times="winding-at-25")]


def transfer_bench() -> dict:
    """The accessory supply vanishes while USB is present and the MCU draws 500 mA at its own pad."""
    bench = power_bench("transfer", [*accessory_startup(ACCESSORY_V), [LOSS_S, ACCESSORY_V], [LOSS_S + 1e-6, 0.0], [STOP_S, 0.0]],
                        [[0.0, 0.0], [0.002, 5.0], [STOP_S, 5.0]])
    mcu = {"ref": "U1", "pad": "3"}
    loads = [load for load in bench["loads"] if load["net"] != "3V3"]
    loads += [{"id": "mcu", "net": "3V3", "at": mcu, "current": {"kind": "dc", "value": MCU_A, "knee_v": 1.8}},
              {"id": "bridge", "net": "3V3", "current": {
                  "kind": "dc", "value": PARTS["CP2102N"]["supply_current"].typ, "knee_v": 1.8}}]
    variations = {ref: storage(ref) for ref in BULK_STORAGE}
    variations |= {ref: {"derating": 0.45} for ref in SMALL_CERAMICS} | {ref: {"derating": 0.6} for ref in INPUT_CERAMICS}
    variations["L1"] = {"esr_ohm": PARTS["SRP7028A-220M"]["dc_resistance"].typ}
    typical = {"id": "typical", "temperature_c": 25.0, "variations": variations}
    limits = PARTS["ESP32-MINI-1"]["supply_voltage"]
    window = {"requirement": "supply", "probe": "rail", "start": LOSS_S - 0.005}
    return bench | {
        "duration_s": STOP_S, "loads": loads, "solver": {"record_from_s": LOSS_S - 0.01},
        "probes": [{"id": "rail", "kind": "voltage", "net": "3V3", "at": mcu},
                   {"id": "from-usb", "kind": "device_current", "ref": "U3", "observable": "secondary"}],
        "corners": [typical, typical | {"id": "recovering", "parameters": {"U2": RECOVERING_LIMIT}}],
        "assertions": [
            {"id": "rail-lowest", "metric": "min", "minimum": limits.min, **window},
            {"id": "rail-highest", "metric": "max", "maximum": limits.max, **window},
            {**window, "id": "usb-carries-load", "requirement": "usb-takeover", "probe": "from-usb",
             "metric": "last", "minimum": USB_TAKEOVER_MIN_A}]}


def transfer_studies(networks: list[dict]) -> list[dict]:
    """Use the same ranges with and without a full-period restriction on the converter model, and with a current limit that recovers.

    After the unrestricted failure, before running the second study, we required at least 1 A to remain after
    subtracting a full clock period of slope compensation from the peak limit. TI's current rating, discussion
    of current limiting and typical dropout curves motivated this check (SNVSBD7B, sections 6.3 and 7.3.3,
    figures 8-10 and 8-11). A pulse can be shorter than a period. The rule neither predicts actual dropout
    nor determines which combinations are physically possible.

    The model's limit never gets back what the slope compensation takes off it. TI's simulation model gives it back, so the
    third study repeats the first one with a converter that does the same.
    """
    parameters = [*storage_parameters(), *converter_parameters(), *transfer_parameters(), *supply_parameters(),
                  *board_parameters(networks)]
    every_range = {
        "id": "every-range", "bench": "transfer", "corner": "typical", "parameters": parameters,
        "derived": derived_values(parameters),
        "correlations": [{"id": "buck-limits", "together": ["buck-peak-limit", "buck-valley-limit"],
                          "reason": "Limits of one die. The model refuses a valley limit that reaches the peak limit, and the ends "
                                    "of the two ranges meet at 1.6 A."}],
        "one_at_a_time": {}, "extremes": {"max_runs": 128}, "search": {"max_runs": 2000}}
    full_period_limit = {"lower": "buck-ramp", "upper": "buck-peak-limit", "gap": RATED_OUTPUT_A}
    return [every_range, every_range | {"id": "rated-converter", "orderings": [full_period_limit]},
            every_range | {"id": "recovering-limit", "corner": "recovering"}]


def load_design() -> dict:
    networks = json.loads(COPPER.read_text())
    design = core_design(MODELS)
    design["name"] = "garage-simulation-joint"
    supply_limits = PARTS["ESP32-MINI-1"]["supply_voltage"]
    spec = design["simulation_spec"] | {
        "testbenches": [transfer_bench()], "interconnect": networks, "studies": transfer_studies(networks),
        "requirements": {
            "supply": (f"ESP32 supply of {supply_limits.min:.1f} to {supply_limits.max:.1f} V at the module's own pad "
                       f"while the board changes to USB. Source: {supply_limits.source}."),
            "usb-takeover": (f"Assumed minimum of {USB_TAKEOVER_MIN_A * 1000:g} mA from USB at the end of the run "
                             "to confirm takeover; not a USB specification."),
        },
        "assumed_requirements": ["usb-takeover"],
    }
    design["simulation_spec"] = SimulationSpec.model_validate(spec).model_dump(exclude_none=True)
    return design


if __name__ == "__main__":
    print(json.dumps(load_design(), indent=2))
