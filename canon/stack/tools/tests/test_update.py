"""L4-0180: `frostline update` -- sha refusal, device-up refusal, atomic switch and rollback.

Run: python3 -m unittest canon/stack/tools/tests/test_update.py

The kits and tarballs here are tiny throwaway fixtures (no Apple file, no runtime, no binary); every sha256 is
computed from those fixture bytes. The module is loaded directly (not through frostline.py) with a throwaway
FROSTLINE_HOME/STATE so the update helpers run without the iOS runtime or a live session.
"""
from _scratch import scratch_dir
import hashlib
import importlib.util
import json
import os
import shutil
import sys
import tarfile
import tempfile
import time
import unittest
from pathlib import Path

_HOME = tempfile.TemporaryDirectory()
_STATE = tempfile.TemporaryDirectory()
os.environ['FROSTLINE_HOME'] = _HOME.name
os.environ['FROSTLINE_STATE'] = _STATE.name
_spec = importlib.util.spec_from_file_location('frostline_update', Path(__file__).resolve().parents[1] / 'frostline_update.py')
FU = importlib.util.module_from_spec(_spec)
sys.dont_write_bytecode = True
_spec.loader.exec_module(FU)


def sha_file(p):
    h = hashlib.sha256()
    with open(p, 'rb') as f:
        while b := f.read(1 << 20):
            h.update(b)
    return h.hexdigest()


def pin_dir(kit):
    """re-seal the fixture kit the same way repin.py / verify_pin hash it (KIT-FILES.json content_sha256)."""
    files = {}
    for p in sorted(Path(kit).rglob('*')):
        if not p.is_file():
            continue
        rel = str(p.relative_to(kit))
        if rel in ('stack/KIT-FILES.json', 'stack/core.json', 'KIT-MANIFEST.sha256'):
            continue
        files[rel] = sha_file(p)
    return hashlib.sha256(json.dumps(files, sort_keys=True).encode()).hexdigest()


def make_kit(version):
    d = Path(scratch_dir()) / 'kit'      # under a unique parent so sibling kit dirs never collide across tests
    (d / 'bin').mkdir(parents=True)
    (d / 'stack/tools').mkdir(parents=True)
    (d / 'bin/frostline').write_text('#!/bin/sh\nexit 0\n')
    (d / 'stack/tools/frostline.py').write_text('# frostline\n')
    (d / 'stack/tools/frostline_derive.py').write_text('# derive\n')
    core = {'version': version, 'kit': {'recipe_content_sha256': 'placeholder'}}
    (d / 'stack/core.json').write_text(json.dumps(core))
    content = pin_dir(d)
    (d / 'stack/KIT-FILES.json').write_text(json.dumps({'kind': 'frostline-kit-files', 'version': version,
                                                        'content_sha256': content}))
    core['kit']['recipe_content_sha256'] = content
    (d / 'stack/core.json').write_text(json.dumps(core))
    return d, content


def tar_up(kit, dest):
    with tarfile.open(dest, 'w') as t:
        for p in sorted(Path(kit).rglob('*')):
            rel = str(p.relative_to(kit))
            if p.is_file() and rel not in ('stack/KIT-FILES.json', 'stack/core.json'):
                continue
            t.add(str(p), arcname='./' + rel, recursive=False)
    return dest


def make_cfg(kit):
    return FU.FC.Config(True, str(kit), _STATE.name + '/state', _STATE.name + '/cache')


class ShaRefusal(unittest.TestCase):
    def test_url_requires_sha256(self):
        work = Path(scratch_dir(self.addCleanup))
        with self.assertRaises(FU.UpdateError) as e:
            FU.fetch_tarball('https://example.invalid/kit.tar', None, work)
        self.assertIn('--sha256', str(e.exception))

    def test_path_mismatch_is_refused(self):
        work = Path(scratch_dir(self.addCleanup))
        p = work / 'kit.tar'
        p.write_bytes(b'not a real kit')
        with self.assertRaises(FU.UpdateError) as e:
            FU.fetch_tarball(str(p), 'f' * 64, work)
        self.assertIn('sha256', str(e.exception))

    def test_path_match_returns_the_tarball(self):
        work = Path(scratch_dir(self.addCleanup))
        p = work / 'kit.tar'
        p.write_bytes(b'not a real kit')
        self.assertEqual(FU.fetch_tarball(str(p), sha_file(p), work), p)


