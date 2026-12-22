"""Pin helpers shared by the host build and the build container (standard library only)."""

import hashlib
import re

KEY_KIND = "synthetic-test-key"
ARTIFACTS = ("firmware.bin", "firmware.elf", "bootloader.bin", "partitions.bin")
OUTPUT_FILES = (*ARTIFACTS, "build.json")
# The words a build's record names its subject with. The tool's table and the record writer's choices
# are both built from this definition.
FIRMWARE_IMAGE = "firmware-image"
PROFILE_IMAGE = "profile-image"
TEST_KEY_IMAGE = "test-key-image"
FIXTURE_SUBJECT = "fixture"
SUBJECTS = (FIRMWARE_IMAGE, PROFILE_IMAGE, TEST_KEY_IMAGE, FIXTURE_SUBJECT)
FIXTURE_FILES = ("platformio.ini", "src/main.cpp", "src/rmt_timer.cpp")
CONTROLLER_FILES = ("relay_controller.cpp", "relay_controller.h", "pulse_state.h")
# The string as the image holds it: GCC compiles printf("...\\n") to puts("..."), so the image has a
# NUL where the source had a newline. Either byte ends the text. The text must start after a
# non-printable byte, so a longer or prefixed string does not count.
TRACE_TARGET_PATTERN = re.compile(rb"(?<![\x20-\x7e])TRACE_TARGET native-rmt[\n\x00]")
KIND_DIGEST_PREFIX = "public-sha256: "
# requirements-ci.txt pins cryptography 51.0.1 for release signing; the esptool pin (45.0.7) is the one PlatformIO's esptool needs.
RELEASE_ONLY = frozenset({"cryptography"})
TOOLCHAIN_PATH = "/toolchain-xtensa-esp32/"
REQUIREMENT = re.compile(r"([A-Za-z0-9][A-Za-z0-9._-]*)==(\S+)")
PINNED_LINE = re.compile(r"([A-Za-z0-9][A-Za-z0-9._-]*)==(\S+)\s+--hash=sha256:([0-9a-f]{64})")  # fullmatch: one hash only


def normalize(name: str) -> str:
    return name.lower().replace("_", "-")


def entries(text: str):
    for raw in text.splitlines():
        line = raw.strip()
        if line and not line.startswith("#"):
            yield line


def requirement(line: str) -> tuple[str, str]:
    found = REQUIREMENT.match(line)
    if found is None:
        raise ValueError(f"not an exact requirement: {line}")
    return found.group(1), found.group(2)


def parse_pins(text: str) -> dict[tuple[str, str], str]:
    """Map (normalized name, version) to the SHA-256 of a hash-pinned requirements file."""
    pins: dict[tuple[str, str], str] = {}
    for line in entries(text):
        found = PINNED_LINE.fullmatch(line)
        if found is None:
            raise ValueError(f"requirement lacks an exact version and a sha256: {line}")
        pins[(normalize(found.group(1)), found.group(2))] = found.group(3)
    return pins


def pio_requirements(requirements_ci: str, esptool_ci: str) -> str:
    """Exact versions for pip to download, without hashes; the esptool pins win."""
    versions: dict[str, str] = {}
    for line in entries(requirements_ci):
        name, version = requirement(line)
        if normalize(name) not in RELEASE_ONLY:
            versions[normalize(name)] = f"{name}=={version}"
    for line in entries(esptool_ci):
        name, version = requirement(line)
        versions[normalize(name)] = f"{name}=={version}"
    return "".join(versions[name] + "\n" for name in sorted(versions))


def kind_file(public_pem: bytes) -> str:
    """The KIND marker: the test key kind, then the SHA-256 of the public key file."""
    return f"{KEY_KIND}\n{KIND_DIGEST_PREFIX}{hashlib.sha256(public_pem).hexdigest()}\n"


def parse_kind(text: str) -> tuple[str, str]:
    """Return (kind, public key digest); ValueError when the marker lacks either line."""
    lines = text.splitlines()
    if len(lines) != 2 or not lines[1].startswith(KIND_DIGEST_PREFIX):
        raise ValueError("a KIND marker has a kind line and a digest line")
    digest = lines[1][len(KIND_DIGEST_PREFIX):]
    if not re.fullmatch(r"[0-9a-f]{64}", digest):
        raise ValueError("the KIND digest is not a SHA-256")
    return lines[0], digest


def apply_toolchain(lock_text: str, arch: str, toolchain: dict) -> str:
    """Return the lock with its toolchain line replaced for arm64; amd64 keeps the lock as it is.

    The override must name the same package, name and version as the lock's line; a lock
    that moved to another toolchain must not build silently with the old one.
    """
    lines = lock_text.splitlines(keepends=True)
    found = [index for index, line in enumerate(lines) if TOOLCHAIN_PATH in line]
    if len(found) != 1:
        raise ValueError("the lock must hold exactly one toolchain line")
    if arch != "arm64":
        return lock_text
    fields = lines[found[0]].split()
    if len(fields) != 3:
        raise ValueError("the lock's toolchain line is malformed")
    package_id, _, url = fields
    parts = url.split("/")
    lock_name, lock_version = parts[-3], parts[-2]
    wanted = (str(toolchain["id"]), toolchain["name"], toolchain["version"])
    if (package_id, lock_name, lock_version) != wanted:
        raise ValueError(
            f"the firmware lock's toolchain is {lock_name} {lock_version} (package {package_id}), "
            f"but locks/linux-arm64.json pins {toolchain['name']} {toolchain['version']} "
            f"(package {toolchain['id']}); update locks/linux-arm64.json to match the lock"
        )
    if "linux_aarch64" not in toolchain["url"]:
        raise ValueError("the arm64 toolchain must be a linux_aarch64 archive")
    lines[found[0]] = f"{package_id}\t{toolchain['sha256']}\t{toolchain['url']}\n"
    return "".join(lines)


def wheel_source(
    file_name: str,
    digest: str,
    firmware_pins: dict[tuple[str, str], str],
    arch: str,
    tool_wheels: dict[str, str],
) -> str | None:
    """'firmware' or 'tool' for the pin that matched the wheel; None when nothing matched."""
    name, version = file_name.split("-")[:2]
    if firmware_pins.get((normalize(name), version)) == digest:
        return "firmware"
    if arch == "arm64" and tool_wheels.get(file_name) == digest:
        return "tool"
    return None


def check_wheel(
    file_name: str,
    digest: str,
    firmware_pins: dict[tuple[str, str], str],
    arch: str,
    tool_wheels: dict[str, str],
) -> str | None:
    """None when the wheel is pinned; otherwise the reason it is refused."""
    if wheel_source(file_name, digest, firmware_pins, arch, tool_wheels) is None:
        return f"{file_name}: sha256 {digest} is not pinned"
    return None
