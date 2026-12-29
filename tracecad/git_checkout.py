"""Deterministic, explicitly pinned exports into a local Git checkout."""

import base64
import binascii
import fnmatch
import hashlib
import ipaddress
import json
import os
import re
import subprocess
import tempfile
from pathlib import Path, PurePosixPath
from urllib.parse import quote, urlsplit

import httpx

from .store import IDENTIFIER, SLUG, SOURCE_FILES

REF = re.compile(r"[A-Za-z][A-Za-z0-9_-]{0,63}\Z")
TARGET = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}\Z")
DIGEST = re.compile(r"[0-9a-f]{64}\Z")
DIAGNOSTIC_FILE = "diagnostic-suite.json"
SOURCE_DIRS = {"src", "include", "lib", "test", "tests", "tools", "components", "main"}
ROOT_FILES = {"platformio.ini", "CMakeLists.txt", "sdkconfig.defaults", "Makefile", "partitions.csv"}
EXCLUDED = {".git", ".github", "hardware", ".pio", "build", "dist", "__pycache__", "node_modules"}
PRIVATE = {".ssh", ".aws", ".gnupg", "id_rsa", "id_ed25519", "credentials", "secrets"}


def _git(root: Path, *args: str) -> bytes:
    try:
        return subprocess.run(
            ["git", *args], cwd=root, check=True, capture_output=True
        ).stdout
    except (OSError, subprocess.CalledProcessError) as error:
        raise ValueError("Git command failed") from error


def _root(root: Path) -> Path:
    root = root.resolve()
    if Path(os.fsdecode(_git(root, "rev-parse", "--show-toplevel")).strip()).resolve() != root:
        raise ValueError("run from the Git repository root")
    return root


def _safe_path(root: Path, value: str) -> Path:
    if not isinstance(value, str) or "\\" in value or "\0" in value:
        raise ValueError("invalid path")
    path = PurePosixPath(value)
    if (path.is_absolute() or value not in {".", path.as_posix()} or
            any(part in {".", ".."} for part in path.parts)):
        raise ValueError("invalid path")
    current = root
    for part in path.parts:
        current /= part
        if current.is_symlink():
            raise ValueError("symlink in managed path")
    return root / path


def _excluded(parts: tuple[str, ...]) -> bool:
    return any(part.lower() in EXCLUDED or part.lower() in PRIVATE or part.lower().startswith(".env")
               or part.lower().endswith(
        (".key", ".pem", ".p12", ".pfx", ".crt", ".der")
    ) for part in parts)


def _selected(path: PurePosixPath) -> bool:
    parts = path.parts
    if not parts or _excluded(parts):
        return False
    if len(parts) > 1:
        return parts[0] in SOURCE_DIRS
    name = parts[0]
    return (name in ROOT_FILES or fnmatch.fnmatchcase(name, "requirements*.txt")
            or path.suffix in {".ino", ".c", ".cpp", ".h"})


def _firmware_digest(root: Path, mapping: str) -> str:
    _safe_path(root, mapping)
    if _excluded(PurePosixPath(mapping).parts):
        raise ValueError("firmware mapping overlaps an excluded directory")
    prefix = "" if mapping == "." else mapping + "/"
    records = []
    for entry in _git(root, "ls-files", "--stage", "-z").split(b"\0"):
        if not entry:
            continue
        metadata, filename = entry.split(b"\t", 1)
        mode, oid, stage = metadata.decode("ascii").split()
        name = os.fsdecode(filename)
        if not name.startswith(prefix):
            continue
        relative = name[len(prefix):]
        if not _selected(PurePosixPath(relative)):
            continue
        if stage != "0" or mode not in {"100644", "100755"}:
            raise ValueError("firmware contains an unsafe Git index entry")
        path = _safe_path(root, name)
        if not path.is_file() or _git(root, "hash-object", "--", name).strip() != oid.encode():
            raise ValueError(f"firmware file differs from index: {name}")
        records.append((name, oid))
    payload = b"".join(os.fsencode(name) + b"\0" + oid.encode() + b"\n" for name, oid in sorted(records))
    return hashlib.sha256(payload).hexdigest()


