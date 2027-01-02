"""Dart files that a generator makes and the project does not keep: build_runner's (*.g.dart, *.freezed.dart, ...) and the translations of slang and intl_utils.

Without them the app cannot be compiled, on a Mac either: the project's own step has to run first. flb says so before the build, with the command as the project
writes it. A file counts as missing only when the app reaches it, from lib/main.dart through the imports, exports and parts of the project's own packages. Dart refuses
such an app always, so this never stops one that would have been built."""
import json
import os
import re
import shlex
from pathlib import Path
from urllib.parse import unquote, urlparse

RUNNER, SLANG, INTL = 'build_runner', 'slang', 'intl_utils'
WAITS = re.compile(r'\b%s(?:\s+-\S+)*\s+(?:watch|serve)\b' % RUNNER)
# build_runner asks before it writes over files that lie there already, and without a terminal it stops at its question
STEPS = {RUNNER: RUNNER + ' build --delete-conflicting-outputs', SLANG: SLANG, INTL: INTL + ':generate'}
PROTOBUF = re.compile(r'\.pb(enum|json|server|grpc)?\.dart$')      # protoc makes these, not build_runner
MADE = re.compile(r'\.\w+\.dart$')
SKIP = re.compile(r'(?:\s+|//[^\n]*|/\*.*?\*/|@[\w.]+(?:\([^()]*\))?|library\b[^;]*;|part\s+of\b[^;]*;|augment\s+library\b[^;]*;)+', re.S)
DIRECTIVE = re.compile(r'(import|export|part)\s+(?:augment\s+)?r?(["\'])(.*?)\2([^;]*);', re.S)
CONDITION = re.compile(r'if\s*\(\s*([\w.]+)\s*(?:==\s*["\'](\w+)["\']\s*)?\)\s*r?(["\'])(.*?)\3', re.S)
# what an iOS app has of the libraries that such an import asks for
PRESENT = {'dart.library.' + name: True for name in ('io', 'ui', 'ffi', 'isolate')} | {'dart.library.' + name: False for name in ('html', 'js', 'js_interop', 'js_util', 'web_gl', 'wasm')}


def _read(path):
    try:
        return Path(path).read_text(errors='replace')
    except OSError:
        return None


def directives(text):
    """The URIs one Dart file names at its top; None in place of one that depends on a condition not known here."""
    at, found = 0, []
    while True:
        skipped = SKIP.match(text, at)
        at = skipped.end() if skipped else at
        match = DIRECTIVE.match(text, at)
        if not match:
            return found
        at, uri = match.end(), match[3]
        for name, value, _, other in CONDITION.findall(match[4]):
            if name not in PRESENT:
                uri = None
                break
            if PRESENT[name] == (value != 'false'):
                uri = other
                break
        found.append(uri)


def own_packages(app):
    """{name: (root, lib)} of the packages of the project itself: those that the package list names by a folder outside every package cache."""
    file = next((d / '.dart_tool/package_config.json' for d in (app, *app.parents) if (d / '.dart_tool/package_config.json').is_file()), None)
    try:
        listed = json.loads(file.read_text())['packages']
    except (AttributeError, OSError, ValueError, KeyError):
        return {}
    top = next((d for d in (app, *app.parents) if (d / '.git').exists()), app)
    out = {}
    for package in listed:
        uri = urlparse(package.get('rootUri', ''))
        root = Path(os.path.normpath(file.parent / unquote(uri.path)))
        if uri.scheme in ('', 'file') and root.is_relative_to(top) and not {'.pub-cache', '.symlinks', '.fvm'} & set(root.parts):
            out[package.get('name')] = (root, Path(os.path.normpath(root / unquote(package.get('packageUri') or 'lib/'))))
    return out


def maker(root, file):
    """Which step of the package ROOT makes FILE, by what the package uses; None when it uses neither. slang makes one file by itself (and others
    beside it), named in slang.yaml or in build.yaml; with slang_build_runner it is build_runner that makes it."""
    if file.name in re.findall(r'^\s*output-localization-file\s*:\s*["\']?([\w.-]+)', _read(root / 'l10n.yaml') or '', re.M):
        return None         # Flutter's own gen-l10n makes it in every build that finds an l10n.yaml
    text = _read(root / 'pubspec.yaml') or ''

    def uses(name):
        return re.search(r'^\s+%s\s*:' % name, text, re.M)
    if uses(SLANG) and not uses('slang_build_runner'):
        named = re.search(r'^\s*output_file_name\s*:\s*["\']?([\w.-]+)', (_read(root / 'slang.yaml') or _read(root / 'build.yaml') or ''), re.M)
        if file.name == (named[1] if named else 'strings.g.dart'):
            return SLANG
    if uses(INTL) and re.search(r'^flutter_intl\s*:', text, re.M):
        folder = re.search(r'^\s+output_dir\s*:\s*["\']?([\w./-]+)', text[text.index('flutter_intl'):], re.M)
        if file == root / (folder[1] if folder else 'lib/generated') / 'l10n.dart':
            return INTL
    return RUNNER if uses(RUNNER) and MADE.search(file.name) else None


