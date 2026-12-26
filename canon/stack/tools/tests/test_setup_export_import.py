"""canon4.24: frostline setup --export / --import on a synthetic pinned runtime (a tiny manifest, base_layer.py re-pinned to it).
Round trip, then refusals: a flipped byte, a truncated file, a foreign header, an extra trailing byte.
Run: python3 -m unittest canon/stack/tools/tests/test_setup_export_import.py   (needs zstd)"""
import argparse
import contextlib
import errno
import hashlib
import importlib.util
import io
import json
import lzma
import os
import pty
import shutil
import signal
import struct
import subprocess
import sys
import tempfile
import unittest
from collections.abc import Callable
from pathlib import Path
from typing import Any
from unittest import mock

TOOLS = Path(__file__).resolve().parents[1]
REPO = TOOLS.parents[2]
spec = importlib.util.spec_from_file_location('frostline_setup_t', TOOLS / 'frostline_setup.py')
S = importlib.util.module_from_spec(spec)
sys.path.insert(0, str(TOOLS))
spec.loader.exec_module(S)
import frostline_ui as U  # noqa: E402

PRE = 'Contents/Resources/RuntimeRoot/'


def macho(paths):
    """a thin arm64 Mach-O header: LC_BUILD_VERSION (macOS 13.0 / sdk 14.0) + one LC_LOAD_DYLIB per path"""
    cmds = [struct.pack('<IIIIII', 0x32, 24, 1, 0xd0000, 0xe0000, 0)]
    for p in paths:
        s = p.encode() + b'\0'
        s += b'\0' * (-(24 + len(s)) % 8)
        cmds.append(struct.pack('<IIIIII', 0xc, 24 + len(s), 24, 2, 0, 0) + s)
    body = b''.join(cmds)
    return struct.pack('<IIIIIIII', 0xfeedfacf, 0x0100000c, 0, 2, len(cmds), len(body), 0, 0) + body + os.urandom(5000)


# what a program run over an export sees: whether /dev/tty opens, and its session and process group
PROBE = """import errno, json, os, sys
try:
    os.close(os.open('/dev/tty', os.O_RDWR | os.O_NOCTTY)); e = 0
except OSError as x:
    e = x.errno
json.dump({'tty_errno': e, 'sid': os.getsid(0), 'pgrp': os.getpgrp()}, open(sys.argv[1], 'w'))"""


