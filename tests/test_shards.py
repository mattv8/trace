"""The parts of a split test run together hold every test exactly once."""

import re
import subprocess
import sys
from argparse import ArgumentTypeError
from pathlib import Path

import pytest
import shards

WORKFLOW = Path(__file__).parents[1] / ".github/workflows/ci.yml"
FILES = [path.name for path in Path(__file__).parent.glob("test_*.py")]


@pytest.mark.parametrize("count", [1, 2, 3, 7])
def test_every_file_gets_one_part_and_no_part_is_empty(count):
    parts = shards.assign(FILES, count)
    assert set(parts) == set(FILES)
    assert set(parts.values()) == set(range(1, count + 1))


def test_the_parts_do_not_depend_on_the_order_of_the_files():
    assert shards.assign(FILES, 3) == shards.assign(reversed(FILES), 3)


@pytest.mark.parametrize("count", [3, 6])
def test_parts_take_about_as_long(count):
    work = [0.0] * count
    for file, part in shards.assign(FILES, count).items():
        work[part - 1] += shards.seconds(file)
    assert max(work) - min(work) <= max(map(shards.seconds, FILES))


def test_only_present_files_have_a_measured_time():
    assert set(shards.MEASURED_S) <= set(FILES)


@pytest.mark.parametrize("text", ["0/3", "4/3", "1/0", "1", "a/b", "1/2/3", "-1/3"])
def test_a_part_that_does_not_exist_is_refused(text):
    with pytest.raises(ArgumentTypeError, match="K/N"):
        shards.parse(text)


def collected(folder, *options):
    run = subprocess.run([sys.executable, "-m", "pytest", "-q", "--collect-only", "-p", "no:cacheprovider", *options],
                         cwd=folder, capture_output=True, text=True, check=False)
    return run.returncode, sorted(line for line in run.stdout.splitlines() if "::" in line)


@pytest.fixture(name="project")
def fixture_project(tmp_path):
    """A project with this directory's option and three small test files."""
    folder = tmp_path / "tests"
    folder.mkdir()
    for name in ("conftest.py", "shards.py"):
        (folder / name).write_text((Path(__file__).parent / name).read_text())
    for name in "abc":
        (folder / f"test_{name}.py").write_text("def test_one(): pass\ndef test_two(): pass\n")
    (tmp_path / "pyproject.toml").write_text('[tool.pytest.ini_options]\ntestpaths = ["tests"]\n')
    return tmp_path


def test_the_parts_of_a_run_hold_every_test_once(project):
    _, everything = collected(project)
    parts = [collected(project, "--shard", f"{part}/2") for part in (1, 2)]
    assert len(everything) == 6 and all(status == 0 and tests for status, tests in parts)
    assert sorted(parts[0][1] + parts[1][1]) == everything


def test_a_run_with_an_impossible_part_fails(project):
    status, tests = collected(project, "--shard", "3/2")
    assert status == pytest.ExitCode.USAGE_ERROR and not tests


def test_unassigned_files_are_not_imported_during_shard_collection(project):
    (project / "tests" / "test_b.py").write_text('raise RuntimeError("unassigned module imported")\n')
    owner = shards.assign(["test_a.py", "test_b.py", "test_c.py"], 2)["test_b.py"]
    other = 3 - owner
    other_status, other_tests = collected(project, "--shard", f"{other}/2")
    owner_status, _ = collected(project, "--shard", f"{owner}/2")
    assert other_status == 0 and len(other_tests) == 4
    assert owner_status != 0


def test_explicit_targets_and_ignore_flags_respect_shards(project):
    explicit_one = collected(project, "tests/test_a.py", "tests/test_b.py", "--shard", "1/2")[1]
    explicit_two = collected(project, "tests/test_a.py", "tests/test_b.py", "--shard", "2/2")[1]
    assert len(explicit_one) + len(explicit_two) == 4
    assert not (set(explicit_one) & set(explicit_two))

    node_parts = [collected(project, "tests/test_a.py::test_one", "--shard", f"{part}/2")[1] for part in (1, 2)]
    assert sum(map(len, node_parts)) == 1

    owner = shards.assign(["test_a.py", "test_b.py", "test_c.py"], 2)["test_a.py"]
    status, kept = collected(project, "--shard", f"{owner}/2", "--ignore=tests/test_a.py")
    assert status in (0, pytest.ExitCode.NO_TESTS_COLLECTED)
    assert all("test_a.py" not in item for item in kept)


def _backend_job_block(text: str) -> list[str]:
    lines = text.splitlines()
    start = next(i for i, line in enumerate(lines) if line == "  backend:")
    end = next(
        (i for i in range(start + 1, len(lines)) if lines[i] and not lines[i].startswith("    ") and not lines[i].lstrip().startswith("#")),
        len(lines),
    )
    return lines[start + 1 : end]


def _backend_steps(block: list[str]) -> list[dict[str, str]]:
    start = next(i for i, line in enumerate(block) if line == "    steps:")
    steps: list[dict[str, str]] = []
    current: dict[str, str] | None = None
    active_key: str | None = None
    for line in block[start + 1 :]:
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        indent = len(line) - len(line.lstrip(" "))
        if indent <= 4:
            break
        if line.startswith("      - "):
            current = {}
            steps.append(current)
            active_key = None
            rest = line[8:]
            if ":" in rest:
                key, val = rest.split(":", 1)
                current[key.strip()] = val.strip()
                active_key = key.strip() if val.strip() in {"|", ">", "|-", ">-"} else None
        elif current is not None and indent == 8 and ":" in line:
            key, val = line.strip().split(":", 1)
            current[key.strip()] = val.strip()
            active_key = key.strip() if val.strip() in {"|", ">", "|-", ">-"} else None
        elif current is not None and active_key is not None and indent > 8:
            current[active_key] = f"{current[active_key]}\n{line.strip()}"
    return steps


def _runs_sharded_pytest(script):
    shard = "--shard ${{ matrix.shard }}/${{ strategy.job-total }}"
    return any(line.startswith("uv run pytest ") and shard in line
               for raw in script.splitlines() if (line := raw.strip()) and not line.startswith("#"))


@pytest.mark.parametrize("script", [
    "# uv run pytest --shard ${{ matrix.shard }}/${{ strategy.job-total }}",
    "echo uv run pytest --shard ${{ matrix.shard }}/${{ strategy.job-total }}",
])
def test_sharded_pytest_must_be_an_executable_command(script):
    assert not _runs_sharded_pytest(script)


def test_ci_runs_every_part():
    """A repeated or forgotten number in the list would lose a part without a failing job."""
    block = _backend_job_block(WORKFLOW.read_text())
    job_keys = {line.strip().split(":", 1)[0] for line in block if line.startswith("    ") and not line.startswith("     ") and ":" in line}
    assert "if" not in job_keys
    text = "\n".join(block)
    flow = re.search(r"^\s+shard:\s*\[([^\]]+)\]", text, re.MULTILINE)
    if flow is not None:
        parts = [int(number.strip()) for number in flow[1].split(",")]
    else:
        shard_block = re.search(r"^\s+shard:\n((?:\s+-\s*\d+\n?)+)", text, re.MULTILINE)
        assert shard_block is not None
        parts = [int(match) for match in re.findall(r"-\s*(\d+)", shard_block[1])]
    assert parts == list(range(1, len(parts) + 1))
    steps = [step for step in _backend_steps(block) if _runs_sharded_pytest(step.get("run", ""))]
    assert len(steps) == 1
    assert "if" not in steps[0]
