"""lab 5 r27 (root's fix list, the port mapping): the device-facing port equals Metro's port on BOTH launch paths.

Path 1, the fixture setup: the runner starts the per-run front with `FRONT_DEVICE_HOSTS`; the front binds the first free
loopback alias AT THE UPSTREAM PORT (Metro's port), writes `HOST:UPSTREAM` to `FRONT_DEVICE_FILE`, and takes that host
as its public host - so the prime's Host and the device's Host are the same authority and Metro's URLs already name it.
The fixture passes the authority as ordered app arguments and uses it for the precheck.
Path 2 passes the forward address unchanged, without starting the front."""
import os
import json
import socket
import subprocess
import sys
import tempfile

import time
import unittest
from pathlib import Path

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.join(HERE, '..')
REPO = Path(__file__).resolve().parents[4]
sys.path.insert(0, HERE)
from test_metro_manifest_r25 import DEV, DEVICE_EXTRAS, FakeMetro, free_port  # noqa: E402


def device_headers(extra=None):
    h = dict(DEV)
    h.update(DEVICE_EXTRAS)
    h.update(extra or {})
    return h


def raw_request(host, port, headers, path=b'/'):
    """one raw GET to an explicit authority (the device dials HOST:PORT, not 127.0.0.1:mgmt)"""
    c = socket.create_connection((host, port), timeout=15)
    lines = [b'GET ' + path + b' HTTP/1.1', b'Host: %s:%d' % (host.encode(), port)]
    for k, v in headers.items():
        lines.append(b'%s: %s' % (k.encode(), v.encode()))
    c.sendall(b'\r\n'.join(lines) + b'\r\nConnection: close\r\n\r\n')
    data = b''
    while True:
        d = c.recv(65536)
        if not d:
            break
        data += d
    c.close()
    head, _, body = data.partition(b'\r\n\r\n')
    return head, body


