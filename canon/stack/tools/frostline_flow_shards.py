"""Run a directory of Maestro flows on dedicated, provisioned team accounts."""

import argparse
from collections.abc import Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import uuid
import xml.etree.ElementTree as ET
from typing import Any

import frostline_users as users


class ShardError(Exception):
    pass


def positive_int(value):
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError('use a positive integer')
    return number


class FlowArgumentParser(argparse.ArgumentParser):
    def error(self, message):
        raise ShardError(message)


def parser():
    p = FlowArgumentParser(prog='frostline flow')
    p.add_argument('directory', type=Path)
    p.add_argument('--app', help='shared app name (default: the unique shared match for the suite appId)')
    p.add_argument('--devices', metavar='N|auto')
    mode = p.add_mutually_exclusive_group()
    mode.add_argument('--shard-split', action='store_true', help='split evenly by flow count')
    mode.add_argument('--shard-all', action='store_true', help='run the full suite on each device')
    mode.add_argument('--shard-index', type=positive_int, help='one-based shard index for a CI matrix')
    p.add_argument('--shards', type=positive_int, help='total shards in the CI matrix')
    p.add_argument('--split', choices=('count', 'duration'))
    p.add_argument('--timings', type=Path, help='summary.json from a previous run')
    p.add_argument('--out', '--output', type=Path, help='new results directory')
    p.add_argument('--deadline', type=positive_int, default=240, help='per-flow deadline in wall seconds')
    p.add_argument('--ephemeral', action='store_true', help='start with empty app data and save nothing')
    p.add_argument('--force', action='store_true', help='override this command’s capacity estimate')
    p.add_argument('--dry-run', action='store_true', help='show assignments without starting devices')
    p.add_argument('--strict', action='store_true')
    p.add_argument('--lead-first', action=argparse.BooleanOptionalAction, default=None,
                   help='start one device alone first, the others after it is ready (a cold disk serves one launch before four); '
                        f'on by default only when this host booted under {LEAD_FIRST_BOOT_S // 60} minutes ago')
    p.add_argument('--variant')
    p.add_argument('--app-id')
    p.add_argument('--env-file', type=Path, action='append', default=[])
    p.add_argument('--shard-env-file', action='append', default=[], metavar='INDEX=FILE')
    p.add_argument('--config', type=Path, help='Maestro workspace config (default: config.yaml in the folder)')
    p.add_argument('--include-tags', help='comma-separated tags: run only flows with one of them')
    p.add_argument('--exclude-tags', help='comma-separated tags: skip flows with any of them')
    p.add_argument('--pin', action='append', default=[], metavar='GLOB=INDEX',
                   help='run the flows whose path matches GLOB on shard INDEX (as a `shard:` header would), e.g. flows that '
                        'share fixture state; repeatable')
    return p


def pins(specs: list[str]) -> list[tuple[re.Pattern[str], int]]:
    out = []
    for spec in specs:
        pattern, sep, index = spec.rpartition('=')
        if not sep or not pattern or not index.isascii() or not index.isdecimal() or int(index) < 1:
            raise ShardError('--pin needs GLOB=INDEX with a one-based shard index')
        out.append((glob_regex(pattern), int(index)))
    return out


def apply_pins(flows: list['Flow'], specs: list[str]) -> list['Flow']:
    """--pin wins over a flow's own `shard:` header; a pin that matches no flow is a usage error (a typo would
    otherwise split flows that must stay together)."""
    rules = pins(specs)
    used = set()
    out = []
    for flow in flows:
        pin = flow.pin
        for n, (pattern, index) in enumerate(rules):
            if pattern.fullmatch(flow.filename) or pattern.fullmatch(flow.name):
                pin = index
                used.add(n)
        out.append(Flow(flow.name, flow.filename, pin, flow.app_id))
    missing = [specs[n] for n in range(len(rules)) if n not in used]
    if missing:
        raise ShardError(f'--pin matches no flow: {", ".join(missing)}')
    return out


LEAD_FIRST_BOOT_S = 30 * 60


def host_uptime_s(path='/proc/uptime'):
    try:
        return float(Path(path).read_text().split()[0])
    except (OSError, ValueError, IndexError):
        return None


def lead_first(args, uptime=host_uptime_s):
    # A disk made from a snapshot reads lazily until it has been read once, so only a freshly booted host needs it.
    if args.lead_first is not None:
        return args.lead_first
    seconds_up = uptime()
    return seconds_up is not None and seconds_up < LEAD_FIRST_BOOT_S


SHARD_OPTIONS = {'--devices', '--shard-split', '--shard-all', '--shards', '--shard-index',
                 '--split', '--shard-env-file', '--timings'}


def requested(argv):
    return any(word.split('=', 1)[0] in SHARD_OPTIONS for word in argv)


