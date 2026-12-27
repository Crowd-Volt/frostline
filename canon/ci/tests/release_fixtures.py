"""Fixtures for the release tests (test_release_checks, test_release_cut, test_release_publish): a kit tar whose content
digests are what make_kit412.py seals, a proof receipt, an openssl key standing in for the vault's, and a fake gh and git
that hold one repository with its releases. Nothing here talks to GitHub or a vault; openssl is the real one."""
from __future__ import annotations

import contextlib
import gzip
import hashlib
import importlib.util
import io
import json
import lzma
import os
import shutil
import subprocess
import tarfile
from pathlib import Path

CI = Path(__file__).resolve().parents[1]
COMMIT = 'c' * 40
CLAIM = 'a' * 40
REPO = 'Owner/frostline'
RELEASE = '1.2.3'
TAG = 'v' + RELEASE
OLDER = 'v1.2.2'     # the release that GitHub shows as the latest until TAG is out
KIT = '4.5.6'       # the kit's own number, never the tag's (RELEASE.md, "Two numbers")
RELEASED = '4.5.5'  # the newest one already published
# COMMIT's files the checks read: the pinned inputs and the core's patches
PINNED = {'canon/darling/base.json': b'{"base": 1}\n', 'runtime/arm-bootstrap/inputs.lock.json': b'{"lock": 1}\n'}
SERIES = {'canon/darling/series/0001-D1-one.patch': b'one\n', 'canon/darling/series/0002-D2-two.patch': b'two\n',
          'canon/darling/superseded.json': b'{"superseded": {}}\n',
          'canon/stack/core.json': b'{"darling_tree": {"series": ["D2: two"]}}\n'}
DIGEST = {'order': ['0002-D2-two.patch', '0001-D1-one.patch'],
          'files': {n: hashlib.sha256(SERIES['canon/darling/series/' + n]).hexdigest() for n in ('0001-D1-one.patch', '0002-D2-two.patch')}}
DARLING_HEAD = 'abcdef012345' + '6' * 28
SOURCE = 'frostline-darling-source-%s.tar.xz' % DARLING_HEAD[:12]
APPLE_FILE = hashlib.sha256(b'a file of the runtime').hexdigest()
NOT_FOUND = b'gh: Not Found (HTTP 404)\n'
INSTALL_SH = b'#!/bin/bash\nKIT_PIN_NAME=""\nKIT_PIN_SHA256=""\necho installs\n'
CANVASKIT = {'canvaskit.js': b'// canvaskit\n', 'canvaskit.wasm': b'\0asm'}
APP = {'ParityLab.app/Info.plist': b'<plist/>\n', 'ParityLab.app/ParityLab': b'the app\n'}
SAMPLE = {'README.md': b'# the sample\n', 'check.ts': b'// a check\n', 'parity.yaml': b'steps: []\n'}
# the kit's own files: two of the commit, one the builder changes, one it writes, and other people's under a pin (release_kit_files.py)
LAUNCH_PY, HELPER, FRONT = b'print(1)\n', b'root = git()\n', b'#!/bin/sh\n'
HEADERS, COMPILER = {'cpp/skia/include/a.h': b'int a;\n'}, {'tsc': b'\x7fELF tsc\n', 'lib.d.ts': b'declare var a;\n'}


def folder_pin(files: dict[str, bytes]) -> str:
    return hashlib.sha256(json.dumps({rel: hashlib.sha256(d).hexdigest() for rel, d in files.items()}, sort_keys=True).encode()).hexdigest()


INFRA_TEXTS = {'arm-cpu-query/workspace.py': b'root = kit()\n', 'ui-frame-probe/run.py': b'root = kit()\n', 'ui-runtime-inputs/inputs.py': b'root = kit()  # tree\n'}
BUILDER = '\n'.join([
    "LAB_LINE = ('^HOME = .*', 'HOME = 1')",
    'INFRA_EDITS = %r' % {rel: (('git()', 'kit()'),) for rel in INFRA_TEXTS},
    'TREE_EDITS = %r' % {'ui-runtime-inputs/inputs.py': (('kit()\n', 'kit()  # tree\n'),)},
    "put('bin/frostline', text=%r, mode=0o755)" % FRONT.decode(),
    "put('install/systemd/frostline-gc.service', text='[Service]\\n')",
    "put('install/systemd/frostline-gc.timer', text='[Timer]\\n')",
    "put('infra/runtime-verdict10/app-runner/README', text='empty\\n')",
    "put('stack/runner/launch.py', S / 'runner/launch.py')",
    "if args.bootstrap:\n    put('prebuilt/index.json', text='{}\\n')\n"])
