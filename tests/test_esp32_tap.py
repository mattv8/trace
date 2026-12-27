import pytest

from tracecad.esp32.tap import decode
from tracecad.evidence import Intervention
from tracecad.pintrace import Circuit, ResetEvent

METHOD = "emulated-peripheral"
# The initial block gives all 40 pads at time zero (the decoder refuses a tap without them); 25 and 26 are requested.
_INITIAL = [f"P 0 {gpio} X N none c" for gpio in range(40)]
_INITIAL[25] = "P 0 25 Z N gpio c"
_INITIAL[26] = "P 0 26 L D none c"
_HEAD = "\n".join(["trace-tap 1", *_INITIAL, ""])
BASE = _HEAD + "R 0 f 1 1\n"


def run(text, **kwargs):
    return decode(text, pins=[25, 26], duration_ns=100, method=METHOD, **kwargs)


@pytest.mark.parametrize(("line", "reason", "attribute"), [
    ("R 1 1 3 3\n", "resets", "resets"),
    ("U 1 rmt 0 0\n", "unmodelled records", "unmodelled"),
])
def test_record_count_bound(line, reason, attribute):
    result = run(BASE + line * 1024)
    assert len(getattr(result.trace if attribute == "resets" else result, attribute)) == 1024
    with pytest.raises(ValueError, match=rf"line 1067: more than 1024 {reason}"):
        run(BASE + line * 1025)


def test_scripted_trace():
    result = run(
        BASE + "P 1 30 H U sig1 p\nW 2 25 out_sel\nW 3 25 pin\n"
        "P 4 25 H U sig1 p\nP 5 25 X D input-only c\n"
        "R 6 a 3 1\nR 7 f 99 3\nU 8 rmt 10 ffffffff\n",
        injected=[(6, "test")],
    )
    assert result.trace.model_dump(by_alias=True) == {
        "schema": "trace.pin-trace/1", "time_base": "virtual_ns",
        "producer": {"backend": "qemu-esp32", "method": METHOD},
        "duration_ns": 100, "pins": [25, 26],
        "initial": {"25": {"drive": "hiz", "pull": "none"},
                    "26": {"drive": "low", "pull": "down"}},
        "events": [
            {"t_ns": 4, "gpio": 25, "drive": "high", "pull": "up",
             "source": "sig1", "timed_by": "peripheral"},
            {"t_ns": 5, "gpio": 25, "drive": "unknown", "pull": "down",
             "source": "input-only", "timed_by": "cpu"},
        ],
        "resets": [{"t_ns": 6, "cause": "POWERON", "scope": "mask-a", "injected_by": "test"},
                   {"t_ns": 7, "cause": "UNKNOWN_99", "scope": "power-on", "injected_by": "firmware"}],
        "audits": {"25": {"register_writes": 2}, "26": {"register_writes": 0}},
        "interventions": [], "circuit": None, "limitations": [],
    }
    assert [item.model_dump() for item in result.unmodelled] == [
        {"t_ns": 8, "block": "rmt", "offset": 16, "value": 0xFFFFFFFF}
    ]
    assert not result.truncated


def test_truncated_tail_is_dropped():
    result = run(BASE + "P 1 25 H N gpio p\nP 2 25")
    assert result.truncated
    assert len(result.trace.events) == 1
    assert result.trace.limitations == ["tap truncated at end of run"]


def test_unmatched_injection_rejected():
    with pytest.raises(ValueError, match="injected"):
        run(BASE, injected=[(9, "test")])


def test_injection_count_bound():
    with pytest.raises(ValueError, match="line 1: more than 1024 injected resets"):
        run(BASE, injected=[(time, "test") for time in range(1025)])


def test_intervention_count_bound():
    item = Intervention(id="test", kind="environment", description="test")
    with pytest.raises(ValueError, match="line 1: more than 64 interventions"):
        run(BASE, interventions=[item] * 65)


@pytest.fixture
def circuit():
    return Circuit(design_sha256="a" * 64, settings={}, corner="nominal")


def test_circuit_injection_with_metadata(circuit):
    trace = run(BASE + "R 1 1 15 15\n", injected=[(1, "circuit")], circuit=circuit).trace
    assert trace.resets[0].injected_by == "circuit"
    assert trace.resets[0].cause == "BROWNOUT"
    assert trace.circuit == circuit


