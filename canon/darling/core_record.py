"""The one writer of a Darling core's records: core.json and fastloop-build-receipt.json.

Two builds make a core: the lab's (build_canon3.py, all seven artifacts on o2's command lines) and the public build (core_public.py record).
Both call write() below, so every field they share (kind, passed, the gates, build.artifacts, diagnostic_receipt,
capabilities, system_link_inputs, darling_tree) comes from one function, and the two routes cannot disagree on what a
field means.

`passed` comes only from gates(): the guest probes and darlingserver's two tests, run by write() on the very files it
hashes, and the files are hashed again after the gates, so the record names the bytes that passed. A gate that fails
raises GateFailed before either record is written.

The records are the builder's own statement. What ties a core to a series for anyone else is the series digest a seal
computes from the tree it seals (seal.py tree_series_digest), in a released kit, or a rebuild.
"""
from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
KIND = 'fastloop-diagnostic-incremental-core'
RECEIPT = 'fastloop-build-receipt.json'
KERNEL = 'src/external/xnu/darling/src/libsystem_kernel/'
LIBKQ = 'src/external/libkqueue/'
SERVER = 'src/external/darlingserver/'
SRVBIN = SERVER + 'darlingserver'
# the gates, in order. A probe gets ({'build': ...} as a file, the link runtime, its evidence folder, the native-build folder
# it compiles with); the server's two tests get the Darling tree and the darlingserver to test.
GUEST_PROBES = (sys.executable, '-B', str(HERE / 'tests/run_guest_probes.py'))
DSERVER_SAFETY = ('bash', str(HERE / 'tests/run_dserver_safety_test.sh'))
DSERVER_ONE_THREAD = ('bash', str(HERE / 'tests/run_dserver_one_thread_test.sh'))
# To do with the next core: make tests/run_dserver_dead_client_test.sh DARLINGSERVER a gate here (clients that die in the middle of a
# call). Nothing runs it today.
# capability -> every (tree file, text) it needs: run.py and launch.py read them from core.json
CAPABILITIES = {
    # canon4.12 (lab 4 L4-0065): run.py admits a dyld shared cache only on a core whose mldr binds cached TPIDRRO sites
    'tpidrro-shared-cache': (('src/startup/mldr/elfcalls/tpidrro.c', 'tpidrro_set_shared_cache'),),
    # canon4.12 r5 (lab 4 L4-0079 = D72): app CPUs are capped at 4 only for cores without the workloop gate handoff
    'workloop-gate-handoff': ((KERNEL + 'emulation/src/xnu_syscall/bsd/impl/kqueue/kevent_qos.c', 'wl_gate_handoff'),),
    # canon 4.38 (lab 3 D224): a process whose darlingserver is gone exits (libkqueue kqchan EOF), so the runner may turn
    # in-process psynch (D218) on by default again
    'kqchan-eof-exit': ((LIBKQ + 'src/linux/machport.c', 'darling_kqchan_server_gone'),
                        (LIBKQ + 'src/linux/proc.c', 'darling_kqchan_server_gone')),
    # canon 4.38 (D251): the libsystem_kernel time page reader. `up --variant framestep` (frame-step tools, #1224) refuses up
    # front on a core without it, instead of starting a device whose clocks ignore the page
    'live-time-page': ((KERNEL + 'emulation/src/linux_premigration/ext/clock_gettime.c', '__fl_ts_live'),),
    # Darling D260 (lane darling-identity): darlingserver answers task_identity_for_pidfd and libsystem_kernel exports
    # __frostline_task_identity_for_pidfd; DisplayHost's launcher reads a child's audit token only through it and fails
    # closed on a core without this capability
    'task-identity-for-pidfd': ((SERVER + 'src/call.cpp', 'TaskIdentityForPidfd::processCall'),
                                (KERNEL + 'emulation/src/xnu_syscall/bsd/impl/misc/proc_info.c',
                                 '__frostline_task_identity_for_pidfd')),
}


class GateFailed(Exception):
    pass


def sha(path: Path | str) -> str:
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        for block in iter(lambda: f.read(1 << 20), b''):
            h.update(block)
    return h.hexdigest()


def artifact(path: Path, recorded: str) -> dict:
    """a build.artifacts entry: the file at PATH, recorded under RECORDED (absolute on the lab, relative to the core
    folder for a public core)"""
    return {'path': recorded, 'bytes': path.stat().st_size, 'sha256': sha(path)}


def capabilities(tree: Path) -> list[str]:
    """the capabilities the Darling source TREE gives its core: each one's texts are all in its files"""
    return sorted(name for name, needs in CAPABILITIES.items()
                  if all(text in (tree / rel).read_text(errors='replace') for rel, text in needs))


def system_link_inputs(platform: Path, libsystem: Path, show) -> dict:
    """what libsystem_kernel was relinked against (L4-0064): SHOW(path) is how each path is recorded"""
    return {'purpose': 'explicit calloc and unfair-lock bindings for a simulator cache build',
            'runtime_root': show(libsystem.parents[2]),
            'platform': {'path': show(platform), 'sha256': sha(platform)},
            'libSystem': {'path': show(libsystem), 'sha256': sha(libsystem)}}


