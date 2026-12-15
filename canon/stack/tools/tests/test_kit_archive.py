"""Exercise the kit writer and both update routes with small, sealed fixtures."""
import ast
import hashlib
import importlib.util
import io
import json
import lzma
import os
import re
import shutil
import subprocess
import tarfile
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock
from unittest.mock import patch

import frostline_derive as derive
import frostline_update as update
import kit_verify

STACK = Path(__file__).resolve().parents[2]
KIT_TOOLS = STACK / 'kit'
_seal_spec = importlib.util.spec_from_file_location('kit_archive_seal', STACK / 'seal.py')
assert _seal_spec is not None and _seal_spec.loader is not None
SEAL = importlib.util.module_from_spec(_seal_spec)
_seal_spec.loader.exec_module(SEAL)
OVERLAYS = ('additions', 'additions-glass', 'additions-xct', 'additions-car')


# The fronts the kit ships: the box's own (linux-arm64) and the ones a member's laptop installs from the box.
FRONT_TARGETS = ('darwin-amd64', 'darwin-arm64', 'linux-amd64', 'linux-arm64')

# Each Go binary the kit ships: its source directory, then the kit paths of the binary and of its digest.
GO_BINARIES = {
    'go/cmd/frostline-core': ('libexec/frostline-core', 'libexec/frostline-core.sha256'),
    'go/cmd/frostline': ('libexec/frostline-client/frostline-linux-arm64', 'libexec/frostline-client/linux-arm64.sha256'),
    'stack/tools/resident-worker': ('stack/tools/frostline-resident', 'stack/tools/frostline-resident.sha256'),
    'stack/tools/goru-worker': ('stack/tools/frostline-goru', 'stack/tools/frostline-goru.sha256'),
}


def write_go_builders(canon: Path, body: str = 'printf "mock worker" > "$out"') -> None:
    """A build.sh per Go source that runs BODY with $out = the binary to write. The front's takes an output directory and
    builds one binary per target (the one named by $2, else every target)."""
    for source in GO_BINARIES:
        (canon / source).mkdir(parents=True, exist_ok=True)
        if source == 'go/cmd/frostline':
            script = (f'mkdir -p "$1"\nfor t in ${{2:-{" ".join(FRONT_TARGETS)}}}; do\nout="$1/frostline-$t"\n'
                      f'(set -- "$1"\n{body}\n)\ndone\n')
        else:
            script = f'out="$1"\n{body}\n'
        (canon / source / 'build.sh').write_text(script)


def builder_functions(stage):
    # The builder stages the production kit at import time. Load only the functions that write fixture files.
    path = KIT_TOOLS / 'make_kit412.py'
    tree = ast.parse(path.read_text())
    names = {'put', 'portable_prebuilt_meta', 'stage_overlay', 'check_runtime_pins', 'stage_setup_vendor',
             'sha', 'go_pin', 'put_core', 'put_front', 'put_resident_worker', 'put_goru_worker', 'extract_runtime',
             'vendored_infra_files'}
    constants = {'BACKUP', 'FRONT_TARGETS'}
    tree.body = [node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name in names
                 or isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id in constants for t in node.targets)]
    scope = dict(STAGE=stage, Path=Path, os=os, shutil=shutil, re=re, json=json, hashlib=hashlib, subprocess=subprocess,
                 tempfile=tempfile, ast=ast, io=io, tarfile=tarfile, _seal=SEAL)
    exec(compile(tree, str(path), 'exec'), scope)
    return scope


