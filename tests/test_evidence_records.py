import pytest
from pydantic import ValidationError

from tracecad.engine import Evidence


@pytest.mark.parametrize("needs", ["measurement", "vendor", "owner", "review", "design", "software"])
def test_disposition_accepts_each_kind(needs):
    record = Evidence.model_validate({
        "id": "review", "category": "task", "text": "Review", "status": "open",
        "disposition": {"needs": needs, "responsible": "Alice", "action": "Check"},
    })
    assert record.disposition.needs == needs


@pytest.mark.parametrize("changes", [
    {"responsible": ""}, {"action": "   "}, {"responsible": "x" * 81}, {"action": "x" * 241},
    {"action": "two\nlines"}, {"responsible": "two\nlines"}, {"responsible": "a\tb"},
    {"needs": "other"}, {"extra": "value"},
])
def test_disposition_refuses_invalid_values(changes):
    disposition = {"needs": "review", "responsible": "Alice", "action": "Check", **changes}
    with pytest.raises(ValidationError):
        Evidence.model_validate({
            "id": "review", "category": "task", "text": "Review", "status": "open", "disposition": disposition,
        })


def test_disposition_requires_every_field():
    with pytest.raises(ValidationError):
        Evidence.model_validate({
            "id": "review", "category": "task", "text": "Review", "status": "open",
            "disposition": {"needs": "review", "responsible": "Alice"},
        })


def test_open_record_accepts_a_disposition():
    record = Evidence.model_validate({
        "id": "review", "category": "task", "text": "Review", "status": "open",
        "disposition": {"needs": "review", "responsible": " Alice ", "action": " Check "},
    })
    assert record.disposition.responsible == "Alice"
    assert record.disposition.action == "Check"


def test_disposition_accepts_text_at_both_length_limits():
    record = Evidence.model_validate({
        "id": "review", "category": "task", "text": "Review", "status": "open",
        "disposition": {"needs": "review", "responsible": "x" * 80, "action": "y" * 240},
    })
    assert len(record.disposition.responsible) == 80
    assert len(record.disposition.action) == 240


def test_disposition_round_trips_through_store(tmp_path):
    from tracecad.cli import example
    from tracecad.store import Store

    design = example("led-circuit")
    disposition = {"needs": "vendor", "responsible": "Maker", "action": "Confirm dimensions"}
    design["evidence"] = [{"id": "package", "category": "question", "text": "Dimensions?",
                           "status": "open", "disposition": disposition}]
    store = Store(tmp_path)
    saved = store.save(design, None)
    assert saved["design"]["evidence"][0]["disposition"] == disposition
    assert store.inspect("led-circuit")["design"]["evidence"][0]["disposition"] == disposition


def test_resolved_record_rejects_a_disposition():
    with pytest.raises(ValidationError, match="only an open entry"):
        Evidence.model_validate({
            "id": "review", "category": "task", "text": "Review", "status": "resolved", "source": "report",
            "disposition": {"needs": "review", "responsible": "Alice", "action": "Check"},
        })