def capacity(state):
    gib = 1 << 30
    cpu = len(os.sched_getaffinity(0))
    memory = next(int(line.split()[1]) * 1024 for line in Path('/proc/meminfo').read_text().splitlines()
                  if line.startswith('MemAvailable:'))
    disk = shutil.disk_usage(state).free
    limits = {'cpu': cpu // 2, 'memory': memory // (2 * gib), 'disk': disk // (2 * gib), 'max': 4}
    return {'cpus': cpu, 'mem_available_bytes': memory, 'state_free_bytes': disk,
            'limits': limits, 'admitted': max(1, min(limits.values())),
            'arithmetic': f'max(1, min({cpu} CPUs / 2 = {limits["cpu"]}, '
                          f'{memory / gib:.2f} GiB RAM / 2 = {limits["memory"]}, '
                          f'{disk / gib:.2f} GiB disk / 2 = {limits["disk"]}, 4))'}


@dataclass(frozen=True)
class Flow:
    name: str
    filename: str
    pin: int | None
    app_id: str = ''


CONFIG_NAMES = ('config.yaml', 'config.yml')
# cv-ci r2: the shard's copy of the suite is named .maestro, because `frostline flow FILE` stages the nearest .maestro folder
# above FILE (else FILE's own folder): a nested flow's `runFlow: ../visual/_common/x.yaml` resolved only from a .maestro tree
# (MEASURED: every e2e/ and e2e-money/ flow of DemoApp failed with exit 12 "cannot read flow sign-in.yaml" from `suite/`).
STAGED_SUITE = '.maestro'
CHILD_ENV_PREFIX = 'FROSTLINE_CHILD_ENV_'
CHILD_ENV_NAME = re.compile(r'FROSTLINE_CHILD_ENV_[A-Za-z0-9_]{1,64}')
CHILD_ENV_VALUE = re.compile(r'[A-Za-z0-9_.,:=+-]{0,64}')   # the member rule of frostline.py's CHILD_ENV_SWITCH


def _yaml() -> Any:   # noqa: ANN401 - PyYAML ships without type information
    import yaml

    return yaml


def glob_regex(pattern: str) -> re.Pattern[str]:
    """Maestro's workspace glob (Java PathMatcher glob): `*` and `?` stay inside one folder, `**` crosses folders."""
    out, i = [], 0
    while i < len(pattern):
        if pattern.startswith('**/', i):
            out.append('(?:.*/)?')
            i += 3
        elif pattern.startswith('**', i):
            out.append('.*')
            i += 2
        elif pattern[i] == '*':
            out.append('[^/]*')
            i += 1
        elif pattern[i] == '?':
            out.append('[^/]')
            i += 1
        else:
            out.append(re.escape(pattern[i]))
            i += 1
    return re.compile(''.join(out))


def tag_list(value: object, where: str) -> set[str]:
    if value is None:
        return set()
    if isinstance(value, str):
        value = [part.strip() for part in value.split(',')]
    if not isinstance(value, list) or not all(isinstance(tag, str) for tag in value):
        raise ShardError(f'{where} needs a list of tags')
    return {tag for tag in value if tag}


def workspace(
    directory: Path, config: Path | str | None = None, include_tags: object = None, exclude_tags: object = None
) -> tuple[list[re.Pattern[str]], set[str], set[str]]:
    """The suite's flow selection, as Maestro reads a workspace: `config.yaml` (or --config) at the top may list
    `flows:` globs relative to the folder and `includeTags`/`excludeTags`; without `flows:` only the top-level files are
    flows and subfolders hold helpers. Command-line tags replace the file's, as in `maestro test`."""
    yaml = _yaml()

    path = config or next((directory / name for name in CONFIG_NAMES if (directory / name).is_file()), None)
    data = {}
    if path is not None:
        try:
            data = yaml.safe_load(Path(path).read_text()) or {}
        except (OSError, UnicodeError, yaml.YAMLError):
            raise ShardError(f'{Path(path).name} is not a readable YAML workspace config') from None
        if not isinstance(data, dict):
            raise ShardError(f'{Path(path).name} needs a mapping (flows, includeTags, excludeTags)')
    globs = data.get('flows') or ['*']
    if isinstance(globs, str):
        globs = [globs]
    if not isinstance(globs, list) or not all(isinstance(g, str) and g and not g.startswith('/') and '..' not in g.split('/')
                                              for g in globs):
        raise ShardError('config flows: needs relative globs inside the suite folder')
    include = tag_list(include_tags, '--include-tags') if include_tags is not None else tag_list(data.get('includeTags'), 'includeTags')
    exclude = tag_list(exclude_tags, '--exclude-tags') if exclude_tags is not None else tag_list(data.get('excludeTags'), 'excludeTags')
    return [glob_regex(g) for g in globs], include, exclude


def discover(
    directory: Path, config: Path | str | None = None, include_tags: object = None, exclude_tags: object = None
) -> list['Flow']:
    yaml = _yaml()

    patterns, include, exclude = workspace(directory, config, include_tags, exclude_tags)
    found = []
    for path in sorted(directory.rglob('*')):
        rel = path.relative_to(directory).as_posix()
        if (path.suffix.lower() not in {'.yaml', '.yml'} or not path.is_file() or path.is_symlink()
                or rel in CONFIG_NAMES or not any(p.fullmatch(rel) for p in patterns)):
            continue
        try:
            docs = yaml.safe_load_all(path.read_text())
            header = next(docs, None)
        except (UnicodeError, yaml.YAMLError):
            raise ShardError(f'{rel} has an invalid YAML header') from None
        if isinstance(header, list):
            continue
        if not isinstance(header, dict) or not isinstance(header.get('appId'), str) or not header['appId']:
            raise ShardError(f'{rel} needs a config header with appId')
        tags = tag_list(header.get('tags'), f'{rel} tags')
        if (include and not tags & include) or tags & exclude:
            continue
        pin = header.get('shard')
        if pin is not None and (type(pin) is not int or pin < 1):
            raise ShardError(f'{rel} needs a positive one-based shard index')
        parts = rel[:-len(path.suffix)].split('/')
        if not all(re.fullmatch(r'[A-Za-z0-9_.-]+', part) and part not in {'.', '..'} for part in parts):
            raise ShardError(f'{rel} needs a path made of letters, digits, dots, underscores or hyphens')
        found.append((parts, rel, pin, header['appId']))
    if not found:
        raise ShardError('the directory contains no Maestro flows with appId')
    # A flow is named by its file stem; flows in different folders that share a stem are named by their path.
    stems = [parts[-1] for parts, *_ in found]
    flows = [Flow(parts[-1] if stems.count(parts[-1]) == 1 else '.'.join(parts), rel, pin, app_id)
             for parts, rel, pin, app_id in found]
    if len({flow.name for flow in flows}) != len(flows):
        raise ShardError('flow names must be unique (rename one of the flows that share a name)')
    return flows


def child_env(environ: Mapping[str, str]) -> list[str]:
    """`sudo -u fl-shard-N` resets the environment, so an app opt-in such as FROSTLINE_CHILD_ENV_FROSTLINE_TREE_MODAL=1
    set for the run never reached the shard devices (cv-ci r1, MEASURED). Pass each one on explicitly, after sudo, under
    the same rule the shared box applies to a member's own values (short switches, no paths)."""
    pairs = []
    for key in sorted(k for k in environ if k.startswith(CHILD_ENV_PREFIX)):
        if not CHILD_ENV_NAME.fullmatch(key) or not CHILD_ENV_VALUE.fullmatch(environ[key]):
            raise ShardError(f'{key} takes a short switch value (letters, digits and _.,:=+-, at most 64) for shard devices')
        pairs.append(f'{key}={environ[key]}')
    return ['/usr/bin/env', *pairs] if pairs else []


def split(flows, count, mode, times):
    for flow in flows:
        if flow.pin and flow.pin > count:
            raise ShardError(f'{flow.filename} pins itself to shard {flow.pin}, but the run has {count} shards')
    if mode == 'all':
        return mode, [[flow for flow in flows if flow.pin in (None, index)] for index in range(1, count + 1)]
    weights = [times.get(flow.name) for flow in flows]
    if mode == 'duration' and not all(isinstance(n, (int, float)) and not isinstance(n, bool)
                                      and math.isfinite(n) and n > 0 for n in weights):
        mode = 'count'
    loads = [0] * count
    assignments = [[] for _ in range(count)]
    weight = lambda flow: times[flow.name] if mode == 'duration' else 1

    def assign(index, flow):
        assignments[index].append(flow)
        loads[index] += weight(flow)

    for flow in flows:
        if flow.pin:
            assign(flow.pin - 1, flow)
    for flow in sorted((flow for flow in flows if not flow.pin), key=weight, reverse=True):
        assign(min(range(count), key=lambda i: (loads[i], len(assignments[i]), i)), flow)
    order = {flow: i for i, flow in enumerate(flows)}
    for jobs in assignments:
        jobs.sort(key=order.__getitem__)
    return mode, assignments


def resolve_shared_app(front, flows, alias):
    bundle_ids = {flow.app_id for flow in flows}
    if not alias and len(bundle_ids) != 1:
        raise ShardError('the suite names multiple app IDs; use --app NAME to select a shared build')
    bundle = alias or next(iter(bundle_ids))
    try:
        proc = subprocess.run([front, 'apps', '--json'], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                              check=True, timeout=20)
        apps = json.loads(proc.stdout)['apps']
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError):
        raise ShardError('could not list shared apps; select one with --app NAME') from None
    matches = [row['name'] for row in apps if row.get('shared') and row.get('bundle_id') == bundle]
    if len(matches) != 1:
        raise ShardError('the suite appId must have one shared match; use --app NAME or frostline add BUILD --shared')
    return matches[0]