def test_circuit_injection_requires_metadata():
    with pytest.raises(ValueError, match="circuit"):
        run(BASE + "R 1 1 15 15\n", injected=[(1, "circuit")])


def test_circuit_metadata_without_injection(circuit):
    assert run(BASE, circuit=circuit).trace.circuit == circuit


@pytest.mark.parametrize(("line", "reason"), [
    ("Q 1", "record"),
    ("P 1 25 H N gpio", "field"),
    ("P abc 25 H N gpio c", "number"),
    ("P -1 25 H N gpio c", "number"),
    ("P 101 25 H N gpio c", "duration"),
    ("P 1 40 H N gpio c", "GPIO"),
    ("P 1 25 H N bad! c", "token"),
    ("P 1 25 Y N gpio c", "drive"),
    ("P 1 25 H Q gpio c", "pull"),
    ("P 1 25 H N gpio x", "tim"),
    ("W 1 25 other", "register"),
    ("R 1 0x1 1 1", "hex"),
    ("U 1 rmt 100000000 1", "range"),
])
def test_malformed_lines_report_line(line, reason):
    with pytest.raises(ValueError, match=rf"line 43.*{reason}"):
        run(BASE + line + "\n")


def test_timestamp_order():
    with pytest.raises(ValueError, match="line 44.*timestamp"):
        run(BASE + "W 2 25 out\nW 1 25 out\n")


def test_missing_initial():
    with pytest.raises(ValueError, match="initial"):
        run("trace-tap 1\nP 0 25 H N gpio c\n")


def test_bad_header():
    with pytest.raises(ValueError, match="line 1"):
        run("trace-tap 2\n")


def test_event_limit():
    with pytest.raises(ValueError, match="line 10043.*10000"):
        run(BASE + "P 1 25 H N gpio p\n" * 10001)


def test_ignored_records_still_validate():
    with pytest.raises(ValueError, match="line 43.*drive"):
        run(BASE + "P 1 30 bad N gpio c\n")


def test_no_terminating_header_is_invalid():
    with pytest.raises(ValueError, match="line 1"):
        run("trace-tap 1")


def test_duplicate_requested_initial_is_error():
    with pytest.raises(ValueError, match="line 3: duplicate initial state for GPIO 25"):
        run("trace-tap 1\nP 0 25 Z N gpio c\nP 0 25 H N gpio c\n")


@pytest.mark.parametrize("record", ["R 0 1 3 3", "W 0 25 out"])
def test_zero_time_pin_after_initial_block_is_event(record):
    trace = run(BASE + record + "\nP 0 25 H N gpio c\n").trace
    assert trace.initial["25"].drive == "hiz"
    assert len(trace.events) == 1
    assert (trace.events[0].t_ns, trace.events[0].drive) == (0, "high")


def test_repeated_unrequested_pin_ends_initial_block():
    text = "trace-tap 1\nP 0 30 Z N gpio c\nP 0 30 H N gpio c\n"
    with pytest.raises(ValueError, match="line 3: repeated pad in the initial block"):
        run(text)


@pytest.mark.parametrize(("mask", "scope"), [
    ("f", "power-on"), ("7", "digital"), ("1", "pro-cpu"), ("2", "app-cpu"),
    ("3", "cpus"), ("a", "mask-a"), ("8", "mask-8"),
])
def test_reset_scope_comes_from_mask(mask, scope):
    assert run(BASE + f"R 1 {mask} 1 1\n").trace.resets[0].scope == scope


def test_cause_comes_from_pro_cpu_only_when_its_bit_is_set():
    resets = run(BASE + "R 1 2 3 12\nR 2 1 3 12\n").trace.resets
    assert [(reset.cause, reset.scope) for reset in resets] == [("SW_CPU", "app-cpu"), ("SW", "pro-cpu")]


def test_real_boot_records_decode_to_one_app_cpu_reset():
    pads = [f"P 0 {gpio} X N none c" for gpio in range(40)]
    pads[25] = "P 0 25 X N iomux0 c"
    pads[26] = "P 0 26 L D none c"
    pads[27] = "P 0 27 X X iomux0 c"
    pads[32] = "P 0 32 X N iomux0 c"
    text = "\n".join(["trace-tap 1", *pads, "R 0 f 1 1", "R 363811176 2 1 12", "W 702071936 25 out", ""])
    result = decode(text, pins=[25, 26, 27, 32], duration_ns=800_000_000, method=METHOD)
    assert result.trace.resets == [
        ResetEvent(t_ns=363811176, cause="SW_CPU", scope="app-cpu", injected_by="firmware")]
    assert result.first_writes == {"25": 702071936}
    assert result.trace.audits["25"].register_writes == 1


