import importlib.util
import json
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from urllib.parse import urlsplit

from tracecad.esp32 import record

ROOT = Path(__file__).resolve().parents[1] / "tools" / "esp32" / "qemu"
ARCHIVE_PATTERNS = {
    "github.com": r"/[^/]+/[^/]+/archive/([^/]+)\.tar\.gz",
    "codeload.github.com": r"/[^/]+/[^/]+/tar\.gz/([^/]+)",
    "gitlab.com": r"/(?:[^/]+/)+-/archive/([^/]+)/[^/]+\.tar\.gz",
}


def archive_pins_commit(url: str, commit: str) -> bool:
    """True when the archive path's revision segment is exactly commit, with no query or fragment."""
    parts = urlsplit(url)
    pattern = ARCHIVE_PATTERNS.get(parts.netloc)
    if pattern is None or parts.scheme != "https" or "?" in url or "#" in url:
        return False
    match = re.fullmatch(pattern, parts.path)
    return match is not None and match.group(1) == commit


def test_source_lock_has_full_commits_and_sha256():
    sources = json.loads((ROOT / "source.lock").read_text())
    assert set(sources) == {
        "qemu",
        "keycodemapdb",
        "berkeley-softfloat-3",
        "berkeley-testfloat-3",
        "esp-rom-elfs",
    }
    for name, source in sources.items():
        assert re.fullmatch(r"[0-9a-f]{40}", source["commit"])
        assert re.fullmatch(r"[0-9a-f]{64}", source["sha256"])
        if name == "esp-rom-elfs":
            assert source["url"] == (
                "https://github.com/espressif/esp-rom-elfs/releases/download/"
                "20260528/esp-rom-elfs-20260528.tar.gz"
            )
            assert source["license_url"] == (
                f"https://raw.githubusercontent.com/espressif/esp-rom-elfs/{source['commit']}/LICENSE"
            )
            assert source["member"] == "esp32c6_rev0_rom.elf"
            assert source["member_sha256"] == "788e1d38724aeb8fd974fa10c4a7b089c02627d35342ce84b9e0b12b239f3551"
            assert re.fullmatch(r"[0-9a-f]{64}", source["license_sha256"])
        else:
            assert archive_pins_commit(source["url"], source["commit"]), source["url"]
    dockerfile = (ROOT.parents[2] / "docker" / "Dockerfile").read_text()
    assert 'print(q["mirror"]); print(q["url"])' in dockerfile


def test_qemu_mirror_is_the_release_copy_of_the_pinned_archive():
    qemu = json.loads((ROOT / "source.lock").read_text())["qemu"]
    name = urlsplit(qemu["url"]).path.rsplit("/", 1)[-1]
    expected = (
        "https://github.com/mattv8/trace/releases/download/emulator-source-1/"
        f"esp_qemu-{qemu['commit']}.tar.gz"
    )
    assert qemu["mirror"] == expected
    assert name == f"{qemu['commit']}.tar.gz"
    assert re.fullmatch(r"[0-9a-f]{64}", qemu["sha256"])


def test_archive_urls_must_pin_commit_in_path():
    commit = "a" * 40
    other = "b" * 40
    assert archive_pins_commit(
        f"https://github.com/o/r/archive/{commit}.tar.gz", commit
    )
    assert archive_pins_commit(
        f"https://codeload.github.com/o/r/tar.gz/{commit}", commit
    )
    assert archive_pins_commit(
        f"https://gitlab.com/g/sub/r/-/archive/{commit}/r-{commit}.tar.gz", commit
    )
    assert not archive_pins_commit(
        f"https://github.com/o/r/archive/main.tar.gz?commit={commit}", commit
    )
    assert not archive_pins_commit("https://github.com/o/r/archive/main.tar.gz", commit)
    assert not archive_pins_commit(
        "https://gitlab.com/g/r/-/archive/main/r-main.tar.gz", commit
    )
    assert not archive_pins_commit(
        f"https://github.com/o/r/archive/{other}.tar.gz", commit
    )
    assert not archive_pins_commit(
        f"https://github.com/o/r/archive/{commit}.tar.gz#x", commit
    )
    assert not archive_pins_commit(
        f"http://github.com/o/r/archive/{commit}.tar.gz", commit
    )


def test_patch_series_lists_every_patch_once():
    directory = ROOT / "patches"
    lines = (directory / "series").read_bytes().decode("utf-8").split("\n")
    if lines[-1] == "":
        lines.pop()
    assert all(
        re.fullmatch(r"#[^\r\n]*\S|#|[A-Za-z0-9][A-Za-z0-9._+-]*\.patch", line)
        for line in lines
    )
    entries = [line for line in lines if line and not line.startswith("#")]
    assert len(entries) == len(set(entries))
    assert set(entries) == {path.name for path in directory.glob("*.patch")}
    assert all((directory / entry).is_file() for entry in entries)


