"""Sourced pin roles and conservative, library-independent connectivity checks."""

from collections import defaultdict
from typing import Annotated, Literal, get_args

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
    model_validator,
)

from .links import source_url

PinElectricalRole = Literal["input", "output", "bidirectional", "tri_state", "passive", "free", "unspecified", "power_in", "power_out", "open_collector", "open_emitter", "no_connect"]
VALID_ROLES = frozenset(get_args(PinElectricalRole))
PinNumber = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_.-]{1,12}$")]


class PinRoleSpec(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    role: PinElectricalRole
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=64)] | None = None
    enable_pin: PinNumber | None = None
    active_level: Literal["high", "low"] | None = None
    driver_group: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=64)] | None = None

    @model_validator(mode="after")
    def validate_role_options(self):
        if (self.enable_pin is None) != (self.active_level is None):
            raise ValueError("enable_pin and active_level must be specified together")
        if self.enable_pin is not None and self.role not in {"output", "tri_state"}:
            raise ValueError("enable is only supported for output or tri_state pins")
        if self.driver_group is not None and self.role != "power_out":
            raise ValueError("driver_group is only supported for power_out pins")
        return self


class PinRoles(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    source: str = Field(max_length=1024)
    library_symbol: Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_.-]{1,64}:[A-Za-z0-9_.+-]{1,128}$")] | None = None
    library_version: Annotated[str, StringConstraints(pattern=r"^[0-9]{1,4}\.[0-9]{1,4}\.[0-9]{1,4}$")] | None = None
    pins: dict[PinNumber, PinRoleSpec] = Field(min_length=1, max_length=256)

    @field_validator("source")
    @classmethod
    def validate_source(cls, value):
        return source_url(value)


def _state(component, spec, power_nets, ground):
    role = spec["role"]
    if role not in {"output", "tri_state", "power_out"}:
        return role
    pins = component.get("pins") or {}
    roles = (component.get("pin_roles") or {}).get("pins") or {}
    supplies = [pins.get(pin, "") for pin, item in roles.items() if item["role"] == "power_in"]
    if supplies and not any(supplies):
        return "disabled_high_z"
    if role == "power_out":
        return "active_output"
    enable = spec.get("enable_pin")
    if not enable:
        return "active_output" if role == "output" else "unknown_enable"
    level = _enable_level(pins.get(enable, ""), ground, {*supplies, *power_nets})
    if level == "unknown":
        return "unknown_enable"
    return "active_output" if level == spec["active_level"] else "disabled_high_z"


def _enable_level(net, ground, rails):
    """Only a declared ground proves low, and only a declared rail proves high."""
    if not ground or not net:
        return "unknown"
    if net == ground:
        return "low"
    return "high" if net in rails else "unknown"


def _label(endpoint):
    ref, pin, spec, state = endpoint
    detail = spec["role"]
    if spec.get("name"):
        detail = f'{spec["name"]}, {detail}'
    if spec.get("enable_pin") or spec["role"] == "tri_state":
        detail += f", {state}"
    return f"{ref}.{pin} ({detail})"


def validate_pin_roles(design: dict) -> list[dict]:
    components = design.get("components") or []
    ground = (design.get("simulation_spec") or {}).get("ground")
    external = set((design.get("rules") or {}).get("external_drivers") or [])
    power_nets = {
        (component.get("pins") or {}).get(pin)
        for component in components
        for pin, spec in ((component.get("pin_roles") or {}).get("pins") or {}).items()
        if spec["role"] == "power_out"
    }
    nets = defaultdict(list)
    for component in components:
        roles = (component.get("pin_roles") or {}).get("pins") or {}
        for pin, net in (component.get("pins") or {}).items():
            if net:
                spec = roles.get(pin)
                state = _state(component, spec, power_nets, ground) if spec else "untyped"
                nets[net].append((component.get("ref", "?"), pin, spec, state))
    findings = []
    for net, endpoints in sorted(nets.items()):
        typed = [item for item in endpoints if item[2]]
        if not typed:
            continue
        active = [item for item in typed if item[3] == "active_output"]
        uncertain = [item for item in typed if item[3] == "unknown_enable"]
        open_outputs = [item for item in typed if item[3] in {"open_collector", "open_emitter"}]
        drivers = active + open_outputs
        active_count = len({(ref, ("group", spec["driver_group"]) if spec.get("driver_group") else ("pin", pin))
                            for ref, pin, spec, _ in active})
        if active_count >= 2 or (active and open_outputs):
            findings.append({"severity": "error", "code": "pin_driver_conflict",
                             "message": f"Net {net} has conflicting drivers: {', '.join(map(_label, drivers))}."})
        elif uncertain and active_count + len(open_outputs) + len(uncertain) >= 2:
            findings.append({"severity": "warning", "code": "pin_driver_uncertain",
                             "message": f"Net {net}: {', '.join(map(_label, drivers + uncertain))}; enable exclusivity cannot be statically verified."})
        inputs = [item for item in typed if item[3] == "input"]
        potential = {"active_output", "unknown_enable", "open_collector", "open_emitter", "bidirectional", "passive", "free", "unspecified", "untyped"}
        if net not in external and inputs and not any(item[3] in potential for item in endpoints):
            findings.append({"severity": "error", "code": "pin_undriven_input",
                             "message": f"Net {net} has undriven inputs: {', '.join(map(_label, inputs))}."})
    return findings