KIT_FILES = {
    'bin/frostline': FRONT, 'install/install.sh': INSTALL_SH, 'stack/runner/launch.py': LAUNCH_PY, 'frostline/PROVIDER-HEAD': COMMIT.encode() + b'\n',
    'install/systemd/frostline-gc.service': b'[Service]\n', **{'infra/runtime-verdict10/' + rel: text for rel, text in INFRA_TEXTS.items()},
    **{'stack/rnskia/' + rel: d for rel, d in HEADERS.items()}, **{'stack/tools/frostline-tsc/' + rel: d for rel, d in COMPILER.items()},
    **{'stack/canvaskit/' + rel: d for rel, d in CANVASKIT.items()}}
LAST = {'release': RELEASED, 'kit_sha256': '5' * 64}   # what GitHub has of the newest published release
COMMIT_FILES = {
    **PINNED, 'canon/stack/kit/install.sh': INSTALL_SH, **{'canon/ci/examples/sample/' + n: data for n, data in SAMPLE.items()},
    'canon/stack/kit/fetch_canvaskit.py': ('import os\nFILES = %r\n' % {n: hashlib.sha256(d).hexdigest() for n, d in CANVASKIT.items()}).encode(),
    'canon/stack/kit/make_kit412.py': BUILDER.encode(), 'canon/stack/runner/launch.py': LAUNCH_PY,
    **{'runtime/' + rel: HELPER for rel in INFRA_TEXTS}, 'canon/stack/kit/fetch_rnskia.py': ('TREE_SHA256 = %r\n' % folder_pin(HEADERS)).encode(),
    'canon/go/tools/typescript.py': ('TREE_SHA256 = %r\n' % folder_pin(COMPILER)).encode(),
    'canon/ci/examples/sample-app.sha256': ('# the app\n' + ''.join('%s  %s\n' % (hashlib.sha256(d).hexdigest(), n)
                                                                    for n, d in APP.items())).encode()}
MLDR = b'\x7fELF mldr\n'   # the one binary of the fixture's core
CORE_CHECK = {'passed': True, 'release': KIT, 'artifacts': {'mldr': hashlib.sha256(MLDR).hexdigest()}, 'last': dict(LAST, changes=[]),
              'series_digest_sha256': hashlib.sha256(json.dumps(DIGEST, sort_keys=True, separators=(',', ':')).encode()).hexdigest()}


def load(name: str, file: str):
    spec = importlib.util.spec_from_file_location(name, CI / file)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def done(rc: int = 0, out: bytes = b'', err: bytes = b'') -> subprocess.CompletedProcess:
    return subprocess.CompletedProcess([], rc, out, err)


def info(name: str, data: bytes = b'', kind: bytes = tarfile.REGTYPE, link: str = '') -> tuple[tarfile.TarInfo, bytes]:
    i = tarfile.TarInfo(name)
    i.type = kind
    i.linkname = link
    i.size = len(data) if kind == tarfile.REGTYPE else 0
    i.mode = 0o755 if kind == tarfile.DIRTYPE else 0o644
    return i, data


def core_record(**change) -> bytes:
    """the core's own record in a kit: the commit it was built at, and its pinned inputs"""
    return json.dumps({'darling_tree': dict({'head': DARLING_HEAD, 'input_pins': {
        rel: hashlib.sha256(data).hexdigest() for rel, data in PINNED.items()}}, **change)}).encode()