class ExportImport(unittest.TestCase):
    def setUp(self):
        self.t = tempfile.TemporaryDirectory()
        t = Path(self.t.name)
        files = {'usr/lib/a.dylib': os.urandom(70000), 'usr/lib/big.bin': os.urandom(40 << 20), 'etc/x.txt': b'hello\n',
                 'Applications/E.app/Info.plist': b''}
        links = {'usr/lib/link.dylib': 'a.dylib'}
        dirs = ['usr', 'usr/lib', 'etc', 'Applications', 'Applications/E.app', 'empty']
        tools = {'update_dyld_sim_shared_cache': macho(['/System/Library/Frameworks/Foundation.framework/Versions/C/Foundation']),
                 'dylib-order.txt': b'/usr/lib/a.dylib\n', 'dirty-data-segments-order.txt': b'x\n'}
        rows = [json.dumps({'path': 'Contents/Resources/RuntimeRoot', 'type': 'dir', 'mode': 0o755})]
        for d in dirs:
            rows.append(json.dumps({'path': PRE + d, 'type': 'dir', 'mode': 0o755, 'mtime_ns': 1700000000000000000}))
        for p, b in files.items():
            rows.append(json.dumps({'path': PRE + p, 'type': 'file', 'mode': 0o644, 'size': len(b), 'sha256': hashlib.sha256(b).hexdigest(),
                                    'mtime_ns': 1700000000000000000}))
        for p, tg in links.items():
            rows.append(json.dumps({'path': PRE + p, 'type': 'symlink', 'mode': 0o755, 'target': tg, 'mtime_ns': 1700000000000000000}))
        for n, b in tools.items():
            rows.append(json.dumps({'path': 'Contents/Resources/' + n, 'type': 'file', 'mode': 0o755, 'size': len(b),
                                    'sha256': hashlib.sha256(b).hexdigest()}))
        raw = ('\n'.join(rows) + '\n').encode()
        setup = t / 'setupdata'
        (setup / 'manifests').mkdir(parents=True)
        (setup / 'manifests/t.jsonl.xz').write_bytes(lzma.compress(raw))
        pin = hashlib.sha256(raw).hexdigest()
        bl = (REPO / 'runtime/ui-runtime-inputs/base_layer.py').read_text()
        (t / 'base_layer.py').write_text(bl)
        # base_layer.py reads its manifest pins from runtime_pins.py beside it (the runtime descriptors); the copy gets
        # a stand-in that pins this test's manifest as the 23F77 row
        (t / 'runtime_pins.py').write_text(f'MANIFESTS = {{"23F77": ("26.5", {pin!r})}}\nINVENTORIES = {{}}\nADDITIONS = {{}}\nDEFAULT_BUILD = "23F77"\n'
                                           'def digest(table):\n    return "0" * 64\n')
        self.row = dict(S.BUILDS[S.DEFAULT_KEY], manifest='manifests/t.jsonl.xz', manifest_sha256=pin,
                        runtime_bytes=sum(map(len, files.values())), build='23F77')
        self.row['runtime_tools_sha256'] = S.tools_digest({n: {'bytes': len(b), 'sha256': hashlib.sha256(b).hexdigest()}
                                                           for n, b in tools.items()})
        self.key = 'test-key'
        self.saved = (dict(S.BUILDS), S.SETUP_DATA)
        S.BUILDS[self.key] = self.row   # with its status, as a descriptor gives both
        S.STATUS[self.key] = 'complete'
        S.SETUP_DATA = setup
        self.files, self.links, self.tools = files, links, tools
        self.bl = str(t / 'base_layer.py')
        # an exporter's state: the tree as setup leaves it, sealed, plus <layer>.tools
        self.a_cache = t / 'a'
        layer = self.a_cache / 'runtimes' / self.key
        root = layer / 'RuntimeRoot'
        for d in dirs:
            (root / d).mkdir(parents=True, exist_ok=True)
        for p, b in files.items():
            (root / p).write_bytes(b)
        for p, tg in links.items():
            os.symlink(tg, root / p)
        manifest = S.load_manifest_mtimes(self.row)
        S.seal_fast(layer, self.row, manifest, self.bl)
        ex = t / 'ex'
        ex.mkdir()
        for n, b in tools.items():
            (ex / n).write_bytes(b)
        digest = S.sha_file(layer / 'receipt.json')
        S.runtime_tools(self.row, ex, {}, layer, digest)
        (self.a_cache / 'runtimes' / (self.key + '.setup.json')).write_text(json.dumps({'receipt_sha256': digest}))
        self.export = t / 'state.zst'

    def tearDown(self):
        S.BUILDS.clear()
        S.BUILDS.update(self.saved[0])
        S.STATUS.pop(self.key)
        S.SETUP_DATA = self.saved[1]
        for p in Path(self.t.name).rglob('*'):
            if p.is_dir() and not p.is_symlink():
                os.chmod(p, 0o755)
        self.t.cleanup()

    def args(self, cache, **kw):
        d = dict(key=self.key, build='23F77', arch='arm64', cache_dir=str(cache), jobs=2, min_free_gb=0.0, force=False, verbose=False,
                 base_layer_module=self.bl, export_state=None, import_state=None)
        d.update(kw)
        return argparse.Namespace(**d)

    def ui(self):
        return U.UI(json_out=True, out=io.StringIO(), err=io.StringIO())

    def do_export(self):
        return S.export_state(self.args(self.a_cache, export_state=str(self.export)), self.ui())

    def do_import(self, cache):
        S.LAB2_VERIFY.clear()
        prov = S.run_import(self.args(cache, import_state=str(self.export)), self.ui())
        S.LAB2_VERIFY['thread'].join()
        return prov

    def test_round_trip(self):
        res = self.do_export()
        self.assertEqual(res['header']['builder_build_version'], {'minos': 0xd0000, 'sdk': 0xe0000})
        b = Path(self.t.name) / 'b'
        prov = self.do_import(b)
        layer = b / 'runtimes' / self.key
        self.assertEqual(prov['pipeline'], 'import')
        self.assertTrue(prov['verification']['ok'])
        m, _ = S.base_layer_module(self.bl)
        m.verify(layer, prov['receipt_sha256'], deep=True)   # lab 2's own check, every byte
        self.assertEqual((layer / 'RuntimeRoot/usr/lib/big.bin').read_bytes(), self.files['usr/lib/big.bin'])
        self.assertEqual(os.readlink(layer / 'RuntimeRoot/usr/lib/link.dylib'), 'a.dylib')
        self.assertEqual(prov['runtime_tools']['files'], json.loads(
            (self.a_cache / 'runtimes' / (self.key + '.tools') / 'receipt.json').read_text())['files'])
        self.assertNotIn('error', S.LAB2_VERIFY['box'])

    def refused(self, mutate):
        self.do_export()
        raw = bytearray(subprocess.run(['zstd', '-q', '-d', '-c', str(self.export)], capture_output=True, check=True).stdout)
        raw = mutate(raw)
        self.export.write_bytes(subprocess.run(['zstd', '-q', '-c'], input=bytes(raw), capture_output=True, check=True).stdout)
        b = Path(self.t.name) / 'b'
        with self.assertRaises(S.SetupError) as cm:
            self.do_import(b)
        self.assertFalse((b / 'runtimes' / self.key).exists(), 'nothing is published after a refusal')
        self.assertFalse((b / 'runtimes' / ('.staging-' + self.key)).exists())
        return str(cm.exception)

    def test_flipped_byte(self):
        def flip(raw):
            i = raw.index(self.files['usr/lib/a.dylib'][:64]) + 100
            raw[i] ^= 1
            return raw
        self.assertIn('does not match the pinned manifest', self.refused(flip))

    def test_flipped_tool(self):
        def flip(raw):
            i = raw.rindex(b'/usr/lib/a.dylib\n')
            raw[i] ^= 1
            return raw
        # a bad tool is not a refusal of the layer: setup records it and launches run without the shared cache
        self.do_export()
        raw = bytearray(subprocess.run(['zstd', '-q', '-d', '-c', str(self.export)], capture_output=True, check=True).stdout)
        self.export.write_bytes(subprocess.run(['zstd', '-q', '-c'], input=bytes(flip(raw)), capture_output=True, check=True).stdout)
        prov = self.do_import(Path(self.t.name) / 'c')
        self.assertIn('the runtime tools differ from the ones this kit pins', prov['runtime_tools']['error'])

    def test_truncated(self):
        self.assertIn('export', self.refused(lambda raw: raw[:len(raw) // 2]))

    def test_trailing(self):
        self.assertIn('unexpected bytes', self.refused(lambda raw: raw + b'x'))

    def test_foreign_header(self):
        def foreign(raw):
            n = struct.unpack('>Q', raw[len(S.EXPORT_MAGIC):len(S.EXPORT_MAGIC) + 8])[0]
            h0 = len(S.EXPORT_MAGIC) + 8
            h = json.loads(raw[h0:h0 + n])
            h['manifest_sha256'] = '0' * 64
            hb = json.dumps(h, sort_keys=True).encode()
            return raw[:len(S.EXPORT_MAGIC)] + struct.pack('>Q', len(hb)) + hb + raw[h0 + n:]
        self.assertIn('not this kit', self.refused(foreign))

    def test_root_decompresses_an_export_as_the_extractor_account(self) -> None:
        # the installer's --import FILE: root's store build runs zstd over bytes anyone could have written
        pw = mock.Mock(pw_uid=4242, pw_gid=4343)
        with mock.patch.object(S.os, 'geteuid', return_value=0), mock.patch.object(S, 'extractor_account', return_value=pw):
            argv = S._unzstd('/usr/bin/zstd')
        self.assertEqual(argv, S.as_extractor(pw, ['/usr/bin/zstd', '-q', '-d', '-c']))
        self.assertEqual(argv[:6], ['/usr/bin/unshare', '--pid', '--net', '--fork', '--kill-child', '--'])
        self.assertIn('--reuid=4242', argv)
        self.assertIn('--no-new-privs', argv)
        # an account's own setup runs it as itself; the file is zstd's stdin either way (no path for it to open)
        self.assertEqual(S._unzstd('/usr/bin/zstd'), ['/usr/bin/zstd', '-q', '-d', '-c'])

    def test_the_import_runs_the_unzstd_argv_with_its_own_env_and_log(self) -> None:
        # SEC-3154 F1/F2: root's build must run what _unzstd gives (the extractor drop), never zstd itself, with EXTRACT_ENV and
        # zstd's words in a file of their own; a stand-in prefix that changes nothing shows run_import takes the argv as given
        self.do_export()
        seen = []
        real_popen = subprocess.Popen

        def spy(argv: list[str], *a: Any, **k: Any) -> subprocess.Popen:  # noqa: ANN401
            seen.append((list(argv), k.get('env'), k.get('stderr')))
            return real_popen(argv, *a, **k)
        with mock.patch.object(S, '_unzstd', side_effect=lambda z: ['/usr/bin/env', '--', z, '-q', '-d', '-c']), \
                mock.patch.object(S.subprocess, 'Popen', side_effect=spy):
            self.do_import(Path(self.t.name) / 'b')
        argv, env, err = next(x for x in seen if '-d' in x[0])
        self.assertEqual(argv[:2], ['/usr/bin/env', '--'])
        self.assertEqual(env, {'PATH': '/usr/bin:/bin', 'LANG': 'C.UTF-8'})   # its value: never root's own env
        self.assertIsNotNone(err)   # None would be the caller's own stderr: the admin's terminal

    def test_an_export_that_is_a_link_or_no_file_is_refused_before_zstd(self) -> None:
        # SEC-3154 F3: opened as the file itself (no link at its end), and a FIFO is refused without waiting for a writer
        self.do_export()
        link = Path(self.t.name) / 'link.zst'
        link.symlink_to(self.export)
        fifo = Path(self.t.name) / 'fifo.zst'
        os.mkfifo(fifo)
        def waited(*_: object) -> None:
            raise TimeoutError('the export open waited for a writer')
        old = signal.signal(signal.SIGALRM, waited)
        self.addCleanup(signal.signal, signal.SIGALRM, old)
        for path, said in ((link, 'is a link'), (fifo, 'is not a file'), (Path(self.t.name) / 'none.zst', 'no export file')):
            signal.alarm(10)
            try:
                with self.assertRaises(S.SetupError) as cm, mock.patch.object(S.subprocess, 'Popen') as popen:
                    S.run_import(self.args(Path(self.t.name) / 'b', import_state=str(path)), self.ui())
            finally:
                signal.alarm(0)
            self.assertIn(said, str(cm.exception))
            popen.assert_not_called()

    def test_zstds_words_come_back_printable_and_capped(self) -> None:
        # SEC-3154 G2: a failed zstd's first 400 bytes are repeated, with every control character (C0, DEL, C1) as '?': an
        # export cannot write an escape sequence onto the admin's terminal through the error
        self.do_export()
        payload = r"printf '\033]0;PWNED\007\302\23331m' >&2; head -c 1000 /dev/zero | tr '\0' x >&2; exit 1"
        with mock.patch.object(S, '_unzstd', side_effect=lambda z: ['/bin/sh', '-c', f'"$0" -q -d -c && {{ {payload}; }}', z]), \
                self.assertRaises(S.SetupError) as cm:
            self.do_import(Path(self.t.name) / 'b')
        said = str(cm.exception).split(' (zstd: ', 1)[1][:-1]
        self.assertTrue(said.startswith('?]0;PWNED??31m'), said[:40])
        self.assertFalse(any(not c.isprintable() for c in str(cm.exception)))
        self.assertLessEqual(len(said), 400)

    def in_a_terminal(self, run: Callable[[str], None]) -> tuple[dict, dict]:
        """(what PROBE saw, the terminal's own session) after RUN(probe file) in a child that owns a pty as its terminal"""
        seen, own = Path(self.t.name) / 'probe.json', Path(self.t.name) / 'own.json'
        pid, fd = pty.fork()
        if pid == 0:   # the session leader of a new terminal, as an admin running the installer is
            try:
                own.write_text(json.dumps({'sid': os.getsid(0), 'pgrp': os.getpgrp()}))
                run(str(seen))
            finally:
                os._exit(0)
        while True:
            try:
                if not os.read(fd, 4096):
                    break
            except OSError:
                break
        os.waitpid(pid, 0)
        os.close(fd)
        return json.loads(seen.read_text()), json.loads(own.read_text())

    def test_the_extractor_has_no_terminal_and_no_place_in_the_installers_group(self) -> None:
        # SEC-3154 G1: a program over anyone's bytes in a session of its own, so /dev/tty is ENXIO and the admin's keys never
        # reach it; zstd in the import and 7-Zip's run_capped both
        self.do_export()
        probe = [sys.executable, '-I', '-c', PROBE]

        def zstd(out: str) -> None:
            with mock.patch.object(S, '_unzstd', side_effect=lambda z: ['/bin/sh', '-c', '"$1" "$2" "$3" "$4" "$5"; exec "$0" -q -d -c',
                                                                       z, *probe, out]):
                self.do_import(Path(self.t.name) / 'b')

        def seven_zip(out: str) -> None:
            S.run_capped([*probe, out], Path(self.t.name) / 'log', S.EXTRACT_ENV)
        for run in (zstd, seven_zip):
            seen, own = self.in_a_terminal(run)
            self.assertEqual(seen['tty_errno'], errno.ENXIO, run.__name__)
            self.assertNotEqual(seen['sid'], own['sid'], run.__name__)
            self.assertNotEqual(seen['pgrp'], own['pgrp'], run.__name__)

    def test_only_an_account_whose_state_is_the_store_is_sent_to_the_installer(self) -> None:
        # SEC-3154 F2: root's own store build (euid 0) and a setup with a state of its own (a dev tree, a test) set up here
        def command(uid: int, state: str) -> str | None:
            with mock.patch.dict(os.environ, {'FROSTLINE_HOME': '/opt/frostline-kits/k', 'FROSTLINE_STATE': state}), \
                    mock.patch.object(S.os, 'geteuid', return_value=uid):
                return S.installer_command()
        self.assertEqual(command(1000, '/var/lib/frostline'), 'sudo bash /opt/frostline-kits/k/install/install.sh --yes')
        self.assertIsNone(command(0, '/var/lib/frostline'))
        self.assertIsNone(command(1000, self.t.name))

    def run_main(self, cache: Path, *argv: str, home: str = '/opt/frostline-kits/k', state: str | None = None) -> tuple[int, str]:
        out, err = io.StringIO(), io.StringIO()
        env = {'FROSTLINE_HOME': home, **({'FROSTLINE_STATE': state} if state else {})}
        with mock.patch.dict(os.environ, env), contextlib.redirect_stdout(out), \
                contextlib.redirect_stderr(err):
            rc = S.main([*argv, '--key', self.key, '--cache-dir', str(cache), '--json'])
        return rc, out.getvalue() + err.getvalue()

    def test_an_accounts_setup_on_an_installed_box_names_the_installer_and_writes_nothing(self) -> None:
        # free-ci 12-14: an account's import on an installed box made a copy of its own that the store build never read, and
        # the installer downloaded the runtime again; with a store, it failed on the read-only folder with a traceback
        self.do_export()
        b = Path(self.t.name) / 'b'
        for argv in (['--import', str(self.export)], ['--import-from', str(self.export)], []):
            # the account's state is the store, bound read-only in its namespace; the runtime is the one every install has
            with mock.patch.object(S, 'DEFAULT_KEY', self.key):
                rc, said = self.run_main(b, *argv, state='/var/lib/frostline')
            self.assertEqual(rc, 2, said)
            self.assertIn('on this installed box the iOS runtime is set up by root', said)
            self.assertIn('sudo bash /opt/frostline-kits/k/install/install.sh --yes --import FILE', said)
            self.assertIn('On this installed box, the installer sets up the iOS runtime.', said)
            self.assertNotIn("That export file can't be used here.", said)
            self.assertFalse((b / 'runtimes').exists() and any((b / 'runtimes').iterdir()), argv)

    def test_an_import_onto_a_set_up_runtime_is_already_set_up(self) -> None:
        # an update's installer passes its --import again: the store already has the runtime, as with --import-from
        self.do_export()
        with mock.patch.object(S, 'already_set_up', side_effect=SystemExit('already')) as already, \
                mock.patch.object(S, 'run_import') as run_import:
            with self.assertRaises(SystemExit):
                self.run_main(self.a_cache, '--import', str(self.export), home='')
        already.assert_called_once()
        run_import.assert_not_called()

    def test_a_runtime_in_apples_folders_is_found_exported_and_not_replaced(self) -> None:
        # a runtime whose libraries exist only in Apple's cache lies deeper (S.layer_dir); looked for in the plain folder it would
        # be fetched again (9 GB) at every setup
        folder = f'{self.key}.simruntime/Contents/Resources'
        self.enterContext(mock.patch.dict(S.LAYERS, {self.key: folder}))
        plain, layer = self.a_cache / 'runtimes' / self.key, self.a_cache / 'runtimes' / folder
        layer.parent.mkdir(parents=True)
        for suffix in ('', '.tools'):
            old = Path(f'{plain}{suffix}')
            old.chmod(0o755)
            old.rename(f'{layer}{suffix}')
        self.do_export()
        b = Path(self.t.name) / 'b'
        self.do_import(b)
        self.assertEqual((b / 'runtimes' / folder / 'RuntimeRoot/etc/x.txt').read_bytes(), b'hello\n')
        self.assertFalse((b / 'runtimes' / self.key).exists())
        with self.assertRaisesRegex(S.SetupError, 'already set up here'):
            self.do_import(b)
        with mock.patch.object(S, 'already_set_up', side_effect=SystemExit('already')) as already, \
                mock.patch.object(S, 'run_import') as run_import, mock.patch.object(S, 'run_setup') as run_setup:
            for argv in ([], ['--import', str(self.export)]):
                with self.assertRaises(SystemExit):
                    self.run_main(b, *argv, home='')
        self.assertEqual(already.call_count, 2)
        run_import.assert_not_called()
        run_setup.assert_not_called()


if __name__ == '__main__':
    unittest.main()