def test_first_write_per_pad_is_the_earliest_one():
    assert run(BASE + "W 5 25 pin\nW 7 25 out\n").first_writes == {"25": 5}


@pytest.mark.parametrize("gpio", [1, 3, *range(5, 12), *range(16, 20), *range(21, 24)])
def test_hold_clear_is_audited_but_not_a_configuring_write(gpio):
    result = decode(BASE + f"W 1 {gpio} hold-clear\nW 3 {gpio} rtcio\n",
                    pins=[gpio], duration_ns=100, method=METHOD)
    assert result.trace.audits[str(gpio)].register_writes == 2
    assert result.first_writes == {str(gpio): 3}


def test_hold_clear_alone_still_makes_a_pad_touched():
    from tracecad.pintrace import untouched

    result = decode(BASE + "W 1 21 hold-clear\n", pins=[21], duration_ns=100, method=METHOD)
    assert result.first_writes == {}
    assert not untouched(result.trace, 21)


def test_hold_clear_inside_fault_pair_remains_in_fault_writes():
    result = decode(BASE + "F 1 0 begin\nW 1 18 hold-clear\nF 1 0 end\n",
                    pins=[18], duration_ns=100, method=METHOD)
    assert result.faults[0].writes[0].field == "hold-clear"
    assert result.trace.audits["18"].register_writes == 1


@pytest.mark.parametrize("gpio", [0, 2, 4, *range(12, 16), 20, *range(24, 40)])
def test_hold_clear_rejects_unmapped_gpio(gpio):
    with pytest.raises(ValueError, match="register"):
        run(BASE + f"W 1 {gpio} hold-clear\n")


def test_write_inside_fault_pair_is_recorded_as_a_first_write():
    assert run(BASE + "F 1 0 begin\nW 1 25 out\nF 1 0 end\n").first_writes == {"25": 1}


def test_unrequested_pin_write_is_not_recorded():
    assert run(BASE + "W 1 30 out\nW 2 26 out\n").first_writes == {"26": 2}


def test_truncated_tap_without_power_on_returns_a_truncated_decode():
    result = run(_HEAD + "R 0 f 1")
    assert result.truncated and result.dropped_tail == "R 0 f 1"
    assert result.trace.limitations == ["tap truncated at end of run"]
    assert result.trace.resets == []


def test_truncated_tap_whose_complete_line_ends_the_block_is_not_an_error():
    result = run(_HEAD + "P 1 25 H N gpio c\nP 2 2")
    assert result.truncated and result.dropped_tail == "P 2 2"
    assert [(event.t_ns, event.drive) for event in result.trace.events] == [(1, "high")]


def test_missing_power_on_record_is_error():
    with pytest.raises(ValueError, match="line 42.*power-on"):
        run(_HEAD + "P 1 25 H N gpio c\n")


def test_power_on_record_elsewhere_is_error():
    with pytest.raises(ValueError, match="line 43.*power-on"):
        run(BASE + "R 0 f 1 1\n")


def test_power_on_record_with_other_mask_is_missing():
    with pytest.raises(ValueError, match="line 42.*power-on"):
        run(_HEAD + "R 0 1 3 3\n")


def test_fault_at_zero_directly_after_block_is_missing_power_on():
    with pytest.raises(ValueError, match="line 42.*power-on"):
        run(_HEAD + "F 0 0 begin\nF 0 0 end\nP 0 26 L N gpio c\n")


def test_digital_reset_inside_fault_pair_keeps_scope_and_mask():
    result = run(BASE + "F 1 0 begin\nR 1 7 3 3\nF 1 0 end\n", injected=[(1, "test")])
    assert result.trace.resets[0].scope == "digital"
    assert result.trace.resets[0].injected_by == "test"
    assert [reset.model_dump() for reset in result.faults[0].resets] == [
        {"mask": 7, "pro_cause": "SW", "app_cause": "SW"}]


