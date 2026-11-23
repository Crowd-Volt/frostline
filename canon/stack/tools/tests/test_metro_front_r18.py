"""lab 5 r18: the per-run Metro front (metro-ws-front.py) against a stand-in that answers the way a stock Metro does:
HTTP/1.1 keep-alive, chunked bodies, a slow bundle with early bytes, a WebSocket endpoint."""
import base64
import hashlib
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request

TOOLS = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..')
GUID = b'258EAFA5-E914-47DA-95CA-C5AB0DC85B11'


def chunked(parts):
    return b''.join(b'%x\r\n%s\r\n' % (len(p), p) for p in parts) + b'0\r\n\r\n'


class FakeMetro:
    """keeps every connection open after an answer (Keep-Alive, like Node), so a front that waits for the close hangs"""
    def __init__(self):
        self.s = socket.socket()
        self.s.bind(('127.0.0.1', 0))
        self.s.listen(16)
        self.port = self.s.getsockname()[1]
        self.reloads = 0
        self.saw_close = []
        threading.Thread(target=self.loop, daemon=True).start()

    def loop(self):
        while True:
            try:
                c, _ = self.s.accept()
            except OSError:
                return
            threading.Thread(target=self.serve, args=(c,), daemon=True).start()

    def serve(self, c):
        try:
            data = b''
            while b'\r\n\r\n' not in data:
                d = c.recv(65536)
                if not d:
                    return
                data += d
            head = data.split(b'\r\n\r\n')[0]
            line = head.split(b'\r\n')[0]
            path = line.split(b' ')[1]
            host = [l.split(b':', 1)[1].strip() for l in head.split(b'\r\n') if l.lower().startswith(b'host:')][0]
            close = b'connection: close' in head.lower()
            self.saw_close.append(close)
            ka = b'Connection: close\r\n' if close else b'Connection: keep-alive\r\nKeep-Alive: timeout=5\r\n'
            if b'upgrade: websocket' in head.lower():
                key = [l.split(b':', 1)[1].strip() for l in head.split(b'\r\n') if l.lower().startswith(b'sec-websocket-key:')][0]
                c.sendall(b'HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Accept: '
                          + base64.b64encode(hashlib.sha1(key + GUID).digest()) + b'\r\n\r\n')
                c.sendall(b'\x81\x05hello')          # one text frame from "Metro"
                while c.recv(4096):
                    pass
                return
            if path == b'/status':
                body = b'packager-status:running'
                c.sendall(b'HTTP/1.1 200 OK\r\nContent-Type: text/plain\r\n' + ka + b'Content-Length: %d\r\n\r\n' % len(body) + body)
            elif path == b'/reload':
                self.reloads += 1
                c.sendall(b'HTTP/1.1 200 OK\r\n' + ka + b'Content-Length: 2\r\n\r\nOK')
            elif path.startswith(b'/index.bundle'):
                c.sendall(b'HTTP/1.1 200 OK\r\nContent-Type: multipart/mixed; boundary="x"\r\n' + ka + b'Transfer-Encoding: chunked\r\n\r\n')
                c.sendall(b'%x\r\n%s\r\n' % (8, b'progress'))
                time.sleep(1.5)                      # the bundle takes a while; progress went out first
                c.sendall(b'%x\r\n%s\r\n0\r\n\r\n' % (11, b'var a=1;//!'))
            else:
                url = b'http://' + host + b'/index.bundle?platform=ios'
                m = json.dumps({'launchAsset': {'url': url.decode()}, 'pad': 'x' * 3000,
                                'debuggerHost': '127.0.0.1:%d' % self.port}).encode()
                c.sendall(b'HTTP/1.1 200 OK\r\nContent-Type: application/expo+json\r\n' + ka + b'Transfer-Encoding: chunked\r\n\r\n'
                          + chunked([m[:1000], m[1000:2500], m[2500:]]))
            if not close:
                time.sleep(5)                        # the keep-alive the old front waited out
        except OSError:
            pass
        finally:
            c.close()


def free_port():
    s = socket.socket()
    s.bind(('127.0.0.1', 0))
    p = s.getsockname()[1]
    s.close()
    return p


