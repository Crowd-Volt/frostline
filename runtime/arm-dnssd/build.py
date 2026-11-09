#!/usr/bin/env python3
"""Prepare/build only a pinned POSIX mDNSResponder in new owned output; never install/start it."""
import argparse
import hashlib
import io
import json
import os
from pathlib import Path, PurePosixPath
import platform
import re
import shutil
import signal
import stat
import subprocess
import tarfile
import time
import urllib.request

HERE = Path(__file__).resolve().parent
ROOT = Path(os.environ.get('ARM_RUNTIME_OUTPUT_ROOT') or '/run/ios-linux-lab-1000')   # canon4.10 P100: an installed box's state root



def host_cpus():
    """canon4.11 P118 (fresh-VM K2): the CPU list for helper steps: FROSTLINE_APP_CPUS (run.sh exports launch.py's app set),
    else this process's allowed CPUs. Never a literal: a 4-CPU box has no CPU 4 or 5."""
    v = os.environ.get('FROSTLINE_APP_CPUS', '').strip()
    return v or ','.join(str(c) for c in sorted(os.sched_getaffinity(0)))

def sha(path):
    digest = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for block in iter(lambda: stream.read(1048576), b''):
            digest.update(block)
    return digest.hexdigest()


def tree(root):
    result = []
    for directory, dirs, names in os.walk(root, followlinks=False):
        dirs.sort()
        for name in sorted(names):
            path = Path(directory) / name
            assert path.is_file() and not path.is_symlink()
            result.append({'path': str(path.relative_to(root)), 'mode': stat.S_IMODE(path.stat().st_mode),
                           'bytes': path.stat().st_size, 'sha256': sha(path)})
    return result


