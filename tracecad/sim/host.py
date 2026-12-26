"""Size the shared solver limit separately from the workers a new pool can start now."""

import argparse
import ctypes
import logging
import os
import re
import resource
import stat
import subprocess
import sys
from collections.abc import Iterator
from dataclasses import dataclass
from functools import lru_cache
from multiprocessing import process, resource_tracker, spawn
from pathlib import Path
from typing import Literal

MAX_WORKERS = 64
_COORDINATOR_RESERVE_BYTES = 256 * 1024 * 1024
_ASSUMED_MEMORY_BYTES = 2 * 1024 * 1024 * 1024  # What the supplied container files give the application.
_NATIVE_WORKER_BYTES = 128 * 1024 * 1024
_CONTAINER_WORKER_BYTES = 320 * 1024 * 1024
_MAX_CPU_ID = 16384
_MAX_PROC_ENTRIES = 4096
_PROBE_TIMEOUT_S = 3
_PRELOAD_FILE = Path("/etc/ld.so.preload")
_MAX_PRELOAD_BYTES = 64 * 1024
_DESCRIPTOR_RESERVE = 64
_DESCRIPTORS_PER_WORKER = 6
_COORDINATOR_TASK_RESERVE = 2
_GUARD_TASKS = 1
_NATIVE_SOLVER_TASKS = 2
_CONTAINER_SOLVER_TASKS = 32  # Isolated solver's 16-task limit plus room for the Docker client.
_MAX_NAMESPACE_DEPTH = 6
_MAX_NAMESPACE_BRANCHES = 4096
_MEMTOTAL_RE = re.compile(r"^MemTotal:\s+(\d+)\s+kB\b", re.MULTILINE)
_PROC = Path("/proc")
_SYS_CPU = Path("/sys/devices/system/cpu")
_PROC_CGROUP = Path("/proc/self/cgroup")
_PROC_MOUNTINFO = Path("/proc/self/mountinfo")
_PROC_MEMINFO = Path("/proc/meminfo")
_V1_CONTROLLERS = frozenset(("cpu", "cpuset", "memory", "pids"))
_LOG = logging.getLogger(__name__)


@dataclass(frozen=True)
class _CgroupEntry:
    controllers: frozenset[str]
    raw_path: str


@dataclass(frozen=True)
class _CgroupMount:
    kind: Literal["v1", "v2"]
    mount_point: Path
    mount_root: str
    controllers: frozenset[str] = frozenset()


@dataclass(frozen=True)
class _CgroupChain:
    kind: Literal["v1", "v2"]
    directories: tuple[Path, ...]
    resolved: bool = True


def cpu_lanes() -> int:
    """Physical or performance CPU cores permitted by affinity, cpuset and processor quota."""
    if sys.platform == "darwin":
        return _darwin_performance_cores()
    try:
        return _linux_cores()
    except (OSError, ValueError) as error:
        _warn_once(f"Using one simulation worker: cannot determine CPU capacity: {error}")
        return 1


def machine_cores() -> int:
    """Physical or performance CPU cores that this process may use, whatever processor quota its container has."""
    if sys.platform == "darwin":
        return _darwin_performance_cores()
    return _linux_physical_cores(_online_cpus(_allowed_cpus(), _SYS_CPU), _SYS_CPU)


def solver_lanes() -> int:
    """Shared ceiling from CPU and configured memory. Occupied lanes still count toward it."""
    lanes = cpu_lanes()
    if lanes <= 1:
        return 1
    try:
        memory = _host_memory_bytes()
        if not memory:
            return 1
        if sys.platform == "linux":
            for limit, _ in _memory_limits():
                memory = min(memory, limit)
        return min(lanes, _memory_slots(memory))
    except (OSError, ValueError) as error:
        _warn_once(f"Using one simulation worker: cannot determine memory capacity: {error}")
        return 1


def container_memory_bytes() -> int | None:
    """The smallest memory limit of the control groups around this process, or None without one.

    Where a group cannot be read, it may have a limit, so the usual one of our containers is assumed for it.
    """
    if sys.platform != "linux":
        return None
    smallest = None
    try:
        for limit, _ in _memory_limits():
            smallest = limit if smallest is None else min(smallest, limit)
    except (OSError, ValueError) as error:
        smallest = min(smallest or _ASSUMED_MEMORY_BYTES, _ASSUMED_MEMORY_BYTES)
        _warn_once(f"Assuming a memory limit of {smallest >> 20} MiB: cannot read all control groups: {error}")
    return smallest