@pytest.mark.parametrize("tail", ["U 1 rmt 10 ff", "W 1 25 out"])
def test_unterminated_record_is_preserved_as_tail(tail):
    result = run(BASE + tail)
    assert result.truncated
    assert result.dropped_tail == tail
    assert result.unmodelled == []
    assert result.trace.audits["25"].register_writes == 0


def test_complete_tap_has_empty_dropped_tail():
    assert run(BASE).dropped_tail == ""


def test_existing_tap_has_no_fault_marks():
    assert run(BASE + "P 1 25 H N gpio c\n").faults == []


def test_fault_pair_tracks_ordered_observed_events_resets_and_writes():
    result = run(
        BASE + "P 1 25 H N gpio c\nP 1 30 H N gpio c\n"
        "F 2 3 begin\nW 2 30 rmt\nW 2 25 out\nP 2 30 L N gpio c\n"
        "P 2 25 L N gpio c\nR 2 a 3 3\nU 2 rmt 0 1\nF 2 3 end\n"
        "P 2 26 H N gpio c\n"
    )
    assert [mark.model_dump() for mark in result.faults] == [{
        "index": 3, "t_ns": 2, "events_before": 1, "events_inside": 1,
        "resets": [{"mask": 10, "pro_cause": "SW", "app_cause": "SW"}],
        # Each write names the matrix source its pad had when it was made: the pads' `gpio` sources here.
        "writes": [{"gpio": 30, "field": "rmt", "source": "gpio"}, {"gpio": 25, "field": "out", "source": "gpio"}],
    }]
    assert result.trace.resets[0].injected_by == "test"
    assert len(result.trace.events) == 3
    assert result.trace.audits["25"].register_writes == 1


def test_empty_and_multiple_fault_pairs_in_tap_order():
    result = run(BASE + "F 1 7 begin\nF 1 7 end\nF 2 0 begin\nF 2 0 end\n")
    assert [(mark.index, mark.t_ns, mark.events_before, mark.events_inside, mark.resets_inside, mark.writes)
            for mark in result.faults] == [(7, 1, 0, 0, 0, []), (0, 2, 0, 0, 0, [])]


@pytest.mark.parametrize(("records", "line"), [
    ("F 1 0 end\n", 43),
    ("F 1 0 begin\nF 1 1 begin\n", 44),
    ("F 1 0 begin\nF 1 1 end\n", 44),
    ("F 1 0 begin\nF 2 0 end\n", 44),
    ("F 1 0 begin\nW 2 25 out\n", 44),
    ("F 1 0 begin\nF 1 0 end\nF 2 0 begin\n", 45),
    ("F 1 0 begin\n", 43),
    ("F 1 8 begin\n", 43),
    ("F 1 00 begin\n", 43),
    ("F 1 0 START\n", 43),
    ("F 1 0 begin\nQ 1\n", 44),
])
def test_fault_pair_violations_report_line(records, line):
    with pytest.raises(ValueError, match=rf"line {line}(?:\D|$)"):
        run(BASE + records)


def test_truncated_fault_pair_is_not_reported():
    result = run(BASE + "F 1 0 begin\nW 1 25 rmt\nP 1 25 H N gpio")
    assert result.truncated and result.faults == []
    assert result.trace.audits["25"].register_writes == 1


def test_truncated_fault_pair_keeps_earlier_completed_pair():
    result = run(BASE + "F 1 0 begin\nF 1 0 end\nF 2 1 begin\nP 2 25 H N gpio")
    assert result.truncated
    assert [mark.index for mark in result.faults] == [0]


def test_rmt_write_counts_like_other_configuring_writes():
    result = run(BASE + "W 1 25 rmt\n")
    assert result.trace.audits["25"].register_writes == 1
    assert result.faults == []


def test_unknown_register_inside_fault_is_rejected():
    with pytest.raises(ValueError, match="line 44.*register"):
        run(BASE + "F 1 0 begin\nW 1 25 unknown\nF 1 0 end\n")


@pytest.mark.parametrize(("count", "valid"), [(64, True), (65, False)])
def test_fault_write_limit(count, valid):
    text = BASE + "F 1 0 begin\n" + "W 1 30 rmt\n" * count + "F 1 0 end\n"
    if valid:
        assert len(run(text).faults[0].writes) == count
    else:
        with pytest.raises(ValueError, match="line 108"):
            run(text)


