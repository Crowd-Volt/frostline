"""lab 5 r28: the Metro front asks its upstream with Connection: close.

Before: a request through the front went upstream exactly as the client sent it; a client that keeps the connection
alive (the Expo dev launcher's requests do) then waited for Metro's keep-alive to run out - canon MEASURED /status
6.03 s, HEAD / 6.09 s, GET / 6.06 s including the front's hop - and the dev launcher gives up on a server that slow,
so an app launched with --metro-url stayed on the dev launcher. The fake upstream here answers at once and holds the
connection open for 6 s unless the request asks it to close, exactly like Metro; a keep-alive client's request through
the front must come back in well under a second, and HEAD must work the same way.

The client here is a raw socket on purpose: urllib sends `Connection: close` by itself, which made the unpatched
passthrough accidentally fast and hid the bug.

Run: python3 -m unittest canon/stack/tools/tests/test_metro_front_conn_close_r28.py
"""
import json
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent          # canon/stack/tools
FRONT = HERE / 'metro-ws-front.py'
HOLD_S = 6.0


def free_port():
    s = socket.socket()
    s.bind(('127.0.0.1', 0))
    p = s.getsockname()[1]
    s.close()
    return p


def raw_request(port, method=b'GET', path=b'/status', keep_alive=True):
    """one request as the dev launcher sends it (keep-alive), reading the answer until the peer closes; (seconds, bytes)"""
    s = socket.create_connection(('127.0.0.1', port), timeout=30)
    t0 = time.time()
    conn = b'Connection: keep-alive\r\n' if keep_alive else b''
    s.sendall(b'%s %s HTTP/1.1\r\nHost: 127.0.0.1:%d\r\n%s\r\n' % (method, path, port, conn))
    data = b''
    try:
        while True:
            chunk = s.recv(65536)
            if not chunk:
                break
            data += chunk
    except OSError:
        pass
    dt = time.time() - t0
    s.close()
    return dt, data


class FakeKeepAliveUpstream:
    """answers at once, then holds the connection open HOLD_S unless the request asked for close (Metro's keep-alive)"""

    def __init__(self):
        self.port = free_port()
        self.seen = []
        self.srv = socket.socket()
        self.srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.srv.bind(('127.0.0.1', self.port))
        self.srv.listen(16)
        self.stop = threading.Event()
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self):
        while not self.stop.is_set():
            try:
                c, _ = self.srv.accept()
            except OSError:
                return
            threading.Thread(target=self._one, args=(c,), daemon=True).start()

    def _one(self, c):
        try:
            head = b''
            while b'\r\n\r\n' not in head:
                chunk = c.recv(65536)
                if not chunk:
                    return
                head += chunk
            self.seen.append(head)
            method = head.split(b' ')[0]
            path = head.split(b' ')[1] if head.count(b' ') >= 2 else b'/'
            if path.startswith(b'/manifest'):
                # Metro's manifest answer: chunked JSON that names the upstream's own host:port
                doc = (b'{"launchAsset":{"url":"http://127.0.0.1:%d/index.bundle","contentType":"application/javascript"},'
                       b'"runtimeVersion":"exposdk:55.0.0"}' % self.port)
                c.sendall(b'HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nTransfer-Encoding: chunked\r\n\r\n'
                          + b'%x\r\n' % (len(doc) // 2) + doc[:len(doc) // 2] + b'\r\n'
                          + b'%x\r\n' % (len(doc) - len(doc) // 2) + doc[len(doc) // 2:] + b'\r\n0\r\n\r\n')
            elif method == b'HEAD':
                c.sendall(b'HTTP/1.1 200 OK\r\nContent-Type: text/plain\r\nContent-Length: 2\r\n\r\n')
            else:
                c.sendall(b'HTTP/1.1 200 OK\r\nContent-Type: text/plain\r\nContent-Length: 2\r\n\r\nok')
            if b'connection: close' not in head.lower():
                time.sleep(HOLD_S)          # Metro's keep-alive: the socket stays open after the answer
        except OSError:
            pass
        finally:
            c.close()

    def close(self):
        self.stop.set()
        self.srv.close()


class ConnClose(unittest.TestCase):
    def setUp(self):
        self.up = FakeKeepAliveUpstream()
        self.tmp = tempfile.TemporaryDirectory()
        self.fport = free_port()
        self.proc = subprocess.Popen([sys.executable, str(FRONT), str(self.fport), str(self.up.port),
                                      str(Path(self.tmp.name) / 'front.log'), '300'],
                                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        end = time.time() + 20
        while time.time() < end:
            try:
                with socket.create_connection(('127.0.0.1', self.fport), timeout=0.5):
                    return
            except OSError:
                time.sleep(0.1)
        self.fail('the front did not listen')

    def tearDown(self):
        self.proc.terminate()
        try:
            self.proc.wait(10)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait(5)
        self.up.close()
        self.tmp.cleanup()

    def test_a_keep_alive_request_comes_back_at_once(self):
        dt, data = raw_request(self.fport)
        self.assertIn(b'200 OK', data, data[:200])
        self.assertIn(b'ok', data, data[:200])
        self.assertLess(dt, 1.0, 'the front held the answer %.2f s (keep-alive not closed)' % dt)

    def test_the_upstream_was_asked_to_close(self):
        raw_request(self.fport)
        self.assertTrue(self.up.seen)
        head = self.up.seen[0].lower()
        self.assertIn(b'connection: close', head, self.up.seen[0])
        self.assertNotIn(b'keep-alive', head, self.up.seen[0])

    def test_head_works_the_same_way(self):
        dt, data = raw_request(self.fport, method=b'HEAD', path=b'/')
        self.assertIn(b'200 OK', data, data[:200])
        self.assertLess(dt, 1.0, 'HEAD held %.2f s' % dt)

    def test_a_chunked_rewritten_answer_is_correct(self):
        """a chunked manifest that names the upstream must go out de-chunked, rewritten to the front, with a
        Content-Length and no Transfer-Encoding: chunk sizes cannot survive the rewrite (the old front added a
        Content-Length beside Transfer-Encoding and left the shifted chunks in place)."""
        dt, data = raw_request(self.fport, path=b'/manifest')
        self.assertLess(dt, 1.0)
        head, _, body = data.partition(b'\r\n\r\n')
        head_l = head.lower()
        self.assertIn(b'200 ok', head_l)
        self.assertNotIn(b'transfer-encoding', head_l)
        self.assertIn(b'content-length: %d' % len(body), head_l)
        self.assertNotIn(b'\r\n0\r\n', body)              # no chunk framing left
        doc = json.loads(body)
        self.assertEqual(doc['launchAsset']['url'], 'http://127.0.0.1:%d/index.bundle' % self.fport)

    def test_the_fake_itself_really_holds_keep_alive(self):
        """the premise: without Connection: close this upstream keeps the answer unreadable until it times out"""
        dt, data = raw_request(self.up.port, keep_alive=False)
        self.assertLessEqual(dt, HOLD_S + 2)
        self.assertGreaterEqual(dt, HOLD_S - 1.0)
        self.assertIn(b'200 OK', data)


if __name__ == '__main__':
    unittest.main()
