"""Where every file of a release's kit comes from. release_checks.py asks it for the kit it is about to let through
(canon/ci/RELEASE.md, "What is trusted, and what is shown"). A file is one of these, and anything else is refused by its name:

  the commit's  a file of the commit, byte for byte, at the place PLACES and RENAMED give it: every script, unit, page and source
  made again    a text the builder writes itself (MADE_AGAIN): made once more from the commit's own builder, and compared
  pinned        other people's files (PINNED): the commit holds their digests
  filled in     the lists setup lays iOS out by, and their receipts (FILLED): the commit's own texts with a sha256 in each of
                their holes, so every path and link in them is the commit's, and every digest of a library of ours
  compiled      the kit's own modules, compiled by Python (canon/stack/kit/kit_pyc.py): made once more from the source beside each, and compared
  built         what the build machine compiled, and its records about that (BUILT). Here its word is all there is. A compiled
                file is looked at by its first four bytes only: it may hold anything, a script too. A record may hold anything
                as well. The one record that says what is started is the recipe, stack/core.json, and it may point only to
                where RECIPE_PATHS says

Nothing of the commit or of the kit is run: the builder's texts and pins are read out of its source.

  release_kit_files.py REPO COMMIT FOLDER    the same for an unpacked kit; build.sh --release runs it on what it has just built"""
from __future__ import annotations

import ast
import hashlib
import importlib.util
import json
import os
import re
import subprocess
import sys
from collections.abc import Callable
from fnmatch import fnmatchcase
from pathlib import Path
from types import ModuleType

BUILDER = 'canon/stack/kit/make_kit412.py'
INFRA = 'infra/runtime-verdict10/'
RECIPE = 'stack/core.json'
# a kit's folder -> the commit's folder it is copied from. The first match counts
PLACES = (
    ('frostline/', ''),
    ('infra/ios-linux-lab/arm-hello/tool/015d75f57f53/runtime/', 'runtime/'),
    (INFRA, 'runtime/'),
    ('infra/runtime-transfer/', 'canon/stack/derive-spec/runtime-transfer/'),
    ('install/', 'canon/stack/kit/'),
    ('docs/', 'canon/docs/'),
    ('derive/', 'canon/stack/derive-spec/'),
    ('libexec/frostline/rn/', 'canon/extensions/rn/'),
    ('stack/review/', 'review/'),
    ('stack/', 'canon/stack/'),
)
# the kit's files that have another name in the commit; `*` is any part of a path
RENAMED = {
    'LICENSE': 'canon/stack/legal/LICENSE',
    'THIRD-PARTY-NOTICES': 'canon/stack/legal/THIRD-PARTY-NOTICES',
    'install/get.sh': 'get.sh',
    'libexec/frostline-client/install.sh': 'canon/stack/kit/client-install.sh',
    'libexec/frostline/frostline-matrix': 'canon/stack/tools/frostline_matrix.py',
    'libexec/frostline/frostline-limits': 'canon/stack/tools/frostline_limits.py',
    'libexec/frostline/frostline-usage': 'canon/stack/tools/frostline_usage.py',
    'libexec/frostline/matrix.ext.json': 'canon/stack/tools/matrix.ext.json',
    'libexec/frostline/limits.ext.json': 'canon/stack/tools/limits.ext.json',
    'libexec/frostline/usage.ext.json': 'canon/stack/tools/usage.ext.json',
    'stack/runner/run.py': 'canon/stack/runner/entrypoint.py',
    'stack/runner/xct-run.py': 'canon/stack/runner/entrypoint.py',
    'stack/canvaskit/NOTICES.txt': 'canon/stack/kit/canvaskit-NOTICES.txt',
    'derive/*/files/resources/Library/Frostline/DeviceTypes/iPhone-17/capabilities.plist': 'canon/stack/capabilities/iphone-17.capabilities.plist',
    'derive/*/files/resources/usr/lib/frostline-vulkan/lvp_icd.json': 'canon/stack/derive-spec/ours/lvp_icd.json',
}
# every text the builder writes itself, and why it is no file of the commit. All of them can be made again. A builder that
# writes another one is refused until it stands here
MADE_AGAIN = {
    'bin/frostline': 'the command of an installed kit; a checkout has none. A fixed text in the builder',
    'install/systemd/frostline-gc.service': 'the daily cleanup. A fixed text in the builder',
    'install/systemd/frostline-gc.timer': 'the daily cleanup. A fixed text in the builder',
    INFRA + 'app-runner/README': 'one line that says why its folder is empty. A fixed text in the builder',
    INFRA + 'arm-cpu-query/workspace.py': "the commit's script, writing into the state folder of an installed kit (INFRA_EDITS)",
    INFRA + 'ui-frame-probe/run.py': "the commit's script, reading its harness from the kit and asking no git (INFRA_EDITS)",
    INFRA + 'ui-runtime-inputs/inputs.py': "the commit's script, asking no git and naming no file the kit lacks (INFRA_EDITS, TREE_EDITS)",
    'frostline/PROVIDER-HEAD': "the commit's own id",
}
# a kit's folder with other people's files -> the pin in the commit: (file, name of the constant). A folder's pin is the
# sha256 of the sorted {relative path: sha256} JSON (fetch_rnskia.py tree_digest)
PINNED = {
    'stack/rnskia/': ('canon/stack/kit/fetch_rnskia.py', 'TREE_SHA256'),
    'stack/tools/frostline-tsc/': ('canon/go/tools/typescript.py', 'TREE_SHA256'),
}
CANVASKIT, CANVASKIT_PINS = 'stack/canvaskit/', ('canon/stack/kit/fetch_canvaskit.py', 'FILES')   # {name: sha256}
# the commit has each of these with a hole wherever the sha256 of one of Apple's files belongs; derive_inputs.py fills them
FILLED = ('derive/*/layout.json', 'derive/*/files/receipt.json', 'derive/runtime/receipt.template.json',
          'infra/runtime-transfer/receipt.json', 'infra/runtime-transfer/manifest.jsonl')