def kit_members(tree: dict, mark: dict | None, extra: dict[str, bytes | None] | None = None,
                recipe: dict | None = None) -> list[tuple[tarfile.TarInfo, bytes]]:
    """the members of a kit sealed as make_kit412.py seals one: its files, then core.json, KIT-FILES.json and KIT-VERSION.json
    carrying the content digest of every file but those, and the release MARK claims. RECIPE: more of what core.json says"""
    files = {**KIT_FILES, 'core/artifacts/mldr': MLDR,
             'core/core.template.json': core_record(),
             'stack/setup/manifests/runtime.manifest.jsonl.xz': lzma.compress(
                 json.dumps({'path': 'usr/lib/a', 'size': 21, 'sha256': APPLE_FILE}).encode() + b'\n'),
             'stack/setup/layouts/runtime.apfs-layout.xz': lzma.compress(b'layout\n'),
             'stack/SOURCE-OFFER.json': offer_bytes(source_bytes())}
    if mark is not None:
        files['stack/KIT-RELEASE.json'] = json.dumps(mark).encode()
    files.update(extra or {})
    files = {rel: data for rel, data in files.items() if data is not None}   # None in EXTRA: the kit lacks that file
    listed = {rel: hashlib.sha256(data).hexdigest() for rel, data in sorted(files.items())}
    content = hashlib.sha256(json.dumps(listed, sort_keys=True).encode()).hexdigest()
    release = {k: v for k, v in (mark or {}).items() if k in ('release', 'not_a_release')}
    files['stack/core.json'] = json.dumps(dict(release, darling_tree=tree, kit={'recipe_content_sha256': content}, **(recipe or {}))).encode()
    files['stack/KIT-FILES.json'] = json.dumps(dict(release, content_sha256=content, files=listed)).encode()
    files['stack/KIT-VERSION.json'] = json.dumps(dict(release, content_sha256=content)).encode()
    out = [info('./', kind=tarfile.DIRTYPE)]
    for d in sorted({str(Path(rel).parent) for rel in files} - {'.'}):
        for i in range(len(Path(d).parts)):
            name = './' + '/'.join(Path(d).parts[:i + 1])
            if name not in [m.name for m, _ in out]:
                out.append(info(name, kind=tarfile.DIRTYPE))
    out += [info('./' + rel, data) for rel, data in sorted(files.items())]
    return out


def tar_of(members: list[tuple[tarfile.TarInfo, bytes]]) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode='w', format=tarfile.GNU_FORMAT) as t:
        for i, data in members:
            t.addfile(i, io.BytesIO(data) if i.type == tarfile.REGTYPE else None)
    return buf.getvalue()


def kit_bytes(tree: dict, mark: dict | None, extra: dict[str, bytes | None] | None = None) -> bytes:
    return tar_of(kit_members(tree, mark, extra))


def source_bytes(commit: str = DARLING_HEAD, order: list[str] | None = None, files: dict[str, bytes | None] | None = None) -> bytes:
    """a source archive as canon/darling/pack_source.py packs one; None in FILES leaves a file out"""
    source = json.dumps({'darling_commit': commit, 'series_order': DIGEST['order'] if order is None else order}).encode()
    held = {'SOURCE.json': source, 'darling/x.c': b'int x;\n', 'darling-compiled/src/y.c': b'int y;\n',
            **{rel.replace('canon/darling/', 'build/'): data for rel, data in SERIES.items() if rel.endswith('.patch')}, **(files or {})}
    return lzma.compress(tar_of([info('./', kind=tarfile.DIRTYPE), *(info('./' + rel, d) for rel, d in held.items() if d is not None)]))


def sample_bytes(files: dict[str, bytes] | None = None, members: tuple = ()) -> bytes:
    """the sample archive: one folder with the app and its three files, FILES in their place and MEMBERS after them"""
    top, held = 'frostline-sample-paritylab/', {**APP, **SAMPLE, **(files or {})}
    return gzip.compress(tar_of([info(top, kind=tarfile.DIRTYPE), info(top + 'ParityLab.app/', kind=tarfile.DIRTYPE),
                                 *(info(top + rel, data) for rel, data in held.items()), *members]), mtime=0)


def offer_bytes(archive: bytes, **change) -> bytes:
    return json.dumps(dict({'tarball': SOURCE, 'sha256': hashlib.sha256(archive).hexdigest(), 'bytes': len(archive),
                            'darling_head': DARLING_HEAD}, **change)).encode()