def write_json(path, value):
    path.write_text(json.dumps(value, indent=2, ensure_ascii=True) + '\n')


def import_artifacts(stream, destination):
    limit = 1 << 30
    with tarfile.open(fileobj=stream, mode='r|') as archive:
        for index, entry in enumerate(archive):
            relative = Path(entry.name)
            if (index >= 10000 or relative.is_absolute() or '..' in relative.parts
                    or entry.size < 0 or entry.size > limit or not (entry.isdir() or entry.isfile())):
                raise ShardError('flow artifacts contain an unsafe or oversized entry')
            target = destination / relative
            if entry.isdir():
                target.mkdir(parents=True, exist_ok=True)
            else:
                limit -= entry.size
                target.parent.mkdir(parents=True, exist_ok=True)
                with archive.extractfile(entry) as source, target.open('xb') as output:
                    shutil.copyfileobj(source, output)


class Device:
    def __init__(
        self,
        index: int,
        account: str,
        cli: str,
        sudo: str,
        options: argparse.Namespace,
        run_id: str,
        output: Path,
        env_count: int,
        passed_env: Sequence[str] = (),
    ) -> None:
        self.index = index
        self.name = users.default_device(account)
        self.prefix = [sudo, '-n', '-H', '-u', account, '--', *passed_env]
        self.cli = cli
        self.options = options
        self.sid = f'flow-{run_id}-s{index}'
        self.output = output
        self.env_count = env_count
        self.stage = None
        self.launch_attempted = False
        self.errors = []
        self.flows = []
        self.resets = 0
        self.broken = False
        self.boot_s = 0
        self.ready_s = 0
        self.cleanup_s = 0

    def run(self, argv, *, stderr=subprocess.DEVNULL, **kwargs):
        return subprocess.run(self.prefix + argv, cwd='/', stderr=stderr, **kwargs)

    def command(self, operation, args=(), *, timeout=30, stderr=subprocess.DEVNULL):
        argv = [self.cli, '--device', self.name, operation, *args, '--json']
        if operation == 'flow':
            output, code = self.run_flow(argv, timeout, stderr)
        else:
            result = self.run(argv, stdout=subprocess.PIPE, timeout=timeout, stderr=stderr)
            output, code = result.stdout, result.returncode
        try:
            data = json.loads(output)
            if isinstance(data, dict):
                data['ok'] = bool(data.get('ok') and code == 0)
                return data
        except ValueError:
            pass
        return {'ok': False, 'error': f'{operation} returned no JSON (exit {code})'}

    def run_flow(self, argv, timeout, stderr):
        # A healthy command normally returns before the first heartbeat. Watch slower
        # commands so a dead device need not wait out a long UI assertion or deadline.
        with subprocess.Popen(self.prefix + argv, cwd='/', stdout=subprocess.PIPE, stderr=stderr) as child:
            end = time.monotonic() + timeout
            try:
                while True:
                    remaining = end - time.monotonic()
                    if remaining <= 0:
                        raise ShardError('flow command exceeded its host deadline')
                    try:
                        output, _ = child.communicate(timeout=min(5, remaining))
                        return output, child.returncode
                    except subprocess.TimeoutExpired:
                        self.check(in_flow=True)
            finally:
                if child.poll() is None:
                    child.terminate()
                    try:
                        child.communicate(timeout=8)
                    except subprocess.TimeoutExpired:
                        child.kill()
                        child.stdout.close()
                        child.wait()

    def prepare(self, archive):
        result = self.run(['/usr/bin/mktemp', '-d', '/var/tmp/frostline-shard.XXXXXXXX'],
                          stdout=subprocess.PIPE, timeout=15, check=True)
        stage = result.stdout.decode().strip()
        if not re.fullmatch(r'/var/tmp/frostline-shard\.[A-Za-z0-9]{8}', stage):
            raise ShardError('could not create the shard staging directory')
        self.stage = Path(stage)
        with archive.open('rb') as source:
            self.run(['/usr/bin/tar', '-xf', '-', '-C', stage, '--no-same-owner'], stdin=source,
                     timeout=60, check=True)
        for n in range(self.env_count):
            self.run(['/usr/bin/chmod', '600', str(self.stage / f'env-{n}')], timeout=15, check=True)

    def up(self):
        args = ['--name', self.sid, '--app', self.options.app, '--minutes', '120']
        if self.options.variant:
            args += ['--variant', self.options.variant]
        if self.options.ephemeral:
            args.append('--ephemeral')
        self.launch_attempted = True
        start = time.monotonic()
        try:
            with tempfile.TemporaryFile() as diagnostics:
                result = self.command('up', args, timeout=270, stderr=diagnostics)
                if not result.get('ok'):
                    result.setdefault('message', stderr_tail(diagnostics))
        finally:
            self.boot_s = seconds(start)
        if not result.get('ok') or result.get('session') != self.sid or result.get('state') != 'ready':
            reason = result.get('error') or result.get('state') or 'unknown'
            raise ShardError(f'device start failed ({reason}{cause(result.get("message"))})')
        self.await_input_ready()

    def await_input_ready(self):
        """`up` returns once the first screen is read, which can be before the device takes input: on a cold clone
        the first tap failed with "no CA context id yet" or the app's main thread did not answer for 10 s (MEASURED:
        all four devices of 2 of 10 clones lost their first flow). Wait until the device has its CA context id and
        the view tree answers quickly twice in a row, so the first flow does not pay for the device's own warm-up."""
        start = time.monotonic()
        quick = 0
        last = 'no status'
        while True:
            status = self.command('status')
            if not status.get('ok') or status.get('session') != self.sid or status.get('app_alive') is False:
                raise ShardError(f'device became unavailable while starting ({status.get("reason") or status.get("state") or status.get("error")})')
            if not status.get('context'):
                quick, last = 0, 'no CA context id yet'
            else:
                began = time.monotonic()
                tree = self.command('ui-tree', ['--compact', '--deadline', '5'], timeout=20)
                answered = time.monotonic() - began
                if tree.get('ok') and answered <= READY_TREE_S:
                    quick += 1
                else:
                    quick, last = 0, f'view tree {"answered in %.1f s" % answered if tree.get("ok") else tree.get("error") or "did not answer"}'
            if quick >= 2:
                break
            if time.monotonic() - start > READY_LIMIT_S:
                raise ShardError(f'device not ready for input after {READY_LIMIT_S} s ({last})')
            time.sleep(1)
        self.ready_s = seconds(start)

    def check(self, *, in_flow=False):
        """in_flow: the heartbeat while a flow command runs. The flow's own launchApp (clearState, permissions)
        relaunches the app, and the session reads `relaunching` until the new process draws (DemoApp: about
        6.3 s, longer than the 5 s heartbeat), so that state is the flow working, not the device failing."""
        status = self.command('status')
        states = ('ready', 'relaunching') if in_flow else ('ready',)
        # `status` derives app_alive from the current app PID, and a healthy relaunch exits the old process before the
        # new one exists: app_alive is false for that window only. Tolerate it while the live supervisor of this session
        # reads `relaunching` during a flow; a `ready` session with no app is a dead app, and a relaunch that never ends
        # is bounded by the flow's host deadline.
        relaunching = in_flow and status.get('state') == 'relaunching'
        if (not status.get('ok') or status.get('session') != self.sid
                or status.get('state') not in states or not status.get('supervisor_alive')
                or (status.get('app_alive') is False and not relaunching)):
            raise ShardError(f'device became unavailable ({status.get("reason") or status.get("state") or status.get("error")})')

    def reset(self):
        """A failed flow leaves the app on whatever screen it died on, and every flow that follows starts
        by expecting the first screen: one misplaced tap would fail the rest of the shard. Relaunch the app
        so the next flow starts from the launch state, and give the shard up if it cannot."""
        result = self.command('relaunch', ['--timeout', '90'], timeout=150)
        if not result.get('ok'):
            reason = result.get('error') or 'unknown'
            raise ShardError(f'device reset after a failed flow failed ({reason}{cause(result.get("message"))})')
        self.resets += 1

    def artifacts(self, remote, local):
        with tempfile.TemporaryFile() as packed:
            # The result archive includes only the flow's output folder. Bound the copy
            # before writing to the coordinator's disk as well as during extraction.
            command = ['/usr/bin/prlimit', '--fsize=1100000000', '--',
                       '/usr/bin/tar', '-cf', '-', '-C', str(remote), '.']
            result = self.run(command, stdout=packed, timeout=60)
            # A timeout before the first step may leave no output directory.
            if result.returncode and packed.tell() == 0:
                return
            packed.seek(0)
            import_artifacts(packed, local)
            if result.returncode:
                raise ShardError('could not collect all flow artifacts')

    def flow(self, flow, assignment):
        row = record(flow, assignment, self.name, self.sid, 'infra-failed')
        start = time.monotonic()
        folder = f'{assignment}-{flow.name}'
        local = self.output / 'flows' / folder
        local.mkdir(parents=True)
        row['artifacts'] = str(local)
        remote = self.stage / folder
        args = [str(self.stage / STAGED_SUITE / flow.filename), '--output', str(remote),
                f'--deadline={self.options.deadline}']
        for n in range(self.env_count):
            args += ['--env-file', str(self.stage / f'env-{n}')]
        if self.options.strict:
            args.append('--strict')
        if self.options.app_id:
            args += ['--app-id', self.options.app_id]
        try:
            self.check()
            try:
                with tempfile.TemporaryFile() as progress:
                    try:
                        result = self.command('flow', args, timeout=self.options.deadline + 45, stderr=progress)
                    finally:
                        row['steps'] = step_events(progress)
            except ShardError:
                try:
                    self.artifacts(remote, local)
                except (OSError, ShardError, tarfile.TarError, subprocess.SubprocessError):
                    pass  # Keep the device error and any artifacts already collected.
                raise
            row['steps'] = result.get('steps') or row['steps']
            row['first_failing_step'] = (result.get('failure') or {}).get('step') or next(
                (step.get('n') for step in row['steps'] if step.get('status') == 'failed'), None)
            self.artifacts(remote, local)
            # cv-ci r2: a flow stopped at its deadline inside launchApp leaves the session `relaunching` (MEASURED: DemoApp's
            # whos-interested at 4 devices, reported as "device became unavailable (relaunching)" and never reset). That is a
            # timed-out flow on a working device: report it as one, and the reset below relaunches the app.
            self.check(in_flow=result.get('error') == 'timeout')
            if result.get('ok'):
                row['status'] = 'passed'
            elif result.get('error') in {'flow-failed', 'unsupported', 'usage', 'timeout'}:
                row.update(status='failed', error=result.get('error'))
            else:
                row['error'] = result.get('error') or 'flow returned an unknown error'
        except (OSError, ShardError, tarfile.TarError, subprocess.SubprocessError) as exc:
            row['error'] = isinstance(exc, ShardError) and str(exc) or type(exc).__name__
        if row['steps']:
            row['last_step'] = row['steps'][-1].get('n')
        row['wall_s'] = seconds(start)
        self.flows.append(row)
        if row['status'] == 'failed':
            try:
                self.reset()
            except (OSError, ShardError, subprocess.SubprocessError) as exc:
                self.broken = True
                self.errors.append(isinstance(exc, ShardError) and str(exc) or type(exc).__name__)
        return row

    def close(self):
        start = time.monotonic()
        try:
            if self.launch_attempted:
                status = self.command('status')
                if status.get('session') == self.sid:
                    stopped = self.command('down', ['--wait'], timeout=140)
                    if not stopped.get('ok'):
                        self.errors.append('device cleanup failed')
                elif not status.get('ok'):
                    self.errors.append('could not verify device cleanup')
        except (OSError, subprocess.SubprocessError):
            self.errors.append('device cleanup failed')
        finally:
            if self.stage:
                try:
                    self.run(['/usr/bin/rm', '-rf', '--', str(self.stage)], timeout=30, check=True)
                except (OSError, subprocess.SubprocessError):
                    self.errors.append('could not remove shard staging')
            self.cleanup_s = seconds(start)


