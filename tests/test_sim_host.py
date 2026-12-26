"""Host capability detection, cgroup mount/quota bounding and CLI worker sizing tests."""

import argparse
import json
import os
import resource
import subprocess
import sys
from pathlib import Path
from typing import NamedTuple

import pytest

from tracecad.sim import host, matrix, supervision
from tracecad.sim.matrix import Case, Gate, MatrixReport, product_cases
from tracecad.sim.study import command as study_command
from tracecad.sim.study.engine import Problem
from tracecad.sim.study.verdict import Objective
from tracecad.sim.study_contracts import Plan

BLAS_THREAD_VARS = (
    "VECLIB_MAXIMUM_THREADS",
    "OMP_NUM_THREADS",
    "OPENBLAS_NUM_THREADS",
    "MKL_NUM_THREADS",
    "BLIS_NUM_THREADS",
    "NUMEXPR_NUM_THREADS",
)


def _ambient_env_probe(case: Case):
    settings = {name: os.environ.get(name, "unset") for name in BLAS_THREAD_VARS}
    return {"x": float(case.axes["x"])}, (), {"solver": "env-probe-1", **settings}


def _mount_line(mount_point: Path, root: str = "/", fstype: str = "cgroup2", options: str = "rw") -> str:
    escaped = str(mount_point).replace(" ", r"\040")
    return f"50 34 0:27 {root} {escaped} rw,nosuid,nodev,noexec,relatime - {fstype} cgroup {options}\n"


def _group(root: Path, *parts: str) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    (root / "cgroup.controllers").touch()
    (root / "cgroup.threads").touch()
    (root / "cgroup.procs").touch()
    for part in parts:
        root /= part
        root.mkdir(exist_ok=True)
        (root / "cgroup.controllers").touch()
        (root / "cgroup.type").write_text("domain")
    return root


class _LinuxPaths(NamedTuple):
    sys_cpu: Path
    proc_cgroup: Path
    cgroup_root: Path
    mountinfo: Path


def _fake_linux(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, allowed: set[int]) -> _LinuxPaths:
    sys_cpu = tmp_path / "sys_cpu"
    cgroup_root = tmp_path / "cgroup"
    proc_cgroup = tmp_path / "proc_cgroup"
    mountinfo = tmp_path / "mountinfo"
    sys_cpu.mkdir(parents=True, exist_ok=True)
    _group(cgroup_root)
    proc_cgroup.write_text("0::/\n", encoding="utf-8")
    mountinfo.write_text(_mount_line(cgroup_root), encoding="utf-8")

    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(host, "_SYS_CPU", sys_cpu)
    monkeypatch.setattr(host, "_PROC_CGROUP", proc_cgroup)
    monkeypatch.setattr(host, "_PROC_MOUNTINFO", mountinfo)
    monkeypatch.setattr(host, "_allowed_cpus", lambda: set(allowed))
    monkeypatch.setattr(host, "_host_memory_bytes", lambda: 64 * 1024**3)
    getlimit = resource.getrlimit
    monkeypatch.setattr(resource, "getrlimit", lambda kind: (
        (resource.RLIM_INFINITY, resource.RLIM_INFINITY) if kind == resource.RLIMIT_NPROC else getlimit(kind)
    ))
    monkeypatch.delenv("TRACE_NGSPICE_IMAGE", raising=False)
    return _LinuxPaths(sys_cpu, proc_cgroup, cgroup_root, mountinfo)


def _write_siblings(sys_cpu: Path, mapping: dict[int, str], filename: str = "thread_siblings_list") -> None:
    for cpu, siblings in mapping.items():
        topo = sys_cpu / f"cpu{cpu}" / "topology"
        topo.mkdir(parents=True, exist_ok=True)
        (topo / filename).write_text(f"{siblings}\n", encoding="utf-8")