def rows(sums_sha256: str) -> list[dict]:
    """one passed row for each check of the table, as the people who ran them write them down"""
    return [{'name': n, 'command': ['true'], 'rc': 0, 'ok': True, 'sums_sha256': sums_sha256, 'log_sha256': '1' * 64}
            for n in load('release_proof_fixture', 'release_proof.py').CHECKS]


def receipt_bytes(commit: str, sums_sha256: str, /, **change) -> bytes:
    body = json.loads(load('release_proof_fixture', 'release_proof.py').receipt(commit, sums_sha256, rows(sums_sha256)))
    body.update(change)
    return json.dumps(body).encode()


class Key:
    """a P-256 key pair made with openssl, standing in for the vault's"""
    def __init__(self, d: Path) -> None:
        self.key, self.pub = d / 'k.pem', d / 'release-key.pub'
        subprocess.run(['openssl', 'genpkey', '-algorithm', 'EC', '-pkeyopt', 'ec_paramgen_curve:P-256', '-out', str(self.key)],
                       check=True, capture_output=True)
        subprocess.run(['openssl', 'pkey', '-in', str(self.key), '-pubout', '-out', str(self.pub)], check=True, capture_output=True)

    def sign(self, data: bytes) -> bytes:
        return subprocess.run(['openssl', 'dgst', '-sha256', '-sign', str(self.key)], input=data, check=True,
                              capture_output=True).stdout


class Assets:
    """a release's assets folder: the kit, its pinned installer, the sample, the source archive, CanvasKit, SHA256SUMS and the
    proof receipt"""
    def __init__(self, d: Path, checks) -> None:
        self.dir, self.C = d, checks
        d.mkdir()
        self.tree = {'release_series': True, 'series_release': KIT, 'release': KIT, 'series_private_commit': CLAIM,
                     'series_at': COMMIT, 'series_digest': DIGEST, 'core_check': CORE_CHECK}
        self.mark = {'release': 'canon' + KIT, 'build_commit': COMMIT, 'build_tree_clean': True}
        self.write_kit()
        (d / ('frostline-sample-paritylab-canon%s.tar.gz' % KIT)).write_bytes(sample_bytes())
        (d / SOURCE).write_bytes(source_bytes())
        for name, data in CANVASKIT.items():
            (d / name).write_bytes(data)
        self.write_sums()

    def write_kit(self, data: bytes | None = None, tree: dict | None = None, mark: dict | None | str = 'default',
                  extra: dict[str, bytes | None] | None = None) -> None:
        kit = self.dir / ('frostline-kit-canon%s.tar' % KIT)
        kit.write_bytes(data if data is not None else kit_bytes(self.tree if tree is None else tree,
                                                                self.mark if mark == 'default' else mark, extra))
        installer = self.dir / ('install-canon%s.sh' % KIT)
        installer.write_bytes(INSTALL_SH)
        with contextlib.redirect_stdout(io.StringIO()):
            load('pin_kit_fixture', '../stack/kit/pin_kit.py').pin(installer, kit)

    def write_sums(self, receipt: bool = True) -> str:
        rows = sorted(p for p in self.dir.iterdir() if p.name not in self.C.UNSUMMED)
        sums = ''.join('%s  %s\n' % (hashlib.sha256(p.read_bytes()).hexdigest(), p.name) for p in rows).encode()
        (self.dir / 'SHA256SUMS').write_bytes(sums)
        self.sums = hashlib.sha256(sums).hexdigest()
        if receipt:
            (self.dir / self.C.RECEIPT).write_bytes(receipt_bytes(COMMIT, self.sums))
        return self.sums


