"""Guard the built-in circuit boundary so generic code does not know one board."""

import ast
import re
import tokenize
from pathlib import Path

ROOT = Path(__file__).parents[1] / "tracecad"
GARAGE = "tracecad.circuits.garage"
_PROFILE = "tracecad.circuits.garage.firmware"
MAY_IMPORT = {
    # The registry collects the built-in circuit models.
    "circuits/registry.py": {"tracecad.circuits.garage.model"},
    # The firmware lab still reads this firmware's pins and cases; each entry goes once a project declares its own.
    "evidence.py": {_PROFILE}, "cosim.py": {_PROFILE}, "lab_firmware.py": {_PROFILE},
    "esp32/scenarios.py": {_PROFILE}, "esp32/accept_faults.py": {_PROFILE}, "esp32/tap.py": {_PROFILE},
}
MAY_NAME = {
    "cli.py": ("garage-controller",),  # the name of an example project
    # The registry lists the imported model.
    "circuits/registry.py": ("GARAGE",),
    # This released limitation describes the source of the approximation.
    "sim/devices/supervisor.py": ("Behavioural approximation based on the legacy garage model; not measured or qualified.",),
}


def read_source(path):
    with tokenize.open(path) as source:
        return source.read()


def sources():
    for path in sorted(ROOT.rglob("*.py")):
        relative = path.relative_to(ROOT)
        if relative.parts[0] == "examples" or "__pycache__" in relative.parts:
            continue
        if relative.parts[:2] == ("circuits", "garage"):
            continue
        text = read_source(path)
        yield relative.as_posix(), ast.parse(text, filename=str(path)), text.splitlines()


def imported_modules(path, node):
    if isinstance(node, ast.Import):
        return {alias.name for alias in node.names}
    if not isinstance(node, ast.ImportFrom):
        return set()
    package = ["tracecad", *Path(path).parts[:-1]]
    if node.level:
        base = package[:len(package) - node.level + 1]
        if node.module:
            base.extend(node.module.split("."))
        module = ".".join(base)
    else:
        module = node.module or ""
    names = set()
    for alias in node.names:
        candidate = f"{module}.{alias.name}"
        relative = candidate.removeprefix("tracecad.").replace(".", "/")
        if module == GARAGE or (ROOT / f"{relative}.py").is_file() or (ROOT / relative / "__init__.py").is_file():
            names.add(candidate)
    return names if module == GARAGE else {module, *names}


def test_imports_stay_behind_the_registry():
    errors = []
    seen = {}
    for path, tree, _ in sources():
        garage_imports = sorted(
            (node.lineno, module)
            for node in ast.walk(tree)
            for module in imported_modules(path, node)
            if module == GARAGE or module.startswith(GARAGE + ".")
        )
        seen[path] = {module for _, module in garage_imports}
        for line, module in garage_imports:
            if module in MAY_IMPORT.get(path, set()):
                continue
            errors.append(
                f"{path}:{line} imports {module}. Only the registry may import a built-in circuit, and only "
                "the firmware lab modules listed in MAY_IMPORT may read the firmware profile; "
                "see .agents/simulation.md, 'Where the garage lives'."
            )
    for path, modules in MAY_IMPORT.items():
        if path not in seen:
            errors.append(f"{path} in MAY_IMPORT does not exist.")
        else:
            for module in sorted(modules - seen[path]):
                errors.append(f"{path} no longer imports {module}; remove it from MAY_IMPORT.")
    assert not errors, "\n" + "\n".join(errors)


def test_generic_code_does_not_name_one_board():
    errors = []
    seen = set()
    for path, tree, lines in sources():
        seen.add(path)
        imports = {
            line
            for node in ast.walk(tree) if isinstance(node, (ast.Import, ast.ImportFrom))
            for line in range(node.lineno, node.end_lineno + 1)
        }
        phrases = MAY_NAME.get(path, ())
        for phrase in phrases:
            if not any(phrase in line for number, line in enumerate(lines, 1) if number not in imports):
                errors.append(f"{path} no longer names {phrase!r}; remove it from MAY_NAME.")
        for number, line in enumerate(lines, 1):
            if number in imports:
                continue
            for phrase in phrases:
                line = line.replace(phrase, "")
            if re.search("garage", line, re.IGNORECASE):
                errors.append(
                    f"{path}:{number} names the garage. Code for one board belongs in "
                    "tracecad/circuits/garage/ and reaches generic code through a CircuitModel hook "
                    "(tracecad/lab_models.py)."
                )
    for path in MAY_NAME.keys() - seen:
        errors.append(f"{path} in MAY_NAME does not exist.")
    assert not errors, "\n" + "\n".join(errors)


def test_circuit_package_initializers_have_no_imports():
    errors = []
    for path in ("circuits/__init__.py", "circuits/garage/__init__.py"):
        tree = ast.parse(read_source(ROOT / path), filename=path)
        for node in ast.walk(tree):
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                errors.append(f"{path}:{node.lineno} imports a module; package initializers must not create cycles.")
    assert not errors, "\n" + "\n".join(errors)