HOLE = re.compile(rb'@([LU])[0-9]+@')
FILL = {b'L': re.compile(rb'[0-9a-f]{64}'), b'U': re.compile(rb'[0-9A-F]{64}')}
# every `path` the kit's recipe names. launch.py starts the first three with python3 and reads or lays out the others
SCRIPTS = {'runner': 'stack/runner/run.py', 'xct_runner': 'stack/runner/xct-run.py', 'dns_sd_serve': 'frostline/runtime/arm-dnssd/serve.py'}
UPSTREAM = 'frostline/runtime/arm-dnssd/inputs.json'   # the commit's
RUNNER = 'frostline/runtime/app-runner/run.py'   # what the two runners start themselves
RECIPE_PATHS = {**{key: '${HOME}/' + rel for key, rel in SCRIPTS.items()}, 'core': '${STATE}/core/core.json',
                'rnskia_include': '${HOME}/stack/rnskia/cpp/skia', 'additions': '${STATE}/derived/additions',
                'additions_glass': '${STATE}/derived/additions-glass', 'additions_car': '${STATE}/derived/additions-car',
                'additions_xct': '${STATE}/derived/additions-xct'}
# what only the build machine can make: compiled files, and the records about them
COMPILED, RECORD = 'compiled', 'record'
BUILT = {
    'core/artifacts/*': COMPILED,   # the Darling core: release_checks.core_check_refusal ties these to the core check
    'libexec/frostline-core': COMPILED,
    'libexec/frostline-client/frostline-*-*': COMPILED,
    'stack/tools/frostline-goru': COMPILED,
    'stack/tools/frostline-resident': COMPILED,
    'stack/xct/libFrostlineXCTConfig2.dylib': COMPILED,
    'derive/additions*/files/resources/usr/lib/*': COMPILED,
    'prebuilt/*/out[0-9]*': COMPILED,
    'prebuilt-dnssd/*/bin/mdnsd': COMPILED,
    'prebuilt-native/*/*.so': COMPILED,
    'core/*.template.json': RECORD,
    'libexec/frostline-core.sha256': RECORD,
    'libexec/frostline-client/*.sha256': RECORD,
    'prebuilt/index.json': RECORD,
    'prebuilt/VARIANTS.json': RECORD,
    'prebuilt/*/meta.json': RECORD,
    'prebuilt-dnssd/*/build.json': RECORD,
    'prebuilt-dnssd/*/template.json': RECORD,
    'prebuilt-dnssd/*.stdout': RECORD,
    'prebuilt-dnssd/*.stderr': RECORD,
    'prebuilt-native/*/meta.json': RECORD,
    'stack/tools/frostline-goru.sha256': RECORD,
    'stack/tools/frostline-goru-NOTICES.txt': RECORD,
    'stack/tools/frostline-resident.sha256': RECORD,
    'stack/tools/frostline-tsc.sha256': RECORD,
    'stack/setup/layouts/*.apfs-layout.xz': RECORD,
    'stack/setup/manifests/*.manifest.jsonl.xz': RECORD,
    'stack/SOURCE-OFFER.json': RECORD,
    RECIPE: RECORD,
    'stack/KIT-RELEASE.json': RECORD,
    'stack/KIT-VERSION.json': RECORD,
    'stack/KIT-FILES.json': RECORD,
    'KIT-MANIFEST.sha256': RECORD,
}
MACHINE_CODE = (b'\x7fELF', b'\xcf\xfa\xed\xfe', b'\xca\xfe\xba\xbe')   # ELF; Mach-O, for one processor and for several