class GoReproducibility(unittest.TestCase):
    """No Go binary digest is committed. go-pins.sh proves each kit build reproducible and make_kit412.py packs only
    the binaries it proved."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.canon = self.root / 'canon'
        self.pins = self.root / 'pins'
        write_go_builders(self.canon)

    def go_pins(self, **extra: str) -> subprocess.CompletedProcess[str]:
        env = dict(os.environ, TMPDIR=str(self.root), GOCACHE=str(self.root / 'ambient-cache'))
        env.pop('FROSTLINE_GO_PINS_CACHE', None)   # the caller's is not the test's
        env.update(extra)
        return subprocess.run(['bash', str(KIT_TOOLS / 'go-pins.sh'), str(self.pins), str(self.canon)],
                              capture_output=True, text=True, env=env, timeout=30)

    def test_every_list_of_front_targets_agrees(self) -> None:
        """The kit's pins, the packer, the build, the installer's pin set and serve's protocol name the same four systems."""
        def listed(rel: str, pattern: str) -> list:
            found = re.search(pattern, (STACK.parent / rel).read_text())
            if found is None:
                self.fail(rel + ': no list of front targets')
            return sorted(re.findall(r'(?:darwin|linux)-(?:amd64|arm64)', found.group(1)))

        for rel, pattern in (('go/cmd/frostline/build.sh', r'targets=\(([^)]*)\)'),
                             ('stack/kit/go-pins.sh', r'for target in ([^;]*);'),
                             ('stack/kit/make_kit412.py', r'FRONT_TARGETS = \(([^)]*)\)'),
                             ('stack/kit/client-install.sh', r'FRONT_TARGETS="([^"]*)"'),
                             ('go/api/https/protocol.go', r'func validTarget\(t string\) bool \{\s*switch t \{\s*case ([^:]*):')):
            with self.subTest(source=rel):
                self.assertEqual(listed(rel, pattern), list(FRONT_TARGETS))

    def test_no_go_binary_digest_is_committed(self) -> None:
        self.assertEqual(sorted(str(p.relative_to(STACK.parent)) for p in STACK.parent.rglob('linux-arm64.sha256')), [])

    def test_two_equal_builds_publish_their_digests(self) -> None:
        done = self.go_pins()
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        digest = hashlib.sha256(b'mock worker').hexdigest() + '\n'
        self.assertEqual({str(p.relative_to(self.pins)): p.read_text() for p in self.pins.rglob('*.sha256')},
                         {f'{source}/{target}.sha256': digest for source in GO_BINARIES
                          for target in (FRONT_TARGETS if source == 'go/cmd/frostline' else ('linux-arm64',))})

    def assert_not_reproducible(self, body: str) -> None:
        for source in GO_BINARIES:
            with self.subTest(source=source):
                write_go_builders(self.canon)
                script = self.canon / source / 'build.sh'
                script.write_text(script.read_text().replace('printf "mock worker" > "$out"', body))
                done = self.go_pins()
                self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
                self.assertIn(' builds differ', done.stdout)
                self.assertEqual(list(self.pins.iterdir()), [])

    def caches_seen(self, **extra: str) -> tuple[subprocess.CompletedProcess[str], set]:
        seen = self.root / 'caches-seen'
        write_go_builders(self.canon, f'printf "%s\\n" "$GOCACHE" >> {seen}; printf "mock worker" > "$out"')
        done = self.go_pins(**extra)
        return done, set(seen.read_text().split()) if seen.exists() else set()

    def test_the_second_build_uses_an_empty_cache_of_its_own_by_default(self) -> None:
        done, seen = self.caches_seen()
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(len(seen), 2, seen)
        self.assertIn(str(self.root / 'ambient-cache'), seen)
        second = (seen - {str(self.root / 'ambient-cache')}).pop()
        self.assertTrue(second.startswith(str(self.root / 'fl-go-pins.')), second)   # in the run's scratch, removed with it
        self.assertFalse(Path(second).exists())

    def test_a_kept_second_cache_is_used_for_the_second_build(self) -> None:
        kept = self.root / 'kept'
        done, seen = self.caches_seen(FROSTLINE_GO_PINS_CACHE=str(kept))
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(seen, {str(self.root / 'ambient-cache'), str(kept)})
        self.assertTrue(kept.is_dir())

    def test_the_first_builds_cache_is_refused_as_the_second(self) -> None:
        for same in (str(self.root / 'ambient-cache'), str(self.root / 'x' / '..' / 'ambient-cache')):
            with self.subTest(same=same):
                done, seen = self.caches_seen(FROSTLINE_GO_PINS_CACHE=same)
                self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
                self.assertIn('must be a Go build cache of its own', done.stdout)
                self.assertEqual(seen, set())
                self.assertEqual(list(self.pins.iterdir()) if self.pins.exists() else [], [])

    def test_output_that_depends_on_the_go_cache_fails(self) -> None:
        self.assert_not_reproducible('printf "%s" "$GOCACHE" > "$out"')

    def test_output_that_depends_on_the_source_path_fails(self) -> None:
        self.assert_not_reproducible('(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd) > "$out"')

    def test_a_failed_hash_tool_fails_instead_of_comparing_two_empty_digests(self) -> None:
        broken = self.root / 'broken-bin'
        broken.mkdir()
        (broken / 'shasum').write_text('#!/bin/sh\nexit 1\n')
        (broken / 'shasum').chmod(0o755)
        with mock.patch.dict(os.environ, {'PATH': f'{broken}:{os.environ["PATH"]}'}):
            done = self.go_pins()
        self.assertNotEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn('has no sha256', done.stdout)
        self.assertEqual(list(self.pins.rglob('linux-arm64.sha256')), [])

    def test_packer_ships_only_the_binary_go_pins_proved(self) -> None:
        stage = self.root / 'stage'
        builder = builder_functions(stage)
        builder.update(S=self.canon / 'stack', GO_PINS=self.pins)
        unit = self.canon / 'stack/kit/systemd'
        unit.mkdir(parents=True)
        for name in ('frostline-core.socket', 'frostline-core.service', 'frostline-serve.service', 'frostline-mcp-broker.socket', 'frostline-mcp-broker.service',
                     'frostline-forward-broker.socket', 'frostline-forward-broker.service'):
            (unit / name).write_text(name)
        (self.canon / 'stack/kit/client-install.sh').write_text('#!/bin/sh\n')   # packed beside the front for GET /i/CODE
        write_go_builders(self.canon, 'printf "mock worker" > "$out"\n[ -z "${2:-}" ] || echo notice > "$2"')
        packers = {'go/cmd/frostline-core': 'put_core', 'go/cmd/frostline': 'put_front',
                   'stack/tools/resident-worker': 'put_resident_worker', 'stack/tools/goru-worker': 'put_goru_worker'}
        for source, packer in packers.items():
            with self.subTest(source=source):
                with self.assertRaises(FileNotFoundError):   # no go-pins.sh digest for this build
                    builder[packer]()
                front = source == 'go/cmd/frostline'
                pins = [self.pins / source / f'{target}.sha256' for target in (FRONT_TARGETS if front else ('linux-arm64',))]
                pins[0].parent.mkdir(parents=True)
                for pin in pins:
                    pin.write_text('0' * 64 + '\n')
                with self.assertRaisesRegex(RuntimeError, 'differs from the one go-pins.sh built twice'):
                    builder[packer]()
                binary, sidecar = (stage / rel for rel in GO_BINARIES[source])
                self.assertFalse(binary.exists())
                for pin in pins:
                    pin.write_text(hashlib.sha256(b'mock worker').hexdigest() + '\n')
                builder[packer]()
                self.assertEqual(binary.read_bytes(), b'mock worker')
                self.assertEqual(sidecar.read_text(), pins[-1].read_text())
                if front:   # a member's laptop installs the front for its own system from the box
                    shipped = stage / 'libexec/frostline-client'
                    self.assertEqual(sorted(p.name for p in shipped.glob('frostline-*')), [f'frostline-{t}' for t in FRONT_TARGETS])
                    self.assertEqual(sorted(p.name for p in shipped.glob('*.sha256')), [f'{t}.sha256' for t in FRONT_TARGETS])