def test_apple_silicon_counts_performance_levels_and_skips_efficiency(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(sys, "platform", "darwin")
    m_pro = {
        "hw.nperflevels": "2",
        "hw.perflevel0.name": "Performance",
        "hw.perflevel0.physicalcpu": "8",
        "hw.perflevel1.name": "Efficiency",
        "hw.perflevel1.physicalcpu": "4",
        "hw.physicalcpu": "12",
        "hw.memsize": str(64 * 1024**3),
    }
    monkeypatch.setattr(host, "_sysctl_text", m_pro.get)
    assert host.solver_lanes() == 8

    m5_max = {
        "hw.nperflevels": "2",
        "hw.perflevel0.name": "Super",
        "hw.perflevel0.physicalcpu": "6",
        "hw.perflevel1.name": "Performance",
        "hw.perflevel1.physicalcpu": "12",
        "hw.physicalcpu": "18",
        "hw.memsize": str(128 * 1024**3),
    }
    monkeypatch.setattr(host, "_sysctl_text", m5_max.get)
    assert host.solver_lanes() == 18

    efficiency_only = {
        "hw.nperflevels": "1",
        "hw.perflevel0.name": "Efficiency",
        "hw.perflevel0.physicalcpu": "4",
        "hw.physicalcpu": "4",
        "hw.memsize": str(16 * 1024**3),
    }
    monkeypatch.setattr(host, "_sysctl_text", efficiency_only.get)
    assert host.solver_lanes() == 4


def test_x86_with_and_without_hyperthreads(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    paths_no_smt = _fake_linux(tmp_path / "no_smt", monkeypatch, set(range(8)))
    _write_siblings(paths_no_smt.sys_cpu, {cpu: str(cpu) for cpu in range(8)})
    assert host.solver_lanes() == 8

    paths_smt = _fake_linux(tmp_path / "smt", monkeypatch, set(range(32)))
    _write_siblings(paths_smt.sys_cpu, {cpu: f"{cpu % 16},{(cpu % 16) + 16}" for cpu in range(32)})
    assert host.solver_lanes() == 16


def test_hybrid_intel_multi_socket_and_partial_sysfs_topologies(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    hybrid = _fake_linux(tmp_path / "hybrid", monkeypatch, set(range(32)))
    siblings = {cpu: f"{cpu - (cpu % 2)}-{cpu - (cpu % 2) + 1}" for cpu in range(16)}
    siblings.update({cpu: str(cpu) for cpu in range(16, 32)})
    _write_siblings(hybrid.sys_cpu, siblings)
    assert host.solver_lanes() == 24
    monkeypatch.setattr(host, "_allowed_cpus", lambda *_: {0, 1, 16})
    assert host.solver_lanes() == 2

    dual = _fake_linux(tmp_path / "dual_socket", monkeypatch, set(range(32)))
    for cpu in range(32):
        socket = (cpu % 16) // 8
        core = cpu % 8
        topo = dual.sys_cpu / f"cpu{cpu}" / "topology"
        topo.mkdir(parents=True, exist_ok=True)
        (topo / "physical_package_id").write_text(f"{socket}\n", encoding="utf-8")
        (topo / "core_id").write_text(f"{core}\n", encoding="utf-8")
    assert host.solver_lanes() == 16

    # Partial sysfs: package/core IDs on all threads, sibling lists on only one thread per SMT pair
    partial_sys = _fake_linux(tmp_path / "partial_smt", monkeypatch, {0, 1, 4, 5})
    for cpu in (0, 1, 4, 5):
        topo = partial_sys.sys_cpu / f"cpu{cpu}" / "topology"
        topo.mkdir(parents=True, exist_ok=True)
        (topo / "physical_package_id").write_text("0\n", encoding="utf-8")
        (topo / "core_id").write_text(f"{cpu % 4}\n", encoding="utf-8")
        if cpu < 4:
            (topo / "core_cpus_list").write_text(f"{cpu},{cpu + 4}\n", encoding="utf-8")
    assert host.solver_lanes() == 2

    # Placeholder package -1 / core 0 or missing second-socket package_id must not merge disjoint singleton masks
    defaults = _fake_linux(tmp_path / "default_ids", monkeypatch, set(range(8)))
    for cpu in range(8):
        topo = defaults.sys_cpu / f"cpu{cpu}" / "topology"
        topo.mkdir(parents=True, exist_ok=True)
        (topo / "core_cpus_list").write_text(f"{cpu}\n", encoding="utf-8")
        (topo / "physical_package_id").write_text("-1\n", encoding="utf-8")
        (topo / "core_id").write_text("0\n", encoding="utf-8")
    assert host.solver_lanes() == 8

    for cpu in range(8):
        topo = defaults.sys_cpu / f"cpu{cpu}" / "topology"
        if cpu < 4:
            (topo / "physical_package_id").write_text("0\n", encoding="utf-8")
        else:
            (topo / "physical_package_id").unlink()
        (topo / "core_id").write_text(f"{cpu % 4}\n", encoding="utf-8")
    assert host.solver_lanes() == 8


def test_affinity_offline_cpuset_and_exclusive_v2_partition(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    paths = _fake_linux(tmp_path, monkeypatch, {0, 1, 2})
    _write_siblings(paths.sys_cpu, {cpu: f"{cpu % 4},{(cpu % 4) + 4}" for cpu in range(8)})
    assert host.solver_lanes() == 3

    monkeypatch.setattr(host, "_allowed_cpus", lambda *_: {0, 1, 4})
    assert host.solver_lanes() == 2

    monkeypatch.setattr(host, "_allowed_cpus", lambda *_: set(range(8)))
    (paths.sys_cpu / "online").write_text("0-2\n", encoding="utf-8")
    for offline in range(3, 8):
        cpu_dir = paths.sys_cpu / f"cpu{offline}"
        cpu_dir.mkdir(parents=True, exist_ok=True)
        (cpu_dir / "online").write_text("0\n", encoding="utf-8")
    assert host.solver_lanes() == 3

    (paths.sys_cpu / "online").write_text("0-7\n", encoding="utf-8")
    for cpu in range(3, 8):
        (paths.sys_cpu / f"cpu{cpu}" / "online").write_text("1\n", encoding="utf-8")
    (paths.cgroup_root / "cpuset.cpus.effective").write_text("0,1,4\n", encoding="utf-8")
    assert host.solver_lanes() == 2

    # Exclusive cgroup v2 partition granted CPUs 4-7 while parent retains 0-3
    part = _fake_linux(tmp_path / "partition", monkeypatch, {4, 5, 6, 7})
    _write_siblings(part.sys_cpu, {cpu: str(cpu) for cpu in range(8)})
    part.proc_cgroup.write_text("0::/tenant/job\n", encoding="utf-8")
    (part.cgroup_root / "cpuset.cpus.effective").write_text("0-3\n", encoding="utf-8")
    leaf = _group(part.cgroup_root, "tenant", "job")
    (part.cgroup_root / "tenant" / "cpuset.cpus.partition").write_text("root\n", encoding="utf-8")
    (part.cgroup_root / "tenant" / "cpuset.cpus.effective").write_text("4-7\n", encoding="utf-8")
    (leaf / "cpuset.cpus.effective").write_text("4-7\n", encoding="utf-8")
    assert host.solver_lanes() == 4


def test_quota_of_one_point_five_processors_and_mount_matching(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    paths = _fake_linux(tmp_path, monkeypatch, set(range(8)))
    _write_siblings(paths.sys_cpu, {cpu: str(cpu) for cpu in range(8)})

    # Sibling /cpu and /memory groups under cgroup v2 must not constrain /homelab.slice/homelab-job.service
    (paths.cgroup_root / "cpu").mkdir()
    (paths.cgroup_root / "cpu" / "cpu.max").write_text("100000 100000\n", encoding="utf-8")
    (paths.cgroup_root / "memory").mkdir()
    (paths.cgroup_root / "memory" / "memory.max").write_text(f"{512 * 1024 * 1024}\n", encoding="utf-8")

    leaf = _group(paths.cgroup_root, "homelab.slice", "homelab-job.service")
    paths.proc_cgroup.write_text("0::/homelab.slice/homelab-job.service\n", encoding="utf-8")
    assert host.solver_lanes() == 8

    (paths.cgroup_root / "homelab.slice" / "cpu.max").write_text("800000 100000\n", encoding="utf-8")
    (leaf / "cpu.max").write_text("150000 100000\n", encoding="utf-8")
    assert host.solver_lanes() == 1

    (leaf / "cpu.max").write_text("max 100000\n", encoding="utf-8")
    (paths.cgroup_root / "homelab.slice" / "cpu.max").write_text("250000 100000\n", encoding="utf-8")
    assert host.solver_lanes() == 2

    # Custom v2 mountpoint (/sys/fs/cgroup/unified), escaped-space mountpoint, subtree duplicate, /.., trailing space
    alt = _fake_linux(tmp_path / "unified", monkeypatch, set(range(8)))
    _write_siblings(alt.sys_cpu, {cpu: str(cpu) for cpu in range(8)})
    unified = alt.cgroup_root / "unified"
    _group(unified, "tenant", "job")
    alt.proc_cgroup.write_text("0::/tenant/job\n", encoding="utf-8")
    alt.mountinfo.write_text(_mount_line(unified), encoding="utf-8")
    (unified / "tenant" / "cpu.max").write_text("150000 100000\n", encoding="utf-8")
    (unified / "tenant" / "job" / "cpu.max").write_text("max 100000\n", encoding="utf-8")
    assert host.solver_lanes() == 1

    delegated = _fake_linux(tmp_path / "delegated", monkeypatch, set(range(8)))
    _write_siblings(delegated.sys_cpu, {cpu: str(cpu) for cpu in range(8)})
    spaced = tmp_path / "delegated slice"
    _group(spaced, "tenant", "job")
    delegated.proc_cgroup.write_text("0::/outer/tenant/job\n", encoding="utf-8")
    delegated.mountinfo.write_text(_mount_line(spaced, root="/outer"), encoding="utf-8")
    (spaced / "tenant" / "memory.max").write_text(f"{512 * 1024 * 1024}\n", encoding="utf-8")
    (spaced / "tenant" / "job" / "memory.max").write_text("max\n", encoding="utf-8")
    (spaced / "outer" / "tenant" / "job").mkdir(parents=True)
    (spaced / "outer" / "tenant" / "job" / "cpu.max").write_text("100000 100000\n", encoding="utf-8")
    assert host.solver_lanes() == 2

    inherited = _fake_linux(tmp_path / "inherited", monkeypatch, set(range(12)))
    _write_siblings(inherited.sys_cpu, {cpu: str(cpu) for cpu in range(12)})
    inherited.proc_cgroup.write_text("0::/\n", encoding="utf-8")
    inherited.mountinfo.write_text(_mount_line(inherited.cgroup_root, root="/../.."), encoding="utf-8")
    own = _group(inherited.cgroup_root, "docker", "own")
    sibling = _group(inherited.cgroup_root, "docker", "other")
    (own.parent / "cpu.max").write_text("max 100000")
    (own.parent / "memory.max").write_text("max")
    (own / "cgroup.procs").write_text(f"{os.getpid()}\n", encoding="utf-8")
    (own / "cpu.max").write_text("150000 100000\n", encoding="utf-8")
    (own / "memory.max").write_text(f"{512 * 1024 * 1024}\n", encoding="utf-8")
    (sibling / "cgroup.procs").write_text("\n", encoding="utf-8")
    (sibling / "cpu.max").write_text("max 100000\n", encoding="utf-8")
    (sibling / "memory.max").write_text("max\n", encoding="utf-8")
    assert host.solver_lanes() == 1
    (own / "cpu.max").write_text("max 100000\n", encoding="utf-8")
    assert host.solver_lanes() == 2
    # Ambiguous inherited outer mount without cgroup.procs fails closed to 1 lane instead of 12
    (own / "cgroup.procs").unlink()
    (sibling / "cgroup.procs").unlink()
    assert host.solver_lanes() == 1

    # Unrelated descendant bind-mount (/child) must not constrain caller at 0::/
    unrelated = _fake_linux(tmp_path / "unrelated", monkeypatch, set(range(8)))
    _write_siblings(unrelated.sys_cpu, {cpu: str(cpu) for cpu in range(8)})
    unrelated.proc_cgroup.write_text("0::/\n", encoding="utf-8")
    bound_child = tmp_path / "bound_child"
    bound_child.mkdir()
    (bound_child / "cpu.max").write_text("150000 100000\n", encoding="utf-8")
    unrelated.mountinfo.write_text(
        _mount_line(unrelated.cgroup_root) + _mount_line(bound_child, root="/child"), encoding="utf-8"
    )
    assert host.solver_lanes() == 8

    trailing = _fake_linux(tmp_path / "trailing", monkeypatch, set(range(8)))
    _write_siblings(trailing.sys_cpu, {cpu: str(cpu) for cpu in range(8)})
    trailing.proc_cgroup.write_text("0::/work.slice/job \n", encoding="utf-8")
    _group(trailing.cgroup_root, "work.slice", "job ")
    (trailing.cgroup_root / "work.slice" / "cpu.max").write_text("max 100000")
    (trailing.cgroup_root / "work.slice" / "job " / "cpu.max").write_text("150000 100000\n", encoding="utf-8")
    assert host.solver_lanes() == 1

    # Cgroup v1 cpu,cpuacct mounted at directory named cpuacct
    v1 = _fake_linux(tmp_path / "v1", monkeypatch, set(range(8)))
    _write_siblings(v1.sys_cpu, {cpu: str(cpu) for cpu in range(8)})
    cpuacct = v1.cgroup_root / "cpuacct"
    (cpuacct / "kubepods" / "pod1").mkdir(parents=True)
    v1.proc_cgroup.write_text("6:cpu,cpuacct:/kubepods/pod1\n", encoding="utf-8")
    v1.mountinfo.write_text(_mount_line(cpuacct, fstype="cgroup", options="rw,cpu,cpuacct"), encoding="utf-8")
    (cpuacct / "cpu.cfs_quota_us").write_text("-1")
    (cpuacct / "kubepods" / "cpu.cfs_quota_us").write_text("150000\n", encoding="utf-8")
    (cpuacct / "kubepods" / "cpu.cfs_period_us").write_text("100000\n", encoding="utf-8")
    (cpuacct / "kubepods" / "pod1" / "cpu.cfs_quota_us").write_text("-1\n", encoding="utf-8")
    (cpuacct / "kubepods" / "pod1" / "cpu.cfs_period_us").write_text("100000\n", encoding="utf-8")
    assert host.solver_lanes() == 1


def test_cores_of_the_machine_count_without_the_quota_of_the_container(tmp_path, monkeypatch):
    paths = _fake_linux(tmp_path, monkeypatch, set(range(8)))
    _write_siblings(paths.sys_cpu, {cpu: f"{cpu % 4},{cpu % 4 + 4}" for cpu in range(8)})
    (paths.cgroup_root / "cpu.max").write_text("200000 100000")
    assert host.cpu_lanes() == 2
    assert host.machine_cores() == 4
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(host, "_darwin_performance_cores", lambda: 12)
    assert host.machine_cores() == 12


def test_memory_of_512_mb_one_core_unreadable_files_and_py312_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    paths = _fake_linux(tmp_path / "mem", monkeypatch, set(range(16)))
    _write_siblings(paths.sys_cpu, {cpu: str(cpu) for cpu in range(16)})
    (paths.cgroup_root / "memory.max").write_text(f"{512 * 1024 * 1024}\n", encoding="utf-8")
    assert host.solver_lanes() == 2
    monkeypatch.setenv("TRACE_NGSPICE_IMAGE", "sha256:" + "0" * 64)
    assert host.solver_lanes() == 1
    monkeypatch.delenv("TRACE_NGSPICE_IMAGE", raising=False)
    (paths.cgroup_root / "memory.max").write_text("512000000\n", encoding="utf-8")
    assert host.solver_lanes() == 1

    single = _fake_linux(tmp_path / "one_core", monkeypatch, {0})
    _write_siblings(single.sys_cpu, {0: "0"})
    assert host.solver_lanes() == 1

    # Simulate Python 3.12 (no os.process_cpu_count) with all OS probes unreadable/denied
    missing = tmp_path / "does_not_exist"
    monkeypatch.delattr(os, "process_cpu_count", raising=False)
    monkeypatch.setattr(os, "cpu_count", lambda: None)
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(host, "_sysctl_text", lambda _key: None)
    assert host.solver_lanes() == 1

    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(host, "_SYS_CPU", missing)
    monkeypatch.setattr(host, "_PROC_CGROUP", missing)
    monkeypatch.setattr(host, "_PROC_MOUNTINFO", missing)
    monkeypatch.setattr(host, "_PROC_MEMINFO", missing)
    if hasattr(os, "sched_getaffinity"):
        monkeypatch.setattr(os, "sched_getaffinity", lambda _pid: (_ for _ in ()).throw(PermissionError("denied")))
    monkeypatch.setattr(os, "sysconf", lambda _name: (_ for _ in ()).throw(OSError("unavailable")), raising=False)
    assert host.solver_lanes() == 1


def test_descriptor_budget_caps_auto_pool_under_tight_nofile(tmp_path, monkeypatch):
    _fake_linux(tmp_path, monkeypatch, set(range(64)))
    monkeypatch.setattr(host, "_open_descriptor_count", lambda: 10)
    soft = 256
    monkeypatch.setattr(resource, "getrlimit", lambda kind: (
        (soft, 4096) if kind == resource.RLIMIT_NOFILE else (resource.RLIM_INFINITY, resource.RLIM_INFINITY)
    ))
    capped = host.pool_capacity()
    assert capped == 32
    assert host.pool_capacity(64) == capped
    endings = list(supervision.supervise(abs, list(range(-capped, 0)), capped, 20.0))
    assert sorted(ending.reply for ending in endings) == list(range(1, capped + 1))

    soft = 1024
    assert host.pool_capacity() == 64


@pytest.fixture(params=["v1", "v2"])
def memory_controls(request, tmp_path, monkeypatch):
    paths = _fake_linux(tmp_path, monkeypatch, set(range(8)))
    root = paths.cgroup_root
    leaf = _group(root, "tenant", "job")
    if request.param == "v1":
        paths.proc_cgroup.write_text("4:memory:/tenant/job\n")
        paths.mountinfo.write_text(_mount_line(root, fstype="cgroup", options="rw,memory"))
        (root / "release_agent").touch()
        limit, current = "memory.limit_in_bytes", "memory.usage_in_bytes"
        unlimited = str((2**63 - 1) & -os.sysconf("SC_PAGE_SIZE"))
    else:
        paths.proc_cgroup.write_text("0::/tenant/job\n")
        limit, current, unlimited = "memory.max", "memory.current", "max"
    (leaf / limit).write_text(unlimited)
    (leaf.parent / limit).write_text(str(512 * 1024**2))
    return leaf.parent / current, leaf / current, leaf / limit


def test_memory_headroom_is_live_but_the_lane_ceiling_is_not(memory_controls):
    parent, child, child_limit = memory_controls
    for used, expected in [(0, 2), (256, 2), (257, 1), (384, 1), (520, 1), (128, 2)]:
        parent.write_text(str(used * 1024**2))
        assert host.solver_lanes() == 2
        assert host.pool_capacity() == host.pool_capacity(8) == expected
    child_limit.write_text(str(512 * 1024**2))
    child.write_text(str(128 * 1024**2))
    assert host.pool_capacity() == 2
    parent.write_text(str(384 * 1024**2))
    assert host.pool_capacity() == 1
    parent.with_name(child_limit.name).write_text(str(1024 * 1024**2))
    assert host.pool_capacity() == 2
    child.write_text(str(256 * 1024**2 + 1))
    assert host.pool_capacity() == 1


def test_isolated_workers_use_their_larger_memory_allowance(memory_controls, monkeypatch):
    parent, _, child_limit = memory_controls
    parent.with_name(child_limit.name).write_text(str(1024 * 1024**2))
    monkeypatch.setenv("TRACE_NGSPICE_IMAGE", "image")
    parent.write_text(str(384 * 1024**2))
    assert host.solver_lanes() == host.pool_capacity() == 2
    parent.write_text(str(384 * 1024**2 + 1))
    assert host.pool_capacity() == 1


def test_each_finite_limit_requires_readable_usage(memory_controls):
    parent, child, child_limit = memory_controls
    child_limit.write_text(str(512 * 1024**2))
    for current in (parent, child):
        current.write_text("0")
    for current in (parent, child):
        assert host.pool_capacity() == 2
        for invalid in ("", "max", "-1", "1_024", "invalid"):
            current.write_text(invalid)
            assert host.pool_capacity() == 1
        current.unlink()
        assert host.pool_capacity() == 1
        current.mkdir()  # A read error even under root.
        assert host.pool_capacity() == 1
        current.rmdir()
        current.write_text("0")
    assert host.pool_capacity() == 2


def test_missing_memory_limit_with_visible_charge_cannot_increase_capacity(tmp_path, monkeypatch):
    root = _fake_linux(tmp_path, monkeypatch, set(range(8))).cgroup_root
    (root / "memory.max").write_text(str(512 * 1024**2))
    (root / "memory.current").write_text("0")
    assert host.pool_capacity() == 2
    (root / "memory.max").unlink()
    assert host.pool_capacity() == 1


def test_memory_consumed_during_a_numerical_probe_is_not_available(tmp_path, monkeypatch):
    root = _fake_linux(tmp_path, monkeypatch, set(range(8))).cgroup_root
    (root / "memory.max").write_text(str(1024 * 1024**2))
    (root / "pids.max").write_text("128")
    (root / "pids.current").write_text("1")
    current = root / "memory.current"
    current.write_text("0")

    def probe():
        current.write_text(str(640 * 1024**2))
        return 1

    monkeypatch.setattr(host, "_numerical_threads_per_worker", probe)
    assert host.pool_capacity() == 3
    assert host.solver_lanes() == 6


def test_charged_tasks_do_not_reduce_the_shared_lane_ceiling(tmp_path, monkeypatch):
    root = _fake_linux(tmp_path, monkeypatch, set(range(8))).cgroup_root
    monkeypatch.setattr(host, "_numerical_threads_per_worker", lambda: 1)
    (root / "pids.max").write_text("64")
    for charged, expected in [(1, 8), (49, 3), (60, 1), (1, 8)]:
        (root / "pids.current").write_text(str(charged))
        assert host.solver_lanes() == 8
        assert host.pool_capacity() == expected


def test_pids_headroom_and_partial_outer_scan_separate_cpu_sizing_from_safe_capacity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    # 8-CPU container with pids.max=16 and unset or 8-thread BLAS separates cpu_lanes=8 from safe capacity=1
    paths = _fake_linux(tmp_path / "pids", monkeypatch, set(range(8)))
    _write_siblings(paths.sys_cpu, {cpu: str(cpu) for cpu in range(8)})
    leaf = _group(paths.cgroup_root, "tenant", "job")
    paths.proc_cgroup.write_text("0::/tenant/job\n", encoding="utf-8")
    monkeypatch.setattr(host, "_numerical_threads_per_worker", lambda: 8)
    (paths.cgroup_root / "tenant" / "pids.max").write_text("16\n", encoding="utf-8")
    (paths.cgroup_root / "tenant" / "pids.current").write_text("1\n", encoding="utf-8")
    (leaf / "pids.max").write_text("max\n", encoding="utf-8")
    (leaf / "pids.current").write_text("1\n", encoding="utf-8")
    assert host.cpu_lanes() == 8
    assert host.solver_lanes() == 8
    assert host.pool_capacity() == 1

    # Single-thread BLAS allows 3 workers at pids.max=16, and tightening child pids.max=8 drops back to 1
    monkeypatch.setattr(host, "_numerical_threads_per_worker", lambda: 1)
    assert host.solver_lanes() == 8
    assert host.pool_capacity() == 3
    (leaf / "pids.max").write_text("8\n", encoding="utf-8")
    assert host.pool_capacity() == host.pool_capacity(8) == 1

    # 2-CPU container with 8-thread BLAS and pids.max=16 or 20 selects 1 safe worker; pids.max=32 allows 2
    two_cpu = _fake_linux(tmp_path / "mesh_pids", monkeypatch, {0, 1})
    _write_siblings(two_cpu.sys_cpu, {0: "0", 1: "1"})
    monkeypatch.setattr(host, "_numerical_threads_per_worker", lambda: 8)
    (two_cpu.cgroup_root / "pids.current").write_text("1\n", encoding="utf-8")
    for tight in (16, 20):
        (two_cpu.cgroup_root / "pids.max").write_text(f"{tight}\n", encoding="utf-8")
        assert host.cpu_lanes() == 2
        assert host.solver_lanes() == 2
        assert host.pool_capacity() == 1
    (two_cpu.cgroup_root / "pids.max").write_text("32\n", encoding="utf-8")
    assert host.pool_capacity() == 2

    # Partial outer directory scan + unreadable sibling cgroup.procs must never pick the unconstrained sibling
    partial = _fake_linux(tmp_path / "partial_scan", monkeypatch, set(range(12)))
    _write_siblings(partial.sys_cpu, {cpu: str(cpu) for cpu in range(12)})
    partial.proc_cgroup.write_text("0::/job\n", encoding="utf-8")
    partial.mountinfo.write_text(_mount_line(partial.cgroup_root, root="/../.."), encoding="utf-8")
    own = _group(partial.cgroup_root, "tenant", "own", "job")
    sibling = _group(partial.cgroup_root, "other", "worker", "job")
    (own.parent.parent / "cpu.max").write_text("max 100000")
    (own / "cgroup.procs").write_text(f"{os.getpid()}\n", encoding="utf-8")
    (own.parent / "cpu.max").write_text("250000 100000\n", encoding="utf-8")
    (sibling / "cpu.max").write_text("max 100000\n", encoding="utf-8")
    (sibling / "cgroup.procs").write_text("\n", encoding="utf-8")
    assert host.solver_lanes() == 2

    orig_scandir = os.scandir

    def partial_scandir(path):
        if Path(path) == partial.cgroup_root / "tenant":
            raise PermissionError("tenant not listable")
        return orig_scandir(path)

    (sibling / "cgroup.procs").unlink()
    (sibling / "cgroup.procs").mkdir()
    monkeypatch.setattr(os, "scandir", partial_scandir)
    (chain,) = host._cgroup_chains("cpu")
    assert not chain.resolved
    assert host.solver_lanes() == 1
    assert host.pool_capacity() == 1


@pytest.mark.parametrize("filename, finite, unlimited, expected", [
    ("cpu.max", "250000 100000", "max 100000", 2),
    ("memory.max", str(512 * 1024**2), "max", 2),
    ("pids.max", "16", "max", 3),
    ("cpuset.cpus.effective", "0-1", "0-7", 2),
])
def test_parent_limit_errors_cannot_raise_capacity(tmp_path, monkeypatch, filename, finite, unlimited, expected):
    paths = _fake_linux(tmp_path, monkeypatch, set(range(8)))
    monkeypatch.setattr(host, "_numerical_threads_per_worker", lambda *_: 1)
    paths.proc_cgroup.write_text("0::/tenant/job\n")
    leaf = _group(paths.cgroup_root, "tenant", "job")
    parent = leaf.parent
    control = parent / filename
    control.write_text(finite)
    (parent / "cgroup.controllers").write_text(filename.partition(".")[0])
    if filename == "pids.max":
        (parent / "pids.current").write_text("1")
    if filename == "memory.max":
        (parent / "memory.current").write_text("0")
    if filename != "cpuset.cpus.effective":
        (leaf / filename).write_text(unlimited)
    assert host.pool_capacity() == expected
    control.unlink()
    control.mkdir()  # EISDIR, even as root.
    assert host.pool_capacity() == 1
    control.rmdir()
    for invalid in ("", "bad", "1_000", "-3"):
        control.write_text(invalid)
        assert host.pool_capacity() == 1
    control.unlink()
    assert host.pool_capacity() == 1
    (parent / "cgroup.controllers").unlink()
    assert host.pool_capacity() == 1


def test_partial_cgroup_data_does_not_hide_other_tasks_or_cpu_quota(tmp_path, monkeypatch):
    paths = _fake_linux(tmp_path, monkeypatch, set(range(8)))
    monkeypatch.setattr(host, "_numerical_threads_per_worker", lambda *_: 1)
    root = paths.cgroup_root
    (root / "pids.max").write_text("64")
    assert host.pool_capacity(8) == 1
    (root / "pids.current").write_text("1")
    assert host.pool_capacity(8) == 8
    (root / "pids.max").unlink()
    assert host.pool_capacity(8) == 1
    (root / "pids.max").write_text("64")
    for malformed in ("", "max", "-1", "0_1"):
        (root / "pids.current").write_text(malformed)
        assert host.pool_capacity(8) == 1
    (root / "pids.max").write_text("4194304")
    (root / "pids.current").write_text("4194302")
    assert host.pool_capacity(8) == 1
    paths.proc_cgroup.write_text("2:cpu,cpuacct:/\n")
    paths.mountinfo.write_text(_mount_line(root, fstype="cgroup", options="rw,cpu,cpuacct"))
    (root / "cpu.cfs_quota_us").write_text("300000")
    assert host.cpu_lanes() == 1
    (root / "cpu.cfs_period_us").write_text("100000")
    assert host.cpu_lanes() == 3
    paths.mountinfo.write_text("truncated\n")
    assert host.pool_capacity() == 1


def test_docker_netns_mount_does_not_hide_a_cgroup_quota(tmp_path, monkeypatch):
    paths = _fake_linux(tmp_path, monkeypatch, set(range(8)))
    (paths.cgroup_root / "cpu.max").write_text("400000 100000")
    netns = "580 28 0:4 net:[4026532508] /run/docker/netns/abc rw - nsfs nsfs rw\n"
    paths.mountinfo.write_text(netns + _mount_line(paths.cgroup_root))
    assert host.pool_capacity() == 4
    assert host.pool_capacity(8) == 8
    paths.mountinfo.write_text(_mount_line(paths.cgroup_root, root="invalid"))
    assert host.pool_capacity() == 1


def test_unmounted_default_hierarchy_only_yields_to_a_mounted_v1_controller(tmp_path, monkeypatch):
    paths = _fake_linux(tmp_path, monkeypatch, set(range(8)))
    paths.proc_cgroup.write_text("6:cpu,cpuacct:/\n5:cpuset:/\n4:memory:/\n3:pids:/\n0::/\n")
    mounts = []
    for controller in ("cpu", "cpuset", "memory", "pids"):
        root = paths.cgroup_root / controller
        root.mkdir()
        (root / "release_agent").touch()
        mounts.append(_mount_line(root, fstype="cgroup", options=f"rw,{controller}"))
    (paths.cgroup_root / "cpu/cpu.cfs_quota_us").write_text("400000")
    (paths.cgroup_root / "cpu/cpu.cfs_period_us").write_text("100000")
    (paths.cgroup_root / "cpuset/cpuset.cpus").write_text("0-7")
    paths.mountinfo.write_text("".join(mounts))
    assert host.pool_capacity() == 4
    assert host.pool_capacity(8) == 8
    paths.mountinfo.write_text("".join(mounts[:-1]))
    assert host.pool_capacity(8) == 1


def test_true_unified_root_can_report_pid_usage_without_a_limit(tmp_path, monkeypatch):
    paths = _fake_linux(tmp_path, monkeypatch, set(range(8)))
    root = paths.cgroup_root
    (root / "cgroup.controllers").write_text("pids")
    (root / "pids.current").write_text("4096")
    assert host.pool_capacity() == host.pool_capacity(8) == 8
    (root / "cgroup.controllers").unlink()
    assert host.pool_capacity() == host.pool_capacity(8) == 1
    (root / "cgroup.controllers").write_text("pids")
    (root / "cgroup.events").touch()
    assert host.pool_capacity() == host.pool_capacity(8) == 1


def test_missing_control_requires_evidence_of_a_root_or_disabled_controller(tmp_path, monkeypatch):
    paths = _fake_linux(tmp_path, monkeypatch, set(range(8)))
    root = paths.cgroup_root
    (root / "cgroup.controllers").write_text("cpu memory pids")
    assert host.pool_capacity() == 8  # The real hierarchy root has no max files.
    (root / "cgroup.type").write_text("domain")
    assert host.pool_capacity() == 1
    (root / "cgroup.controllers").write_text("")
    assert host.pool_capacity() == 8  # No controllers were delegated.
    (root / "cgroup.controllers").unlink()
    assert host.pool_capacity() == 1
    (root / "cgroup.type").unlink()
    (root / "cgroup.procs").unlink()
    assert host.pool_capacity() == 1
    paths.proc_cgroup.write_text("2:cpuacct:/\n")
    assert host.pool_capacity() == 1


def test_legacy_pid_hierarchy_requires_a_real_root_and_complete_ancestry(tmp_path, monkeypatch):
    paths = _fake_linux(tmp_path, monkeypatch, set(range(8)))
    root = paths.cgroup_root / "pids"
    parent = root / "service"
    leaf = parent / "job"
    leaf.mkdir(parents=True)
    paths.proc_cgroup.write_text("4:pids:/service/job\n")
    paths.mountinfo.write_text(_mount_line(root, fstype="cgroup", options="rw,pids"))
    (root / "release_agent").touch()
    (root / "pids.current").write_text("4096")
    (parent / "pids.max").write_text("16")
    (parent / "pids.current").write_text("1")
    (leaf / "pids.max").write_text("max")
    monkeypatch.setattr(host, "_numerical_threads_per_worker", lambda: 1)
    assert host.pool_capacity() == 3
    (root / "release_agent").unlink()
    assert host.pool_capacity() == 1
    (root / "release_agent").touch()
    (parent / "pids.max").unlink()
    assert host.pool_capacity() == 1


def test_avoid_a_numerical_probe_when_it_cannot_change_capacity(tmp_path, monkeypatch):
    paths = _fake_linux(tmp_path, monkeypatch, set(range(8)))
    monkeypatch.setattr(subprocess, "run", lambda *a, **kw: pytest.fail("unexpected numerical probe"))
    assert host.pool_capacity() == 8
    (paths.cgroup_root / "pids.max").write_text("10")
    (paths.cgroup_root / "pids.current").write_text("1")
    assert host.pool_capacity() == 1
    (paths.cgroup_root / "pids.max").write_text("512")
    assert host.pool_capacity(1) == host.pool_capacity(maximum=1) == 1


def test_capacity_never_spends_tasks_taken_while_the_probe_was_running(tmp_path, monkeypatch):
    root = _fake_linux(tmp_path, monkeypatch, set(range(8))).cgroup_root
    (root / "pids.max").write_text("64")
    (root / "pids.current").write_text("1")

    def probe():
        (root / "pids.current").write_text("60")
        return 1

    monkeypatch.setattr(host, "_numerical_threads_per_worker", probe)
    assert host.pool_capacity(8) == 1


@pytest.mark.parametrize("charged, expected", [(1, 21), (7, 15), (11, 11), (20, 2), (21, 0), (22, 0)])
def test_kernel_uid_charge_includes_hidden_threads_and_excludes_probe(monkeypatch, charged, expected):
    import threading

    limit = 22

    def set_limit(kind, limits):
        nonlocal limit
        assert kind == resource.RLIMIT_NPROC and limits[0] <= 22 and limits[1] == 512
        limit = limits[0]

    def start(thread):
        if charged + 2 > limit:  # The separate interpreter and this thread.
            raise RuntimeError("can't start new thread")

    monkeypatch.setattr(resource, "getrlimit", lambda kind: (limit, 512))
    monkeypatch.setattr(resource, "setrlimit", set_limit)
    monkeypatch.setattr(threading.Thread, "start", start)
    monkeypatch.setattr(threading.Thread, "join", lambda thread: None)
    assert host._measure_user_headroom() == expected


@pytest.mark.parametrize("charged, expected", [(7, 3), (11, 2), (17, 1)])
def test_uid_budget_limits_pools_with_ample_cgroup_headroom(tmp_path, monkeypatch, charged, expected):
    paths = _fake_linux(tmp_path, monkeypatch, set(range(8)))
    (paths.cgroup_root / "pids.max").write_text("512")
    (paths.cgroup_root / "pids.current").write_text("1")
    monkeypatch.setattr(host, "_numerical_threads_per_worker", lambda: 1)
    monkeypatch.setattr(host, "_resource_tracker_running", lambda: False)
    monkeypatch.setattr(host, "_user_task_headroom", lambda: 22 - charged)
    assert host.pool_capacity() == host.pool_capacity(8) == expected


def test_private_user_namespace_and_failed_uid_probes_have_no_proven_spare_slots(tmp_path, monkeypatch):
    _fake_linux(tmp_path, monkeypatch, set(range(8)))
    monkeypatch.setattr(os, "getuid", lambda: 61001)
    monkeypatch.setattr(host, "_PROC", tmp_path)
    monkeypatch.setattr(resource, "getrlimit", lambda kind: (2048, 4096))
    monkeypatch.setattr(host, "_numerical_threads_per_worker", lambda: 1)
    uid_map = tmp_path / "self/uid_map"
    uid_map.parent.mkdir()
    uid_map.write_text("0 100000 65536\n")
    assert host.pool_capacity() == 1

    def unavailable(*args, **kwargs):
        raise PermissionError("no process creation")

    uid_map.write_text("0 0 4294967295\n")
    monkeypatch.setattr(subprocess, "run", unavailable)
    assert host.pool_capacity() == host.pool_capacity(8) == 1


def test_unknown_numerical_demand_falls_back_to_serial(tmp_path, monkeypatch):
    paths = _fake_linux(tmp_path, monkeypatch, set(range(8)))
    (paths.cgroup_root / "pids.max").write_text("512")
    (paths.cgroup_root / "pids.current").write_text("1")

    def timeout(*args, **kwargs):
        raise subprocess.TimeoutExpired(args, kwargs["timeout"])

    monkeypatch.setenv("OPENBLAS_DEFAULT_NUM_THREADS", "11")
    monkeypatch.setattr(subprocess, "run", timeout)
    assert host.pool_capacity() == host.pool_capacity(8) == 1


@pytest.fixture
def loader_host(tmp_path, monkeypatch):
    _fake_linux(tmp_path, monkeypatch, set(range(4)))
    monkeypatch.setattr(host, "_PRELOAD_FILE", tmp_path / "manifest")
    monkeypatch.setattr(subprocess, "run", lambda *a, **kw: pytest.fail("started a sizing child"))
    return tmp_path


@pytest.mark.parametrize("variable", ["LD_PRELOAD", "LD_AUDIT", "DYLD_INSERT_LIBRARIES"])
def test_native_loader_settings_prevent_uid_and_numerical_probes(loader_host, monkeypatch, variable):
    monkeypatch.setattr(host, "_PROC", loader_host)
    (loader_host / "self").mkdir()
    (loader_host / "self/uid_map").write_text("0 0 4294967295\n")
    monkeypatch.setattr(resource, "getrlimit", lambda kind: (2048, 4096))
    monkeypatch.setattr(os, "getuid", lambda: 61001)
    # Change only a Python copy, never the process's actual dynamic loader settings.
    ambient = {**os.environ, variable: "inert"}
    monkeypatch.setattr(os, "environ", ambient.copy())
    assert host.pool_capacity() == host.pool_capacity(8) == 1
    with pytest.raises(ValueError):
        host._user_task_headroom()
    assert host._numerical_threads_per_worker() is None
    assert os.environ == ambient and host.solver_lanes() == 4


def test_loader_checks_the_inherited_environment_even_if_python_has_a_stale_copy(loader_host, monkeypatch):
    from types import SimpleNamespace

    monkeypatch.setattr(os, "environ", {})
    libc = SimpleNamespace(getenv=lambda key: b"inert" if key == b"LD_AUDIT" else None)
    monkeypatch.setattr(host.ctypes, "PyDLL", lambda name: libc)
    assert host.pool_capacity() == host.pool_capacity(8) == 1
    assert host._numerical_threads_per_worker() is None


def test_loader_manifest_must_be_absent_or_provably_inactive(loader_host, monkeypatch):
    manifest = loader_host / "manifest"
    monkeypatch.setattr(os, "environ", {**os.environ, "LD_PRELOAD": "", "LD_AUDIT": "", "DYLD_INSERT_LIBRARIES": ""})
    assert host.pool_capacity() == 4
    manifest.write_bytes(b" \t # disabled\n# another comment\n\n")
    assert host.pool_capacity() == 4
    for data in (b"# disabled\ninert # active", b"\xff", b"#\0", b"#" * 100_000):
        manifest.write_bytes(data)
        assert host.pool_capacity() == host.pool_capacity(8) == 1
        assert host._numerical_threads_per_worker() is None
    manifest.unlink()
    manifest.symlink_to("unresolved")
    assert host.pool_capacity() == 1
    manifest.unlink()
    assert host.pool_capacity() == 4
    open_file = os.open

    def denied(path, *args, **kwargs):
        if path == manifest:
            raise PermissionError("cannot read manifest")
        return open_file(path, *args, **kwargs)

    monkeypatch.setattr(os, "open", denied)
    assert host.pool_capacity() == host.pool_capacity(8) == 1


@pytest.mark.skipif(sys.flags.no_site or sys.flags.ignore_environment, reason="spawn disables startup hooks")
def test_probe_deadline_precedes_ambient_startup_and_restores_the_worker_path(tmp_path, monkeypatch):
    startup = tmp_path / "startup"
    startup.mkdir()
    (startup / "sitecustomize.py").write_text(
        "import json, os, signal, sys\n"
        "from pathlib import Path\n"
        "state = (signal.getitimer(signal.ITIMER_REAL)[0], sys.argv, os.getenv('OPENBLAS_DEFAULT_NUM_THREADS'))\n"
        "Path(__file__).with_suffix('.json').write_text(json.dumps(state))\n"
    )
    (tmp_path / "shapely.py").write_text(
        "import signal\n"
        "from pathlib import Path\n"
        "Path(__file__).with_suffix('.txt').write_text(str(signal.getitimer(signal.ITIMER_REAL)[0]))\n"
    )
    monkeypatch.setenv("PYTHONPATH", str(startup))
    monkeypatch.setenv("OPENBLAS_DEFAULT_NUM_THREADS", "8")
    monkeypatch.syspath_prepend(str(tmp_path))
    host._numerical_threads_per_worker()
    timer, argv, threads = json.loads((startup / "sitecustomize.json").read_text())
    assert 0 < timer <= 3
    assert argv == ["-c", "--multiprocessing-fork"]
    assert threads == "8"
    assert 0 < float((tmp_path / "shapely.txt").read_text()) <= timer


def test_replay_refuses_missing_inputs_without_starting_probes(tmp_path, monkeypatch):
    parser = argparse.ArgumentParser()
    study_command.add_arguments(parser)
    monkeypatch.setattr(study_command, "pool_capacity", lambda: pytest.fail("replay needs only one worker"))
    args = ["--workers", "auto", "--replay", "nominal"]
    with pytest.raises(ValueError, match="--report"):
        study_command.execute(None, parser.parse_args(args))
    path = tmp_path / "damaged.json"
    path.write_text("{}")
    with pytest.raises(ValueError, match="report"):
        study_command.execute(None, parser.parse_args([*args, "--report", str(path)]))


def test_mixed_lazy_and_resident_numerical_backends_cannot_use_a_partial_count(tmp_path, monkeypatch):
    monkeypatch.setattr(host, "_PROC", tmp_path)
    monkeypatch.setattr(host, "_blas_team", lambda _: (4, True))
    (tmp_path / "self/task").mkdir(parents=True)
    maps = tmp_path / "self/maps"
    resident = "aa r--p 0 0:0 0 /lib/libopenblas.so\n"
    maps.write_text(resident * 3 + "bb r--p 0 0:0 1 /other/libopenblas.so\n")
    assert host._resident_numerical_threads(6) == 13
    def unavailable(*args, **kwargs):
        raise OSError("unavailable backend")

    monkeypatch.setattr(host.ctypes, "CDLL", unavailable)
    for name in ("libmkl_core.so.2", "libmkl_rt.so.2"):
        maps.write_text(resident + f"cc r--p 0 0:0 2 /lib/{name}\n")
        with pytest.raises((ValueError, OSError)):
            host._resident_numerical_threads(6)


def test_loaded_runtime_limits_add_to_resident_numerical_tasks(tmp_path, monkeypatch):
    from types import SimpleNamespace

    monkeypatch.setattr(host, "_PROC", tmp_path)
    monkeypatch.setattr(os, "RTLD_NOLOAD", 4, raising=False)
    monkeypatch.setattr(os, "sysconf", lambda name: 16)
    libraries = {
        "libblas.so.3": SimpleNamespace(dgemm_=object(), cblas_dgemm=object()),
        "libopenblas.so": SimpleNamespace(openblas_get_parallel=lambda: 2, openblas_get_num_threads=lambda: 6),
        "libgomp.so.1": SimpleNamespace(omp_get_max_active_levels=lambda: 1, omp_get_max_threads=lambda: 24),
        "libmkl_rt.so.2": SimpleNamespace(MKL_Get_Max_Threads=lambda: 8,
                                          MKL_Domain_Get_Max_Threads=lambda domain: 32 if domain == 1 else 8),
        "libblis.so.4": SimpleNamespace(bli_thread_get_num_threads=lambda: 12),
        "libtbb.so.12": SimpleNamespace(TBB_runtime_interface_version=lambda: 12000),
    }
    monkeypatch.setattr(host.ctypes, "CDLL", lambda path, mode: libraries[Path(path).name])
    tasks = tmp_path / "self/task"
    tasks.mkdir(parents=True)
    for task in range(8):
        (tasks / str(task)).touch()
    maps = tmp_path / "self/maps"
    for library, minimum in zip(libraries, (16, 6, 24, 32, 12, 16), strict=True):
        maps.write_text(f"aa r--p 0 0:0 0 /lib/{library}\nbb r--p 0 0:0 1 /lib/libblas.so.3\n")
        other = 0 if library == "libblas.so.3" else 15
        assert host._resident_numerical_threads(0) >= 8 + other + minimum - 1
    libraries["libomp-1234.so"] = libraries["libgomp.so.1"]
    maps.write_text("aa r--p 0 0:0 0 /lib/libopenblas.so\nbb r--p 0 0:0 1 /lib/libomp-1234.so\n")
    assert host._resident_numerical_threads(0) >= 8 + 23
    maps.write_text("aa r--p 0 0:0 0 /lib/libopenblas.so\nbb r--p 0 0:0 1 /lib/libgomp.so.1\n")
    assert host._resident_numerical_threads(0) >= 8 + 23
    libraries["libgomp.so.1"].omp_get_max_threads = lambda: -1
    with pytest.raises(ValueError):
        host._resident_numerical_threads(0)


@pytest.mark.skipif(sys.platform != "linux", reason="Linux OpenMP runtime")
def test_lazy_openmp_team_adds_to_the_numpy_pool(tmp_path, monkeypatch):
    import ctypes.util

    if ctypes.util.find_library("gomp") is None:
        pytest.skip("no GNU OpenMP runtime")
    scipy = tmp_path / "scipy"
    scipy.mkdir()
    (scipy / "__init__.py").touch()
    (scipy / "linalg.py").write_text('import ctypes\nruntime = ctypes.CDLL("libgomp.so.1")\n')
    monkeypatch.syspath_prepend(str(tmp_path))
    monkeypatch.setenv("OMP_NUM_THREADS", "24")
    monkeypatch.setenv("OPENBLAS_NUM_THREADS", "8")
    monkeypatch.setenv("OPENBLAS_DEFAULT_NUM_THREADS", "8")
    count = host._numerical_threads_per_worker()
    assert count is not None and count >= 24
    monkeypatch.setenv("OMP_NUM_THREADS", "24,4")
    assert host._numerical_threads_per_worker() is None  # Nested teams have no measured bound.


@pytest.mark.skipif(sys.platform != "linux", reason="Linux task counting")
def test_numerical_threads_reflect_the_actual_worker_environment(tmp_path, monkeypatch):
    paths = _fake_linux(tmp_path, monkeypatch, {0, 1})
    (paths.cgroup_root / "pids.max").write_text("16")
    (paths.cgroup_root / "pids.current").write_text("1")
    for name in (*BLAS_THREAD_VARS, "GOTO_NUM_THREADS"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("OMP_NUM_THREADS", "1")
    for key in ("OPENBLAS_DEFAULT_NUM_THREADS", "OPENBLAS_NUM_THREADS"):
        monkeypatch.setenv(key, "8")
        before = os.environ.copy()
        count = int(subprocess.check_output([
            sys.executable, "-B", "-c", "import numpy,os; print(len(os.listdir('/proc/self/task')))",
        ]))
        automatic = host.pool_capacity()
        assert automatic == 1 or 2 * (count + 3) + 3 <= 15
        assert os.environ == before
        monkeypatch.delenv(key)


@pytest.mark.parametrize("args", [[], ["--workers", "auto"]])
def test_gate_sizes_after_identity_and_expected_have_charged_their_tasks(tmp_path, monkeypatch, args):
    paths = _fake_linux(tmp_path, monkeypatch, set(range(8)))
    current = paths.cgroup_root / "pids.current"
    (paths.cgroup_root / "pids.max").write_text("36")
    current.write_text("1")
    monkeypatch.setattr(host, "_numerical_threads_per_worker", lambda: 12)
    assert host.pool_capacity() == 2

    def identity():
        current.write_text("2")
        return {}

    def expected(case):
        current.write_text("12")
        return {}

    sizes = []

    def supervise(work, items, workers, timeout_s):
        sizes.append(workers)
        return supervision.supervise(work, items, workers, timeout_s)

    monkeypatch.setattr(matrix, "supervise", supervise)
    gate = Gate("late", product_cases({"x": [1, 2]}), _ambient_env_probe, 20, identity=identity, expected=expected)
    assert gate.main(args) == 0
    assert sizes == [1]


def test_cli_preserves_ambient_gate_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    _fake_linux(tmp_path, monkeypatch, set(range(8)))
    monkeypatch.setattr(host, "_descriptor_slots", lambda: 128)
    monkeypatch.setattr(host, "solver_lanes", lambda: 3)
    monkeypatch.setenv("OPENBLAS_NUM_THREADS", "8")
    monkeypatch.delenv("OMP_NUM_THREADS", raising=False)
    settings = {name: os.environ.get(name, "unset") for name in BLAS_THREAD_VARS}
    gate = Gate(
        title="Ambient probe",
        cases=product_cases({"x": [1, 2]}),
        evaluate=_ambient_env_probe,
        timeout_s=30.0,
        worst_is={"x": "min"},
        identity=lambda: {"openblas": os.environ["OPENBLAS_NUM_THREADS"]},
    )
    assert gate._parser().parse_args([]).workers is None
    assert gate._parser().parse_args(["--workers", "auto"]).workers is None
    assert gate._parser().parse_args(["--workers", "2"]).workers == 2

    study_parser = argparse.ArgumentParser()
    study_command.add_arguments(study_parser)
    assert study_parser.parse_args([]).workers is None
    assert study_parser.parse_args(["--workers", "auto"]).workers is None
    assert study_parser.parse_args(["--workers", "4"]).workers == 4

    sizes = []

    def supervise(work, items, workers, timeout_s):
        sizes.append(workers)
        return supervision.supervise(work, items, workers, timeout_s)

    monkeypatch.setattr(matrix, "supervise", supervise)
    assert gate.main([]) == 0
    assert sizes == [3]
    study_options = study_parser.parse_args(["--report", str(tmp_path / "study.json")])
    monkeypatch.setattr(host, "solver_lanes", lambda: 128)
    assert gate.main(["--workers", "auto"]) == 0
    assert sizes == [3, 64]

    for invalid in ("0", "-1", "65", "1.5", "many"):
        with pytest.raises(SystemExit) as gate_exit:
            gate._parser().parse_args(["--workers", invalid])
        assert gate_exit.value.code == 2
        with pytest.raises(SystemExit) as study_exit:
            study_parser.parse_args(["--workers", invalid])
        assert study_exit.value.code == 2

    # External Gate preserves ambient OPENBLAS_NUM_THREADS=8 in workers and merges its own shard
    monkeypatch.setattr(host, "solver_lanes", lambda: 2)
    shard1, shard2, merged = tmp_path / "s1.json", tmp_path / "s2.json", tmp_path / "merged.json"
    assert gate.main(["--shard", "1/2", "--out", str(shard1)]) == 0
    assert gate.main(["--shard", "2/2", "--out", str(shard2)]) == 0
    assert gate.main(["--merge", str(shard1), str(shard2), "--out", str(merged)]) == 0
    report = MatrixReport.from_json(merged.read_text(encoding="ascii"))
    assert report.passed and report.identity["openblas"] == "8"
    for result in report.results:
        assert {key: result.provenance[key] for key in settings} == settings

    plan = Plan.model_validate({
        "parameters": [{
            "id": "x", "nominal": 1.0, "low": 0.5, "high": 1.5,
            "unit": "V", "provenance": "assumption", "source": "test",
        }],
        "one_at_a_time": {},
    })
    problem = Problem("probe", plan, (Objective("x", "minimum", 0.0),), _ambient_env_probe)
    sizes.clear()
    monkeypatch.setattr(
        matrix, "Crew",
        lambda work, workers, timeout_s: sizes.append(workers) or supervision.Crew(work, workers, timeout_s),
    )
    monkeypatch.setattr(host, "solver_lanes", lambda: 128)
    assert study_command.execute(problem, study_options) == 0
    assert sizes == [64]
    assert {key: os.environ.get(key, "unset") for key in settings} == settings

    # execute() also accepts a caller-built Namespace. Only None means auto.
    study_options.replay = json.loads(study_options.report.read_text())["cases"][0]["id"]
    study_options.workers = 0
    with pytest.raises(ValueError, match="workers"):
        study_command.execute(problem, study_options)