class Unreadable(Exception):
    """the commit's builder or a pin is not written as it is read here"""


def git_blob(data: bytes) -> str:
    return hashlib.sha1(b'blob %d\0' % len(data) + data, usedforsecurity=False).hexdigest()


def listed(ls_tree: bytes) -> dict[str, str]:
    """{path: git's id of its content} from what `git ls-tree -r -z COMMIT` prints"""
    rows = [row.partition(b'\t') for row in ls_tree.split(b'\0') if row]
    return {os.fsdecode(path): head.split()[2].decode() for head, _, path in rows}


def place(rel: str) -> str:
    """the commit's file that the kit's file REL is a copy of, if it is one"""
    for pattern, at in RENAMED.items():
        if fnmatchcase(rel, pattern):
            return at
    for prefix, folder in PLACES:
        if rel.startswith(prefix):
            return folder + rel.removeprefix(prefix)
    return rel


def constant(source: bytes, name: str, where: str) -> object:
    """the value of the one module-level NAME = <literal> in SOURCE, read and never run"""
    found = [n.value for n in ast.parse(source).body
             if isinstance(n, ast.Assign) and [getattr(t, 'id', None) for t in n.targets] == [name]]
    try:
        return ast.literal_eval(found[0]) if len(found) == 1 else None
    except ValueError:
        raise Unreadable('%s: %s is not a plain value' % (where, name)) from None


def fixed_texts(builder: bytes) -> dict[str, bytes]:
    """{kit path: text} of every module-level put(PATH, text='...') of BUILDER. (One inside an `if` is another kind of kit's.)"""
    out = {}
    for n in ast.parse(builder).body:
        call = n.value if isinstance(n, ast.Expr) else None
        if isinstance(call, ast.Call) and getattr(call.func, 'id', None) == 'put' and call.args and isinstance(call.args[0], ast.Constant):
            text = [k.value.value for k in call.keywords if k.arg == 'text' and isinstance(k.value, ast.Constant)]
            if text:
                out[str(call.args[0].value)] = str(text[0]).encode()
    return out


def made_again(commit: str, read: Callable[[str], bytes]) -> dict[str, bytes]:
    """{kit path: its bytes} of MADE_AGAIN, from the builder and the scripts of COMMIT; READ gives the commit's file at a path"""
    builder = read(BUILDER)
    out, lab_line = fixed_texts(builder), constant(builder, 'LAB_LINE', BUILDER)
    if not isinstance(lab_line, tuple) or len(lab_line) != 2:
        raise Unreadable('%s has no LAB_LINE' % BUILDER)
    for table in ('INFRA_EDITS', 'TREE_EDITS'):   # the builder's order
        edits = constant(builder, table, BUILDER)
        if not isinstance(edits, dict):
            raise Unreadable('%s has no table %s' % (BUILDER, table))
        for rel, pairs in edits.items():
            text = out[INFRA + rel].decode() if INFRA + rel in out else re.sub(*lab_line, read('runtime/' + rel).decode())
            for old, new in pairs:
                if text.count(old) != 1:
                    raise Unreadable('%s, %s: a text that runtime/%s must hold once stands there %d times' % (BUILDER, table, rel, text.count(old)))
                text = text.replace(old, new)
            out[INFRA + rel] = text.encode()
    out['frostline/PROVIDER-HEAD'] = commit.encode() + b'\n'
    if set(out) != set(MADE_AGAIN):
        raise Unreadable('%s writes other texts of its own than MADE_AGAIN names (%s)' % (BUILDER, ', '.join(sorted(set(out) ^ set(MADE_AGAIN)))))
    return out