def kit_inputs(out: Path) -> Path:
    """A valid inputs file whose folders are empty: the stub builder reads none of them."""
    folders = {key: out / 'inputs' / key for key in ('runtime', 'derived', 'core', 'cache', 'work', 'record')}
    for folder in folders.values():
        folder.mkdir(parents=True)
    inputs = out / 'inputs.json'
    inputs.write_text(json.dumps({'format': 'frostline-kit-inputs-1', 'xct': 'omit',
                                  **{key: str(folder) for key, folder in folders.items()}}))
    return inputs


class KitEvidence(unittest.TestCase):
    # scrub gate 12-14: a lab's run records and the tests under runtime/ never ship; seal's sources and both runtime copies
    # the kit carries (frostline/runtime and the vendored infra) go by seal's one kit_evidence rule
    SHIPPED = ['ui-frame-probe/run.py', 'ui-frame-probe/fixtures/hello.c']
    PLANTED = ['ui-frame-probe/observed/x.json', 'ui-frame-probe/test_reader.py', 'ui-frame-probe/fixture/clips/x.json',
               'ui-frame-probe/tests/lookup.hex', 'ui-frame-probe/r.stderr', 'ui-frame-probe/fixtures/cache-trie/lab.json']

    def test_a_kit_built_with_planted_evidence_holds_none_of_it(self) -> None:
        with tempfile.TemporaryDirectory() as scratch:
            provider = Path(scratch) / 'provider'
            for rel in self.SHIPPED + self.PLANTED:
                (provider / 'runtime' / rel).parent.mkdir(parents=True, exist_ok=True)
                (provider / 'runtime' / rel).write_text(rel)
            git = ['git', '-c', 'user.name=t', '-c', 'user.email=t@t', '-c', 'commit.gpgsign=false']
            subprocess.run(['git', 'init', '-q', str(provider)], check=True)
            subprocess.run(git + ['-C', str(provider), 'add', '-A'], check=True)
            subprocess.run(git + ['-C', str(provider), 'commit', '-qm', 'x'], check=True)
            builder = builder_functions(Path(scratch) / 'stage')
            builder['extract_runtime'](provider, Path(scratch) / 'kit')
            shipped = sorted(str(p.relative_to(Path(scratch) / 'kit/runtime'))
                             for p in (Path(scratch) / 'kit/runtime').rglob('*') if p.is_file())
            self.assertEqual(shipped, sorted(self.SHIPPED))
            self.assertFalse((Path(scratch) / 'kit/runtime/ui-frame-probe/observed').exists())
            builder['V10_DIRS'] = ['ui-frame-probe']
            self.assertEqual(sorted(builder['vendored_infra_files'](provider / 'runtime', True)), sorted(self.SHIPPED))
            self.assertEqual(sorted(SEAL.runtime_sources(provider / 'runtime')), sorted(self.SHIPPED))