def test_fault_reset_accepts_test_injection_and_rejects_circuit_origin(circuit):
    text = BASE + "F 1 0 begin\nR 1 1 3 3\nF 1 0 end\n"
    assert run(text, injected=[(1, "test")]).trace.resets[0].injected_by == "test"
    with pytest.raises(ValueError, match="line 44"):
        run(text, injected=[(1, "circuit")], circuit=circuit)


def test_same_timestamp_pad_events_are_sliced_by_position():
    result = run(BASE + "P 2 25 H N gpio p\nF 2 0 begin\nP 2 25 L N gpio c\nF 2 0 end\nP 2 26 H N gpio c\n")
    mark = result.faults[0]
    assert (mark.events_before, mark.events_inside) == (1, 1)
    assert [(event.t_ns, event.gpio, event.drive) for event in result.trace.events] == [
        (2, 25, "high"), (2, 25, "low"), (2, 26, "high")]


def test_timing_tag_of_pad_event_inside_pair_is_kept():
    result = run(BASE + "F 1 0 begin\nP 1 25 H U sig1 p\nP 1 26 L D gpio c\nF 1 0 end\n")
    assert [(event.gpio, event.timed_by) for event in result.trace.events] == [(25, "peripheral"), (26, "cpu")]
    assert result.faults[0].events_inside == 2


def test_unmodelled_write_inside_pair_stays_in_global_list():
    result = run(BASE + "F 1 0 begin\nU 1 rmt 10 ff\nF 1 0 end\n")
    assert [(item.t_ns, item.block, item.offset, item.value) for item in result.unmodelled] == [
        (1, "rmt", 16, 255)]
    assert result.faults[0].events_inside == 0 and result.faults[0].writes == []


def test_reset_inside_and_outside_pair_at_same_timestamp_are_distinct():
    result = run(BASE + "F 1 0 begin\nR 1 1 3 3\nF 1 0 end\nR 1 1 3 3\n")
    assert [reset.injected_by for reset in result.trace.resets] == ["test", "firmware"]
    assert len(result.faults[0].resets) == 1
    assert result.faults[0].resets_inside == 1


def test_fault_reset_record_decodes_both_cpu_causes():
    result = run(BASE + "F 1 0 begin\nR 1 1f 1 15\nR 1 0 1 99\nF 1 0 end\n", injected=[(1, "test")])
    assert [(reset.mask, reset.pro_cause, reset.app_cause) for reset in result.faults[0].resets] == [
        (31, "POWERON", "BROWNOUT"), (0, "POWERON", "UNKNOWN_99")]


def test_eight_completed_marks_are_accepted_in_order():
    text = BASE + "".join(f"F 1 {index} begin\nF 1 {index} end\n" for index in range(8))
    assert [mark.index for mark in run(text).faults] == list(range(8))


@pytest.mark.parametrize("count", [10000, 10001])
def test_event_limit_inside_fault_pair(count):
    text = BASE + "F 1 0 begin\n" + "P 1 25 H N gpio p\n" * count + "F 1 0 end\n"
    if count == 10000:
        assert run(text).faults[0].events_inside == 10000
    else:
        with pytest.raises(ValueError, match="line 10044.*10000"):
            run(text)


def test_unknown_pull_is_accepted_in_initial_state_and_event():
    pads = list(_INITIAL)
    pads[25], pads[26] = "P 0 25 Z X gpio c", "P 0 26 L N gpio c"
    result = run("\n".join(["trace-tap 1", *pads, "R 0 f 1 1", "P 1 25 H X sig1 p", ""]))
    assert result.trace.initial["25"].pull == "unknown"
    assert result.trace.events[0].pull == "unknown"


@pytest.mark.parametrize("letter", ["Q", "x", "0", "Y", "?"])
def test_pull_letters_outside_the_vocabulary_are_rejected(letter):
    with pytest.raises(ValueError, match="pull"):
        run(BASE + f"P 1 25 H {letter} gpio p\n")


@pytest.mark.parametrize("source", ["unset", "pkg"])
def test_unset_and_pkg_sources_decode(source):
    result = run(BASE + f"P 1 25 H N {source} p\n")
    assert result.trace.events[0].source == source