def _validate_manifest(manifest: dict) -> None:
    try:
        if (not isinstance(manifest, dict)
                or set(manifest) - {"diagnostic_suite"} != {"version", "project", "revision", "files", "chips", "assignments"}
                or not SLUG.fullmatch(manifest["project"]) or not IDENTIFIER.fullmatch(manifest["revision"])
                or manifest["version"] != 1 or not isinstance(manifest["files"], dict)
                or set(manifest["files"]) != set(SOURCE_FILES)
                or not isinstance(manifest["chips"], dict) or not isinstance(manifest["assignments"], dict)):
            raise ValueError("invalid snapshot manifest")
        if "diagnostic_suite" in manifest and (not isinstance(manifest["diagnostic_suite"], str)
                                                or not DIGEST.fullmatch(manifest["diagnostic_suite"])):
            raise ValueError("invalid diagnostic suite digest")
        if any(not isinstance(digest, str) or not DIGEST.fullmatch(digest)
               for digest in manifest["files"].values()):
            raise ValueError("invalid snapshot file digest")
        if any(not isinstance(ref, str) or not REF.fullmatch(ref) or not isinstance(part, str)
               for ref, part in manifest["chips"].items()):
            raise ValueError("invalid snapshot chips")
        if any(not isinstance(ref, str) or not REF.fullmatch(ref)
               or not isinstance(digest, str) or not DIGEST.fullmatch(digest)
               for ref, digest in manifest["assignments"].items()):
            raise ValueError("invalid snapshot assignments")
    except (KeyError, TypeError, AttributeError) as error:
        raise ValueError("invalid snapshot manifest") from error


def _validate_snapshot(data: dict, project: str | None = None, revision: str | None = None) -> dict:
    try:
        manifest = data["manifest"]
        _validate_manifest(manifest)
        if ((project is not None and manifest["project"] != project)
                or (revision is not None and manifest["revision"] != revision)
                or not isinstance(data["files"], dict)
                or set(data["files"]) != set(SOURCE_FILES) | ({DIAGNOSTIC_FILE} if "diagnostic_suite" in manifest else set())
                or any(not isinstance(value, str) for value in data["files"].values())):
            raise ValueError("invalid snapshot manifest")
        return manifest
    except (KeyError, TypeError, AttributeError) as error:
        raise ValueError("invalid snapshot") from error


def _snapshot(data: dict, project: str | None = None, revision: str | None = None) -> tuple[dict, dict]:
    try:
        manifest = _validate_snapshot(data, project, revision)
        files = {}
        for name in data["files"]:
            content = base64.b64decode(data["files"][name], validate=True)
            digest = manifest["diagnostic_suite"] if name == DIAGNOSTIC_FILE else manifest["files"][name]
            if hashlib.sha256(content).hexdigest() != digest:
                raise ValueError("snapshot digest mismatch")
            files[name] = content
        return dict(manifest), files
    except (KeyError, TypeError, AttributeError, binascii.Error) as error:
        raise ValueError("invalid snapshot") from error


