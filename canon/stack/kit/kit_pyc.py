#!/usr/bin/env python3
"""The kit's own Python modules, compiled once when the kit is made. A device's start imports them from the kit, which is root's and read-only, so
Python compiled each of them again at every start, and again whenever a device's sleeping launch script came back. MEASURED, runtime/app-runner/run.py
alone, Python 3.12, arm64: 121 ms of processor and 48 MB from its source, 26 ms and 11 MB from its compiled file.

Python finds the files by itself: __pycache__/NAME.cpython-312.pyc beside NAME.py. Each is a "checked hash" file (PEP 552): Python reads the source as
before and takes the compiled file only when that is this very source's, so a kit whose source was changed (a developer's overlay, a patched kit) runs
what it was changed to. A machine with another Python version finds no file of its name and compiles, as every machine did.

  kit_pyc.py KIT           write them (the kit builder calls write())
  kit_pyc.py --check KIT   what is wrong with those in KIT; nothing is printed when each is its source's
"""

import importlib.util
import marshal
import sys
from fnmatch import fnmatchcase
from pathlib import Path

# the folders whose modules a device's processes import. A program that Python starts by its path is compiled at each start all the same.
MODULES = (
    'frostline/runtime/app-runner/*.py',
    'frostline/runtime/ui-runtime-inputs/*.py',
    'infra/ios-linux-lab/arm-hello/*/hello.py',
    'infra/runtime-verdict10/arm-bootstrap/macho.py',
    'infra/runtime-verdict10/arm-cpu-query/workspace.py',
    'infra/runtime-verdict10/ui-frame-probe/run.py',
    'stack/runner/launch.py',
    'stack/runtimes/runtime_descriptor.py',
    'stack/tools/*.py',
)
CHECKED = 0b11  # the header's flags: by the hash of the source, looked at each time


def wanted(rel: str) -> bool:
    return any(fnmatchcase(rel, pattern) for pattern in MODULES) and not Path(rel).name.startswith('test_') and '/tests/' not in rel


def compiled(rel: str) -> str:
    """the kit path of the compiled file of the module at REL, for the Python that runs this"""
    return importlib.util.cache_from_source(rel, optimization='')


def made(source: Path, rel: str) -> bytes:
    """the compiled file of SOURCE, the module at REL: the same bytes wherever and however often it is made. No path of this machine goes into it (Python
    puts the module's own there as it reads it), and marshal's format 2 marks no object as shared: from format 3 on, which ones are hangs on what else
    the process that writes them has loaded."""
    text = source.read_bytes()
    head = importlib.util.MAGIC_NUMBER + CHECKED.to_bytes(4, 'little') + importlib.util.source_hash(text)
    return head + marshal.dumps(compile(text, rel, 'exec', dont_inherit=True, optimize=0), 2)


def write(kit: Path) -> list[str]:
    """The compiled file of every module of KIT that is wanted."""
    out = []
    for source in sorted(kit.rglob('*.py')):
        rel = source.relative_to(kit).as_posix()
        if source.is_symlink() or not wanted(rel):
            continue
        target = kit / compiled(rel)
        target.parent.mkdir(exist_ok=True)
        target.write_bytes(made(source, rel))
        out.append(compiled(rel))
    return out


def problems(kit: Path) -> list[str]:
    """Every compiled file in KIT that is not its source's beside it, and every one without a source this kit compiles. It is compared with one made again,
    never loaded; so another Python than the kit's says no to all of them."""
    wrong = []
    for file in sorted(kit.rglob('*.pyc')):
        rel = file.relative_to(kit).as_posix()
        source = file.parent.parent / (file.name.split('.')[0] + '.py')
        module = source.relative_to(kit).as_posix()
        if rel != compiled(module) or file.is_symlink() or not source.is_file() or not wanted(module):
            wrong.append(f'{rel}: not the compiled file of a module that this kit compiles, for {sys.implementation.cache_tag}')
        elif file.read_bytes() != made(source, module):
            wrong.append(f'{rel}: not what its source compiles to')
    return wrong


def main(args: list[str]) -> int:
    if len(args) == 2 and args[0] == '--check':
        wrong = problems(Path(args[1]))
        print('\n'.join(wrong), end='\n' if wrong else '')
        return 1 if wrong else 0
    if len(args) != 1:
        print(__doc__, file=sys.stderr)
        return 2
    count = len(write(Path(args[0])))
    print(f'compiled {count} modules for {sys.implementation.cache_tag}')
    return 0


if __name__ == '__main__':
    raise SystemExit(main(sys.argv[1:]))
