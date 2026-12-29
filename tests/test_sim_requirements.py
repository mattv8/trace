import pytest
from pydantic import ValidationError

from tracecad.sim.contracts import SimulationSpec


def test_assumed_requirements_are_optional_and_refer_to_unique_requirements():
    spec = {"version": 1, "ground": "GND", "requirements": {"limit": "provisional"}}
    assert "assumed_requirements" not in SimulationSpec.model_validate(spec).model_dump(exclude_none=True)
    assert SimulationSpec.model_validate({**spec, "assumed_requirements": ["limit"]}).assumed_requirements == ["limit"]
    for invalid in (["missing"], ["limit", "limit"]):
        with pytest.raises(ValidationError):
            SimulationSpec.model_validate({**spec, "assumed_requirements": invalid})