class RollbackRefusal(unittest.TestCase):
    """root ruling 2 (11-28): no rollback below the session store kit while a session is live"""
    MESSAGE = 'A rollback below this kit needs every session down first: run `frostline down --all`, then roll back.'

    def test_a_live_supervisor_refuses_with_the_rulings_words(self) -> None:
        import subprocess
        import sys
        kit, _ = make_kit('4.32')
        cfg = make_cfg(kit)
        root = FU.kits_root(cfg)
        root.mkdir(parents=True, exist_ok=True)
        (root / 'prev').symlink_to('old')
        script = Path(kit).parent / 'frostline.py'
        script.write_text('import time\ntime.sleep(30)\n')
        supervisor = subprocess.Popen([sys.executable, str(script), '_supervise', 'sid-1'])
        self.addCleanup(supervisor.wait)
        self.addCleanup(supervisor.kill)
        deadline = time.monotonic() + 5
        while supervisor.pid not in FU.current_piece() and time.monotonic() < deadline:
            time.sleep(0.02)
        args = FU.argparse.Namespace(no_derive=True, force_derive=False, xctest_platform=None, verbose=False, quiet=False)
        with self.assertRaises(FU.UpdateError) as refused:
            FU.cmd_rollback(args, cfg)
        self.assertEqual(str(refused.exception), self.MESSAGE)
        self.assertEqual(os.readlink(root / 'prev'), 'old')   # nothing was switched

    def test_install_sh_carries_the_same_words(self) -> None:
        text = (Path(__file__).resolve().parents[2] / 'kit/install.sh').read_text()
        self.assertIn(self.MESSAGE.replace('`', '\\`'), text)


class DeviceUpRefusal(unittest.TestCase):
    def setUp(self):
        self.kit, _ = make_kit('4.32')
        self.root = Path(self.kit).parent / '.kits'

    def _args(self):
        return FU.argparse.Namespace(src=str(self.kit / 'missing.tar'), sha256=None, no_derive=True,
                                     force_derive=False, xctest_platform=None, only_tarball=False, verbose=False,
                                     quiet=False)

    def test_device_process_refuses_before_touching_the_tarball(self):
        cfg = make_cfg(self.kit)
        orig = FU.current_piece
        FU.current_piece = lambda fed=None: [4242]   # a darlingserver left behind by a killed parent
        try:
            with self.assertRaises(FU.UpdateError) as e:
                FU.cmd_update(self._args(), cfg)
            self.assertIn('device is up', str(e.exception))
            self.assertIn('down', str(e.exception))
        finally:
            FU.current_piece = orig

    def test_switches_when_no_device_is_up(self):
        cfg = make_cfg(self.kit)
        sdir = Path(cfg.state) / 'frostline-agent'
        sdir.mkdir(parents=True)
        orig = FU.current_piece
        FU.current_piece = lambda fed=None: []
        try:
            with self.assertRaises(FU.UpdateError) as e:
                FU.cmd_update(self._args(), cfg)   # the source tarball does not exist -> this is the *next* refusal
            self.assertNotIn('device is up', str(e.exception))
        finally:
            FU.current_piece = orig