def step_events(progress):
    """Keep the flow engine’s structured step updates when its final report is missing."""
    progress.seek(0)
    rows = []
    for line in progress:
        if len(line) > 4096 or not line.startswith(b'{"step":'):
            continue
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if set(event) != {'step', 'cmd', 'status', 'ms'} or not re.fullmatch(r'[a-z.0-9]+', str(event['step'])):
            continue
        if event['status'] not in ('passed', 'failed', 'skipped', 'warned'):
            continue
        rows.append(dict(n=event['step'], cmd=event['cmd'], status=event['status'], ms=event['ms']))
    return rows


READY_LIMIT_S = 90
READY_TREE_S = 3.0
CLEANUP_ERRORS = {'device cleanup failed', 'could not verify device cleanup', 'could not remove shard staging'}


def mark_recovered(shards):
    """A flow that a lost device never ran, and that another device then ran to a verdict, is recovered."""
    verdicts = {(row['flow'], row['shard']): shard['device'] for shard in shards for row in shard['flows']
                if row['shard'] != shard['index'] and row['status'] in ('passed', 'failed')}
    found = []
    for shard in shards:
        for row in shard['flows']:
            ran_on = verdicts.get((row['flow'], row['shard']))
            if row['shard'] == shard['index'] and row['status'] in ('infra-failed', 'not-run') and ran_on:
                row['recovered'] = ran_on
                found.append(dict(flow=row['flow'], lost=shard['device'], ran_on=ran_on, reason=row['error']))
    return found