def fetch(store, name: str, revision: str, url: str | None, ticket: str | None = None) -> dict:
    if not SLUG.fullmatch(name) or not IDENTIFIER.fullmatch(revision):
        raise ValueError("invalid project or revision")
    if not url:
        from .git_tracking import snapshot

        data = snapshot(store, name, revision)
        _validate_snapshot(data, name, revision)
        return data
    parsed = urlsplit(url)
    try:
        loopback = parsed.hostname == "localhost" or ipaddress.ip_address(parsed.hostname).is_loopback
    except ValueError:
        loopback = False
    if (not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment
            or parsed.scheme not in {"https", "http"} or (parsed.scheme != "https" and not loopback)):
        raise ValueError("snapshot URL must use HTTPS or loopback HTTP")
    token = os.environ.get("TRACE_TOKEN")
    headers = ({"X-Trace-Ticket": ticket} if ticket else
               {"Authorization": f"Bearer {token}"} if token else {})
    endpoint = f"{url.rstrip('/')}/api/projects/{quote(name)}/revisions/{quote(revision)}/snapshot"
    options = {"trust_env": False} if loopback else {}
    response = httpx.get(endpoint, headers=headers, follow_redirects=False, timeout=30, **options)
    if response.status_code == 401 and "www-authenticate" not in response.headers:
        raise ValueError("The ticket is missing or has expired; call project_git_snapshot again for a new --ticket.")
    response.raise_for_status()
    data = response.json()
    _validate_snapshot(data, name, revision)
    return data


def _read_manifest(root: Path) -> dict:
    path = _safe_path(root, "trace.json")
    try:
        manifest = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(manifest, dict) or not isinstance(manifest["firmware"], dict):
            raise TypeError("invalid checkout manifest")
        snapshot_manifest = {key: value for key, value in manifest.items() if key != "firmware"}
        _validate_manifest(snapshot_manifest)
        return manifest
    except (OSError, KeyError, TypeError, AttributeError, json.JSONDecodeError) as error:
        raise ValueError("invalid checkout manifest") from error


def checkout_project(root: Path) -> str:
    return _read_manifest(_root(root))["project"]


def _check(root: Path, *, update_firmware: bool) -> dict:
    root = _root(root)
    manifest = _read_manifest(root)
    digests = dict(manifest["files"])
    if "diagnostic_suite" in manifest:
        digests[DIAGNOSTIC_FILE] = manifest["diagnostic_suite"]
    for name, digest in digests.items():
        path = _safe_path(root, f"hardware/{name}")
        if (not isinstance(digest, str) or not DIGEST.fullmatch(digest) or not path.is_file()
                or hashlib.sha256(path.read_bytes()).hexdigest() != digest):
            raise ValueError(f"hardware file differs from manifest: {name}")
    for ref, item in manifest["firmware"].items():
        if (not isinstance(ref, str) or not REF.fullmatch(ref) or ref not in manifest["chips"]
                or not isinstance(item, dict)
                or set(item) != {"path", "target", "source_sha256", "provenance"}
                or not isinstance(item["target"], str) or not TARGET.fullmatch(item["target"])
                or item["provenance"] != "asserted" or not isinstance(item["source_sha256"], str)
                or not DIGEST.fullmatch(item["source_sha256"])):
            raise ValueError(f"firmware differs from manifest: {ref}")
        if not _safe_path(root, item["path"]).is_dir():
            raise ValueError(f"firmware directory is missing: {ref}")
        digest = _firmware_digest(root, item["path"])
        if update_firmware:
            item["source_sha256"] = digest
        elif item["source_sha256"] != digest:
            raise ValueError(f"firmware differs from manifest: {ref}")
    return manifest


def check(root: Path) -> dict:
    return _check(root, update_firmware=False)


def _replace_file(path: Path, content: bytes) -> None:
    descriptor, temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(content)
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def _write(root: Path, manifest: dict, files: dict) -> None:
    for name, content in files.items():
        path = _safe_path(root, f"hardware/{name}")
        path.parent.mkdir(parents=True, exist_ok=True)
        _replace_file(path, content)
    content = json.dumps(manifest, sort_keys=True, indent=2, ensure_ascii=False) + "\n"
    _replace_file(_safe_path(root, "trace.json"), content.encode("utf-8"))


