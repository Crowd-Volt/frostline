"""Security review of the goru stack, findings 1, 2 and 6: the warm worker's endpoint, identity and containment.

The classes marked `requires a built frostline-goru worker` run the real worker (FROSTLINE_TEST_GORU=1 with the executable
and its .sha256 pin next to frostline_run.py); the rest need no worker."""
import contextlib
import hashlib
import json
import os
from pathlib import Path
import socket
import struct
import subprocess
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

import frostline_run as run

TOOLS = Path(run.__file__).parent


def short_tmp(prefix):
    """A private scratch folder with a short path: Unix socket paths are limited to 107 bytes, and a check's TMPDIR is deep."""
    root = tempfile.mkdtemp(prefix=prefix, dir='/dev/shm' if os.path.isdir('/dev/shm') else None)
    os.chmod(root, 0o700)
    return root


def ok_cli(argv, _run_id):
    return {'ok': True, 'nodes': [], 'truncated': False}


class PrivateEndpoint(unittest.TestCase):
    def setUp(self):
        self.root = Path(short_tmp('fl-gc-'))
        self.addCleanup(lambda: subprocess.run(['rm', '-rf', '--', str(self.root)], check=False))
        os.chmod(self.root, 0o700)

    def test_a_folder_others_can_enter_or_write_is_refused(self):
        folder = self.root / 'goru'
        folder.mkdir(mode=0o700)
        self.assertEqual(run._private_dir(folder), folder.resolve())
        os.chmod(folder, 0o750)
        with self.assertRaisesRegex(OSError, 'private'):
            run._private_dir(folder)
        os.chmod(folder, 0o700)
        os.chmod(self.root, 0o777)
        with self.assertRaisesRegex(OSError, 'writable by other accounts'):
            run._private_dir(folder)

    def test_a_record_others_can_read_or_a_symlinked_record_is_ignored(self):
        record = {'pid': 1, 'start': 2, 'digest': 'd', 'unit': 'goru-0123456789ab', 'key': b'k' * 32}
        run._write_goru_record(self.root, record)
        self.assertEqual(run._read_goru_record(self.root)['key'], b'k' * 32)
        os.chmod(self.root / run.GORU_RECORD, 0o644)
        self.assertIsNone(run._read_goru_record(self.root))
        os.chmod(self.root / run.GORU_RECORD, 0o600)
        os.rename(self.root / run.GORU_RECORD, self.root / 'elsewhere')
        os.symlink(self.root / 'elsewhere', self.root / run.GORU_RECORD)
        self.assertIsNone(run._read_goru_record(self.root))

    def test_an_impostor_listener_gets_nothing(self):
        """A listener planted at the endpoint before the worker (or after it): the launcher refuses it by SO_PEERCRED before
        it sends a byte, so no broker descriptor and no script ever reach it."""
        sleeper = subprocess.Popen(['sleep', '30'])
        self.addCleanup(sleeper.wait)
        self.addCleanup(sleeper.kill)
        record = {'pid': sleeper.pid, 'start': run._proc_start(sleeper.pid), 'digest': 'd', 'unit': 'goru-0123456789ab',
                  'key': os.urandom(32)}
        path = self.root / run.GORU_SOCKET
        impostor = socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        self.addCleanup(impostor.close)
        impostor.bind(str(path))
        impostor.listen(1)
        received = []

        def serve():
            conn, _ = impostor.accept()
            with conn, contextlib.suppress(OSError):
                conn.sendall(b'FLG1' + os.urandom(32))   # pretend to be the worker
                conn.settimeout(2)
                with contextlib.suppress(OSError):
                    received.append(conn.recvmsg(4096, socket.CMSG_SPACE(64)))

        server = threading.Thread(target=serve)
        server.start()
        with self.assertRaisesRegex(OSError, 'not the recorded worker'):
            run._goru_handshake(path, record, time.monotonic() + 5)
        server.join(5)
        self.assertTrue(all(data == b'' and not ancillary for data, ancillary, _flags, _addr in received), received)

    def test_a_peer_that_cannot_prove_the_key_is_refused(self):
        """Even the recorded process (here: this test) must prove the key before the launcher hands over the connection."""
        record = {'pid': os.getpid(), 'start': run._proc_start(os.getpid()), 'digest': 'd', 'unit': 'goru-0123456789ab',
                  'key': os.urandom(32)}
        path = self.root / run.GORU_SOCKET
        listener = socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        self.addCleanup(listener.close)
        listener.bind(str(path))
        listener.listen(1)

        def serve():
            conn, _ = listener.accept()
            with conn:
                conn.sendall(b'FLG1' + os.urandom(32))
                conn.recv(128)
                conn.sendall(os.urandom(32))   # a wrong server proof

        server = threading.Thread(target=serve)
        server.start()
        with self.assertRaisesRegex(OSError, 'did not authenticate'):
            run._goru_handshake(path, record, time.monotonic() + 5)
        server.join(5)