class World:
    """gh and git as the release tools run them (C.run): the pinned public repository, a clean checkout of COMMIT on main, no
    tag, and OLDER as the latest release; releases are held here as {tag: {'isDraft', 'isPrerelease', 'targetCommitish', 'name', 'body', 'files': {name: bytes}}}"""
    def __init__(self, checks, key: Key) -> None:
        self.C = checks
        self.repo = {'id': checks.REPO_ID, 'fork': False, 'visibility': 'public'}
        self.status, self.flags, self.head = b'', b'H canon/ci/release_cut.py\n', COMMIT
        self.config = b'local\tcore.bare\ncommand\tcore.fsmonitor\ncommand\tcore.hookspath\n'
        self.main_key: bytes | None = key.pub.read_bytes()
        self.series = {'release': KIT, 'private_commit': CLAIM}
        self.commit_files, self.series_files = dict(COMMIT_FILES), dict(SERIES)
        self.on_main = True   # COMMIT is an ancestor of main
        self.workflows_changed = b''   # what main has changed under .github/workflows since COMMIT
        self.workflows_unread = False   # git cannot compare them
        # what GitHub lists as releases beside those held here
        self.listed = [{'draft': False, 'assets': [{'name': 'frostline-kit-canon%s.tar' % RELEASED, 'digest': 'sha256:' + LAST['kit_sha256']},
                                                   {'name': 'SHA256SUMS'}]},
                       {'draft': False, 'assets': [{'name': 'install-canon4.5.4.sh'}]}]
        self.tag_answer = [done(1, err=NOT_FOUND)]   # one answer per call, the last repeats
        self.release_absent = done(1, err=b'release not found\n')
        self.releases: dict[str, dict] = {}
        self.fail: set[str] = set()   # gh verbs that fail: 'create', 'upload', 'publish', 'unpublish', 'delete-asset', 'download'
        self.tamper_after_publish = False
        self.latest_answer: subprocess.CompletedProcess | None = None   # what gh says of the latest release, instead of latest()
        self.late: list = []   # changes of the next views' answers once the release is public: one for each view, then none
        self.calls: list[tuple[str, ...]] = []

    def __call__(self, *cmd: str, check: bool = False, data: bytes | None = None) -> subprocess.CompletedProcess:
        self.calls.append(cmd)
        if cmd[0] == self.C.OPENSSL:
            return subprocess.run(list(cmd), input=data, capture_output=True, check=check)
        if cmd[0] == self.C.GIT:
            assert cmd[1:3] == ('-C', str(self.C.ROOT)), cmd
            return self.git(cmd[3:])
        assert cmd[0] == self.C.GH, cmd
        return self.gh(cmd[1:])

    def git(self, a: tuple[str, ...]) -> subprocess.CompletedProcess:
        if a[0] == 'fetch':
            return done()
        if a[0] == 'merge-base':
            return done(0 if a == ('merge-base', '--is-ancestor', COMMIT, self.C.MAIN_REF) and self.on_main else 1)
        if a == ('diff', '--name-only', COMMIT, self.C.MAIN_REF, '--', '.github/workflows'):
            return done(128 if self.workflows_unread else 0, out=self.workflows_changed)
        if a == ('ls-tree', '-r', '-z', COMMIT):
            return done(out=b''.join(b'100644 blob %s\t%s\0' % (hashlib.sha1(b'blob %d\0' % len(d) + d).hexdigest().encode(), rel.encode())
                                     for rel, d in self.commit_files.items()))
        if a[0] == 'config':
            return done(out=self.config)
        if a[0] == 'status':
            return done(out=self.status)
        if a[0] == 'ls-files':
            return done(out=self.flags)
        if a[0] == 'rev-parse':
            return done(out=self.head.encode() + b'\n')
        if a[0] == 'show' and a[1] == '%s:%s' % (self.C.MAIN_REF, self.C.RELEASE_KEY_REL):
            return done(out=self.main_key) if self.main_key is not None else done(128, err=b'no such path')
        if a[0] == 'show' and a[1].endswith(':canon/darling/series-at.json'):
            return done(out=json.dumps(self.series).encode())
        if a[0] == 'show' and a[1].partition(':')[0] == COMMIT and a[1].partition(':')[2] in self.commit_files:
            return done(out=self.commit_files[a[1].partition(':')[2]])
        if a[:3] == ('archive', '--format=tar', COMMIT):
            return done(out=tar_of([info(rel, data) for rel, data in self.series_files.items()]))
        raise AssertionError(a)

    def latest(self) -> str:
        """what GitHub shows on the repository's page: never a draft or a pre-release"""
        marked = [tag for tag, r in self.releases.items() if r.get('latest') and not r['isDraft'] and not r['isPrerelease']]
        return marked[0] if marked else OLDER

    def view_json(self, r: dict) -> bytes:
        assets = [{'name': n, 'digest': 'sha256:' + hashlib.sha256(b).hexdigest()} for n, b in sorted(r['files'].items())]
        if self.tamper_after_publish and not r['isDraft']:
            assets[0]['digest'] = 'sha256:' + '0' * 64
        answer = {'tagName': r['tag'], 'isDraft': r['isDraft'], 'isPrerelease': r['isPrerelease'],
                  'targetCommitish': r['targetCommitish'], 'name': r['name'], 'body': r['body'], 'assets': assets}
        if self.late and not r['isDraft']:
            self.late.pop(0)(answer)
        return json.dumps(answer).encode()

    def gh(self, a: tuple[str, ...]) -> subprocess.CompletedProcess:
        repo = REPO
        if a[:2] == ('api', 'repos/%s' % repo):
            return done(out=json.dumps(self.repo).encode())
        if a[:2] == ('api', 'repos/%s/releases?per_page=100' % repo):
            held = [{'draft': r['isDraft'], 'assets': [{'name': n} for n in r['files']]} for r in self.releases.values()]
            return done(out=json.dumps(held + self.listed).encode())
        if a[:2] == ('api', 'repos/%s/releases/latest' % repo):
            return self.latest_answer or done(out=json.dumps({'tag_name': self.latest()}).encode())
        if a[0] == 'api' and a[1].startswith('repos/%s/git/ref/tags/' % repo):
            return self.tag_answer.pop(0) if len(self.tag_answer) > 1 else self.tag_answer[0]
        if a[0] == 'api' and a[1].startswith('repos/%s/git/tags/' % repo):
            return done(out=json.dumps({'object': {'type': 'commit', 'sha': COMMIT}}).encode())
        verb, tag = a[1], a[2] if len(a) > 2 else None
        r = self.releases.get(tag)
        if a[0] == 'release' and verb in ('create', 'upload', 'delete-asset', 'download') and verb in self.fail:
            return done(1, err=b'%s failed' % verb.encode())
        if a[:2] == ('release', 'view'):
            return done(out=self.view_json(r)) if r else self.release_absent
        if a[:2] == ('release', 'create'):
            assert '--latest' not in a, 'GitHub refuses the mark on a draft'
            files = [Path(p) for p in a[a.index('--notes-file') + 2:]]
            self.releases[tag] = {'tag': tag, 'isDraft': '--draft' in a, 'isPrerelease': '--prerelease' in a,
                                  'targetCommitish': a[a.index('--target') + 1], 'name': a[a.index('--title') + 1],
                                  'body': Path(a[a.index('--notes-file') + 1]).read_text(),
                                  'files': {p.name: p.read_bytes() for p in files}}
            return done()
        if a[:2] == ('release', 'download'):
            out = Path(a[a.index('-D') + 1])
            for name, data in r['files'].items():
                (out / name).write_bytes(data)
            return done()
        if a[:2] == ('release', 'upload'):
            r['files'][Path(a[3]).name] = Path(a[3]).read_bytes()
            return done()
        if a[:2] == ('release', 'delete-asset'):
            if a[3] not in r['files']:
                return done(1, err=b'asset not found')
            del r['files'][a[3]]
            return done()
        if a[:2] == ('release', 'edit'):
            to_draft = a[-1] == '--draft=true'
            if ('unpublish' if to_draft else 'publish') in self.fail:
                return done(1, err=b'edit failed')
            r['isDraft'], r['latest'] = to_draft, '--latest' in a
            if not to_draft:   # publishing makes the tag at the target
                self.tag_answer = [done(out=json.dumps({'object': {'type': 'commit', 'sha': r['targetCommitish']}}).encode())]
            return done()
        raise AssertionError(a)


class Clock:
    """stands in for release_checks.time: a sleep costs nothing but is counted"""
    def __init__(self) -> None:
        self.now, self.slept = 0.0, []

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds
        self.slept.append(seconds)


def scrubbed_env() -> dict:
    """os.environ without the variables release_checks.FORBIDDEN_ENV refuses (for patch.dict(..., clear=True))"""
    checks = load('release_checks_env', 'release_checks.py')
    return {k: v for k, v in os.environ.items() if not checks.FORBIDDEN_ENV.fullmatch(k)}


def copy_tools(into: Path, *names: str) -> None:
    for name in names:
        shutil.copy(CI / name, into / name)