class AtomicSwitch(unittest.TestCase):
    def test_first_switch_points_prev_at_the_old_home(self):
        kit, _ = make_kit('4.30')
        cfg = make_cfg(kit)
        root = FU.kits_root(cfg)
        new = Path(kit).parent / ('new-%s' % 'a' * 10)
        new.mkdir()
        old_cur, old_prev = FU.switch_pointer(cfg, new, root)
        self.assertEqual(old_cur, str(kit))          # rollback can reach the sealed kit we came from
        self.assertIsNone(old_prev)
        self.assertEqual(os.readlink(root / 'current'), str(new))
        self.assertEqual(os.readlink(root / 'prev'), str(kit))

    def test_second_switch_rotates_prev_and_prev2(self):
        kit, _ = make_kit('4.30')
        cfg = make_cfg(kit)
        root = FU.kits_root(cfg)
        new1 = Path(kit).parent / ('new-%s' % 'a' * 10)
        new2 = Path(kit).parent / ('new-%s' % 'b' * 10)
        new1.mkdir(); new2.mkdir()
        FU.switch_pointer(cfg, new1, root)
        old_cur, old_prev = FU.switch_pointer(cfg, new2, root)
        self.assertEqual(os.readlink(root / 'current'), str(new2))
        self.assertEqual(os.readlink(root / 'prev'), str(new1))
        self.assertEqual(os.readlink(root / 'prev2'), str(kit))
        self.assertEqual(old_cur, str(new1))
        self.assertEqual(old_prev, str(kit))


class Rollback(unittest.TestCase):
    def test_rollback_restores_prev(self):
        kit, _ = make_kit('4.30')
        cfg = make_cfg(kit)
        root = FU.kits_root(cfg)
        a = Path(kit).parent / ('a-%s' % '1' * 10)
        b = Path(kit).parent / ('b-%s' % '2' * 10)
        a.mkdir(); b.mkdir()
        FU.switch_pointer(cfg, a, root)
        FU.switch_pointer(cfg, b, root)
        orig = FU.current_piece
        FU.current_piece = lambda fed=None: []
        try:
            res = FU.cmd_rollback(FU.argparse.Namespace(src=None, no_derive=True, force_derive=False,
                                                        xctest_platform=None, sha256=None, rollback=True,
                                                        list=False, only_tarball=False, verbose=False, quiet=False), cfg)
        finally:
            FU.current_piece = orig
        self.assertEqual(os.readlink(root / 'current'), str(a))
        self.assertTrue(res['ok'])

    def test_rollback_with_no_prev_refuses(self):
        kit, _ = make_kit('4.30')
        cfg = make_cfg(kit)
        root = FU.kits_root(cfg)
        root.mkdir(parents=True, exist_ok=True)
        with self.assertRaises(FU.UpdateError) as e:
            FU.cmd_rollback(FU.argparse.Namespace(src=None, no_derive=True, force_derive=False,
                                                  xctest_platform=None, sha256=None, rollback=True, list=False,
                                                  only_tarball=False, verbose=False, quiet=False), cfg)
        self.assertIn('nothing to roll back', str(e.exception))


class KitsRoot(unittest.TestCase):
    def test_finds_the_kits_dir_even_from_the_current_symlink(self):
        kit, _ = make_kit('4.30')
        cfg = make_cfg(kit)
        root = FU.kits_root(cfg)
        new = root / ('new-%s' % 'a' * 10)   # as cmd_update does: the new kit lands *inside* the kits dir
        new.mkdir(parents=True)
        FU.switch_pointer(cfg, new, root)
        # the operator now runs `<current>/bin/frostline update --rollback`: home is the symlink, kits_root must still resolve
        cfg2 = FU.FC.Config(True, str(root / 'current'), cfg.state, cfg.cache)
        self.assertEqual(FU.kits_root(cfg2), root)
        self.assertTrue((FU.kits_root(cfg2) / 'prev').is_symlink())


class PinVerify(unittest.TestCase):
    def test_verify_pin_accepts_a_sealed_kit_and_rejects_tampering(self):
        kit, content = make_kit('4.31')
        self.assertEqual(FU.verify_pin(kit)['content_sha256'], content)
        # tamper with one file: the sealed manifest no longer matches
        (kit / 'stack/tools/frostline.py').write_text('# changed\n')
        with self.assertRaises(FU.UpdateError) as e:
            FU.verify_pin(kit)
        self.assertIn('not sealed', str(e.exception))


if __name__ == '__main__':
    unittest.main()