class Front(unittest.TestCase):
    def start(self, upstream_port):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        port = free_port()
        self.log = os.path.join(self.tmp.name, 'front.log')
        p = subprocess.Popen([sys.executable, '-B', os.path.join(TOOLS, '..', 'harness', 'metro-ws-front.py'), str(port), '127.0.0.1:%d' % upstream_port,
                              self.log, '60'], env=dict(os.environ, FROSTLINE_STATE=self.tmp.name), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.addCleanup(lambda: (p.kill(), p.wait()))
        end = time.time() + 10
        while time.time() < end:
            try:
                socket.create_connection(('127.0.0.1', port), timeout=1).close()
                return port
            except OSError:
                time.sleep(0.05)
        self.fail('the front did not start')

    def get(self, port, path, timeout=10):
        with urllib.request.urlopen('http://127.0.0.1:%d%s' % (port, path), timeout=timeout) as r:
            return r.status, dict(r.headers), r.read()

    def test_chunked_manifest_arrives_whole_and_unrewritten(self):
        m = FakeMetro()
        port = self.start(m.port)
        t0 = time.time()
        status, headers, body = self.get(port, '/')
        self.assertLess(time.time() - t0, 2.0)                     # was 6.0 s: the front waited for Metro's keep-alive
        d = json.loads(body)                                       # was cut short: rewritten inside the chunks
        self.assertEqual(len(d['pad']), 3000)
        self.assertEqual(d['debuggerHost'], '127.0.0.1:%d' % m.port)   # r26: the body goes out exactly as Metro sent it
        self.assertIn(':%d/' % port, d['launchAsset']['url'])      # Metro echoed the request's Host (the device's address)
        self.assertEqual(int(headers['Content-Length']), len(body))
        self.assertNotIn('Transfer-Encoding', headers)
        self.assertTrue(m.saw_close and all(m.saw_close))           # every upstream request went out with Connection: close
        self.assertGreaterEqual(len(m.saw_close), 1)                # the front's own manifest fetch at least (r24)

    def test_a_slow_bundle_is_relayed_as_it_arrives(self):
        m = FakeMetro()
        port = self.start(m.port)
        c = socket.create_connection(('127.0.0.1', port), timeout=10)
        c.sendall(b'GET /index.bundle?platform=ios HTTP/1.1\r\nHost: 127.0.0.1:%d\r\nAccept: multipart/mixed\r\n\r\n' % port)
        t0, data = time.time(), b''
        while b'progress' not in data:
            data += c.recv(65536)
        first = time.time() - t0
        while True:
            d = c.recv(65536)
            if not d:
                break
            data += d
        self.assertLess(first, 1.0)                                # the progress part reached the app before the bundle was done
        self.assertGreater(time.time() - t0, 1.2)
        self.assertIn(b'Transfer-Encoding: chunked', data)
        self.assertTrue(data.endswith(b'b\r\nvar a=1;//!\r\n0\r\n\r\n'))   # byte for byte

    def test_websocket_is_carried_to_metro_and_reload_goes_through_it(self):
        m = FakeMetro()
        port = self.start(m.port)
        c = socket.create_connection(('127.0.0.1', port), timeout=10)
        c.sendall(b'GET /message?role=ios HTTP/1.1\r\nHost: x\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n'
                  b'Sec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==\r\nSec-WebSocket-Version: 13\r\n\r\n')
        data = b''
        while b'hello' not in data:
            data += c.recv(4096)
        self.assertIn(b'101 Switching Protocols', data)            # Metro's own frame came through: not the stub
        self.assertEqual(json.loads(self.get(port, '/__frostline/reload')[2]), {'reload_sent': 1, 'message_sockets': 1})
        self.assertEqual(m.reloads, 1)
        c.close()

    def test_upstream_that_cannot_upgrade_still_gets_the_stub(self):
        class NoWs(FakeMetro):
            def serve(self, c):
                c.recv(65536)
                c.sendall(b'HTTP/1.1 502 Bad Gateway\r\nConnection: close\r\nContent-Length: 0\r\n\r\n')
                c.close()
        port = self.start(NoWs().port)
        c = socket.create_connection(('127.0.0.1', port), timeout=10)
        c.sendall(b'GET /message HTTP/1.1\r\nHost: x\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==\r\n\r\n')
        self.assertIn(b'101 Switching Protocols', c.recv(4096))
        end = time.time() + 5        # the 101 goes out a moment before the socket is listed (seen once on a loaded box)
        while json.loads(self.get(port, '/__frostline/reload')[2])['message_sockets'] != 1 and time.time() < end:
            time.sleep(0.05)
        self.assertEqual(json.loads(self.get(port, '/__frostline/reload')[2])['message_sockets'], 1)
        c.close()

    def test_dead_upstream_says_so(self):
        dead = free_port()
        port = self.start(dead)
        t0 = time.time()
        with self.assertRaises(urllib.error.HTTPError) as e:
            self.get(port, '/')
        self.assertEqual(e.exception.code, 502)
        self.assertLess(time.time() - t0, 2.0)
        text = e.exception.read().decode()
        self.assertIn('nothing answers at 127.0.0.1:%d' % dead, text)
        self.assertIn('--metro-url', text)
        up = json.loads(self.get(port, '/__frostline/upstream')[2])
        self.assertEqual((up['answering'], up['upstream']), (False, '127.0.0.1:%d' % dead))
        self.assertIn('nothing answers', up['error'])

    def test_live_upstream_is_reported(self):
        m = FakeMetro()
        port = self.start(m.port)
        up = json.loads(self.get(port, '/__frostline/upstream')[2])
        self.assertEqual((up['answering'], up['packager']), (True, True))


if __name__ == '__main__':
    unittest.main()