def test_reset_pad_provenance_accepts_initial_and_ordered_digital_release():
    pads = list(_INITIAL)
    pads[25] = "P 0 25 Z N reset-pad c"
    result = run("\n".join(["trace-tap 1", *pads, "R 0 f 1 1",
                            "R 1 7 8 8", "P 1 25 Z N reset-pad c", ""]))
    assert result.trace.events[0].source == "reset-pad"


def test_custom_sequence_and_reset_pad_are_independent():
    text = BASE + "R 1 7 8 8\nP 1 18 Z N reset-pad c\nP 2 25 H N gpio c\nP 3 18 H N gpio c\n"
    result = decode(text, pins=[18, 25, 26], duration_ns=100, method=METHOD, sequence_pads=(18,))
    assert [item for item in result.sequence if item.startswith("P")] == ["P18 hiz", "P18 high"]


@pytest.mark.parametrize("gpio", [*range(20), *range(21, 24), *range(25, 28), 32, 33])
def test_new_reset_pad_is_valid_even_when_not_a_sequence_pad(gpio):
    pads = list(_INITIAL)
    pads[gpio] = f"P 0 {gpio} Z N reset-pad c"
    text = "\n".join(["trace-tap 1", *pads, "R 0 f 1 1",
                      "R 1 7 8 8", f"P 1 {gpio} Z N reset-pad c", ""])
    result = decode(text, pins=[gpio], duration_ns=100, method=METHOD, sequence_pads=())
    assert result.trace.events[0].source == "reset-pad"
    assert not any(item.startswith("P") for item in result.sequence)


@pytest.mark.parametrize("gpio", [20, 24, *range(28, 32), *range(34, 40)])
@pytest.mark.parametrize("initial", [True, False])
def test_reset_pad_rejects_unowned_gpio(gpio, initial):
    pads = list(_INITIAL)
    if initial:
        pads[gpio] = f"P 0 {gpio} Z N reset-pad c"
    tail = "" if initial else f"R 1 7 8 8\nP 1 {gpio} Z N reset-pad c\n"
    with pytest.raises(ValueError, match="reset-pad"):
        decode("\n".join(["trace-tap 1", *pads, "R 0 f 1 1", tail]),
               pins=[gpio], duration_ns=100, method=METHOD, sequence_pads=())


@pytest.mark.parametrize("records", [
    "P 1 25 Z N reset-pad c\n",
    "P 1 25 Z N reset-pad c\nR 1 7 8 8\n",
    "R 1 1 8 8\nP 1 25 Z N reset-pad c\n",
    "R 1 7 8 12\nP 1 25 Z N reset-pad c\n",
    "R 1 7 8 8\nP 2 25 Z N reset-pad c\n",
    "R 1 7 8 8\nW 1 25 out\nP 1 25 Z N reset-pad c\n",
    "R 1 7 8 8\nP 1 25 H N reset-pad c\n",
    "R 1 7 8 8\nP 1 25 Z U reset-pad c\n",
    "R 1 7 8 8\nP 1 25 Z N reset-pad p\n",
    "R 1 7 8 8\nP 1 20 Z N reset-pad c\n",
    "R 1 7 8 8\nP 1 25 Z N reset-pad c\nP 1 25 Z N reset-pad c\n",
    "R 1 7 8 8\nP 1 25 H N gpio c\nP 1 25 Z N reset-pad c\n",
])
def test_reset_pad_rejects_unproven_provenance(records):
    with pytest.raises(ValueError, match="reset-pad"):
        run(BASE + records)


def test_different_cpu_only_reset_causes_remain_valid():
    result = run(BASE + "R 1 1 12 8\n")
    assert result.trace.resets[0].cause == "SW_CPU"


# The window is half-open: no record is stamped at or after the bound, and the bound is at least 1 ns.

def test_a_record_stamped_at_the_bound_is_refused():
    with pytest.raises(ValueError, match="line 43.*duration"):
        run(BASE + "P 100 25 H N gpio p\n")


def test_a_record_one_nanosecond_before_the_bound_is_kept():
    assert run(BASE + "P 99 25 H N gpio p\n").trace.events[0].t_ns == 99


@pytest.mark.parametrize("duration", [0, -1])
def test_a_bound_below_one_nanosecond_is_refused(duration):
    with pytest.raises(ValueError, match="duration"):
        decode(BASE, pins=[25, 26], duration_ns=duration, method=METHOD)