def cause(message):
    """One short line of the command's own explanation, for a device error that only had a class."""
    line = ' '.join(str(message or '').split())[:200]
    return f': {line}' if line else ''


def stderr_tail(stream):
    stream.seek(0, os.SEEK_END)
    stream.seek(max(0, stream.tell() - 400))
    lines = stream.read().decode(errors='replace').strip().splitlines()
    return lines[-1] if lines else ''


def seconds(start):
    return round(time.monotonic() - start, 3)


def record(flow, shard, device, session, status, error=None):
    return dict(flow=flow.name, shard=shard, device=device, session=session, status=status, error=error,
                wall_s=0, first_failing_step=None, steps=[])


def run_shard(device, jobs, archive, lead=None, wait_for=None):
    """lead: an Event the first device sets once it is up and ready (or has failed); wait_for: the others wait for it."""
    started = time.monotonic()
    if not jobs:
        if lead:
            lead.set()
        return 0, [], False
    try:
        device.prepare(archive)
        if wait_for:
            wait_for.wait(READY_LIMIT_S + 300)
        try:
            device.up()
        finally:
            if lead:
                lead.set()
    except (OSError, ShardError, subprocess.SubprocessError) as exc:
        error = str(exc) if isinstance(exc, ShardError) else type(exc).__name__
        device.errors.append(error)
        device.flows.extend(record(flow, device.index, device.name, device.sid, 'infra-failed', error)
                            for flow in jobs)
        return seconds(started), [flow for flow in jobs if not flow.pin], False
    for pos, flow in enumerate(jobs):
        row = device.flow(flow, device.index)
        if row['status'] == 'infra-failed' or device.broken:
            if row['status'] == 'infra-failed':
                device.errors.append(row['error'])
            pending = jobs[pos + 1:]
            why = row['error'] if row['status'] == 'infra-failed' else device.errors[-1]
            device.flows.extend(record(item, device.index, device.name, device.sid, 'not-run', why)
                                for item in pending)
            return seconds(started), [item for item in pending if not item.pin], False
    return seconds(started), [], True