def built(rel: str, data: bytes) -> bool:
    """whether REL is a file only the build machine can make, and DATA is of that kind"""
    kind = next((k for pattern, k in BUILT.items() if fnmatchcase(rel, pattern)), None)
    if kind == COMPILED:
        return data.startswith(MACHINE_CODE)
    if kind == RECORD and rel.endswith('.json'):
        try:
            return isinstance(json.loads(data), dict)
        except ValueError:
            return False
    return kind == RECORD and not data.startswith(b'#!')


def same_but_for_holes(data: bytes, text: bytes) -> bool:
    """whether DATA is TEXT with a sha256 in the place of each hole, and nothing else changed: a digest TEXT has itself is fixed"""
    here = 0
    for n, part in enumerate(HOLE.split(text)):   # text, the letter of a hole, text, ...
        if n % 2:
            found = FILL[part].match(data, here)
            if not found:
                return False
            here = found.end()
        elif data.startswith(part, here):
            here += len(part)
        else:
            return False
    return here == len(data)


def filled(rel: str, data: bytes, text: bytes) -> bool:
    """whether DATA, the kit's file REL, is TEXT, the commit's, with its holes filled. derive_inputs.py computes three values again, all
    of the receipt that a layout lists (its size and its sha256, twice): listed_files() holds them to the file. And the builder
    takes one script out of the receipt template, which a kit built from the tree does not ship"""
    if not rel.endswith('.json'):
        return same_but_for_holes(data, text)
    try:
        kit, commit = json.loads(data), json.loads(text)
        for doc in (kit, commit):
            if 'receipt_sha256' in doc and rel.endswith('/layout.json'):
                doc['receipt_sha256'] = None
            for row in doc.get('entries', []):
                if (row.get('p'), row.get('src')) == ('receipt.json', 'kit'):
                    row['s'] = row['h'] = None
        if rel == 'derive/runtime/receipt.template.json':
            commit['tool']['files_sha256'].pop('runtime/arm-inputs/acquire.py', None)
    except (ValueError, KeyError, TypeError, AttributeError):
        return False
    return same_but_for_holes(*(json.dumps(doc, sort_keys=True).encode() for doc in (kit, commit)))


def listed_files(tree: Path) -> list[str]:
    """the files under derive/ that are not the ones their layout lists. The commit's layouts hold the digests of our own libraries"""
    wrong = []
    for layout in sorted(tree.glob('derive/*/layout.json')):
        try:
            doc = json.loads(layout.read_bytes())
            rows = [(row['p'], row['h'], row['s']) for row in doc.get('entries', []) if row.get('src') == 'kit']
        except (ValueError, KeyError, TypeError, AttributeError):
            continue   # filled() refuses it
        for rel, digest, size in rows:
            name = '%s/files/%s' % (layout.parent.relative_to(tree).as_posix(), rel)
            data = (tree / name).read_bytes() if (tree / name).is_file() else None
            if data is None or (hashlib.sha256(data).hexdigest(), len(data)) != (digest, size) or (
                    rel == 'receipt.json' and doc.get('receipt_sha256') != digest):
                wrong.append(name)
    return wrong