def memory_bytes() -> int:
    """All the memory that this machine or container has, used or not."""
    physical, limit = _host_memory_bytes(), container_memory_bytes()
    if not physical:
        _warn_once(f"Assuming at most {_ASSUMED_MEMORY_BYTES >> 20} MiB of memory: this machine does not report its size")
        physical = _ASSUMED_MEMORY_BYTES
    return min(physical, limit) if limit else physical


@lru_cache(maxsize=16)
def _warn_once(message: str) -> None:
    """Every simulation asks again, and the answer stays the same."""
    _LOG.warning(message)


def pool_capacity(requested: int | None = None, *, maximum: int = MAX_WORKERS) -> int:
    """Size a new pool before starting workers. None also applies the CPU and host memory ceiling.

    Both modes check descriptors and live Linux task and cgroup memory budgets. These already
    reflect existing workers. Do not subtract active solver tickets from this count.
    Native preload or audit settings select one worker without launching a sizing child.
    Numerical demand assumes ordinary spawn startup, not arbitrary hook-dependent settings.
    """
    if maximum < 1:
        raise ValueError("worker limit must be positive")
    if requested is not None and requested < 1:
        raise ValueError("requested workers must be positive")
    if maximum == 1 or requested == 1:
        return 1
    lanes = min(solver_lanes() if requested is None else requested, maximum, _descriptor_slots() or maximum)
    if lanes <= 1:
        return 1
    try:
        _check_native_loader()  # Also covers hosts without a finite task budget to probe.
        if sys.platform != "linux":
            return lanes
        lanes = _available_memory_slots(lanes)
        if lanes <= 1:
            return 1
        lanes = _task_slots(lanes)
        # Another job can consume memory during the UID and numerical probes.
        return _available_memory_slots(lanes) if lanes > 1 else 1
    except (OSError, ValueError) as error:
        _LOG.warning("Using one simulation worker: cannot determine pool capacity: %s", error)
        return 1


def worker_request(text: str) -> int | None:
    """Validate during argument parsing, leaving automatic sizing until the coordinator is ready."""
    if text == "auto":
        return None
    try:
        workers = int(text, 10)
    except ValueError:
        raise argparse.ArgumentTypeError(
            f"expected 'auto' or a whole number from 1 to {MAX_WORKERS}, not {text!r}"
        ) from None
    if not 1 <= workers <= MAX_WORKERS:
        raise argparse.ArgumentTypeError(f"workers must be from 1 to {MAX_WORKERS}, not {workers}")
    return workers