def junit(shard):
    rows = shard['flows']
    suite = ET.Element('testsuite', name=f'shard-{shard["index"]}', time=str(shard['wall_s']),
                       tests=str(len(rows)), failures=str(sum(row['status'] == 'failed' for row in rows)),
                       errors=str(sum(row['status'] == 'infra-failed' and not row.get('recovered') for row in rows)),
                       skipped=str(sum(row['status'] == 'not-run' or bool(row.get('recovered')) for row in rows)))
    props = ET.SubElement(suite, 'properties')
    ET.SubElement(props, 'property', name='split', value=shard['split'])
    for row in rows:
        case = ET.SubElement(suite, 'testcase', name=row['flow'], classname=f'shard-{shard["index"]}',
                             time=str(row['wall_s']))
        tag = {'failed': 'failure', 'infra-failed': 'error', 'not-run': 'skipped'}.get(row['status'])
        if row.get('recovered'):
            ET.SubElement(case, 'skipped', message=f'recovered on {row["recovered"]} after: {row["error"]}')
        elif tag:
            ET.SubElement(case, tag, message=row['error'] or row['status'])
    return suite


def reports(out, summary, repeated):
    totals = summary['totals']
    lost = len(summary.get('recovered', []))
    merged = ET.Element('testsuites', time=str(summary['wall_s']), tests=str(sum(totals.values()) + lost),
                        failures=str(totals['failed']), errors=str(totals['infra-failed']),
                        skipped=str(totals['not-run'] + lost))
    for shard in summary['shards']:
        folder = out / f'shard-{shard["index"]}'
        folder.mkdir(exist_ok=True)
        suite = junit(shard)
        ET.ElementTree(suite).write(folder / 'junit.xml', encoding='utf-8', xml_declaration=True)
        merged.append(suite)
        for row in shard['flows']:
            if not row.get('artifacts'):
                continue
            artifacts = Path(row['artifacts'])
            dest = out / 'screenshots' / row['flow']
            if repeated or row['shard'] != shard['index']:
                dest /= f'shard-{shard["index"]}'
            for png in artifacts.rglob('*.png'):
                target = dest / png.relative_to(artifacts)
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(png, target)
            row['artifacts'] = str(artifacts.relative_to(out))
        write_json(folder / 'summary.json', shard)
    ET.ElementTree(merged).write(out / 'junit.xml', encoding='utf-8', xml_declaration=True)
    write_json(out / 'summary.json', summary)
    lines = [f'Split: {summary["split"]}']
    for shard in summary['shards']:
        lines.extend(f'{row["status"]:12} {row["wall_s"]:7.2f}s shard {shard["index"]} {row["flow"]}'
                     for row in shard['flows'])
    lines.extend(f'recovered    {row["flow"]} ran on {row["ran_on"]} after {row["lost"]} was lost: {row["reason"]}'
                 for row in summary.get('recovered', []))
    (out / 'summary.txt').write_text('\n'.join(lines) + '\n')