def astray(tree: Path) -> list[str]:
    """what the recipe of the unpacked kit TREE names and may not: a path that RECIPE_PATHS has not, or a script of the kit with
    another digest than the file has. The scripts themselves are the commit's: refusal() holds each file to it."""
    try:
        recipe = json.loads((tree / RECIPE).read_bytes())
        named = {key: value for key, value in recipe.items() if isinstance(value, dict) and 'path' in value}
    except (OSError, ValueError, AttributeError):
        return [RECIPE]
    wrong = {key for key, value in named.items() if value['path'] != RECIPE_PATHS.get(key)}
    upstream = tree / UPSTREAM   # `frostline setup` fetches what the recipe names there, and writes it at a path with that commit in it
    if 'dns_upstream' in recipe and recipe['dns_upstream'] != (json.loads(upstream.read_bytes()).get('upstream') if upstream.is_file() else None):
        wrong.add('dns_upstream')
    for key, rel in SCRIPTS.items():
        for field, at in (('sha256', rel), ('implementation_sha256', RUNNER)):
            script = tree / at
            if field in named.get(key, {}) and named[key][field] != (
                    hashlib.sha256(script.read_bytes()).hexdigest() if script.is_file() else None):
                wrong.add(key)
    return ['%s %s' % (RECIPE, key) for key in sorted(wrong)]


def kit_pyc() -> ModuleType:
    """the builder's own judge of the modules it compiled: each is held to the source beside it in the kit, by compiling that again"""
    spec = importlib.util.spec_from_file_location('kit_pyc', Path(__file__).resolve().parents[1] / 'stack/kit/kit_pyc.py')
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def refusal(tree: Path, commit: str, blobs: dict[str, str], read: Callable[[str], bytes]) -> str | None:
    """why the unpacked kit TREE holds a file that is neither COMMIT's nor one of the other three kinds; None when it holds none.
    BLOBS: {path: git's id of its content} of every file of COMMIT."""
    try:
        again = made_again(commit, read)
        pins = {folder: constant(read(at), name, at) for folder, (at, name) in PINNED.items()}
        canvaskit = constant(read(CANVASKIT_PINS[0]), CANVASKIT_PINS[1], CANVASKIT_PINS[0])
    except (Unreadable, SyntaxError, UnicodeDecodeError) as e:
        return 'where the files of the kit come from cannot be read from %s (%s)' % (commit[:12], e)
    if not isinstance(canvaskit, dict):
        return '%s of %s pins no CanvasKit (%s)' % (CANVASKIT_PINS[0], commit[:12], CANVASKIT_PINS[1])
    wrong, held = astray(tree) + listed_files(tree), {folder: {} for folder in PINNED}
    wrong += [line.partition(':')[0] for line in kit_pyc().problems(tree)]   # whatever else a compiled file's module is, it is judged below
    for path in sorted(p for p in tree.rglob('*') if p.is_file()):
        rel, data = path.relative_to(tree).as_posix(), path.read_bytes()
        if rel.endswith('.pyc'):
            continue
        folder = next((f for f in PINNED if rel.startswith(f)), None)
        if folder:
            held[folder][rel.removeprefix(folder)] = hashlib.sha256(data).hexdigest()
        elif rel in again:
            if data != again[rel]:
                wrong.append(rel)
        elif rel.startswith(CANVASKIT) and rel.removeprefix(CANVASKIT) in canvaskit:
            if hashlib.sha256(data).hexdigest() != canvaskit[rel.removeprefix(CANVASKIT)]:
                wrong.append(rel)
        elif any(fnmatchcase(rel, pattern) for pattern in FILLED):
            if place(rel) not in blobs or not filled(rel, data, read(place(rel))):
                wrong.append(rel)
        elif blobs.get(place(rel)) != git_blob(data) and not built(rel, data):
            wrong.append(rel)
    wrong += [folder + '*' for folder, files in held.items()
              if files and hashlib.sha256(json.dumps(files, sort_keys=True).encode()).hexdigest() != pins[folder]]
    if not wrong:
        return None
    return ('the kit holds %d file(s) that are not the ones of %s, not pinned there and not compiled files or records of the build: %s '
            '(canon/ci/release_kit_files.py says where each has to come from)' % (len(wrong), commit[:12], ', '.join(wrong[:10])))


def main(argv: list[str]) -> int:
    repo, commit, folder = argv

    def git(*a: str) -> bytes:
        return subprocess.run(['git', '-C', repo, *a], capture_output=True, check=True).stdout
    why = refusal(Path(folder), commit, listed(git('ls-tree', '-r', '-z', commit)), lambda rel: git('show', '%s:%s' % (commit, rel)))
    print('KIT-FILES %s' % ('REFUSE: ' + why if why else 'PASS: every file comes from %s, or is one that only the build can make' % commit[:12]))
    return 1 if why else 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