def _worker():
    """FROSTLINE_TEST_GORU: the built worker (its .sha256 pin beside it), as test_run_js_reducers takes it"""
    given = os.environ.get('FROSTLINE_TEST_GORU') or ''
    binary = Path(given) if os.sep in given else TOOLS / 'frostline-goru'
    return binary if binary.is_file() and Path(str(binary) + '.sha256').exists() else None


@unittest.skipUnless(os.getenv('FROSTLINE_TEST_GORU') and _worker(), 'requires a built frostline-goru worker')
class ContainedWorker(unittest.TestCase):
    def setUp(self):
        self.state = short_tmp('fl-gw-')
        self.addCleanup(lambda: subprocess.run(['rm', '-rf', '--', self.state], check=False))
        patcher = patch.dict(os.environ, {'XDG_STATE_HOME': self.state})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(lambda: run.retire_goru(run.goru_dir(), run._read_goru_record(run.goru_dir())))

    def js(self, script, timeout=10, cli=ok_cli, **options):
        return run.run_script(script, cli, engine='goru', device='fake', journal=False, timeout=timeout,
                              goru_bin=str(_worker()), **options)

    def record(self):
        return run._read_goru_record(run.goru_dir())

    def test_the_worker_is_contained_and_holds_nothing_else(self):
        out = self.js('console.log(JSON.stringify(call("look", {})))')
        self.assertTrue(out['ok'], out)
        pid = self.record()['pid']
        status = dict(line.split(':', 1) for line in Path('/proc/%d/status' % pid).read_text().splitlines() if ':' in line)
        self.assertEqual((status['NoNewPrivs'].strip(), status['Seccomp'].strip()), ('1', '2'))
        self.assertEqual(Path('/proc/%d/environ' % pid).read_bytes().split(b'\0')[:-1],
                         [item.encode() for item in run.GORU_ENV])
        targets = sorted(os.readlink('/proc/%d/fd/%s' % (pid, fd)) for fd in os.listdir('/proc/%d/fd' % pid))
        others = [t for t in targets if t != '/dev/null' and not t.startswith(('socket:', 'anon_inode:'))]
        self.assertEqual(others, [], targets)
        self.assertEqual(sum(t.startswith('socket:') for t in targets), 1, targets)   # the listener only, between runs

    def test_an_impostor_client_first_does_not_stop_the_member(self):
        self.assertTrue(self.js('console.log(1)')['ok'])
        pid = self.record()['pid']
        path = run.goru_dir() / run.GORU_SOCKET
        reader, writer = os.pipe()
        self.addCleanup(os.close, writer)
        with socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET) as impostor:
            impostor.connect(str(path))
            impostor.settimeout(3)
            hello = impostor.recv(64)
            self.assertEqual(hello[:4], b'FLG1')
            # no key: a forged answer and a descriptor in the same message
            with contextlib.suppress(OSError):
                impostor.sendmsg([os.urandom(64)], [(socket.SOL_SOCKET, socket.SCM_RIGHTS, struct.pack('i', reader))])
            with contextlib.suppress(OSError):
                self.assertEqual(impostor.recv(64), b'')   # refused: closed without a proof
        os.close(reader)
        time.sleep(0.1)
        with self.assertRaises(BrokenPipeError):   # the worker closed the descriptor it was sent
            os.write(writer, b'x')
        out = self.js('console.log(2)')
        self.assertTrue(out['ok'], out)
        self.assertEqual(self.record()['pid'], pid)   # the same worker serves the member afterwards

    def test_a_different_build_is_retired_not_reused(self):
        self.assertTrue(self.js('console.log(1)')['ok'])
        first = self.record()
        run._write_goru_record(run.goru_dir(), dict(first, digest='0' * 64))
        self.assertTrue(self.js('console.log(2)')['ok'])
        self.assertNotEqual(self.record()['pid'], first['pid'])
        time.sleep(0.2)
        self.assertIsNone(run._proc_start(first['pid']))

    def test_an_uncertain_run_retires_the_worker(self):
        self.assertTrue(self.js('console.log(1)')['ok'])
        pid = self.record()['pid']
        out = self.js('while (true) {}', timeout=1)
        self.assertEqual(out['error'], 'timeout', out)
        time.sleep(0.3)
        self.assertIsNone(run._proc_start(pid))
        self.assertIsNone(self.record())

    def test_a_bridge_failure_fails_the_run(self):
        """The guest catches the failed exchange; the run still fails (finding 6)."""
        def cli(argv, _run_id):
            return {'ok': True, 'blob': 'x' * (run.MAX_REPLY_BYTES + 10)}   # a reply the broker refuses to send

        out = self.js('try { call("look", {}) } catch (e) {} try { call("look", {}) } catch (e) {} console.log("done")', cli=cli)
        self.assertFalse(out['ok'], out)

    def test_a_refused_call_fails_the_run_with_no_broker_call(self):
        out = self.js('try { call("svc_up", {}) } catch (e) {} console.log("continued")')
        self.assertEqual((out['ok'], out['error'], out['calls']), (False, 'bridge-error', 0), out)

    def test_typescript_is_stripped_inside_the_contained_worker(self):
        """Finding 3: the transform runs in the contained worker; no transformer process is started."""
        out = self.js('const n: number = 6 * 7;\nconsole.log(n)', lang='ts')
        self.assertEqual((out['ok'], out['stdout'].strip()), (True, '42'), out)
        pid = self.record()['pid']
        children = ''.join(Path(task, 'children').read_text() for task in Path('/proc/%d/task' % pid).iterdir())
        self.assertEqual(children.split(), [])
        out = self.js('const n: = 1', lang='ts')
        self.assertEqual(out['error'], 'script-error', out)
        self.assertEqual(self.record()['pid'], pid)   # a syntax error is an ordinary failed run

    def test_guest_has_no_file_env_exec_or_network(self):
        out = self.js('console.log(JSON.stringify([typeof std.open, typeof std.getenv, typeof os, typeof fetch,'
                      ' typeof require, typeof process, typeof eval]))')
        self.assertTrue(out['ok'], out)
        self.assertEqual(json.loads(out['stdout']), ['undefined'] * 7)
        out = self.js('import("qjs:os").then(m => console.log(typeof m.exec))')
        self.assertFalse(out['ok'])
        self.assertIn('import is not available', out['message'])