def _reserved_outputs(root: Path, paths: list[str]) -> None:
    reserved = set(_git(root, "ls-files", "-z").split(b"\0")) - {b""}
    head = subprocess.run(
        ["git", "rev-parse", "--verify", "--quiet", "HEAD"], cwd=root, capture_output=True, check=False
    )
    if head.returncode == 0:
        reserved.update(_git(root, "ls-tree", "-r", "--name-only", "-z", "HEAD").split(b"\0"))
    elif head.returncode != 1:
        raise ValueError("cannot inspect Git HEAD")
    for output in paths:
        name = os.fsencode(output)
        if any(entry == name or entry.startswith(name + b"/") or name.startswith(entry + b"/")
               for entry in reserved if entry):
            raise ValueError(f"output reserved by Git: {output}")


def _require_clean_managed(root: Path, paths: list[str]) -> None:
    entries = _git(root, "ls-files", "-v", "-z", "--", *paths).split(b"\0")
    flags = {os.fsdecode(entry[2:]): entry[:1] for entry in entries if entry}
    if any(flags.get(path) != b"H" for path in paths):
        raise ValueError("managed files have uncommitted changes or index flags")
    if _git(root, "status", "--porcelain=v1", "-z", "--untracked-files=all", "--", *paths):
        raise ValueError("managed files have uncommitted changes")


def initialize(root: Path, data: dict, mappings: list[str]) -> dict:
    root = _root(root)
    manifest, files = _snapshot(data)
    if _safe_path(root, "trace.json").exists():
        raise ValueError("checkout already initialized")
    for name in files:
        if _safe_path(root, f"hardware/{name}").exists():
            raise ValueError("hardware file already exists")
    firmware = {}
    templates = []
    for mapping in mappings:
        try:
            ref, path, target = mapping.split(":")
        except ValueError as error:
            raise ValueError("firmware mapping must be REF:PATH:TARGET") from error
        if (not REF.fullmatch(ref) or ref not in manifest["chips"] or ref in firmware
                or not TARGET.fullmatch(target)):
            raise ValueError("invalid firmware mapping")
        directory = _safe_path(root, path)
        if not directory.exists():
            if path != f"firmware/{ref}":
                raise ValueError("only firmware/REF may be created")
            templates.append((ref, directory))
        elif not directory.is_dir():
            raise ValueError("firmware path must be a directory")
        firmware[ref] = {"path": path, "target": target,
                         "source_sha256": _firmware_digest(root, path), "provenance": "asserted"}
    outputs = ["trace.json", *(f"hardware/{name}" for name in files)]
    outputs.extend(f"firmware/{ref}/README.md" for ref, _ in templates)
    _reserved_outputs(root, outputs)
    manifest["firmware"] = firmware
    for ref, directory in templates:
        directory.mkdir(parents=True)
        (directory / "README.md").write_text(
            f"# Firmware for {ref}\n\nPlace firmware sources here and stage them with Git.\n", encoding="utf-8"
        )
    _write(root, manifest, files)
    return manifest


def sync(root: Path, data: dict) -> dict:
    root = _root(root)
    previous = _check(root, update_firmware=True)
    manifest, files = _snapshot(data, project=previous["project"])
    for ref in previous["firmware"]:
        if ref not in manifest["chips"]:
            raise ValueError(f"firmware reference is absent from new revision: {ref}")
    manifest["firmware"] = previous["firmware"]
    if manifest == _read_manifest(root) and all(
        (root / "hardware" / name).read_bytes() == content for name, content in files.items()
    ):
        return manifest
    paths = ["trace.json", *(f"hardware/{name}" for name in SOURCE_FILES)]
    companion = f"hardware/{DIAGNOSTIC_FILE}"
    if "diagnostic_suite" in previous:
        paths.append(companion)
    _require_clean_managed(root, paths)
    if "diagnostic_suite" not in previous and "diagnostic_suite" in manifest:
        if _safe_path(root, companion).exists():
            raise ValueError("hardware file already exists")
        _reserved_outputs(root, [companion])
    _write(root, manifest, files)
    if "diagnostic_suite" in previous and "diagnostic_suite" not in manifest:
        _safe_path(root, companion).unlink()
    return manifest
