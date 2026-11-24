"""Exercise the kit writer and both update routes with small, sealed fixtures."""
import ast
import hashlib
import io
import json
import os
from pathlib import Path
import re
import runpy
import shutil
import subprocess
import tarfile
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import frostline_derive as derive
import frostline_update as update
import kit_verify

STACK = Path(__file__).resolve().parents[2]
KIT_TOOLS = STACK / 'kit'
RELEASE = STACK.parent / 'ci/release.py'
OVERLAYS = ('additions', 'additions-glass', 'additions-xct', 'additions-car')


def builder_functions(stage):
    # The builder stages the production kit at import time. Load only the functions that write fixture files.
    path = KIT_TOOLS / 'make_kit412.py'
    tree = ast.parse(path.read_text())
    names = {'put', 'portable_prebuilt_meta', 'stage_overlay', 'launch_runtime_receipt', 'stage_setup_vendor'}
    tree.body = [node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name in names
                 or isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == 'BACKUP' for t in node.targets)]
    scope = dict(STAGE=stage, Path=Path, os=os, shutil=shutil, re=re, json=json)
    exec(compile(tree, str(path), 'exec'), scope)
    return scope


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
        tool = out / 'tools'
        tool.mkdir()
        shutil.copyfile(KIT_TOOLS / 'build.sh', tool / 'build.sh')
        shutil.copyfile(KIT_TOOLS / 'install.sh', tool / 'install.sh')
        shutil.copyfile(KIT_TOOLS / 'go-pins.sh', tool / 'go-pins.sh')
        # Stub the lab-only staging steps. The actual build.sh still writes the manifest,
        # selects the archive format and compares repeated builds under different umasks.
        (tool / 'make_kit412.py').write_text(
            'import os, shutil, sys\nfrom pathlib import Path\n'
            'src, dest = Path(os.environ["KIT_FIXTURE"]), Path(sys.argv[1])\n'
            'for pin in Path(sys.argv[3]).rglob("linux-arm64.sha256"):\n'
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
        canon = out / 'canon'
        (canon / 'stack').mkdir(parents=True)
        (canon / 'stack/seal.py').write_text('print("verify: OK")\n')
        pins = []
        for source in ('go/cmd/frostline-core', 'stack/tools/resident-worker', 'stack/tools/goru-worker'):
            target = canon / source
            target.mkdir(parents=True)
            (target / 'build.sh').write_text('printf "mock worker" > "$1"\n')
            pin = target / 'linux-arm64.sha256'
            pin.write_text('stale\n')
            pins.append(pin)
        env = dict(os.environ, PATH=f'{tool}:{os.environ["PATH"]}', KIT_FIXTURE=str(self.stage),
                   KIT_GO_DIGEST=hashlib.sha256(b'mock worker').hexdigest())
        flags = ['--zstd'] if compressed else []
        subprocess.run(['bash', str(tool / 'build.sh'), '--out', str(out), '--canon', str(canon),
                        '--check-reproducible', *flags], check=True, env=env, capture_output=True)
        for pin in pins:
            self.assertEqual(pin.read_text(), 'stale\n')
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
        source = self.root / 'darling-source.tar.xz'
        source.write_bytes(b'fixture source')
        self.offer = {'tarball': source.name, 'sha256': update.sha256_file(source), 'bytes': source.stat().st_size}
        self.put('stack/SOURCE-OFFER.json', text=json.dumps(self.offer))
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
            'derived': {'runtime': {'path': str(self.root), 'receipt_sha256': update.sha256_file(layer_receipt)}},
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
                shutil.copyfile(self.root / self.offer['tarball'], work / self.offer['tarball'])
                sums = work / 'SHA256SUMS'
                sums.write_text(f'{update.sha256_file(archive)}  {archive.name}\n')
                release = runpy.run_path(str(RELEASE))
                def run(argv, **kwargs):
                    if argv[0] == 'gh':
                        return SimpleNamespace(returncode=1)
                    return subprocess.run(argv, **kwargs)

                self.assertEqual(release['main'](['test-tag', str(work), '--kit', archive.name,
                                                 '--title', 'test', '--notes-file', str(sums), '--dry-run'],
                                                run=run), 0)

    def test_installed_update_reads_compressed_archive(self):
        self.stage_fixture()
        archive = self.make_archive(compressed=True)
        args = SimpleNamespace(src=str(archive), sha256=update.sha256_file(archive), list=False, rollback=False)

        def install(argv, interactive):
            tar = Path(argv[argv.index('--kit') + 1])
            self.assertEqual(update.validate_kit(tar)['content_sha256'], self.pin)
            self.assertEqual(update.read_version_from_tar(tar), '4.12.0')
            return 0

        with patch.object(update.tempfile, 'mkdtemp', return_value=str(self.state)), \
             patch.object(update, '_root', side_effect=install) as sudo, \
             patch.object(update, '_warm_installed', return_value={}):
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
        native = '/home/lab/work/ios-linux-lab/native-build'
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

    def test_formal_receipt_retains_runtime_selection_inputs(self):
        formal = self.root / 'result.json'
        runtime = {'receipt_sha256': 'r', 'manifest_sha256': 'm', 'runtime_root': '/some/legacy/runtime'}
        formal.write_text(json.dumps({'runtime': runtime, 'executions': ['lab-only'] * 100, 'compiler_lane': {}}))
        shipped = json.loads(self.builder['launch_runtime_receipt'](formal))
        self.assertEqual(shipped, {'runtime': runtime})
