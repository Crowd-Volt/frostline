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
import types

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / 'tools'))
from frostline_overlay import ROLES, _directory_chain  # noqa: E402

HOME_CONFIG = Path('/etc/frostline/home')
COMPILER_LOCK = 'infra/ios-linux-lab/arm-hello/tool/015d75f57f53/runtime/arm-hello/hello.lock.json'
NATIVE_ROOT = str(Path(COMPILER_LOCK).parent / 'native_root.py')   # the harness's one resolver of the lock's compiler root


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
        compiler = self.verified_json(COMPILER_LOCK).get('compiler')
        self.native_build = compiler_root(compiler, self.verified_module(NATIVE_ROOT))
        self.tools = {str(under_root(self.native_build, compiler.get(name), f'compiler {name}')) for name in ('clang', 'ld')}

    def verified_bytes(self, relative):
        data = root_bytes(self.home / relative)
        if hashlib.sha256(data).hexdigest() != self.files.get(relative):
            raise ValueError(f'installed recipe differs from inventory: {relative}')
        return data

    def verified_json(self, relative):
        return json.loads(self.verified_bytes(relative))

    def verified_module(self, relative):
        module = types.ModuleType(Path(relative).stem)
        exec(compile(self.verified_bytes(relative), str(self.home / relative), 'exec'), module.__dict__)   # the kit's own, checked
        return module


def private_output(path):
    if not isinstance(path, str) or not re.fullmatch(r'<RUN>/[A-Za-z0-9_.+-]+', path) or Path(path).name in ('.', '..'):
        raise ValueError(f'prebuilt output must stay in build directory: {path!r}')


def checked_source(arg, source, mark='<SRC>'):
    relative = Path(arg.removeprefix(mark + '/'))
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


NATIVE_BUILD = '<NATIVE_BUILD>'


def compiler_root(compiler, resolver):
    """The installed kit's compiler-lane root: RESOLVER (the kit's native_root.py) turns hello.lock.json's <NATIVE_BUILD> into
    the folder this box's administrator names, read only as a root-owned file (root_bytes). A box that names none has no
    lane to build with."""
    def read(path):
        try:
            return root_bytes(Path(path))
        except FileNotFoundError:
            return None
    try:
        root = resolver.native_root(compiler.get('root') if isinstance(compiler, dict) else None, read=read)
    except ValueError as error:
        raise ValueError(f'installed kit compiler root: {error}') from None
    if root == resolver.NATIVE_BUILD:
        raise ValueError(f'this box names no compiler lane: an administrator writes its folder to {resolver.CONFIG}')
    return Path(root)


def under_root(root, relative, what):
    """ROOT/RELATIVE for a relative path that stays inside ROOT once resolved: no absolute path, no '..', no link that leaves
    ROOT (links inside it, such as clang -> clang-19, are kept). The unresolved path is returned, as the recipes record it."""
    if not isinstance(relative, str) or not relative or relative.startswith('/') or '..' in Path(relative).parts:
        raise ValueError(f'{what} must be a relative path inside the compiler root: {relative!r}')
    path = root / relative
    try:
        resolved = path.resolve(strict=True)
    except OSError as error:
        raise ValueError(f'{what} does not exist in the compiler root: {relative} ({error.strerror})') from None
    if not resolved.is_relative_to(root):
        raise ValueError(f'{what} leaves the compiler root through a link: {relative}')
    return path


def native_path(arg, native_build):
    """Sealed kits record the compiler lane's root as <NATIVE_BUILD> (run.py) in prebuilt argv: the toolchain and the
    SDK. NATIVE_BUILD is the installed kit's checked compiler root (compiler_root); only a whole leading path component is
    replaced, and the rest must stay inside it (under_root)."""
    mapped = arg.startswith(f'-ffile-prefix-map={NATIVE_BUILD}=')   # run.py: debug info names the lane; only its source is mapped
    if not mapped and arg != NATIVE_BUILD and not arg.startswith(NATIVE_BUILD + '/'):
        return arg
    if native_build is None:
        raise ValueError('recipe names <NATIVE_BUILD> but the installed kit records no compiler root')
    if mapped:
        return f'-ffile-prefix-map={native_build}={arg[len(NATIVE_BUILD) + 19:]}'
    return str(under_root(native_build, arg[len(NATIVE_BUILD) + 1:], f'recipe path {arg}'))


def extension_root(source):
    """<EXT> in a recipe is the shipped extensions' observer sources (B10: the ui_observer link takes rn/observer/js_console.m):
    canon/extensions beside the runtime checkout, the layout the kit is recorded from."""
    return source.parent / 'canon/extensions'


RNSKIA_PLACEHOLDERS = {'<RNSKIAROOT>': 'stack/rnskia', '<RNSKIA>': 'stack/rnskia/cpp/skia'}


def kit_path(arg, home):
    """A recipe names the React Native Skia headers of the installed kit as <RNSKIA> (cpp/skia) and <RNSKIAROOT> (its parent's
    parent): the skia-raster compile of the ui_observer link takes them as include folders. They are the installed kit's own
    folders; only a whole leading path component is replaced, and the rest must stay inside the kit (under_root)."""
    for mark, relative in RNSKIA_PLACEHOLDERS.items():
        if arg == mark or arg.startswith(mark + '/'):
            if home is None:
                raise ValueError(f'recipe names {mark} but the installed kit is not known')
            return str(under_root(home, relative + arg[len(mark):], f'recipe path {arg}'))
    return arg


def checked_step(meta, tools, source, native_build=None, home=None):
    argv = [kit_path(native_path(arg, native_build), home) for arg in meta['argv']]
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
        elif arg.startswith('<EXT>/'):
            arg = checked_source(arg, extension_root(source), '<EXT>')
        elif arg.startswith('<RUN>/'):
            private_output(arg)
        elif arg == f'-ffile-prefix-map={native_build}={NATIVE_BUILD}':   # the one argument that keeps the name (native_path)
            pass
        elif '<' in arg or '>' in arg or arg.startswith('-o') and arg != '-o':
            raise ValueError(f'unsupported prebuilt argument: {arg}')
        checked.append(arg)
    for dep in meta['files']:
        if dep.startswith('<SRC>/'):
            checked_source(dep, source)
        elif dep.startswith('<EXT>/'):
            checked_source(dep, extension_root(source), '<EXT>')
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
        argv = checked_step(meta, recipes.tools, source, recipes.native_build, getattr(recipes, 'home', None))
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