def test_live_analog_patch_is_listed_and_defines_opt_in_property():
    name = "0032-esp32-live-analog-control.patch"
    directory = ROOT / "patches"
    assert name in (directory / "series").read_text().splitlines()
    raw = (directory / name).read_bytes()
    assert b"\r" not in raw
    patch = raw.decode("utf-8")
    assert 'DEFINE_PROP_BOOL("lab-live-analog", Esp32GpioState, lab_live_analog, false)' in patch
    paths = (
        "hw/gpio/esp32_gpio.c",
        "include/hw/gpio/esp32_gpio.h",
        "tests/qtest/trace-esp32-sens-test.c",
    )
    for path in paths:
        assert f"diff --git a/{path} b/{path}\n" in patch
        assert f"--- a/{path}\n+++ b/{path}\n@@ " in patch
    assert patch.count("diff --git ") == len(paths)


def test_series_runner_handles_real_input(tmp_path):
    patches = tmp_path / "patches"
    patches.mkdir()
    patch = "--- a/file\n+++ b/file\n@@ -1 +1 @@\n-old\n+new\n"
    (patches / "case.patch").write_text(patch)
    for series, succeeds in [
        (b"# note\n\ncase.patch", True),
        (b"case.patch\r\n", False),
        (b"case.patch \n", False),
        (b" case.patch\n", False),
        (b"../case.patch\n", False),
    ]:
        (tmp_path / "file").write_text("old\n")
        (patches / "series").write_bytes(series)
        result = subprocess.run(["sh", str(ROOT / "apply-series.sh"), str(patches)],
                                cwd=tmp_path, capture_output=True, check=False)
        assert (result.returncode == 0) is succeeds, result.stderr
        assert (tmp_path / "file").read_text() == ("new\n" if succeeds else "old\n")


TEST_LISTS = ("qtests.txt", "unittests.txt")
TEST_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._+-]*")


def valid_test_list(data):
    if b"\r" in data or (data and not data.endswith(b"\n")):
        return False
    names = data.decode("ascii").split("\n")[:-1] if data else []
    return all(TEST_NAME.fullmatch(entry) for entry in names) and len(names) == len(set(names))


def test_test_lists_are_well_formed():
    assert not valid_test_list(b"one\r\n")
    assert (ROOT / "qtests.txt").is_file()
    for name in TEST_LISTS:
        path = ROOT / name
        if name == "unittests.txt" and not path.exists():
            # The Dockerfile treats a missing unittests.txt as no unit tests.
            continue
        data = path.read_bytes()
        assert valid_test_list(data), name


def test_added_files_have_licence_header():
    for patch in (ROOT / "patches").glob("*.patch"):
        text = patch.read_text()
        for diff in text.split("diff --git ")[1:]:
            if "\nnew file mode " not in diff:
                continue
            additions = "\n".join(
                line[1:]
                for line in diff.splitlines()
                if line.startswith("+") and not line.startswith("+++")
            )
            header = "\n".join(additions.splitlines()[:15])
            assert re.search(
                r"(?m)^\s*(?:[/#*;!-]+\s*)?SPDX-License-Identifier:\s*"
                r"[A-Za-z0-9][A-Za-z0-9.+()-]*(?:\s+(?:AND|OR|WITH)\s+"
                r"[A-Za-z0-9][A-Za-z0-9.+()-]*)*\s*(?:\*/)?\s*$",
                header,
            ), patch


def test_c6_lab_qtest_is_in_both_build_inputs():
    name = "trace-esp32c6-test"
    assert name in (ROOT / "qtests.txt").read_text().splitlines()
    patches = ROOT / "patches"
    series = (patches / "series").read_text().splitlines()
    patch_name = "0034-esp32c6-lab.patch"
    assert patch_name in series
    lines = (patches / patch_name).read_text().splitlines()
    assert f"+++ b/tests/qtest/{name}.c" in lines
    assert any(
        line.startswith("+") and "CONFIG_RISCV_ESP32C6'" in line and f"'{name}'" in line
        for line in lines
    )


def has_gnu_patch():
    if not shutil.which("patch"):
        return False
    result = subprocess.run(["patch", "--version"], capture_output=True, text=True, check=False)
    return "GNU patch" in result.stdout