def git(repo: Path, *args: str) -> str:
    return subprocess.run(('git', *args), cwd=repo, check=True, text=True, capture_output=True).stdout.strip()


def darling_tree(repo: Path, base: str) -> dict:
    """the Darling git tree a core was built from: its head, its base and the series between them"""
    return {'head': git(repo, 'rev-parse', 'HEAD'), 'base': git(repo, 'rev-parse', base),
            'series': git(repo, 'log', '--reverse', '--format=%h %s', base + '..HEAD').splitlines()}


def resolved(artifacts: dict, root: Path) -> dict:
    """build.artifacts with each path made absolute against ROOT (the core folder)"""
    return {rel: dict(a, path=str(root / a['path'])) for rel, a in artifacts.items()}


def unchanged(artifacts: dict, when: str) -> None:
    for rel, a in artifacts.items():
        if sha(a['path']) != a['sha256']:
            raise GateFailed(f'{rel} changed {when}: the record names other bytes than the gates ran')


def gates(tree: Path, build: dict, runtime_root: Path | None, evidence: Path, native_build: Path) -> list[dict]:
    """run the gates on BUILD's artifacts (absolute paths) -> [{name, exit} | {name, skipped}]; raise GateFailed on a
    failure. The guest probes compile with NATIVE_BUILD, the caller's native-build folder (the compiler lane's root).
    Without RUNTIME_ROOT (an unlinked diagnostic core) the guest probes are recorded as skipped."""
    evidence.mkdir(parents=True, exist_ok=True)
    unchanged(build['artifacts'], 'before the gates')
    results = []

    def gate(name: str, argv: list[str]) -> None:
        r = subprocess.run(argv)
        results.append({'name': name, 'exit': r.returncode})
        if r.returncode:
            raise GateFailed(f'gate {name} exited {r.returncode}')

    if runtime_root is None:
        results.append({'name': 'guest-probes', 'skipped': 'no link runtime: an unlinked diagnostic core'})
        print('  guest probes skipped: FROSTLINE_ALLOW_UNLINKED_CORE core without a runtime')
    else:
        # Darling D271-D276: Mach-O fixtures run on this core against the link runtime
        probe = evidence / 'guest-probe-core.json'
        probe.write_text(json.dumps({'build': build}, indent=2))
        try:
            gate('guest-probes', [*GUEST_PROBES, str(probe), str(runtime_root), str(evidence / 'guest-probes'),
                                  str(native_build)])
        finally:
            probe.unlink()
    # Darling D289-D291, D295: raw RPC calls this core's darlingserver must survive, a fresh server per scenario
    gate('dserver-safety', [*DSERVER_SAFETY, str(tree), build['artifacts'][SRVBIN]['path']])
    # Darling D460, D462: its one thread sleeps once a call, and messages, timers, parked calls and deaths stay right with it
    gate('dserver-one-thread', [*DSERVER_ONE_THREAD, str(tree), build['artifacts'][SRVBIN]['path']])
    unchanged(build['artifacts'], 'during the gates')
    return results


def passed(results: list[dict]) -> bool:
    """every gate that ran passed, and at least the safety test ran"""
    ran = [r for r in results if 'exit' in r]
    return bool(ran) and all(r['exit'] == 0 for r in ran)


def write(out: Path, core: dict, receipt: dict, tree: Path, runtime_root: Path | None, evidence: Path, *,
          native_build: Path, system_link: dict | None = None, bind: dict[str, dict] | None = None) -> dict:
    """gate CORE's build.artifacts (paths absolute or relative to OUT), then write OUT/fastloop-build-receipt.json and
    OUT/core.json. NATIVE_BUILD: the native-build folder the guest probes compile with, named by the caller. BIND: other records ({file name: record}) written first, each bound in core.json by its sha256 under
    the file's stem ('core-public.json' -> core['core_public']). -> core"""
    arts = core['build']['artifacts']
    results = gates(tree, {**core['build'], 'artifacts': resolved(arts, out)}, runtime_root, evidence, native_build)
    core.update(kind=KIND, passed=passed(results),
                capabilities=sorted(set(core.get('capabilities') or []) | set(capabilities(tree))))
    if system_link is not None:
        core['system_link_inputs'] = system_link
    receipt.update(kind=KIND, passed=core['passed'], gates=results, artifacts=arts)
    (out / RECEIPT).write_text(json.dumps(receipt, indent=2))
    core['diagnostic_receipt'] = sha(out / RECEIPT)
    for name, record in (bind or {}).items():
        (out / name).write_text(json.dumps(record, indent=1, sort_keys=True) + '\n')
        core[Path(name).stem.replace('-', '_')] = sha(out / name)
    (out / 'core.json').write_text(json.dumps(core, indent=2))
    return core