def env_files(args, count):
    by_index = {i: list(args.env_file) for i in range(1, count + 1)}
    for spec in args.shard_env_file:
        key, sep, path = spec.partition('=')
        if not sep or not key.isascii() or not key.isdecimal() or int(key) not in by_index or not path:
            raise ShardError('--shard-env-file needs INDEX=FILE for a shard in this run')
        by_index[int(key)].append(Path(path))
    return by_index


def make_archive(archive, suite, files):
    with tarfile.open(archive, 'w') as tar:
        tar.add(suite, arcname=STAGED_SUITE)
        for index, path in enumerate(files):
            with os.fdopen(os.open(path.expanduser(), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), 'rb') as source:
                info = os.fstat(source.fileno())
                if (info.st_uid != os.getuid() or info.st_mode & 0o077 or info.st_size > (4 << 20)
                        or not stat.S_ISREG(info.st_mode)):
                    raise ShardError('each env file must be your own private regular file of at most 4 MiB')
                member = tarfile.TarInfo(f'env-{index}')
                member.mode = 0o600
                member.size = info.st_size
                tar.addfile(member, source)


def run(args, cli, sudo, snapshot, state):
    start = time.monotonic()
    if bool(args.shard_index) != bool(args.shards):
        raise ShardError('use --shard-index I with --shards N (and --devices N for local devices per shard), or --devices N')
    if args.shards and args.shard_index > args.shards:
        raise ShardError('--shard-index exceeds --shards')
    budget = capacity(state)
    if args.devices == 'auto':
        count = budget['admitted']
    else:
        try:
            count = positive_int(args.devices) if args.devices else 1
        except (ValueError, argparse.ArgumentTypeError):
            raise ShardError('--devices needs a positive integer or auto') from None
    # cv-ci r2: a CI matrix of K runners with N local devices each (--shards K --shard-index I --devices N) splits the suite
    # over K x N slots; runner I runs slots (I-1)*N+1 .. I*N on its own N devices (before: one device per runner).
    local = count
    requested_count = local
    if args.shards:
        count = args.shards * local
    if requested_count > budget['admitted'] and not args.force:
        raise ShardError(f'{requested_count} devices requested, {budget["admitted"]} admitted: {budget["arithmetic"]}')
    if requested_count > 4:
        raise ShardError('at most four local devices are supported')
    directory = args.directory.expanduser().resolve(strict=True)
    if not directory.is_dir():
        raise ShardError('sharded flow requires a directory of Maestro YAML flows')
    cache_root = Path(os.getenv('XDG_CACHE_HOME') or Path.home() / '.cache') / 'frostline' / 'flow-timings'
    cache = cache_root / (hashlib.sha256(os.fsencode(directory)).hexdigest() + '.json')
    history = {}
    if args.timings or not args.shards:
        try:
            previous = json.loads((args.timings or cache).expanduser().read_text())
            # cv-ci r2: a flow that failed still took its time; without it one failing flow sent the whole next run back
            # to a count split (a passed time wins over a failed one)
            history = {}
            for status in ('failed', 'passed'):
                history.update({row['flow']: row['wall_s'] for shard in previous['shards'] for row in shard['flows']
                                if row['status'] == status and not row.get('recovered')
                                and isinstance(row.get('wall_s'), (int, float)) and row['wall_s'] > 0})
        except (OSError, ValueError, KeyError, TypeError):
            if args.timings:
                raise ShardError('--timings needs a readable summary.json from a previous sharded flow run') from None
    mode = 'all' if args.shard_all else args.split or ('count' if args.shard_split else 'duration')
    if count > 1024:
        raise ShardError('at most 1024 matrix shards are supported')
    env = env_files(args, count)
    passed_env = child_env(os.environ)
    config = args.config.expanduser().resolve(strict=True) if args.config else None
    first_slot = (args.shard_index - 1) * local if args.shards else 0
    picked = list(range(first_slot + 1, first_slot + local + 1))
    run_id = uuid.uuid4().hex[:12]
    with tempfile.TemporaryDirectory(prefix='frostline-flow-') as temp:
        scratch = Path(temp)
        suite = scratch / 'suite'
        snapshot(directory, suite)
        flows = apply_pins(discover(suite, config, args.include_tags, args.exclude_tags), args.pin)
        mode, assignments = split(flows, count, mode, history)
        summary = {'ok': True, 'run': run_id, 'split': mode, 'capacity': budget,
                   'assignments': {i: [f.name for f in jobs] for i, jobs in enumerate(assignments, 1)}, 'shards': []}
        if args.dry_run:
            return summary, 0
        args.app = args.app or resolve_shared_app(cli, flows, args.app_id)
        if any(c in args.app for c in ('/', '\\')) or args.app.startswith('-'):
            raise ShardError('--app needs the registered name of a shared app')
        out = (args.out or Path(f'frostline-flow-{run_id}')).expanduser().absolute()
        if out.resolve().is_relative_to(directory):
            raise ShardError('--out must be outside the flow directory')
        output_devices = []
        archives = []
        members = users.members()
        for i in picked:
            account = f'fl-shard-{i - first_slot}'
            if account not in members:
                raise ShardError(f'provision {account} with the existing frostline-users team group')
            output_devices.append(Device(i, account, cli, sudo, args, run_id, out / f'shard-{i}', len(env[i]),
                                         passed_env))
            archive = scratch / f'shard-{i}.tar'
            make_archive(archive, suite, env[i])
            archives.append(archive)
        out.mkdir(mode=0o700, parents=True)
        try:
            with ThreadPoolExecutor(max_workers=len(picked)) as pool:
                first = threading.Event() if lead_first(args) and len(picked) > 1 else None
                futures = [pool.submit(run_shard, device, assignments[device.index - 1], archive,
                                       first if n == 0 else None, None if n == 0 else first)
                           for n, (device, archive) in enumerate(zip(output_devices, archives))]
                results = [future.result() for future in futures]
                usable = iter([device for device, (_, _, live) in zip(output_devices, results) if live])
                recovery = next(usable, None)
                for other, (_, pending, _) in zip(output_devices, results):
                    for flow in pending:
                        if recovery is None:
                            break
                        started = time.monotonic()
                        row = recovery.flow(flow, other.index)
                        i = output_devices.index(recovery)
                        elapsed, todo, live = results[i]
                        results[i] = (elapsed + seconds(started), todo, live)
                        if row['status'] == 'infra-failed':
                            recovery.errors.append(row['error'] or 'recovery device became unavailable')
                            recovery = next(usable, None)
                        elif recovery.broken:
                            recovery = next(usable, None)
        finally:
            with ThreadPoolExecutor(max_workers=len(picked)) as pool:
                list(pool.map(Device.close, output_devices))
        for device, (wall, _, _) in zip(output_devices, results):
            jobs = assignments[device.index - 1]
            summary['shards'].append(dict(index=device.index, device=device.name, session=device.sid, split=mode,
                                          load=sum(history[f.name] for f in jobs) if mode == 'duration' else len(jobs),
                                          wall_s=wall, boot_s=device.boot_s, ready_s=device.ready_s, cleanup_s=device.cleanup_s,
                                          device_errors=device.errors, flows=device.flows))
        rows = [row for shard in summary['shards'] for row in shard['flows']]
        recovered = mark_recovered(summary['shards'])
        totals = {status: sum(row['status'] == status and not row.get('recovered') for row in rows)
                  for status in ('passed', 'failed', 'infra-failed', 'not-run')}
        # A device that was lost is a failure of the run only while a flow is left without a verdict, or a device
        # was left behind. Flows another device ran in its place are reported under "recovered", not as the result.
        left_behind = any(error in CLEANUP_ERRORS for device in output_devices for error in device.errors)
        infra = bool(totals['infra-failed'] or totals['not-run']) or left_behind
        summary.update(ok=not (infra or totals['failed']), totals=totals, recovered=recovered, output=str(out),
                       wall_s=seconds(start))
        reports(out, summary, mode == 'all')
        if summary['ok'] and not args.shards:
            try:
                cache_root.mkdir(parents=True, exist_ok=True)
                with tempfile.NamedTemporaryFile(dir=cache_root, mode='w', delete=False) as dest:
                    json.dump(summary, dest)
                os.replace(dest.name, cache)
            except OSError:
                print('flow: could not save timing history', file=sys.stderr)
        return summary, 40 if infra else 11 if totals['failed'] else 0


def main(argv, json_out, cli, sudo, snapshot, state):
    try:
        args = parser().parse_args(argv)
        result, code = run(args, cli, sudo, snapshot, state)
    except (OSError, ShardError, ValueError, KeyError, TypeError, StopIteration) as exc:
        message = str(exc) if isinstance(exc, ShardError) else f'could not prepare the flow suite ({type(exc).__name__})'
        result, code = {'ok': False, 'error': 'usage', 'message': message}, 12
    if json_out:
        print(json.dumps(result))
    elif result.get('output'):
        print(f'Flow results in {result["output"]} ({result["split"]} split, {result["wall_s"]:.1f}s)')
        if result.get('recovered'):
            print(f'flow: {len(result["recovered"])} flows ran on another device after theirs was lost; '
                  'see "recovered" in summary.json', file=sys.stderr)
    elif result.get('ok'):
        print(json.dumps(result, indent=2))
    else:
        print(result['message'], file=sys.stderr)
    return code