def checked_path(path):
    assert path.is_absolute() and path.is_relative_to(ROOT) and path != ROOT
    assert '..' not in path.parts
    assert re.fullmatch(r'[A-Za-z0-9_./-]+', str(path)), 'make/C-string path contains unsupported characters'
    for parent in (path, *path.parents):
        if parent.exists() or parent.is_symlink():
            assert parent.resolve() == parent and parent.stat().st_uid == os.getuid(), str(parent)
        if parent == ROOT:
            break


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--out', type=Path, required=True)
    parser.add_argument('--prefix', type=Path, required=True)
    parser.add_argument('--cc', default='/usr/bin/cc')
    parser.add_argument('--make', default='/usr/bin/make')
    parser.add_argument('--archive', type=Path)
    parser.add_argument('--prepare-only', action='store_true')
    args = parser.parse_args()
    # canon4.11 P118 (fresh-VM K1): any unprivileged user (install.sh's frostline user is a system uid, e.g. 999)
    assert platform.system() == 'Linux' and platform.machine() == 'aarch64' and os.getuid() != 0
    assert ROOT.resolve() == ROOT and stat.S_IMODE(ROOT.stat().st_mode) == 0o700
    checked_path(args.out)
    checked_path(args.prefix)
    assert args.out.is_relative_to(ROOT / 'arm-dnssd')
    assert not args.out.exists() and not args.out.is_symlink(), 'existing output refused'
    assert args.prefix.is_dir(), 'root must create the new explicit prefix first'
    socket_path = args.prefix / 'var/run/mDNSResponder'
    pid_path = args.prefix / 'var/run/mdnsd.pid'
    assert len(os.fsencode(socket_path)) <= 107, 'physical UDS path exceeds Linux sockaddr_un; choose a short owned prefix'
    for path in (socket_path, pid_path):
        checked_path(path)
        assert not path.exists() and not path.is_symlink(), 'existing daemon socket/PID path refused'
    inputs = json.loads((HERE / 'inputs.json').read_text())
    upstream, limits = inputs['upstream'], inputs['limits']
    patches = [inputs['patch'], *inputs.get('additional_patches', [])]
    for patch in patches:
        assert sha(HERE / patch['file']) == patch['sha256']
    args.out.mkdir(parents=True, mode=0o700)
    (args.out / 'tmp').mkdir(mode=0o700)
    source = args.out / 'source'
    record = {'kind': 'private-POSIX-DNS-SD-build', 'passed': False, 'status': 'preparing',
              'inputs': inputs, 'inputs_sha256': sha(HERE / 'inputs.json'),
              'adapter_sha256': sha(__file__), 'prefix': str(args.prefix), 'physical_uds': str(socket_path),
              'physical_uds_bytes': len(os.fsencode(socket_path)), 'guest_uds': '/var/run/mDNSResponder',
              'pid_file': str(pid_path), 'daemon_started': False, 'native_acceptance': False,
              'network_namespace_isolation': False, 'source': str(source), 'steps': [], 'errors': []}
    started = time.monotonic()

    def save():
        (args.out / 'build.json').write_text(json.dumps(record, indent=2) + '\n')

    def command(name, argv, cwd, seconds=90):
        full = ['taskset', '-c', host_cpus() if limits['cpus'] == 'host' else limits['cpus'], 'prlimit', '--as=' + str(limits['address_space_bytes']),
                '--', 'nice', '-n', '10', *map(str, argv)]
        row = {'name': name, 'argv': full, 'timeout_seconds': seconds}
        record['steps'].append(row)
        save()
        with (args.out / (name + '.stdout')).open('xb') as out, (args.out / (name + '.stderr')).open('xb') as err:
            env = {key: value for key, value in os.environ.items()
                   if key not in ('SSH_AUTH_SOCK', 'SSH_AGENT_PID', 'CCACHE_DIR')}
            env.update(TMPDIR=str(args.out / 'tmp'), PYTHONDONTWRITEBYTECODE='1', GIT_OPTIONAL_LOCKS='0')
            child = subprocess.Popen(full, cwd=cwd, stdin=subprocess.DEVNULL, stdout=out, stderr=err, env=env,
                                     start_new_session=True)
            try:
                row['exit'] = child.wait(timeout=seconds)
            except subprocess.TimeoutExpired:
                os.killpg(child.pid, signal.SIGKILL)
                row.update(exit=child.wait(timeout=10), timed_out=True)
        row.update(stdout_sha256=sha(args.out / (name + '.stdout')), stderr_sha256=sha(args.out / (name + '.stderr')))
        save()
        assert row['exit'] == 0 and not row.get('timed_out'), name

    try:
        archive = args.out / 'upstream.tar.gz'
        if args.archive:
            assert sha(args.archive) == upstream['archive_sha256']
            shutil.copyfile(args.archive, archive)
        else:
            with urllib.request.urlopen(upstream['archive_url'], timeout=30) as response, archive.open('xb') as output:
                count = 0
                while True:
                    block = response.read(1048576)
                    if not block:
                        break
                    count += len(block)
                    assert count <= limits['max_archive_bytes']
                    output.write(block)
        assert archive.stat().st_size == upstream['archive_bytes'] and sha(archive) == upstream['archive_sha256']
        source.mkdir(mode=0o700)
        allowed = {'mDNSCore', 'mDNSPosix', 'mDNSShared', 'DSO', 'ServiceRegistration'}
        total, seen = 0, set()
        with tarfile.open(archive, 'r:gz') as stream:
            for item in stream:
                name = PurePosixPath(item.name)
                assert not name.is_absolute() and '..' not in name.parts
                assert name.parts[0] == upstream['archive_root']
                relative = PurePosixPath(*name.parts[1:])
                if not relative.parts or not (relative.parts[0] in allowed or str(relative) == 'LICENSE'):
                    continue
                assert str(relative) not in seen
                seen.add(str(relative))
                destination = source / str(relative)
                if item.isdir():
                    destination.mkdir(parents=True, exist_ok=True)
                else:
                    assert item.isfile() and not item.issym() and not item.islnk(), 'non-regular source member refused'
                    total += item.size
                    assert total <= limits['max_expanded_source_bytes'] and item.size <= 8 * 1024**2
                    destination.parent.mkdir(parents=True, exist_ok=True)
                    with stream.extractfile(item) as incoming, destination.open('xb') as output:
                        shutil.copyfileobj(incoming, output)
                    destination.chmod(item.mode & 0o777)
        for relative, expected in inputs['source_files'].items():
            assert sha(source / relative) == expected, relative
        for index, patch in enumerate(patches):
            assert sha(source / patch['source']) == patch['before_sha256']
            command('patch-check-' + str(index), ['/usr/bin/git', 'apply', '--check', HERE / patch['file']], source)
            command('patch-apply-' + str(index), ['/usr/bin/git', 'apply', HERE / patch['file']], source)
            assert sha(source / patch['source']) == patch['after_sha256']
        before = tree(source)
        record['source_files'] = before
        common = ('-I../mDNSCore -I../mDNSShared -I../mDNSShared/utilities -I../DSO '
                  '-I../ServiceRegistration -I' + str(args.out / 'objects') +
                  ' -fwrapv -W -Wall -DPOSIX_BUILD -DPID_FILE=\\"' + str(pid_path) +
                  '\\" -DMDNS_UDS_SERVERPATH=\\"' + str(socket_path) + '\\" -DMDNS_NO_STRICT=1')
        cc, make = Path(shutil.which(args.cc)).resolve(), Path(shutil.which(args.make)).resolve()
        record['host_tools'] = {str(path): sha(path) for path in (cc, make, Path('/usr/bin/git'), Path('/usr/bin/true'))}
        record['build_argv'] = [str(make), '-j2', 'os=linux', 'tls=no', 'CC=' + str(cc),
                                'STRIP=/usr/bin/true', 'OBJDIR=' + str(args.out / 'objects'),
                                'BUILDDIR=' + str(args.out / 'bin'), 'CFLAGS_COMMON=' + common, 'Daemon']
        record['future_daemon_argv'] = [str(args.out / 'bin/mdnsd'), '-debug']
        if args.prepare_only:
            record['status'] = 'prepared-not-built'
        else:
            command('make-Daemon', record['build_argv'], source / 'mDNSPosix', limits['build_deadline_seconds'])
            binary = args.out / 'bin/mdnsd'
            header = binary.read_bytes()[:64]
            assert header[:4] == bytes((127, 69, 76, 70)) and int.from_bytes(header[18:20], 'little') == 183
            record['binary'] = {'path': str(binary), 'sha256': sha(binary), 'bytes': binary.stat().st_size}
            record.update(passed=True, status='Linux-built-not-executed')
        assert tree(source) == before, 'source mutated during build'
        assert sha(archive) == upstream['archive_sha256']
        assert sha(HERE / 'inputs.json') == record['inputs_sha256'] and sha(__file__) == record['adapter_sha256']
        for patch in patches:
            assert sha(HERE / patch['file']) == patch['sha256']
        assert all(sha(path) == expected for path, expected in record['host_tools'].items())
        record['source_unchanged_after_build'] = True
    except BaseException as error:
        record.update(passed=False, status='failed')
        record['errors'].append(repr(error))
    finally:
        record['seconds'] = time.monotonic() - started
        save()
        print(json.dumps({'record': str(args.out / 'build.json'), 'sha256': sha(args.out / 'build.json'),
                          'passed': record['passed'], 'status': record['status'], 'daemon_started': False}), flush=True)
    return 0 if record['passed'] or record['status'] == 'prepared-not-built' else 1


if __name__ == '__main__':
    raise SystemExit(main())
