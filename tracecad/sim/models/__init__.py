"""Bounded simulation model registry; imported definitions are private data."""

import hashlib
import json
import math
import os
import re
import stat
from pathlib import Path

from ..devices import (
    DEVICES,
    current_limitations,
    describe,
    limitations_digest,
    release_notices_for,
    versions,
)
from ..operating_limits import check_names

_BUILTINS = {
    "resistor": (["p", "n"], {"value": 1000.0}),
    "capacitor": (["p", "n"], {"value": 1e-6}),
    "inductor": (["p", "n"], {"value": 1e-3}),
    "diode": (["a", "k"], {"is": 1e-14, "n": 1.0}),
    "led": (["a", "k"], {"is": 1e-20, "n": 2.0}),
    "npn": (["c", "b", "e"], {"is": 1e-14, "bf": 100.0}),
    "pnp": (["c", "b", "e"], {"is": 1e-14, "bf": 100.0}),
    "nmos": (["d", "g", "s"], {"vto": 1.0, "kp": 0.001}),
    "pmos": (["d", "g", "s"], {"vto": -1.0, "kp": 0.001}),
    "opamp": (["plus", "minus", "vp", "vn", "out"], {"gain": 100000.0}),
    "comparator": (["plus", "minus", "vp", "vn", "out"], {"gain": 100000.0}),
    "switch": (["p", "n", "cp", "cn"], {"ron": 1.0, "roff": 1e9, "vt": 2.5, "vh": 0.0}),
    "regulator": (["in", "gnd", "out"], {"voltage": 3.3, "dropout": 0.2}),
    "port": ([], {}),
    "digital": ([], {}),
}
_FIELDS = {"mpn", "manufacturer", "footprint", "source", "license", "version", "spice"}
_IDENT = re.compile(r"[A-Za-z][A-Za-z0-9]{0,31}\Z", re.ASCII)
_NUMBER = re.compile(r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?(?:meg|[tgkmunpf])?\Z", re.IGNORECASE)
_SCALE = {"t": 1e12, "g": 1e9, "meg": 1e6, "k": 1e3, "m": 1e-3,
          "u": 1e-6, "n": 1e-9, "p": 1e-12, "f": 1e-15}
_MODEL_PARAMS = {"d": {"is", "n"}, "npn": {"is", "bf"}, "pnp": {"is", "bf"},
                 "nmos": {"vto", "kp"}, "pmos": {"vto", "kp"}}
_MODEL_PINS = {"d": ["a", "k"], "npn": ["c", "b", "e"], "pnp": ["c", "b", "e"],
               "nmos": ["d", "g", "s", "b"], "pmos": ["d", "g", "s", "b"]}
_DIGITAL_ROLES = {"a", "b", "out", "vp", "vn", "d", "clk", "reset"}


def _canonical(payload):
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode()


def _digest(payload):
    return hashlib.sha256(_canonical(payload)).hexdigest()


def _number(value):
    if not isinstance(value, str) or not _NUMBER.fullmatch(value):
        raise ValueError("invalid numeric literal")
    suffix = re.search(r"(meg|[tgkmunpf])$", value, re.IGNORECASE)
    multiplier = _SCALE[suffix.group().lower()] if suffix else 1
    number = float(value[:suffix.start()] if suffix else value) * multiplier
    if not math.isfinite(number) or abs(number) > 1e100:
        raise ValueError("numeric value out of range")
    return number


def _design_value(value, kind):
    if not isinstance(value, str):
        raise ValueError("invalid component value")  # noqa: TRY004
    match = re.fullmatch(
        r"([+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?)\s*(meg|[TGMkKmunpfµμ])?\s*(Ω|ohm|F|H)?((?:\s+\S+)*)",
        value.strip(),
    )
    if not match:
        raise ValueError("invalid component value")
    number, prefix, unit, ratings = match.groups()
    if unit and unit not in {"resistor": {"Ω", "ohm"}, "capacitor": {"F"}, "inductor": {"H"}}[kind]:
        raise ValueError("component unit does not match model")
    seen = set()
    for rating in ratings.split():
        parsed = re.fullmatch(r"(±)?((?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?)(%|V|A|W)", rating)
        if not parsed:
            raise ValueError("invalid component rating")
        sign, amount, rating_unit = parsed.groups()
        rating_value = float(amount)
        if (rating_unit in seen or (sign and rating_unit != "%") or not math.isfinite(rating_value)
                or rating_value <= 0 or rating_value > (100 if rating_unit == "%" else 1e100)):
            raise ValueError("invalid component rating")
        seen.add(rating_unit)
    multiplier = {"M": 1e6, "K": 1e3, "µ": 1e-6, "μ": 1e-6}.get(prefix)
    if multiplier is None:
        multiplier = _SCALE[prefix.lower()] if prefix else 1
    result = float(number) * multiplier
    if not math.isfinite(result) or result <= 0 or result > 1e100:
        raise ValueError("component value out of range")
    return result


def _builtin(name):
    if name in DEVICES:
        data = describe(name)
        digest = _digest(data)
        if versions(name)[data["version"]].get("digest", digest) != digest:
            raise ValueError("released model manifest changed without a new version")
        return {**data, "digest": digest}
    terminals, parameters = _BUILTINS[name]
    effects = ["digital"] if name == "digital" else ["op", "dc", "tran"]
    if name not in {"digital", "regulator", "comparator", "switch"}:
        effects.append("ac")
    limitations = ["Mathematical approximation, not physical exactness; independent review required.",
                   "Temperature behavior has not been validated."]
    if name == "opamp":
        limitations.append("Ideal gain and output clipping; no amplifier dynamics.")
    data = {"id": name, "kind": name, "terminals": list(terminals), "parameters": dict(parameters),
            "source": "built-in ideal approximation", "license": "project",
            "effects": effects, "limitations": limitations,
            "verified": False, "private": False, "qualification_eligible": False}
    data["digest"] = _digest(data)
    return data


def _released(name: str, digest: str | None) -> dict | None:
    """The released device manifest with this digest, or None for an unknown digest."""
    if digest is None or name not in DEVICES:
        return None
    for version, changes in versions(name).items():
        if changes.get("digest") != digest:
            continue
        data = describe(name, version)
        if _digest(data) != digest:
            raise ValueError("historical model manifest digest mismatch")
        return {**data, "digest": digest}
    return None


def _registry():
    directory = os.environ.get("TRACE_MODEL_DIR")
    if not directory or not Path(directory).is_absolute() or not Path(directory).is_dir():
        raise ValueError("private model registry is not configured")
    return Path(directory)


def _payload(payload):
    if not isinstance(payload, dict) or set(payload) != _FIELDS:
        raise ValueError("invalid model payload")
    if any(not isinstance(v, str) or not v.strip() for v in payload.values()):
        raise ValueError("model fields must be nonempty strings")
    if len(_canonical(payload)) > 65536:
        raise ValueError("model payload too large")
    if payload["license"] not in {"local-use", "MIT", "BSD-3-Clause"}:
        raise ValueError("unsupported model license")
    for field in _FIELDS - {"spice"}:
        if len(payload[field]) > 512 or any(ord(c) < 32 or ord(c) == 127 for c in payload[field]):
            raise ValueError("invalid model metadata")
        if "://" in payload[field]:
            raise ValueError("URLs are not allowed")
    return payload


def _parse_model(line):
    match = re.fullmatch(r"\.model\s+([A-Za-z][A-Za-z0-9]{0,31})\s+(D|NPN|PNP|NMOS|PMOS)\s*(?:\(([^()]*)\))?",
                         line, re.IGNORECASE | re.ASCII)
    if not match:
        raise ValueError("invalid model declaration")
    name, kind, params = match.groups()
    kind = kind.lower()
    pairs = []
    seen = set()
    for item in (params or "").replace(",", " ").split():
        pair = item.split("=")
        if len(pair) != 2 or pair[0].lower() not in _MODEL_PARAMS[kind] or pair[0].lower() in seen:
            raise ValueError("unsupported model parameter")
        key = pair[0].lower()
        val = _number(pair[1])
        if key != "vto" and val <= 0:
            raise ValueError("invalid model parameter")
        seen.add(key)
        pairs.append(f"{key}={val:.17g}")
    return name.lower(), kind, " ".join(pairs)


def _spice(text, digest):
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if not lines or len(lines) > 512 or any(len(line) > 1024 for line in lines):
        raise ValueError("invalid model definition")
    if len(lines) == 1 and lines[0].lower().startswith(".model "):
        name, kind, params = _parse_model(lines[0])
        pins = _MODEL_PINS[kind]
        primitive = {"d": "D", "npn": "Q", "pnp": "Q", "nmos": "M", "pmos": "M"}[kind]
        lines = [f".subckt single {' '.join(pins)}", f"{primitive}1 {' '.join(pins)} {name}",
                 f".model {name} {kind} ({params})", ".ends single"]
    header = lines[0].split()
    if len(header) < 3 or header[0].lower() != ".subckt" or not all(_IDENT.fullmatch(x) for x in header[1:]):
        raise ValueError("invalid subcircuit header")
    subname, pins = header[1], header[2:]
    if len(pins) > 32 or len({p.lower() for p in pins}) != len(pins):
        raise ValueError("invalid subcircuit pins")
    end = lines[-1].split()
    if len(end) not in (1, 2) or end[0].lower() != ".ends" or (len(end) == 2 and end[1].lower() != subname.lower()):
        raise ValueError("invalid subcircuit end")
    definitions = {}
    for line in lines[1:-1]:
        if line.lower().startswith(".model "):
            name, kind, params = _parse_model(line)
            if name in definitions:
                raise ValueError("duplicate model")
            definitions[name] = (kind, params)
    renamed = {name: f"tm{digest[:24]}{i}" for i, name in enumerate(sorted(definitions))}
    output = [f".subckt tracepart {' '.join(pins)}"]
    used = set()
    names = set()
    for line in lines[1:-1]:
        if line.lower().startswith(".model "):
            name, kind, params = _parse_model(line)
            output.append(f".model {renamed[name]} {kind} ({params})")
            continue
        parts = line.split()
        if not parts or not _IDENT.fullmatch(parts[0]) or parts[0].lower() in names:
            raise ValueError("invalid element")
        names.add(parts[0].lower())
        primitive = parts[0][0].lower()
        count = {"r": 4, "l": 4, "c": 4, "d": 4, "q": 5, "m": 6}.get(primitive)
        if not count or len(parts) != count or not all(_IDENT.fullmatch(n) or n == "0" for n in parts[1:-1]):
            raise ValueError("unsupported element")
        if primitive in "rlc":
            value = _number(parts[-1])
            if value <= 0:
                raise ValueError("invalid passive value")
            parts[-1] = f"{value:.17g}"
        else:
            name = parts[-1].lower()
            allowed = {"d": {"d"}, "q": {"npn", "pnp"}, "m": {"nmos", "pmos"}}[primitive]
            if name not in definitions or definitions[name][0] not in allowed:
                raise ValueError("missing or incompatible model dependency")
            used.add(name)
            parts[-1] = renamed[name]
        output.append(" ".join(parts))
    if set(definitions) != used:
        raise ValueError("unused model dependency")
    return pins, "\n".join([*output, ".ends tracepart"])


def _manifest(payload, digest, include_spice=False):
    pins, spice = _spice(payload["spice"], digest)
    data = {"id": f"private-{digest}", "digest": digest, "kind": "subckt",
            "terminals": pins, "parameters": {}, "source": payload["source"],
            "license": payload["license"], "mpn": payload["mpn"], "manufacturer": payload["manufacturer"],
            "footprint": payload["footprint"], "version": payload["version"], "effects": [],
            "limitations": ["Imported model is unverified; independent engineering review required."],
            "verified": False, "private": True, "qualification_eligible": False}
    if include_spice:
        data["spice"] = spice
    return data


def _load(model):
    if not isinstance(model, str) or not re.fullmatch(r"private-[0-9a-f]{64}", model):
        raise ValueError("unknown model")
    digest = model[8:]
    try:
        fd = os.open(_registry() / f"{digest}.json", os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        with os.fdopen(fd, "rb") as stream:
            if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                raise ValueError("invalid registry entry")
            raw = stream.read(65537)
        if len(raw) > 65536:
            raise ValueError("invalid registry entry")
        payload = _payload(json.loads(raw))
        if _digest(payload) != digest:
            raise ValueError("model digest mismatch")
        return payload, digest
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise ValueError("invalid registry entry") from exc


def import_model(payload: dict) -> dict:
    """Import an operator-provided model; callers must restrict this to local CLI."""
    payload = _payload(payload)
    digest = _digest(payload)
    manifest = _manifest(payload, digest)
    path = _registry() / f"{digest}.json"
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
    except FileExistsError:
        _load(manifest["id"])
    except OSError as exc:
        raise ValueError("model registry is unavailable") from exc
    else:
        try:
            with os.fdopen(fd, "wb") as stream:
                stream.write(_canonical(payload))
        except OSError as exc:
            raise ValueError("model registry is unavailable") from exc
    return manifest


def inspect(model: str) -> dict:
    if not isinstance(model, str):
        raise ValueError("invalid model")  # noqa: TRY004
    if model in _BUILTINS or model in DEVICES:
        manifest = _builtin(model)
        if model == "port":
            manifest["description"] = ("Pin-to-net connectivity only; no electrical behavior is modeled: "
                                       "no load current, regulation, clamping, or switching.")
        return manifest
    payload, digest = _load(model)
    return _manifest(payload, digest)


def inspect_pinned(model: str, *, digest: str | None = None) -> dict:
    if not isinstance(model, str):
        raise ValueError("invalid model")  # noqa: TRY004
    if digest is None:
        return inspect(model)
    if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
        raise ValueError("invalid model digest")
    manifest = (_released(model, digest) or _builtin(model)) if model in DEVICES else inspect(model)
    if manifest["digest"] != digest:
        raise ValueError(f"model digest {digest} is unavailable for {model}")
    if model in DEVICES:
        head = _builtin(model)
        manifest = {
            **manifest,
            "limitations_sha256": limitations_digest(manifest),
            "corrected_limitations": current_limitations(manifest),
            "release_notices": release_notices_for(model, manifest["version"]),
            "newer_version": ({"version": head["version"], "digest": head["digest"]}
                              if head["digest"] != digest else None),
        }
    return manifest


def search(query: str) -> list[dict]:
    if not isinstance(query, str) or len(query) > 256:
        raise ValueError("invalid query")
    result = [_builtin(name) for name in _BUILTINS if query.lower() in name]
    for name in DEVICES:
        item = _builtin(name)
        fields = (item["id"], item["mpn"], item["manufacturer"], item["footprint"], getattr(DEVICES[name], "CATEGORY", ""))
        if any(query.lower() in field.lower() for field in fields):
            result.append(item)
    if os.environ.get("TRACE_MODEL_DIR"):
        for path in sorted(_registry().glob("*.json")):
            if not re.fullmatch(r"[0-9a-f]{64}\.json", path.name):
                continue
            try:
                item = inspect(f"private-{path.stem}")
            except ValueError:
                continue
            if query.lower() in " ".join(str(item[k]) for k in ("id", "mpn", "manufacturer", "footprint")).lower():
                result.append(item)
    return result


def _check_exposed_ground_pad(component: dict, pins: dict, mapping: dict, shared_pads: dict | None) -> None:
    fp_upper = (component.get("footprint") or "").upper()
    mpn_upper = (component.get("mpn") or "").upper()
    if "1EP" not in fp_upper and "DSG" not in mpn_upper:
        return
    if not shared_pads or not shared_pads.get("gnd"):
        raise ValueError("missing exposed ground pad")
    expected_pad: str | None
    if match := re.search(r"-(\d+)-1EP(?![A-Z0-9])", fp_upper):
        expected_pad = str(int(match.group(1)) + 1)
    elif "DSG" in mpn_upper and ("9" in pins or not any(p.isdigit() and int(p) > 9 for p in pins)):
        expected_pad = "9"
    elif "EP" in pins:
        expected_pad = "EP"
    else:
        numeric = [int(p) for p in pins if p.isdigit()]
        expected_pad = str(max(numeric)) if len(numeric) >= 2 else None
    gnd_pads = {mapping.get("gnd"), *shared_pads.get("gnd", ())}
    if expected_pad is not None and (expected_pad not in gnd_pads or not pins.get(expected_pad)):
        raise ValueError("missing exposed ground pad")


def resolve(component: dict, binding: dict) -> dict:
    if not isinstance(component, dict) or not isinstance(binding, dict):
        raise ValueError("invalid model binding")  # noqa: TRY004
    name = binding.get("model")
    if not isinstance(name, str):
        raise ValueError("model is required")  # noqa: TRY004
    if name in _BUILTINS or name in DEVICES:
        manifest = _released(name, binding.get("digest")) or _builtin(name)
    else:
        payload, digest = _load(name)
        manifest = _manifest(payload, digest, include_spice=True)
        if component.get("mpn") != payload["mpn"] or component.get("footprint") != payload["footprint"]:
            raise ValueError("model is incompatible with component")
    if "digest" in binding and binding["digest"] != manifest["digest"]:
        raise ValueError("model digest mismatch")
    pins = component.get("pins")
    mapping = binding.get("pin_map")
    if not isinstance(pins, dict) or not isinstance(mapping, dict) or not mapping:
        raise ValueError("pin mapping is required")
    if any(not isinstance(k, str) or not isinstance(v, str) for k, v in mapping.items()):
        raise ValueError("invalid pin mapping")
    shared_pads = binding.get("shared_pads")
    if shared_pads is not None:
        if (not isinstance(shared_pads, dict) or not shared_pads
                or any(not isinstance(key, str) or not isinstance(pads, list) or not pads
                       or any(not isinstance(pad, str) for pad in pads)
                       for key, pads in shared_pads.items())):
            raise ValueError("invalid shared pads")
        if name == "digital" or manifest.get("mpn"):
            raise ValueError("shared pads are unsupported on this model")
        if not set(shared_pads).issubset(mapping):
            raise ValueError("shared pad terminal is not in pin mapping")
    if name in {"protected_path", "efuse_qod", "efuse_flt"}:
        _check_exposed_ground_pad(component, pins, mapping, shared_pads)
    connected = {pad for pad, net in pins.items() if net}
    all_pads = [*mapping.values(), *(pad for pads in (shared_pads or {}).values() for pad in pads)]
    optional = manifest.get("optional_open", ())
    open_terminals = {terminal for terminal in optional if terminal in mapping and pins.get(mapping[terminal]) == ""}
    open_pads = {mapping[terminal] for terminal in open_terminals}
    if len(set(all_pads)) != len(all_pads) or set(all_pads) != connected | open_pads:
        hint = ", ".join(f"{terminal} (pad {manifest['pin_map'][terminal]})" for terminal in optional)
        raise ValueError("pin mapping must cover connected pads exactly"
                         + (f"; only {hint} may be explicitly open" if hint else ""))
    if any(pins.get(pad) != pins.get(mapping[terminal])
           for terminal, extras in (shared_pads or {}).items() for pad in extras):
        raise ValueError("shared terminal pads must connect to the same net")
    if name == "digital":
        if not set(mapping).issubset(_DIGITAL_ROLES):
            raise ValueError("unsupported digital terminal")
        manifest["terminals"] = list(mapping)
    elif name == "port":
        manifest["terminals"] = sorted(mapping)
    elif set(mapping) != set(manifest["terminals"]):
        raise ValueError("pin mapping must cover model terminals exactly")
    if name in {"protected_path", "efuse_flt"}:
        if pins.get(mapping["flt"]) in {pins.get(mapping["in"]), pins.get(mapping["out"])}:
            raise ValueError("flt terminal cannot connect to in or out net; QOD is not FLT")
        if re.match(r"^TPS2595[0-9][35]", (component.get("mpn") or "").upper()):
            raise ValueError("QOD device variant cannot bind flt terminal; use efuse_qod")
    elif name == "efuse_qod" and re.match(r"^TPS2595[0-9][01]", (component.get("mpn") or "").upper()):
        raise ValueError("FLT device variant cannot bind qod terminal; use efuse_flt")
    if shared_pads is not None:
        manifest["shared_pads"] = {key: list(pads) for key, pads in shared_pads.items()}
    if name in DEVICES and manifest["mpn"]:
        if component.get("mpn") != manifest["mpn"]:
            raise ValueError("device MPN does not match model")
        supplied = binding.get("manufacturer") or component.get("manufacturer")
        if getattr(DEVICES[name], "REQUIRES_MANUFACTURER", False) and not (
                isinstance(supplied, str) and supplied.strip()):
            raise ValueError(f"manufacturer is required to bind {manifest['mpn']} ({manifest['manufacturer']})")
        for manufacturer in (binding.get("manufacturer"), component.get("manufacturer")):
            if manufacturer and (not isinstance(manufacturer, str)
                                 or manufacturer.strip().casefold() != manifest["manufacturer"].casefold()):
                raise ValueError("device manufacturer does not match model")
        if component.get("footprint") != manifest["footprint"]:
            raise ValueError("device footprint does not match model")
        if mapping != manifest["pin_map"]:
            raise ValueError("pin mapping does not match device package")
    parameters = binding.get("parameters", {})
    if not isinstance(parameters, dict) or not set(parameters).issubset(manifest["parameters"]):
        raise ValueError("unsupported model parameters")
    if name in {"resistor", "capacitor", "inductor"} and "value" not in parameters:
        try:
            manifest["parameters"]["value"] = _design_value(component["value"], name)
        except (KeyError, ValueError):
            raise ValueError("passive component requires a numeric value") from None
    for key, value in parameters.items():
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or abs(value) > 1e100:
            raise ValueError("invalid model parameter")
        # Packaged devices check their own ranges below; some of their settings may be zero.
        if name not in DEVICES and key not in {"vto", "vh"} and value <= 0:
            raise ValueError("invalid model parameter")
        manifest["parameters"][key] = float(value)
    if name == "pmos" and manifest["parameters"]["vto"] >= 0:
        raise ValueError("pmos threshold must be negative")
    if name == "nmos" and manifest["parameters"]["vto"] <= 0:
        raise ValueError("nmos threshold must be positive")
    if name in DEVICES:
        DEVICES[name].validate(manifest["parameters"])
    if limits := binding.get("operating_limits"):
        check_names(limits, manifest)
        for limit in limits:
            if invalid := open_terminals.intersection(limit.split("-")):
                raise ValueError(f"operating limit {limit}: {min(invalid)} is open")
        manifest["operating_limits"] = limits
    return manifest