class KitArchive(unittest.TestCase):
    def setUp(self):
        old_umask = os.umask(0o022)
        self.addCleanup(os.umask, old_umask)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.stage = self.root / 'stage'
        self.builder = builder_functions(self.stage)
        self.put = self.builder['put']
        self.state = self.root / 'state'
        self.state.mkdir()

    def make_archive(self, compressed):
        out = self.root / ('zstd' if compressed else 'plain')
        out.mkdir()
        # build.sh builds the tree it sits in: canon/stack/kit/build.sh
        canon = out / 'canon'
        tool = canon / 'stack/kit'
        tool.mkdir(parents=True)
        shutil.copyfile(KIT_TOOLS / 'build.sh', tool / 'build.sh')
        shutil.copyfile(KIT_TOOLS / 'kit_inputs.py', tool / 'kit_inputs.py')
        shutil.copyfile(KIT_TOOLS / 'install.sh', tool / 'install.sh')
        shutil.copyfile(KIT_TOOLS / 'go-pins.sh', tool / 'go-pins.sh')
        # Stub the lab-only staging steps. The actual build.sh still writes the manifest,
        # selects the archive format and compares repeated builds under different umasks.
        (tool / 'make_kit412.py').write_text(
            'import os, shutil, sys\nfrom pathlib import Path\n'
            'src, dest = Path(os.environ["KIT_FIXTURE"]), Path(sys.argv[1])\n'
            'assert sys.argv[2:4] == ["--inputs", os.environ["KIT_INPUTS"]], sys.argv\n'
            'assert sys.argv[4] == "--go-pins", sys.argv\n'
            'pins = list(Path(sys.argv[5]).rglob("linux-arm64.sha256"))\n'
            'assert len(pins) == int(os.environ["KIT_GO_COUNT"]), pins\n'
            'for pin in pins:\n'
            '    assert pin.read_text().strip() == os.environ["KIT_GO_DIGEST"]\n'
            'for p in sorted(src.rglob("*")):\n'
            '    d = dest / p.relative_to(src)\n'
            '    if p.is_dir():\n'
            '        d.mkdir(parents=True, exist_ok=True)\n'
            '        d.chmod(0o755)\n'
            '    else:\n'
            '        os.link(p, d)\n'
        )
        for name, answer in (('uname', 'echo aarch64'), ('git', 'case "$*" in *log*) echo 0;; esac')):
            cmd = tool / name
            cmd.write_text('#!/bin/sh\n' + answer + '\n')
            cmd.chmod(0o755)
        (canon / 'stack/seal.py').write_text('print("verify: OK")\n')
        write_go_builders(canon)
        inputs = kit_inputs(out)
        env = dict(os.environ, PATH=f'{tool}:{os.environ["PATH"]}', KIT_FIXTURE=str(self.stage), KIT_INPUTS=str(inputs),
                   KIT_GO_COUNT=str(len(GO_BINARIES)), KIT_GO_DIGEST=hashlib.sha256(b'mock worker').hexdigest())
        flags = ['--zstd'] if compressed else []
        subprocess.run(['bash', str(tool / 'build.sh'), '--out', str(out), '--inputs', str(inputs),
                        '--check-reproducible', *flags], check=True, env=env, capture_output=True)
        self.assertEqual(list(canon.rglob('*.sha256')), [], 'the kit build writes nothing into the source tree')
        kit = out / ('frostline-kit-canon4.12.tar.zst' if compressed else 'frostline-kit-canon4.12.tar')
        subprocess.run(['sha256sum', '-c', str(kit) + '.sha256'], check=True, capture_output=True)
        return kit

    def stage_fixture(self):
        payload = self.root / 'overlay'
        payload.write_bytes(b'Frostline overlay fixture\n' * 4096)
        digest = update.sha256_file(payload)
        copies = {}
        for i, name in enumerate(OVERLAYS):
            self.builder['stage_overlay'](f'derive/{name}/files/overlay.so', payload, digest, copies)
            receipt = self.put(f'derive/{name}/files/receipt.json', text=f'{{"variant": "{name}"}}\n')
            entries = [
                {'p': 'overlay.so', 'k': 'f', 'h': digest, 's': payload.stat().st_size,
                 'src': 'kit', 'm': 0o644 if i == 0 else 0o755, 't_ns': i * 1000000000},
                {'p': 'receipt.json', 'k': 'f', 'h': update.sha256_file(receipt), 's': receipt.stat().st_size,
                 'src': 'kit', 'm': 0o644, 't_ns': 0},
            ]
            self.put(f'derive/{name}/layout.json', text=json.dumps({'entries': entries}))
        for rel in (*update.KIT_REQUIRED, './stack/tools/kit_verify.py', './stack/setup/manifests/test',
                    './install/systemd/frostline-gc.service', './install/systemd/frostline-gc.timer'):
            self.put(rel, text='')
        for rel in ('tools/frostline_runtimes.py', 'runtimes/runtime_descriptor.py',
                    'runtimes/ios-26.5-23F77.json'):
            self.put(f'stack/{rel}', STACK / rel)
        self.put('install/install.sh', text='# accepts --keep-prev\n')
        source = self.root / 'darling-source.tar.xz'   # release_check.py reads it, with the kit's runtime manifest
        with tarfile.open(source, 'w:xz') as t:
            info = tarfile.TarInfo('./SOURCE.json')
            info.size = 2
            t.addfile(info, io.BytesIO(b'{}'))
        manifest = self.root / 'manifest.jsonl.xz'
        manifest.write_bytes(lzma.compress(b'{"path": "a", "sha256": "%s", "size": 1}\n' % (b'a' * 64)))
        self.put('stack/setup/manifests/ios-99.1-99Z1-arm64.manifest.jsonl.xz', manifest)
        self.offer = {'tarball': source.name, 'sha256': update.sha256_file(source), 'bytes': source.stat().st_size}
        self.put('stack/SOURCE-OFFER.json', text=json.dumps(self.offer))
        transfer = self.put('infra/runtime-transfer/receipt.json', text='{"manifest": {}}\n')   # kit_verify pins its derived copy
        (self.root / 'rt').mkdir()
        shutil.copy(transfer, self.root / 'rt/receipt.json')
        files = {str(p.relative_to(self.stage)): update.sha256_file(p) for p in self.stage.rglob('*')
                 if p.is_file() and p.name not in ('core.json', 'KIT-FILES.json')}
        self.pin = hashlib.sha256(json.dumps(files, sort_keys=True).encode()).hexdigest()
        self.put('stack/KIT-FILES.json', text=json.dumps({'files': files, 'content_sha256': self.pin}))
        self.put('stack/core.json', text=json.dumps({'version': '4.12.0', 'kit': {'recipe_content_sha256': self.pin},
                                                     'runtime_base': {'inventory_sha256': 'fixture-inventory'},
                                                     'derived': {}}))
        layer_receipt = self.root / 'receipt.json'
        layer_receipt.write_text('{}')
        (self.state / 'machine.json').write_text(json.dumps({
            'kit_recipe_sha256': self.pin,
            'runtime_base': {'path': str(self.root), 'inventory_sha256': 'fixture-inventory',
                             'receipt_sha256': update.sha256_file(layer_receipt)},
            'derived': {'runtime': {'path': str(self.root), 'receipt_sha256': update.sha256_file(layer_receipt)},
                        'runtime-transfer': {'path': str(self.root / 'rt'), 'receipt_sha256': update.sha256_file(transfer)}},
        }))

    def test_stage_setup_vendor_omits_only_ipsw_by_default(self):
        setup = self.root / 'setup'
        for rel in ('ipsw/ipsw', 'ipsw/LICENSE', '7zip/7zzs'):
            src = setup / 'vendor' / rel
            src.parent.mkdir(parents=True, exist_ok=True)
            src.write_text(rel)
            src.chmod(0o644 if rel.endswith('LICENSE') else 0o755)
        stage = self.builder['stage_setup_vendor']
        stage(setup)
        dest = self.stage / 'stack/setup/vendor'
        self.assertEqual((dest / 'ipsw/LICENSE').read_text(), 'ipsw/LICENSE')
        self.assertTrue(os.access(dest / '7zip/7zzs', os.X_OK))
        self.assertFalse((dest / 'ipsw/ipsw').exists())
        stage(setup, include_ipsw=True)
        self.assertEqual((dest / 'ipsw/ipsw').read_text(), 'ipsw/ipsw')
        self.assertTrue(os.access(dest / 'ipsw/ipsw', os.X_OK))

    def test_stage_setup_vendor_requires_executable_for_offline_kit(self):
        with self.assertRaisesRegex(SystemExit, '--include-ipsw requires'):
            self.builder['stage_setup_vendor'](self.root / 'setup', include_ipsw=True)

    def test_released_archive_roundtrip(self):
        self.stage_fixture()
        for compressed in (False, True):
            with self.subTest(compressed=compressed):
                archive = self.make_archive(compressed)
                work = archive.parent
                tar = update.unpack_zstd(archive, work)
                self.assertEqual(tar == archive, not compressed)
                with tarfile.open(tar) as members:
                    overlays = [members.getmember(f'./derive/{name}/files/overlay.so') for name in OVERLAYS]
                    self.assertEqual(sum(m.isfile() for m in overlays), 1)
                    self.assertEqual(sum(m.islnk() for m in overlays), 3)
                dest = update.unpack(tar, work / 'update')
                self.assertEqual(update.verify_pin(dest)['content_sha256'], self.pin)
                installed = work / 'install'
                installed.mkdir()
                subprocess.run(['tar', '-xf', archive, '-C', installed, '--no-same-owner'], check=True)
                for tree in (dest, installed):
                    subprocess.run(['sha256sum', '-c', 'KIT-MANIFEST.sha256'], cwd=tree, check=True, capture_output=True)
                    with patch.object(kit_verify, 'HOME', tree), patch.object(kit_verify, 'STATE', self.state), \
                         patch.object(kit_verify, 'STAT_CACHE', self.state / 'protected/kit-verify/stat.json'):
                        self.assertEqual(kit_verify.verify(), 0)
                    with patch.object(derive, 'HOME', tree):
                        for i, name in enumerate(OVERLAYS):
                            layout = json.loads((tree / f'derive/{name}/layout.json').read_text())
                            derived = work / 'derived' / name
                            self.assertTrue(derive.build_tree(name, layout, derived, self.root))
                            self.assertEqual((derived / 'overlay.so').stat().st_mode & 0o777, 0o644 if i == 0 else 0o755)
                            self.assertEqual((derived / 'overlay.so').stat().st_mtime_ns, i * 1000000000)
                            self.assertEqual(json.loads((derived / 'receipt.json').read_text())['variant'], name)
                script = work / 'install.sh'
                preflight = subprocess.run(['bash', script, '--check', '--prefix', '/opt/frostline-kit-fixture',
                                            '--state', '/var/lib/frostline-kit-fixture'],
                                           cwd=work, capture_output=True, text=True)
                self.assertIn(f'content {self.pin[:12]}', preflight.stdout)

    def test_installed_update_reads_compressed_archive(self):
        self.stage_fixture()
        archive = self.make_archive(compressed=True)
        args = SimpleNamespace(src=str(archive), sha256=update.sha256_file(archive), list=False, rollback=False)

        def install(argv, interactive):
            given = Path(argv[4])
            self.assertEqual(argv[:4], ['sh', '-c', update.PINNED_RUN, 'frostline-update'])   # root installs from its own copy
            self.assertEqual(argv[5:7], [str(archive.stat().st_size), args.sha256])   # of the compressed archive that was checked
            self.assertEqual(given.read_bytes(), archive.read_bytes())
            (self.root / 'root-copy').mkdir()
            tar = update.unpack_zstd(given, self.root / 'root-copy')
            self.assertEqual(update.validate_kit(tar)['content_sha256'], self.pin)
            self.assertEqual(update.read_version_from_tar(tar), '4.12.0')
            return 0

        with patch.object(update.tempfile, 'mkdtemp', return_value=str(self.state)), \
             patch.object(update, '_root', side_effect=install) as sudo, \
             patch.object(update, '_warm_installed', return_value={}), \
             patch.object(update, 'refuse_devices_up', return_value=None):   # test_update.InstalledRouteDevicesUp
            self.assertTrue(update.installed_update(args, self.root / 'current')['ok'])
            sudo.assert_called_once()

    def test_user_owned_update_verifies_the_compressed_download(self):
        self.stage_fixture()
        archive = self.make_archive(compressed=True)
        cfg = SimpleNamespace(home=self.stage, state=self.state, cache=self.root)
        args = SimpleNamespace(src='https://example.invalid/download?asset=kit', sha256=update.sha256_file(archive),
                               only_tarball=True, verbose=True)
        with patch.object(update, 'device_is_up', return_value=False), \
             patch('urllib.request.urlopen', side_effect=lambda *a, **k: io.BytesIO(archive.read_bytes())):
            result = update.cmd_update(args, cfg)
            self.assertEqual(result['sha256'], args.sha256)
            self.assertEqual(result['content_sha256'], self.pin)
            args.sha256 = '0' * 64
            with patch.object(update, 'unpack_zstd') as decompress:
                with self.assertRaisesRegex(update.UpdateError, 'sha256'):
                    update.cmd_update(args, cfg)
                decompress.assert_not_called()

    def test_corrupt_zstd_is_refused(self):
        archive = self.root / 'corrupt.tar.zst'
        archive.write_bytes(bytes.fromhex('28 b5 2f fd'))
        with self.assertRaisesRegex(update.UpdateError, 'could not decompress kit'):
            update.unpack_zstd(archive, self.state)

    def test_modified_shared_payload_breaks_all_manifest_entries_and_derive(self):
        self.stage_fixture()
        archive = self.make_archive(compressed=False)
        dest = update.unpack(archive, self.root / 'tampered')
        (dest / 'derive/additions/files/overlay.so').write_bytes(b'corruption')
        with self.assertRaisesRegex(update.UpdateError, 'the kit is not sealed'):
            update.verify_pin(dest)
        manifest = subprocess.run(['sha256sum', '-c', 'KIT-MANIFEST.sha256'], cwd=dest, capture_output=True, text=True)
        self.assertNotEqual(manifest.returncode, 0)
        for name in OVERLAYS:
            self.assertIn(f'./derive/{name}/files/overlay.so: FAILED', manifest.stdout)
        with patch.object(derive, 'HOME', dest):
            layout = json.loads((dest / 'derive/additions-xct/layout.json').read_text())
            with self.assertRaisesRegex(SystemExit, 'does not hash as pinned'):
                derive.build_tree('additions-xct', layout, self.root / 'derived', self.root)

    def test_prebuilt_diagnostics_scrubbed_but_replay_inputs_and_keys_preserved(self):
        native = '<NATIVE_BUILD>'   # run.py records the compiler lane by name (its key hashes the name): shipped as is
        meta = {'name': 'display-link', 'labels': ['default'], 'lookup': 'display-link digest',
                'argv': [native + '/tools/clang', '-isysroot', native + '/.local/apple/sdk', '<SRC>/file.m'],
                'files': ['<SRC>/file.m', '<RUN>/input.o'],
                'outputs': [{'path': '/home/lab/output.o', 'sha256': 'digest', 'mode': 0o700}],
                'stderr': '/home/lab/file.m: warning from /run/ios-linux-lab-1000/run'}
        shipped = self.builder['portable_prebuilt_meta'](meta)
        rendered = json.dumps(shipped)
        self.assertNotIn('/home/lab', rendered)
        self.assertNotIn('/run/ios-linux-lab-1000', rendered)
        self.assertEqual(shipped['argv'][:3], ['<NATIVE_BUILD>/tools/clang', '-isysroot', '<NATIVE_BUILD>/.local/apple/sdk'])
        for key in ('name', 'labels', 'lookup', 'files'):
            self.assertEqual(shipped[key], meta[key])
        self.assertEqual(shipped['outputs'], [{'path': '<BUILD_HOME>/output.o', 'sha256': 'digest', 'mode': 0o700}])

    def test_the_pinned_transfer_receipt_passes_and_no_lab_run_record_ships(self):
        # selected_runtime compares the probe's two pins with the transfer receipt the kit ships; the kit carries no lab
        # exec record for it (scrub gate 12-14: a lab run record is not a launch input)
        transfer = self.root / 'receipt.json'
        transfer.write_text(json.dumps({'manifest': {'sha256': 'm' * 64}, 'runtime_root': '/some/runtime'}))
        digest = hashlib.sha256(transfer.read_bytes()).hexdigest()
        reader = f"import json\nRECEIPT = '{digest}'\nMANIFEST = '{'m' * 64}'\n"
        self.assertIsNone(self.builder['check_runtime_pins'](transfer, reader))
        self.assertNotIn('arm-hello/exec/', (STACK / 'kit/make_kit412.py').read_text())

    def test_hello_receipt_of_another_runtime_than_ui_frame_probe_pins_is_refused(self) -> None:
        # ui-frame-probe's selected_runtime stops every launch whose transfer receipt is not the one it pins: the build
        # refuses such a kit instead
        transfer = self.root / 'receipt.json'
        transfer.write_text(json.dumps({'manifest': {'sha256': 'm' * 64}}))
        digest = hashlib.sha256(transfer.read_bytes()).hexdigest()
        for reader in (f"RECEIPT = '{'0' * 64}'\nMANIFEST = '{'m' * 64}'\n",
                       f"RECEIPT = '{digest}'\nMANIFEST = '{'0' * 64}'\n",
                       "PINS = None\n"):
            with self.assertRaisesRegex(SystemExit, 'ui-frame-probe pins'):
                self.builder['check_runtime_pins'](transfer, reader)

    def test_the_vendored_ui_frame_probe_has_the_two_pins_the_build_reads(self) -> None:
        text = (STACK.parents[1] / 'runtime/ui-frame-probe/run.py').read_text()
        pins = {n.targets[0].id: n.value.value for n in ast.parse(text).body
                if isinstance(n, ast.Assign) and isinstance(n.targets[0], ast.Name) and isinstance(n.value, ast.Constant)
                and n.targets[0].id in ('RECEIPT', 'MANIFEST')}
        self.assertEqual(sorted(pins), ['MANIFEST', 'RECEIPT'])
        self.assertTrue(all(re.fullmatch('[0-9a-f]{64}', str(v)) for v in pins.values()), pins)