def _named(file, uri, libs):
    """The file that a URI without a scheme names in FILE. A library in a package's lib is `package:NAME/...`, and Dart keeps the package's name when it
    resolves against that (sdk/lib/core/uri.dart, Uri.resolveUri, "Merging a path into a package URI", since 2.13; the analyzer's resolveRelativeUri and
    the compiler both call it): `/a.dart` is lib/a.dart, not the root of the disk, and `..` ends at lib."""
    lib = next((one for one in libs if file.is_relative_to(one)), None)
    if lib is None:
        return Path(os.path.normpath(file.parent / unquote(uri)))
    return lib / os.path.normpath(os.path.join('/', file.parent.relative_to(lib), unquote(uri))).lstrip('/')


def missing(app, entry='lib/main.dart'):
    """{package root: {step: [files]}}: what the app reaches, is not there, and is a step's to make. The first package found is the first in it."""
    app = Path(app).resolve()
    packages = own_packages(app)
    roots, libs = (sorted(folders, key=lambda folder: -len(folder.parts)) for folders in zip(*packages.values())) if packages else ((), ())
    ahead, seen, out = [app / entry], set(), {}
    while ahead:
        file = ahead.pop(0)
        if file in seen:
            continue
        seen.add(file)
        text = _read(file)
        if text is None:
            root = next((r for r in roots if file.is_relative_to(r)), None)
            if len(seen) > 1 and root and not file.exists() and not PROTOBUF.search(file.name) and (step := maker(root, file)):
                out.setdefault(root, {}).setdefault(step, []).append(file)
            continue
        for uri in directives(text):
            if uri is None or uri.startswith('dart:'):
                continue
            if uri.startswith('package:'):
                name, _, rest = uri[8:].partition('/')
                if name in packages:
                    ahead.append(Path(os.path.normpath(packages[name][1] / unquote(rest))))
            elif ':' not in uri:
                ahead.append(_named(file, uri, libs))
    return out


def _block_with(text, start, name):
    """The first entry of an indented block (`START:` or, with '', the whole file) whose lines name build_runner and come to an end: `watch` and `serve` wait
    for the next save. NAME: how an entry begins."""
    lines, inside, entry, depth, runs = text.splitlines(), not start, None, None, {}
    for line in lines:
        if start and re.match(r'\s*%s\s*:\s*$' % start, line):
            inside, entry, depth = True, None, None
            continue
        if not inside or not line.strip() or line.lstrip().startswith('#'):
            continue
        match = re.match(name, line)
        if match and (depth is None or len(match[1]) <= depth):
            entry, depth = match[2], len(match[1])
        if entry and RUNNER in line:
            runs.setdefault(entry, []).append(line)
    return next((one for one, lines in runs.items() if not any(WAITS.search(line) for line in lines)), None)


def command(root, app, step=RUNNER):
    """(command, folder) as a person of this project types it: its Melos script or its Makefile's target when one runs build_runner, else
    the step itself, through FVM where the project uses that."""
    app, root = Path(app).resolve(), Path(root)
    top = next((d for d in (app, *app.parents) if (d / '.git').exists()), app)
    folders = [d for d in (root, *root.parents) if d.is_relative_to(top)]
    for folder in folders if step == RUNNER else ():
        for file, start in (('melos.yaml', 'scripts'), ('pubspec.yaml', 'scripts')):
            script = _block_with(_read(folder / file) or '', start, r'(\s+)([\w:.-]+)\s*:')
            if script:
                return 'melos run ' + script, folder
        target = _block_with(_read(folder / 'Makefile') or '', '', r'()([\w.-]+)\s*:(?!=)')
        if target:
            return 'make ' + target, folder
    fvm = any((folder / name).exists() for folder in folders for name in ('.fvmrc', '.fvm/fvm_config.json'))
    return ('fvm ' if fvm else '') + 'dart run ' + STEPS[step], root


def refusal(found, app, dart):
    """What is missing, whose step makes it, and how to run it. DART is the folder with the `dart` of the project's Flutter."""
    app = Path(app).resolve()
    files = [f for made in found.values() for some in made.values() for f in some]
    first, more = os.path.relpath(files[0], app), len(files) - 1
    ways = []
    for root, step in ((root, step) for step in STEPS for root in found if step in found[root]):
        typed, folder = command(root, app, step)
        way = '  cd %s && %s' % (shlex.quote(str(folder)), typed)
        if way not in ways:
            ways.append(way)
    return ('%s%s that the app imports %s not in the project. A generator of the project makes %s, on a Mac too. Run it first, then build again:\n%s\n'
            'Without a Flutter of your own, put the one that flb fetched on your PATH before that: export PATH=%s:$PATH'
            % (first, ' and %d more file%s' % (more, '' if more == 1 else 's') if more else '', 'are' if more else 'is', 'them' if more else 'it', '\n'.join(ways), shlex.quote(str(dart))))