def _descriptor_slots() -> int | None:
    try:
        soft, _ = resource.getrlimit(resource.RLIMIT_NOFILE)
        if soft == resource.RLIM_INFINITY:
            return None
        reserve = max(_DESCRIPTOR_RESERVE, _open_descriptor_count() + 48)
    except (OSError, ValueError) as error:
        _LOG.warning("Using one simulation worker: cannot determine descriptor capacity: %s", error)
        return 1
    return max(1, (soft - reserve) // _DESCRIPTORS_PER_WORKER)


def _open_descriptor_count() -> int:
    for directory in (Path("/proc/self/fd"), Path("/dev/fd")):
        try:
            return len(os.listdir(directory))
        except OSError:
            continue
    raise OSError("cannot count open descriptors")


def _task_slots(lanes: int) -> int:
    available = _task_headroom()
    if available is None:
        return lanes
    tracker = 0 if _resource_tracker_running() else 1
    reserve = tracker + _COORDINATOR_TASK_RESERVE
    if available - reserve < 2 * _worker_task_demand(1):
        return 1
    numerical = _numerical_threads_per_worker()
    if numerical is None:
        _LOG.warning("Using one simulation worker: could not bound numerical thread pools")
        return 1
    current = _task_headroom()
    if current is not None:
        available = min(available, current)
    return max(1, min(lanes, (available - reserve) // _worker_task_demand(numerical)))


def _task_headroom() -> int | None:
    pids = _cgroup_pids_headroom()
    if pids is not None and pids < 2 * _worker_task_demand(1):
        return pids
    budgets = (pids, _user_task_headroom())
    return min((n for n in budgets if n is not None), default=None)


def _cgroup_pids_headroom() -> int | None:
    headrooms: list[int] = []
    for chain in _cgroup_chains("pids"):
        if not chain.resolved:
            return 0
        for directory, raw_max in _limits(chain, "pids", "pids.max"):
            if raw_max == "max":
                continue
            current = _unsigned(_control(directory / "pids.current"))
            headrooms.append(max(0, _unsigned(raw_max) - current))
    return min(headrooms) if headrooms else None


def _user_task_headroom() -> int | None:
    """Ask Linux about all threads charged to our real UID, even in other PID namespaces."""
    soft, _ = resource.getrlimit(resource.RLIMIT_NPROC)
    if soft == resource.RLIM_INFINITY:
        return None
    mapping = (_control(_PROC / "self/uid_map") or "").split()
    if mapping != ["0", "0", "4294967295"]:
        raise ValueError("an ancestor user namespace can impose a separate task ceiling")
    if os.getuid() == 0:
        return None
    if soft < 2 * _worker_task_demand(1):
        return 0
    return _probe("_measure_user_headroom")


def _measure_user_headroom() -> int:
    """Only in a disposable interpreter: find the lowest soft limit admitting one thread."""
    import threading

    soft, hard = resource.getrlimit(resource.RLIMIT_NPROC)
    # /proc can hide same-UID tasks, and loadavg counts unrelated UIDs. The
    # kernel checks every thread creation against the actual charge instead.
    low, high = 2, soft + 1
    while low < high:
        limit = (low + high) // 2
        resource.setrlimit(resource.RLIMIT_NPROC, (limit, hard))
        thread = threading.Thread()
        try:
            thread.start()
        except RuntimeError:
            low = limit + 1
        else:
            thread.join()
            high = limit
    # The probe interpreter and its thread will both be gone at allocation.
    return soft - low + 2 if low <= soft else 0


def _resource_tracker_running() -> bool:
    tracker = getattr(resource_tracker, "_resource_tracker", None)
    return getattr(tracker, "_fd", None) is not None


def _worker_task_demand(numerical_threads: int) -> int:
    isolated = bool(os.environ.get("TRACE_NGSPICE_IMAGE", "").strip())
    solver_tasks = _CONTAINER_SOLVER_TASKS if isolated else _NATIVE_SOLVER_TASKS
    return numerical_threads + _GUARD_TASKS + solver_tasks


def _numerical_threads_per_worker() -> int | None:
    """Estimate ordinary spawn demand without initializing or reconfiguring BLAS in the caller.

    At Python startup the probe uses spawn's flags and sys.argv. Its -c program replaces
    spawn_main, so sys.orig_argv differs. Hooks that depend on that program, change the
    alarm or start other processes are outside this estimate and its cleanup guarantee.
    """
    try:
        return _probe("_measure_numerical_threads", spawn.get_command_line()) or None
    except (OSError, ValueError):
        return None


def _check_native_loader() -> None:
    """Native constructors run before even isolated Python can arm the probe's alarm."""
    # exec inherits the process environment. Direct putenv calls can bypass os.environ.
    getenv = getattr(ctypes.PyDLL(None), "getenv", None)
    if getenv is None:
        raise ValueError("cannot inspect inherited loader settings")
    getenv.argtypes = (ctypes.c_char_p,)
    getenv.restype = ctypes.c_char_p
    for name in ("LD_PRELOAD", "LD_AUDIT", "DYLD_INSERT_LIBRARIES"):
        if os.environ.get(name) or getenv(name.encode("ascii")):
            raise ValueError(f"{name} can run before the sizing deadline")
    if sys.platform != "linux":
        return
    try:
        fd = os.open(_PRELOAD_FILE, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
    except FileNotFoundError:
        return
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_size > _MAX_PRELOAD_BYTES:
            raise ValueError(f"cannot verify {_PRELOAD_FILE}")
        data = os.read(fd, info.st_size + 1)
    finally:
        os.close(fd)
    if len(data) != info.st_size or b"\0" in data:
        raise ValueError(f"invalid or incomplete {_PRELOAD_FILE}")
    if any(line.partition(b"#")[0].strip(b" \t") for line in data.split(b"\n")):
        raise ValueError(f"{_PRELOAD_FILE} can run code before the sizing deadline")


def _probe(measure: str, worker: list[str | bytes] | None = None) -> int:
    # POSIX preserves alarm across exec. Set it in an isolated interpreter
    # before a .pth file or sitecustomize can block, even if the caller dies.
    deadline = (
        "import os, resource, signal, sys\n"
        "resource.setrlimit(resource.RLIMIT_CORE, (0, 0))\n"
        "signal.signal(signal.SIGALRM, signal.SIG_DFL)\n"
        "signal.pthread_sigmask(signal.SIG_UNBLOCK, {signal.SIGALRM})\n"
        f"signal.alarm({_PROBE_TIMEOUT_S})\n"
    )
    paths = sys.path.copy()
    if not all(type(entry) is str for entry in paths):
        raise ValueError("unsupported worker import path")
    if "" in paths and process.ORIGINAL_DIR is not None:
        paths[paths.index("")] = process.ORIGINAL_DIR  # As in spawn.get_preparation_data.
    probe = (
        "import sys\n"
        f"sys.path[:] = {paths!a}\n"
        f"from tracecad.sim.host import {measure}\n"
        f"print({measure}())"
    )
    command: list[str | bytes] = [sys.executable, "-I", "-S", "-B", "-c"]
    if worker is None:
        command.append(deadline + probe)
    else:
        if len(worker) < 4 or worker[-3] != "-c" or worker[-1] != "--multiprocessing-fork":
            raise ValueError("unsupported worker startup")
        command.extend([deadline + "os.execv(sys.argv[1], sys.argv[1:])", *worker[:-2], probe, worker[-1]])
    _check_native_loader()  # Recheck before each launch, including the second UID sample.
    try:
        result = subprocess.run(
            command,
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            timeout=_PROBE_TIMEOUT_S, check=True,
        )
    except subprocess.SubprocessError as error:
        raise ValueError(f"{measure} probe did not complete") from error
    return _unsigned(result.stdout.strip().decode("ascii"))


def _measure_numerical_threads() -> int:
    """Count all live pools, including the worker itself, in the probe process only."""
    from importlib import import_module
    from importlib.util import find_spec

    import_module("shapely")  # Trace's geometry stack also loads NumPy.
    if find_spec("scipy") is not None:
        import_module("scipy.linalg")
    extra = import_module("numexpr").get_num_threads() if find_spec("numexpr") is not None else 0
    return _resident_numerical_threads(extra)


def _resident_numerical_threads(extra: int) -> int:
    # Count independent libraries once each. Idle pthread pools can be
    # resident already; a lazy team can start *in addition* to all of them.
    maps = (_PROC / "self/maps").read_text().splitlines()
    libraries = {line.split(maxsplit=5)[-1] for line in maps if ".so" in line}
    eager, lazy = 1 + extra, 0
    found_blas = False
    for path in libraries:
        name = Path(path).name.lower()
        if name.startswith("lib") and "blas" in name:
            count, resident = _blas_team(path)
            found_blas = True
            if resident:
                eager += count - 1
                continue
        elif name.startswith(("libgomp", "libomp", "libiomp", "libblis", "libmkl_rt", "libtbb.", "libtbb-")):
            count = _lazy_team(path)
            found_blas |= name.startswith(("libblis", "libmkl_rt"))
        elif name.startswith("libmkl") and not any(Path(p).name.startswith("libmkl_rt") for p in libraries):
            raise ValueError("MKL runtime limits unavailable")
        else:
            continue
        if count < 1:
            raise ValueError("invalid numerical team size")
        lazy += count - 1
    if not found_blas or extra < 0:
        raise ValueError("unknown numerical backend")
    return max(eager, len(os.listdir(_PROC / "self/task"))) + lazy


def _blas_team(path: str) -> tuple[int, bool]:
    """Return team width and whether this is a resident pthread pool."""
    library = ctypes.CDLL(path, mode=os.RTLD_NOLOAD)
    for prefix in ("scipy_openblas", "openblas"):
        for suffix in ("64_", "", "_64"):
            parallel = getattr(library, f"{prefix}_get_parallel{suffix}", None)
            threads = getattr(library, f"{prefix}_get_num_threads{suffix}", None)
            if parallel and threads:
                model, count = parallel(), threads()
                if model in (0, 1, 2) and count > 0:
                    return count, model == 1
                raise ValueError("invalid OpenBLAS configuration")
    if Path(path).name.startswith("libblas.so") and hasattr(library, "dgemm_") and hasattr(library, "cblas_dgemm"):
        # System BLAS may have no vendor API. Reserve a full machine team
        # in addition to any separately mapped threading runtimes.
        return os.sysconf("SC_NPROCESSORS_CONF"), False
    raise ValueError("unknown BLAS threading model")


def _lazy_team(path: str) -> int:
    library = ctypes.CDLL(path, mode=os.RTLD_NOLOAD)
    name = Path(path).name.lower()
    if name.startswith("libmkl_rt"):
        # Per-domain settings can be larger than the general runtime limit.
        return max(library.MKL_Get_Max_Threads(), library.MKL_Domain_Get_Max_Threads(1))  # MKL_DOMAIN_BLAS
    if name.startswith("libblis"):
        return library.bli_thread_get_num_threads()
    if name.startswith("libtbb") and library.TBB_runtime_interface_version() > 0:
        # Default task arenas are bounded by hardware concurrency, not CPU quota.
        return os.sysconf("SC_NPROCESSORS_CONF")
    if library.omp_get_max_active_levels() > 1:
        raise ValueError("nested OpenMP teams")
    return library.omp_get_max_threads()


def _fallback_cpu_count() -> int:
    process_cpus = getattr(os, "process_cpu_count", None)
    count = (process_cpus() if callable(process_cpus) else None) or os.cpu_count() or 1
    return max(1, count)


def _darwin_performance_cores() -> int:
    levels = _sysctl_int("hw.nperflevels")
    total = _sysctl_int("hw.physicalcpu")
    if levels is not None and levels > 0:
        fast = 0
        for index in range(levels):
            name = _sysctl_text(f"hw.perflevel{index}.name") or ""
            cores = _sysctl_int(f"hw.perflevel{index}.physicalcpu") or 0
            if cores > 0 and "efficiency" not in name.lower():
                fast += cores
        if fast > 0:
            return min(fast, total) if total is not None and total > 0 else fast
    if total is not None and total > 0:
        return total
    return _fallback_cpu_count()


def _linux_cores() -> int:
    cpus = _online_cpus(_allowed_cpus(), _SYS_CPU)
    cpuset = _cgroup_cpuset()
    if cpuset is not None:
        cpus &= cpuset
    if not cpus:
        return 1
    physical = _linux_physical_cores(cpus, _SYS_CPU)
    quota = _cgroup_cpu_quota()
    return min(physical, quota) if quota is not None else physical


def _allowed_cpus() -> set[int]:
    if hasattr(os, "sched_getaffinity"):
        return set(os.sched_getaffinity(0))
    online = _read_cpu_list(_SYS_CPU / "online")
    if online:
        return online
    return set(range(_fallback_cpu_count()))


def _online_cpus(cpus: set[int], sys_cpu: Path) -> set[int]:
    online = _read_cpu_list(sys_cpu / "online")
    active = cpus & online if online is not None else set(cpus)
    return {cpu for cpu in active if _read_text(sys_cpu / f"cpu{cpu}" / "online") != "0"}


def _linux_physical_cores(allowed: set[int], sys_cpu: Path) -> int:
    if not allowed:
        return 1
    ordered = sorted(allowed)
    parent = {cpu: cpu for cpu in ordered}

    def find(cpu: int) -> int:
        while parent[cpu] != cpu:
            parent[cpu] = parent[parent[cpu]]
            cpu = parent[cpu]
        return cpu

    def union(left: int, right: int) -> None:
        root_left, root_right = find(left), find(right)
        if root_left != root_right:
            parent[max(root_left, root_right)] = min(root_left, root_right)

    has_mask: set[int] = set()
    for cpu in ordered:
        topology = sys_cpu / f"cpu{cpu}" / "topology"
        siblings = _read_cpu_list(topology / "core_cpus_list")
        if siblings is None:
            siblings = _read_cpu_list(topology / "thread_siblings_list")
        if siblings and cpu in siblings:
            has_mask.add(cpu)
            for sibling in siblings & allowed:
                union(cpu, sibling)

    by_core_key: dict[tuple[int, int | None, int | None, int], int] = {}
    for cpu in ordered:
        if cpu in has_mask:
            continue
        topology = sys_cpu / f"cpu{cpu}" / "topology"
        package_id = _non_negative_int(topology / "physical_package_id")
        core_id = _non_negative_int(topology / "core_id")
        if package_id is not None and core_id is not None:
            key = (
                package_id,
                _non_negative_int(topology / "die_id"),
                _non_negative_int(topology / "cluster_id"),
                core_id,
            )
            first = by_core_key.setdefault(key, cpu)
            union(first, cpu)
    return max(1, len({find(cpu) for cpu in ordered}))


def _non_negative_int(path: Path) -> int | None:
    value = _read_int(path)
    return value if value is not None and value >= 0 else None


def _control(path: Path) -> str | None:
    """Only ENOENT means absence. A denied read is not an unlimited controller."""
    try:
        return path.read_text(encoding="ascii").strip()
    except FileNotFoundError:
        return None


def _unsigned(text: str | None) -> int:
    if not text or not text.isascii() or not text.isdecimal():
        raise ValueError("missing or invalid kernel counter")
    value = int(text)
    if value.bit_length() > 64:
        raise ValueError("kernel counter out of range")
    return value


def _hierarchy_root(chain: _CgroupChain) -> bool:
    directory = chain.directories[0]
    if chain.kind == "v1":
        return _path_exists(directory / "release_agent")
    # A v2 namespace root can still be a limited descendant. Only the actual
    # hierarchy root exposes threads and procs without type or events.
    return (
        not _path_exists(directory / "cgroup.type")
        and not _path_exists(directory / "cgroup.events")
        and _path_exists(directory / "cgroup.threads")
        and _path_exists(directory / "cgroup.procs")
    )


def _controllers(directory: Path) -> list[str]:
    raw = _control(directory / "cgroup.controllers")
    if raw is None or not re.fullmatch(r"[a-z0-9_ ]*", raw):
        raise ValueError("missing or invalid cgroup controller metadata")
    return raw.split()


def _limits(chain: _CgroupChain, controller: str, filename: str) -> Iterator[tuple[Path, str]]:
    """Walk up: a delegated controller must also exist on the delegating ancestors."""
    enabled = chain.kind == "v1"
    for directory in reversed(chain.directories):
        value = _control(directory / filename)
        if value is not None:
            enabled = True
            yield directory, value
            continue
        if controller == "memory":
            usage = "memory.current" if chain.kind == "v2" else "memory.usage_in_bytes"
            if _path_exists(directory / usage):
                raise ValueError(f"missing {filename}")
        # The real hierarchy root can expose pids.current but never pids.max.
        if directory == chain.directories[0] and _hierarchy_root(chain):
            if (chain.kind == "v2" and controller == "pids" and _path_exists(directory / "pids.current")
                    and controller not in _controllers(directory)):
                raise ValueError("PID usage without a visible PID controller")
            continue
        if controller == "pids" and _path_exists(directory / "pids.current"):
            raise ValueError(f"missing {filename}")
        if enabled or controller in _controllers(directory):
            raise ValueError(f"missing {filename}")


def _cgroup_cpuset() -> set[int] | None:
    effective: set[int] | None = None
    for chain in _cgroup_chains("cpuset"):
        if not chain.resolved:
            return set()
        chain_cpus = _chain_cpuset(chain)
        if chain_cpus is not None:
            effective = chain_cpus if effective is None else (effective & chain_cpus)
    return effective


def _chain_cpuset(chain: _CgroupChain) -> set[int] | None:
    current: set[int] | None = None
    filename = "cpuset.cpus.effective" if chain.kind == "v2" else "cpuset.effective_cpus"
    for directory in chain.directories:
        effective = _control(directory / filename)
        if effective is not None:
            current = _cpu_list(effective)
        elif chain.kind == "v1":
            configured = _control(directory / "cpuset.cpus")
            if not configured:
                raise ValueError("missing cpuset")
            cpus = _cpu_list(configured)
            current = cpus if current is None else current & cpus
        elif "cpuset" in _controllers(directory) or _path_exists(directory / "cpuset.cpus"):
            raise ValueError("missing effective cpuset")
    return current


def _cgroup_cpu_quota() -> int | None:
    quotas: list[int] = []
    for chain in _cgroup_chains("cpu"):
        if not chain.resolved:
            quotas.append(1)
        filename = "cpu.max" if chain.kind == "v2" else "cpu.cfs_quota_us"
        for directory, raw in _limits(chain, "cpu", filename):
            if chain.kind == "v2":
                quota, raw_period = raw.split()
                period = _unsigned(raw_period)
            else:
                if raw == "-1":
                    continue
                quota = raw
                period = _unsigned(_control(directory / "cpu.cfs_period_us"))
            if not period:
                raise ValueError("invalid CPU period")
            if chain.kind == "v1" or quota != "max":
                quotas.append(max(1, _unsigned(quota) // period))
    return min(quotas) if quotas else None


def _memory_slots(limit: int, charged: int = 0) -> int:
    # The coordinator is already in the charge. Keep its reserve as a floor,
    # rather than subtracting both the charge and the full reserve.
    isolated = bool(os.environ.get("TRACE_NGSPICE_IMAGE", "").strip())
    per_worker = _CONTAINER_WORKER_BYTES if isolated else _NATIVE_WORKER_BYTES
    usable = limit - max(_COORDINATOR_RESERVE_BYTES, charged)
    return max(1, usable // per_worker)


def _available_memory_slots(lanes: int) -> int:
    for limit, usage in _memory_limits():
        lanes = min(lanes, _memory_slots(limit, _unsigned(_control(usage))))
    return lanes


def _host_memory_bytes() -> int | None:
    if sys.platform == "darwin":
        return _sysctl_int("hw.memsize")
    try:
        pages = os.sysconf("SC_PHYS_PAGES")
        page_size = os.sysconf("SC_PAGE_SIZE")
        if isinstance(pages, int) and isinstance(page_size, int) and pages > 0 and page_size > 0:
            return pages * page_size
    except (AttributeError, OSError, ValueError):
        pass
    text = _read_text(_PROC_MEMINFO)
    if text and (match := _MEMTOTAL_RE.search(text)):
        return int(match.group(1)) * 1024
    return None


def _memory_limits() -> Iterator[tuple[int, Path]]:
    """Pair each finite limit with its own charge, including jobs in sibling groups."""
    for chain in _cgroup_chains("memory"):
        if not chain.resolved:
            raise ValueError("cannot locate memory cgroup")
        if chain.kind == "v2":
            for directory, raw in _limits(chain, "memory", "memory.max"):
                if raw != "max":
                    yield _unsigned(raw), directory / "memory.current"
        else:
            # v1 reports an unlimited page counter as LONG_MAX rounded down to a page.
            unlimited = (2**63 - 1) & -os.sysconf("SC_PAGE_SIZE")
            for directory, raw in _limits(chain, "memory", "memory.limit_in_bytes"):
                limit = _unsigned(raw)
                if limit != unlimited:
                    yield limit, directory / "memory.usage_in_bytes"


def _cgroup_chains(controller: str) -> list[_CgroupChain]:
    entries = _parse_proc_cgroup(_PROC_CGROUP)
    mounts = _parse_cgroup_mounts(_PROC_MOUNTINFO)
    unified = any(m.kind == "v2" for m in mounts)
    legacy = any(controller in e.controllers for e in entries)
    if unified and not any(not e.controllers for e in entries):
        raise ValueError("missing unified cgroup membership")
    if any(controller in m.controllers for m in mounts) and not legacy:
        raise ValueError("missing legacy cgroup membership")
    chains: list[_CgroupChain] = []
    for entry in entries:
        if entry.controllers and controller not in entry.controllers:
            continue
        # Linux also reports 0::/ on v1-only hosts. A controller bound to
        # a legacy hierarchy cannot simultaneously be active on cgroup2.
        if not entry.controllers and legacy and not unified:
            continue
        matches = []
        for mount in mounts:
            if entry.controllers and controller not in mount.controllers:
                continue
            if not entry.controllers and mount.kind != "v2":
                continue
            chain = _ancestors_in_mount(mount, entry.raw_path)
            if chain is not None:
                chain.directories[-1].stat()
                matches.append(chain)
        if not matches:
            raise ValueError("no mount for cgroup membership")
        chains.extend(matches)
    return chains


def _parse_proc_cgroup(proc_cgroup: Path) -> list[_CgroupEntry]:
    raw = proc_cgroup.read_text()
    if not raw:
        raise ValueError("unknown cgroup membership")
    entries: list[_CgroupEntry] = []
    for line in raw.splitlines():
        parts = line.split(":", 2)
        if (len(parts) != 3 or not parts[2].startswith("/") or not parts[0].isdecimal()
                or (parts[0] == "0") != (parts[1] == "")):
            raise ValueError("invalid cgroup membership")
        controllers = frozenset(name for name in parts[1].split(",") if name)
        entries.append(_CgroupEntry(controllers, parts[2]))
    return entries


def _parse_cgroup_mounts(mountinfo: Path) -> list[_CgroupMount]:
    raw = mountinfo.read_text()
    mounts: list[_CgroupMount] = []
    for line in raw.splitlines():
        left, sep, right = line.partition(" - ")
        left_fields = left.split()
        right_fields = right.split()
        if not sep or len(left_fields) < 6 or len(right_fields) < 3:
            raise ValueError("incomplete mount information")
        fstype = right_fields[0]
        if fstype not in ("cgroup", "cgroup2"):
            continue  # nsfs, for example, reports a root of the form net:[inode].
        mount_root = _unescape_mount(left_fields[3])
        mount_point = Path(_unescape_mount(left_fields[4]))
        if not mount_root.startswith("/") or not mount_point.is_absolute():
            raise ValueError("invalid mount path")
        if fstype == "cgroup2":
            mounts.append(_CgroupMount("v2", mount_point, mount_root))
        elif fstype == "cgroup":
            super_opts = _unescape_mount(right_fields[2])
            controllers = frozenset(opt for opt in super_opts.split(",") if opt in _V1_CONTROLLERS)
            if controllers:
                mounts.append(_CgroupMount("v1", mount_point, mount_root, controllers))
    return mounts


def _ancestors_in_mount(mount: _CgroupMount, raw_path: str) -> _CgroupChain | None:
    rel_parts = tuple(part for part in raw_path.split("/") if part and part != ".")
    if ".." in rel_parts:
        return None
    root_parts = tuple(part for part in mount.mount_root.split("/") if part and part != ".")
    if not root_parts:
        return _CgroupChain(mount.kind, _prefix_paths(mount.mount_point, rel_parts))
    if all(part == ".." for part in root_parts):
        chain = _resolve_inherited_outer_mount(mount.mount_point, len(root_parts), rel_parts)
        if chain is not None:
            return _CgroupChain(mount.kind, _prefix_paths(mount.mount_point, chain))
        return _CgroupChain(mount.kind, (mount.mount_point,), resolved=False)
    if ".." in root_parts:
        return None
    if rel_parts[:len(root_parts)] == root_parts:
        return _CgroupChain(mount.kind, _prefix_paths(mount.mount_point, rel_parts[len(root_parts):]))
    return None


def _resolve_inherited_outer_mount(
    mount_point: Path, depth_up: int, rel_parts: tuple[str, ...]
) -> tuple[str, ...] | None:
    if not 1 <= depth_up <= _MAX_NAMESPACE_DEPTH:
        return None
    prefixes = _enumerate_namespace_prefixes(mount_point, depth_up)
    if prefixes is None:
        return None
    pid_text = str(os.getpid())
    pid_matches: list[tuple[str, ...]] = []
    for prefix in prefixes:
        candidate = (*prefix, *rel_parts)
        leaf = mount_point.joinpath(*candidate)
        if _contains_pid(leaf, pid_text):
            pid_matches.append(candidate)
        if len(pid_matches) > 1:
            return None
    if len(pid_matches) == 1:
        return pid_matches[0]
    return None


def _enumerate_namespace_prefixes(mount_point: Path, depth_up: int) -> list[tuple[str, ...]] | None:
    prefixes: list[tuple[str, ...]] = [()]
    for _ in range(depth_up):
        next_prefixes: list[tuple[str, ...]] = []
        for prefix in prefixes:
            try:
                with os.scandir(mount_point.joinpath(*prefix)) as iterator:
                    for entry in iterator:
                        if entry.is_dir(follow_symlinks=False):
                            next_prefixes.append((*prefix, entry.name))
                            if len(next_prefixes) > _MAX_NAMESPACE_BRANCHES:
                                return None
            except OSError:
                continue
        prefixes = next_prefixes
    return prefixes


def _contains_pid(directory: Path, pid: str) -> bool:
    for filename in ("cgroup.procs", "tasks"):
        try:
            with (directory / filename).open() as members:
                for index, line in enumerate(members):
                    if index >= _MAX_PROC_ENTRIES:
                        break
                    if line.strip() == pid:
                        return True
        except OSError:
            continue
    return False


def _prefix_paths(base: Path, chain: tuple[str, ...]) -> tuple[Path, ...]:
    return (base, *(base.joinpath(*chain[:depth]) for depth in range(1, len(chain) + 1)))


def _path_exists(path: Path) -> bool:
    try:
        path.stat()
        return True
    except FileNotFoundError:
        return False


def _unescape_mount(token: str) -> str:
    return re.sub(r"\\([0-7]{3})", lambda match: chr(int(match.group(1), 8)), token)


def _read_cpu_list(path: Path) -> set[int] | None:
    text = _read_text(path)
    return _cpu_list(text) if text else None


def _cpu_list(text: str) -> set[int]:
    cpus: set[int] = set()
    for part in text.split(","):
        first, sep, last = part.partition("-")
        start = _unsigned(first)
        end = _unsigned(last) if sep else start
        if not start <= end <= _MAX_CPU_ID:
            raise ValueError("invalid CPU range")
        cpus.update(range(start, end + 1))
    return cpus


def _read_int(path: Path) -> int | None:
    text = _read_text(path)
    if not text:
        return None
    try:
        return int(text, 10)
    except ValueError:
        return None


def _read_text(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return None


def _sysctl_text(name: str) -> str | None:
    try:
        libc = ctypes.CDLL(None)
        sysctlbyname = libc.sysctlbyname
    except (AttributeError, OSError):
        return None
    sysctlbyname.argtypes = (
        ctypes.c_char_p,
        ctypes.c_void_p,
        ctypes.POINTER(ctypes.c_size_t),
        ctypes.c_void_p,
        ctypes.c_size_t,
    )
    sysctlbyname.restype = ctypes.c_int
    if name.endswith(".name"):
        buffer = ctypes.create_string_buffer(64)
        size = ctypes.c_size_t(len(buffer))
        rc = sysctlbyname(name.encode("ascii"), buffer, ctypes.byref(size), None, 0)
        if rc != 0 or size.value == 0:
            return None
        return buffer.raw[:size.value].rstrip(b"\x00").decode("utf-8", errors="replace").strip()
    buffer = ctypes.create_string_buffer(8)
    size = ctypes.c_size_t(len(buffer))
    rc = sysctlbyname(name.encode("ascii"), buffer, ctypes.byref(size), None, 0)
    if rc != 0 or size.value not in (4, 8):
        return None
    signed = name != "hw.memsize"
    return str(int.from_bytes(buffer.raw[:size.value], sys.byteorder, signed=signed))


def _sysctl_int(name: str) -> int | None:
    text = _sysctl_text(name)
    if not text:
        return None
    try:
        return int(text, 10)
    except ValueError:
        return None