@unittest.skipUnless(has_gnu_patch(), "GNU patch is required")
class TestPatchRunner(unittest.TestCase):
    def run_case(self, original, patch_text, expected):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            tree = root / "tree"
            patches = root / "patches"
            tree.mkdir()
            patches.mkdir()
            (tree / "file").write_text(original)
            (patches / "series").write_text("case.patch\n" if patch_text else "")
            if patch_text:
                (patches / "case.patch").write_text(patch_text)
            result = subprocess.run(
                ["sh", str(ROOT / "apply-series.sh"), str(patches)],
                cwd=tree,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(result.returncode == 0, expected, result.stdout + result.stderr)
            contents = "a\nB\nc\n" if expected and patch_text else original
            self.assertEqual((tree / "file").read_text(), contents)

    def test_clean_and_empty_series(self):
        patch = "--- a/file\n+++ b/file\n@@ -1,3 +1,3 @@\n a\n-b\n+B\n c\n"
        self.run_case("a\nb\nc\n", patch, True)
        self.run_case("a\nb\nc\n", "", True)

    def test_rejects_reversed_offset_and_fuzz(self):
        patch = "--- a/file\n+++ b/file\n@@ -1,3 +1,3 @@\n a\n-b\n+B\n c\n"
        for text in ("a\nB\nc\n", "extra\na\nb\nc\n", "x\nb\nc\n"):
            with self.subTest(text=text):
                self.run_case(text, patch, False)

    def test_rejects_partial_application(self):
        patch = (
            "--- a/file\n+++ b/file\n@@ -1,3 +1,3 @@\n a\n-b\n+B\n c\n"
            "@@ -5,3 +5,3 @@\n e\n-f\n+F\n g\n"
        )
        self.run_case("a\nb\nc\nd\ne\nwrong\ng\n", patch, False)


MODELS_PATH = ROOT / "models.json"
ASSUMED_PHRASE = "If this assumption is wrong,"
SCRATCH_MARKERS = (r"\.sessions", "reports/", "refs/", "ledger", r"\blane\b", "L1-", "review/", "/Users", "orchestrator")
ALLOWED_BASES = {"documented", "assumed"}
SOURCE_NAMES = ("Technical Reference Manual", "TRM", "ESP-IDF", "ESP32 Series Datasheet", "IEEE", "RFC")
MIN_CONSEQUENCE_TAIL = 40


def load_model_entries() -> list[dict]:
    return json.loads(MODELS_PATH.read_text(encoding="utf-8"))


def all_rules() -> list[tuple[str, dict]]:
    return [(model["name"], rule) for model in load_model_entries() for rule in model["rules"]]


def test_models_file_loads_through_record_reader():
    models = record.models(MODELS_PATH)
    assert models
    assert all(model.rules for model in models)


def test_rule_ids_are_unique_within_each_model():
    for model in load_model_entries():
        ids = [rule["id"] for rule in model["rules"]]
        assert len(ids) == len(set(ids)), model["name"]


def test_every_rule_has_reference_and_text():
    for name, rule in all_rules():
        assert rule["reference"].strip(), (name, rule["id"])
        assert rule["text"].strip(), (name, rule["id"])


def test_rule_basis_is_documented_or_assumed_only():
    for name, rule in all_rules():
        assert rule["basis"] in ALLOWED_BASES, (name, rule["id"])


def test_references_and_text_name_no_scratch_paths():
    for name, rule in all_rules():
        combined = f"{rule['reference']} {rule['text']}"
        for pattern in SCRATCH_MARKERS:
            assert re.search(pattern, combined) is None, (name, rule["id"], pattern)


def test_model_names_are_unique():
    names = [model["name"] for model in load_model_entries()]
    assert len(names) == len(set(names))


def test_assumed_rules_say_what_follows_if_wrong():
    for name, rule in all_rules():
        if rule["basis"] == "assumed":
            assert ASSUMED_PHRASE in rule["text"], (name, rule["id"])


def test_consequence_has_a_reasonable_tail():
    for name, rule in all_rules():
        if rule["basis"] == "assumed":
            tail = rule["text"].split(ASSUMED_PHRASE, 1)[1]
            assert len(tail.strip()) >= MIN_CONSEQUENCE_TAIL, (name, rule["id"])


def test_documented_rules_cite_a_source_and_carry_no_consequence():
    for name, rule in all_rules():
        if rule["basis"] == "documented":
            assert not rule["reference"].startswith("none"), (name, rule["id"])
            assert any(source in rule["reference"] for source in SOURCE_NAMES), (name, rule["id"])
            assert ASSUMED_PHRASE not in rule["text"], (name, rule["id"])


def load_reset_loop():
    spec = importlib.util.spec_from_file_location("reset_loop", ROOT / "reset-loop.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def burst_events(schedule, delays=None):
    delays = delays or {}
    return "trace-lab 1\n" + "".join(
        f"U {at + delays.get(index, 0)} {byte}\n" for index, (at, byte) in enumerate(schedule)
    )


def test_burst_accepts_only_whole_and_punctual_bytes():
    reset_loop = load_reset_loop()
    schedule = reset_loop.BURST_SCHEDULE
    latest = reset_loop.LATEST_EVENT_NS
    assert reset_loop.burst_passes(burst_events(schedule))
    assert reset_loop.burst_passes(burst_events(schedule, {1: latest}))
    assert not reset_loop.burst_passes(burst_events(schedule, {1: latest + 1}))
    assert not reset_loop.burst_passes(burst_events(schedule, {1: -1}))
    assert not reset_loop.burst_passes(burst_events(schedule[:-1]))
    assert not reset_loop.burst_passes("")


def test_burst_timeout_outlasts_the_next_bytes():
    reset_loop = load_reset_loop()
    timeout_bits = 8 * (reset_loop.UART_TIMEOUT_WITHOUT_WAKING >> 24 & 0x7F)
    full_threshold = reset_loop.UART_TIMEOUT_WITHOUT_WAKING & 0x7F
    assert timeout_bits > 2 * reset_loop.BITS_PER_BYTE
    assert len(reset_loop.BURST_SCHEDULE) == 21 < full_threshold
    assert reset_loop.BURST_SCHEDULE[-1][0] < reset_loop.BURST_RUN_NS
