#!/usr/bin/env python3
"""Rebuild one provider from an installed kit's authenticated native recipes."""
import argparse
from contextlib import ExitStack
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / 'tools'))
from frostline_overlay import ROLES, _directory_chain  # noqa: E402

HOME_CONFIG = Path('/etc/frostline/home')
COMPILER_LOCK = 'infra/ios-linux-lab/arm-hello/tool/015d75f57f53/runtime/arm-hello/hello.lock.json'


def root_bytes(path):
    if path.resolve(strict=True) != path:
        raise ValueError(f'installed kit path must be link-free: {path}')
    with ExitStack() as stack:
        parent, _ = _directory_chain(stack, path.parent, {0})
        fd = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
        with os.fdopen(fd, 'rb') as stream:
            mode = os.fstat(stream.fileno())
            if mode.st_uid != 0 or mode.st_mode & 0o022 or not stat.S_ISREG(mode.st_mode):
                raise ValueError(f'untrusted installed kit file: {path}')
            return stream.read()


class InstalledRecipes:
    def __init__(self):
        home = Path(os.fsdecode(root_bytes(HOME_CONFIG)).strip())
        if not home.is_absolute():
            raise ValueError('installed kit home must be absolute')
        home = Path(os.path.realpath(home))   # PREFIX is a link to the versioned kit (root ruling 9); root_bytes checks the real chain
        self.home = home
        manifest = json.loads(root_bytes(home / 'stack/KIT-FILES.json'))
        self.files = manifest['files']
        content = hashlib.sha256(json.dumps(self.files, sort_keys=True).encode()).hexdigest()
        recipe = json.loads(root_bytes(home / 'stack/core.json'))
        if content != manifest['content_sha256'] or content != recipe['kit']['recipe_content_sha256']:
            raise ValueError('installed kit inventory verification failed')
        compiler = self.verified_json(COMPILER_LOCK)['compiler']
        self.tools = {str(Path(compiler['root']) / compiler[name]) for name in ('clang', 'ld')}

    def verified_json(self, relative):
        data = root_bytes(self.home / relative)
        if hashlib.sha256(data).hexdigest() != self.files.get(relative):
            raise ValueError(f'installed recipe differs from inventory: {relative}')
        return json.loads(data)


def private_output(path):
    if not isinstance(path, str) or not re.fullmatch(r'<RUN>/[A-Za-z0-9_.+-]+', path) or Path(path).name in ('.', '..'):
        raise ValueError(f'prebuilt output must stay in build directory: {path!r}')


def checked_source(arg, source):
    relative = Path(arg.removeprefix('<SRC>/'))
    current = source
    if relative.is_absolute():
        raise ValueError(f'source input must stay inside the checkout: {arg}')
    for part in relative.parts:
        if part == '..':
            if current == source:
                raise ValueError(f'source input escapes the checkout: {arg}')
            current = current.parent
        else:
            current /= part
            if stat.S_ISLNK(current.lstat().st_mode):
                raise ValueError(f'source input must be link-free: {arg}')
    return str(source / relative)


def checked_step(meta, tools, source):
    argv = meta['argv']
    outputs = [item['path'] for item in meta['outputs']]
    for path in outputs:
        private_output(path)
    actual = [value for option, value in zip(argv, argv[1:]) if option == '-o']
    if actual != outputs or len(outputs) != 1:
        raise ValueError('recorded output arguments differ from prebuilt outputs')
    if not argv or argv[0] not in tools:
        raise ValueError('prebuilt tool differs from the installed kit compiler lane')
    checked = []
    for arg in argv:
        if arg.startswith(('@', '-Xclang', '-Xlinker', '-Wl,', '-Wp,', '-B', '--config', '-fplugin', '-fpass-plugin',
                           '-fmodules-cache-path', '-save-temps', '-MJ', '-MF', '-fprofile', '-serialize-diagnostics')):
            raise ValueError(f'indirect or additional-output build option: {arg}')
        if arg.startswith('<SRC>/'):
            arg = checked_source(arg, source)
        elif arg.startswith('<RUN>/'):
            private_output(arg)
        elif '<' in arg or '>' in arg or arg.startswith('-o') and arg != '-o':
            raise ValueError(f'unsupported prebuilt argument: {arg}')
        checked.append(arg)
    for dep in meta['files']:
        if dep.startswith('<SRC>/'):
            checked_source(dep, source)
    return checked


def build(role, run_result, recipes, source, output):
    steps, seen = {}, set()
    for step in json.loads(run_result.read_text())['steps']:
        key = step.get('prebuilt')
        if not key or key in seen:
            continue
        if not isinstance(key, str) or not re.fullmatch(r'[a-f0-9]{64}', key):
            raise ValueError('invalid prebuilt step key')
        seen.add(key)
        meta = recipes.verified_json(f'prebuilt/{key}/meta.json')
        for item in meta['outputs']:
            path = item['path']
            private_output(path)
            if path in steps:
                raise ValueError(f'multiple recorded steps produce {path}')
            steps[path] = meta
    target = '<RUN>/' + ROLES[role]
    if target not in steps:
        raise ValueError(f'{ROLES[role]} was not recorded in this launch. Use a normal launch with the same variant.')

    pending, done, ordered = set(), set(), []

    def visit(path):
        if path in done:
            return
        if path in pending:
            raise ValueError(f'cycle in prebuilt inputs at {path}')
        if path not in steps:
            raise ValueError(f'unrecorded prebuilt input {path}')
        pending.add(path)
        meta = steps[path]
        argv = checked_step(meta, recipes.tools, source)
        dependencies = [dep for dep in meta['files'] if dep.startswith('<RUN>/')]
        for dep in dependencies:
            private_output(dep)
            visit(dep)
        pending.remove(path)
        done.add(path)
        ordered.append((meta['name'], argv))

    visit(target)
    with tempfile.TemporaryDirectory(prefix='dev-build-', dir=output.parent) as tmp:
        env = {'PATH': '/usr/bin:/bin', 'LANG': 'C', 'LC_ALL': 'C', 'TMPDIR': tmp}
        for name, argv in ordered:
            argv = [arg.replace('<RUN>', tmp) if arg.startswith('<RUN>/') else arg for arg in argv]
            print(name, flush=True)
            subprocess.run(argv, check=True, cwd=tmp, env=env, timeout=120)
        artifact = Path(tmp) / ROLES[role]
        artifact.chmod(0o755)
        artifact.replace(output)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('role', choices=sorted(ROLES.keys() - {'indium_metal'}))
    parser.add_argument('result', type=Path, help='result.json from a normal installed-kit launch')
    parser.add_argument('overlay_dir', type=Path, help='existing local directory for the replacement binary')
    parser.add_argument('--source', type=Path, default=HERE.parents[2] / 'runtime')
    args = parser.parse_args()
    if not os.getuid() or os.geteuid() != os.getuid() or os.environ.get('SUDO_UID'):
        parser.exit(1, 'dev_build: run as the local build user without sudo\n')
    try:
        source = args.source.absolute()
        if source.resolve(strict=True) != source or not source.is_dir():
            raise ValueError('source must be a link-free runtime checkout')
        output = args.overlay_dir.resolve(strict=True) / ROLES[args.role]
        build(args.role, args.result, InstalledRecipes(), source, output)
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as error:
        parser.exit(1, f'dev_build: {error}\n')
    print(output)


if __name__ == '__main__':
    main()
