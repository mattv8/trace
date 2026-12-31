"""Guard the built-in circuit boundary so generic code does not know one board."""

import ast
import re
import tokenize
from pathlib import Path

ROOT = Path(__file__).parents[1] / "tracecad"
GARAGE = "tracecad.circuits.garage"
MAY_IMPORT = {
    # Only the registry selects the built-in model and the policy for legacy firmware records.
    "circuits/registry.py": {f"{GARAGE}.model", f"{GARAGE}.firmware", f"{GARAGE}.evidence_policy"},
}
MAY_NAME = {
    "cli.py": ("garage-controller",),  # the name of an example project
    # The registry lists the imported model.
    "circuits/registry.py": ("GARAGE",),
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


def registry_garage_references(path, tree):
    registry = "tracecad.circuits.registry"
    aliases = set()
    references = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and registry in imported_modules(path, node):
            for alias in node.names:
                if alias.name == "GARAGE":
                    references.append(node.lineno)
                if alias.name == "registry":
                    aliases.add(alias.asname or alias.name)
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name == registry:
                    aliases.add(alias.asname or registry)
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and node.attr == "GARAGE" and ast.unparse(node.value) in aliases:
            references.append(node.lineno)
    return references


def test_registry_garage_import_guard_catches_aliases():
    for source in ("from tracecad.circuits.registry import GARAGE as model",
                   "from tracecad.circuits import registry as r\nr.GARAGE",
                   "import tracecad.circuits.registry as r\nr.GARAGE"):
        assert registry_garage_references("generic.py", ast.parse(source))
    assert not registry_garage_references("generic.py", ast.parse("from tracecad.circuits import registry"))


def test_imports_stay_behind_the_registry():
    errors = []
    seen = {}
    for path, tree, _ in sources():
        if path != "circuits/registry.py":
            errors.extend(f"{path}:{line} accesses GARAGE from the registry."
                          for line in registry_garage_references(path, tree))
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
                f"{path}:{line} imports {module}. Only the registry may import a built-in circuit; "
                "see .agents/simulation.md, 'Trace is general, the garage controller is one example'."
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
    for path, tree, _ in sources():
        seen.add(path)
        names = []
        docstrings = {
            id(node.body[0].value)
            for node in ast.walk(tree)
            if isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
            and node.body and isinstance(node.body[0], ast.Expr)
            and isinstance(node.body[0].value, ast.Constant) and isinstance(node.body[0].value.value, str)
        }
        for node in ast.walk(tree):
            if isinstance(node, ast.Name):
                names.append((node.lineno, node.id))
            elif isinstance(node, ast.Attribute):
                names.append((node.lineno, node.attr))
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                names.append((node.lineno, node.name))
            elif isinstance(node, ast.arg) or isinstance(node, ast.keyword) and node.arg is not None:
                names.append((node.lineno, node.arg))
            elif (isinstance(node, ast.Constant) and isinstance(node.value, str)
                  and id(node) not in docstrings and not re.search(r"\s", node.value)):
                names.append((node.lineno, node.value))
        phrases = MAY_NAME.get(path, ())
        for phrase in phrases:
            if not any(phrase in name for _, name in names):
                errors.append(f"{path} no longer names {phrase!r}; remove it from MAY_NAME.")
        for number, line in names:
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