class FrontDeviceFacing(unittest.TestCase):
    """path 1's front, started the way run.sh starts it"""

    def start_like_run_sh(self, upstream_port):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        mgmt = free_port()
        self.device_file = os.path.join(self.tmp.name, 'metro-front.device')
        self.ready = os.path.join(self.tmp.name, 'ready.json')
        env = dict(os.environ, FROSTLINE_STATE=self.tmp.name, FRONT_DEVICE_FILE=self.device_file,
                   FRONT_DEVICE_HOSTS='127.0.0.71 127.0.0.72', FRONT_READY_FILE=self.ready)
        self.p = subprocess.Popen([sys.executable, '-B', os.path.join(TOOLS, '..', 'harness', 'metro-ws-front.py'), str(mgmt),
                                   '127.0.0.1:%d' % upstream_port, os.path.join(self.tmp.name, 'front.log'), '60'],
                                  env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.addCleanup(lambda: (self.p.kill(), self.p.wait()))
        # The management port listens before the front binds the device-facing address and writes metro-front.device (run.sh waits
        # for that file too), so a connect is not "started": the file is. (FileNotFoundError on a busy box.)
        end = time.time() + 60
        while time.time() < end:
            try:
                socket.create_connection(('127.0.0.1', mgmt), timeout=1).close()
                if os.path.exists(self.device_file):
                    break
            except OSError:
                pass
            time.sleep(0.05)
        else:
            self.fail('the front did not start')
        return mgmt

    def test_the_device_facing_authority_is_metros_port_and_the_prime_is_replayed(self):
        m = FakeMetro()
        mgmt = self.start_like_run_sh(m.port)
        # what run.sh reads and passes to launch.py as --metro-front-addr
        host, _, port = open(self.device_file).read().strip().partition(':')
        self.assertEqual((host, int(port)), ('127.0.0.71', m.port))
        end = time.time() + 10
        while time.time() < end:
            try:
                if open(self.ready).read().find('"ready"') >= 0:
                    break
            except OSError:
                pass
            time.sleep(0.05)
        self.assertIn('"ready"', open(self.ready).read())
        # the device's request: exactly the authority the launcher is given, served from the hold byte-for-byte
        head, body = raw_request(host, m.port, device_headers())
        self.assertIn(b'200', head)
        self.assertEqual(body, m.sent_bodies[0])                    # the prime's upstream bytes
        # the management listener (the CLI's window into the front) still answers
        with socket.create_connection(('127.0.0.1', mgmt), timeout=5) as c:
            c.sendall(b'GET /__frostline/ready HTTP/1.1\r\nHost: x\r\nConnection: close\r\n\r\n')
            data = b''
            while True:
                d = c.recv(65536)
                if not d:
                    break
                data += d
        self.assertIn(b'"state": "ready"', data)

    def test_the_second_alias_is_used_when_the_first_is_taken(self):
        m = FakeMetro()
        block = socket.socket()
        block.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            block.bind(('127.0.0.71', m.port))                     # hold the first alias at the port the front wants
            block.listen(1)
        except OSError:
            self.skipTest('127.0.0.71:%d is taken by the environment' % m.port)
        self.addCleanup(block.close)
        self.start_like_run_sh(m.port)
        host, _, port = open(self.device_file).read().strip().partition(':')
        self.assertEqual((host, int(port)), ('127.0.0.72', m.port))  # the first alias was taken

    def test_a_mismatched_front_start_writes_ready_failed_and_stays_failed(self):
        """r27 read fix (A1): FRONT_PUBLIC_HOST with no device-facing alias and a listen port that is not Metro's is
        the laptop one-call loop's shape today: ready must be failed, naming the integration patch, and the later
        prime must not overwrite it."""
        m = FakeMetro()
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        mgmt = free_port()
        while mgmt == m.port:
            mgmt = free_port()
        self.ready = os.path.join(self.tmp.name, 'ready.json')
        env = dict(os.environ, FROSTLINE_STATE=self.tmp.name, FRONT_READY_FILE=self.ready,
                   FRONT_PUBLIC_HOST='127.0.0.9', FRONT_PORT_FILE=os.path.join(self.tmp.name, 'port'))
        p = subprocess.Popen([sys.executable, '-B', os.path.join(TOOLS, '..', 'harness', 'metro-ws-front.py'), str(mgmt),
                              '127.0.0.1:%d' % m.port, os.path.join(self.tmp.name, 'front.log'), '60'],
                             env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.addCleanup(lambda: (p.kill(), p.wait()))
        end = time.time() + 10
        while time.time() < end:
            try:
                if json.load(open(self.ready))['state'] == 'failed':
                    break
            except Exception:
                pass
            time.sleep(0.05)
        rec = json.load(open(self.ready))
        self.assertEqual(rec['state'], 'failed')
        self.assertIn("must equal Metro's port", rec['detail'])
        self.assertIn('FRONT_DEVICE_PORT', rec['detail'])
        self.assertIn('not declared', rec['detail'])
        before = rec['detail']
        m.stop()                                                 # #906: the prime now FAILS; its `failed` must not replace
        time.sleep(3.0)                                          # the refusal's reason (it used to)
        rec = json.load(open(self.ready))
        self.assertEqual(rec['state'], 'failed')
        self.assertEqual(rec['detail'], before)                  # the refusal's reason, byte for byte

    def test_a_declared_equal_device_port_is_not_refused(self):
        """r27 read fix (A1): the integration patch declares FRONT_DEVICE_PORT = Metro's port (the forward maps the
        device's port to the front's own): this is the laptop one-call loop's integrated shape and must NOT be refused."""
        m = FakeMetro()
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        mgmt = free_port()
        while mgmt == m.port:
            mgmt = free_port()
        self.ready = os.path.join(self.tmp.name, 'ready.json')
        env = dict(os.environ, FROSTLINE_STATE=self.tmp.name, FRONT_READY_FILE=self.ready,
                   FRONT_PUBLIC_HOST='127.0.0.9', FRONT_DEVICE_PORT=str(m.port),
                   FRONT_PORT_FILE=os.path.join(self.tmp.name, 'port'))
        p = subprocess.Popen([sys.executable, '-B', os.path.join(TOOLS, '..', 'harness', 'metro-ws-front.py'), str(mgmt),
                              '127.0.0.1:%d' % m.port, os.path.join(self.tmp.name, 'front.log'), '60'],
                             env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.addCleanup(lambda: (p.kill(), p.wait()))
        end = time.time() + 10
        while time.time() < end:
            try:
                if json.load(open(self.ready))['state'] == 'ready':
                    break
            except Exception:
                pass
            time.sleep(0.05)
        self.assertEqual(json.load(open(self.ready))['state'], 'ready')

    def test_a_declared_mismatched_device_port_is_refused(self):
        """r27 read fix (A1): a declared device port that is not Metro's is refused too, and says so"""
        m = FakeMetro()
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        mgmt = free_port()
        while mgmt == m.port:
            mgmt = free_port()
        self.ready = os.path.join(self.tmp.name, 'ready.json')
        env = dict(os.environ, FROSTLINE_STATE=self.tmp.name, FRONT_READY_FILE=self.ready,
                   FRONT_PUBLIC_HOST='127.0.0.9', FRONT_DEVICE_PORT=str(m.port + 1),
                   FRONT_PORT_FILE=os.path.join(self.tmp.name, 'port'))
        p = subprocess.Popen([sys.executable, '-B', os.path.join(TOOLS, '..', 'harness', 'metro-ws-front.py'), str(mgmt),
                              '127.0.0.1:%d' % m.port, os.path.join(self.tmp.name, 'front.log'), '60'],
                             env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.addCleanup(lambda: (p.kill(), p.wait()))
        end = time.time() + 10
        while time.time() < end:
            try:
                if json.load(open(self.ready))['state'] == 'failed':
                    break
            except Exception:
                pass
            time.sleep(0.05)
        rec = json.load(open(self.ready))
        self.assertEqual(rec['state'], 'failed')
        self.assertIn('declared as %d' % (m.port + 1), rec['detail'])

    def test_a_non_local_alias_reports_its_own_errno(self):
        """#906: 'already taken' was wrong for anything but EADDRINUSE - the message carries the errno now"""
        m = FakeMetro()
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        mgmt = free_port()
        log = os.path.join(self.tmp.name, 'front.log')
        env = dict(os.environ, FROSTLINE_STATE=self.tmp.name,
                   FRONT_READY_FILE=os.path.join(self.tmp.name, 'ready.json'),
                   FRONT_DEVICE_FILE=os.path.join(self.tmp.name, 'device'),
                   FRONT_DEVICE_HOSTS='10.255.255.1')             # not a local address: EADDRNOTAVAIL
        p = subprocess.Popen([sys.executable, '-B', os.path.join(TOOLS, '..', 'harness', 'metro-ws-front.py'), str(mgmt),
                              '127.0.0.1:%d' % m.port, log, '60'], env=env,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.addCleanup(lambda: (p.kill(), p.wait()))
        self.assertEqual(p.wait(timeout=10), 8)
        text = open(log).read()
        self.assertIn('failed to bind', text)
        self.assertIn('EADDRNOTAVAIL', text)
        self.assertIn('10.255.255.1', text)

    def test_all_aliases_taken_says_which_and_what_to_do(self):
        """r27 read fix (A2): the front's own reason (the runner tails it into the launch log) names the aliases, the
        port and what to do."""
        m = FakeMetro()
        blocks = []
        for host in ('127.0.0.71', '127.0.0.72'):
            b = socket.socket()
            b.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                b.bind((host, m.port))
                b.listen(1)
            except OSError:
                self.skipTest('%s:%d is taken by the environment' % (host, m.port))
            blocks.append(b)
        self.addCleanup(lambda: [b.close() for b in blocks])
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        mgmt = free_port()
        log = os.path.join(self.tmp.name, 'front.log')
        env = dict(os.environ, FROSTLINE_STATE=self.tmp.name,
                   FRONT_READY_FILE=os.path.join(self.tmp.name, 'ready.json'),
                   FRONT_DEVICE_FILE=os.path.join(self.tmp.name, 'device'),
                   FRONT_DEVICE_HOSTS='127.0.0.71 127.0.0.72')
        p = subprocess.Popen([sys.executable, '-B', os.path.join(TOOLS, '..', 'harness', 'metro-ws-front.py'), str(mgmt),
                              '127.0.0.1:%d' % m.port, log, '60'], env=env,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.addCleanup(lambda: (p.kill(), p.wait()))
        self.assertEqual(p.wait(timeout=10), 8)                  # the device-facing bind is refused
        text = open(log).read()
        self.assertIn('failed to bind', text)                    # #906: the errno, not a generic "already taken"
        self.assertIn('EADDRINUSE', text)
        self.assertIn('127.0.0.71', text)
        self.assertIn(str(m.port), text)
        self.assertIn('FRONT_DEVICE_HOSTS', text)

    def test_a_wildcard_listener_blocks_every_alias_and_says_so(self):
        """r27 read fix (A2): a listener on ALL interfaces at Metro's port blocks every loopback alias by Linux bind
        rules; the message must say that and what to do instead."""
        wild = socket.socket()
        try:
            wild.bind(('0.0.0.0', free_port()))
            wild.listen(1)
        except OSError:
            self.skipTest('cannot bind a wildcard listener')
        self.addCleanup(wild.close)
        port = wild.getsockname()[1]
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        mgmt = free_port()
        log = os.path.join(self.tmp.name, 'front.log')
        env = dict(os.environ, FROSTLINE_STATE=self.tmp.name,
                   FRONT_READY_FILE=os.path.join(self.tmp.name, 'ready.json'),
                   FRONT_DEVICE_FILE=os.path.join(self.tmp.name, 'device'),
                   FRONT_DEVICE_HOSTS='127.0.0.71 127.0.0.72')
        p = subprocess.Popen([sys.executable, '-B', os.path.join(TOOLS, '..', 'harness', 'metro-ws-front.py'), str(mgmt),
                              '127.0.0.1:%d' % port, log, '60'], env=env,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.addCleanup(lambda: (p.kill(), p.wait()))
        self.assertEqual(p.wait(timeout=10), 8)
        text = open(log).read()
        self.assertIn('ALL interfaces', text)
        self.assertIn('--host localhost', text)
        self.assertIn(str(port), text)


class RunnerContract(unittest.TestCase):
    support = REPO / 'canon/stack/harness/dev-launch-support.sh'

    def test_the_front_uses_the_device_facing_listener(self):
        text = self.support.read_text()
        self.assertIn('FRONT_DEVICE_HOSTS=', text)
        self.assertIn('FRONT_DEVICE_FILE="$RUN/metro-front.device"', text)
        self.assertIn('append_packager_arguments "$DEVICE_AUTH"', text)
        self.assertIn('http://$DEVICE_AUTH/', text)


if __name__ == '__main__':
    unittest.main()