class FailClosed(unittest.TestCase):
    """A worker that cannot contain itself refuses the run: no unconfined fallback."""

    def test_a_worker_reporting_failed_containment_refuses_the_run(self):
        if not run.scope_probe()['ok']:
            self.skipTest('needs a systemd user scope')
        root = short_tmp('fl-gf-')
        self.addCleanup(lambda: subprocess.run(['rm', '-rf', '--', root], check=False))
        if True:
            worker = Path(root) / 'frostline-goru'
            worker.write_text('#!/bin/sh\nprintf \'ERR containment: Landlock is unavailable\' > /proc/self/fd/$4\nexit 2\n')
            worker.chmod(0o755)
            Path(root, 'frostline-goru.sha256').write_text(hashlib.sha256(worker.read_bytes()).hexdigest())
            with patch.dict(os.environ, {'XDG_STATE_HOME': root}):
                out = run.run_script('console.log(1)', ok_cli, engine='goru', device='fake', journal=False, timeout=10,
                                     goru_bin=str(worker))
                self.assertEqual(out['error'], 'sandbox-unavailable', out)
                self.assertIn('Landlock is unavailable', out['message'])
                self.assertIsNone(run._read_goru_record(run.goru_dir()))

    def test_an_old_landlock_kernel_is_refused_with_the_requirement(self):
        """goru re-review finding 1: the worker's own refusal (sandbox.go landlockABI) reaches the caller whole"""
        if not run.scope_probe()['ok']:
            self.skipTest('needs a systemd user scope')
        root = short_tmp('fl-ga-')
        self.addCleanup(lambda: subprocess.run(['rm', '-rf', '--', root], check=False))
        msg = ('containment: this kernel has Landlock ABI 2; the goru engine needs ABI 4 (Linux 6.7 or newer) to restrict '
               'truncation and TCP')
        worker = Path(root) / 'frostline-goru'
        worker.write_text("#!/bin/sh\nprintf 'ERR %s' > /proc/self/fd/$4\nexit 2\n" % msg)
        worker.chmod(0o755)
        Path(root, 'frostline-goru.sha256').write_text(hashlib.sha256(worker.read_bytes()).hexdigest())
        with patch.dict(os.environ, {'XDG_STATE_HOME': root}):
            out = run.run_script('console.log(1)', ok_cli, engine='goru', device='fake', journal=False, timeout=10,
                                 goru_bin=str(worker))
        self.assertEqual(out['error'], 'sandbox-unavailable', out)
        self.assertIn(msg, out['message'])
        self.assertIn('no unconfined fallback', out['message'])


if __name__ == '__main__':
    unittest.main()
