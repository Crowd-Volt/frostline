"""HTTP/1.1 chunked streaming through reverse proxies and same-tab viewer slot eviction.

Covers the two live bugs seen behind Cloudflare Tunnel (cloudflared) and standard HTTP/1.1 reverse proxies:
1. /events, /stream.avcc, and /stream.mjpeg must use RFC 9112 Transfer-Encoding: chunked with immediate flush
   and a clean 0\\r\\n\\r\\n terminator on clean exit (with raw fallback for HTTP/1.0 clients).
2. Reconnecting from the same browser tab (?viewer=<32-hex>) supersedes that tab's previous stream slot
   instead of double-counting toward MAX_VIEWERS, while distinct tabs still enforce MAX_VIEWERS.

Run (from canon/stack/tools): PYTHONPATH=tests:. python3 -m unittest tests/test_view_proxy_streaming.py
"""
from _scratch import scratch_dir
import json
import socket
import struct
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

from tests.test_view import V, fake_frames


def read_http_head(sock_file):
    status = sock_file.readline()
    headers = {}
    while True:
        line = sock_file.readline()
        if not line or line in (b'\r\n', b'\n'):
            break
        k, _, v = line.decode('latin-1').partition(':')
        headers[k.strip().lower()] = v.strip()
    return status, headers


def read_chunk(sock_file):
    """Read one RFC 9112 HTTP/1.1 chunk; returns b'' on the 0\\r\\n\\r\\n final chunk."""
    line = sock_file.readline()
    if not line:
        raise EOFError('unexpected EOF reading chunk size')
    if not line.endswith(b'\r\n'):
        raise AssertionError('chunk size line missing CRLF: %r' % line)
    size = int(line.split(b';', 1)[0].strip(), 16)
    if size == 0:
        trailer = sock_file.readline()
        if trailer != b'\r\n':
            raise AssertionError('final chunk missing terminating CRLF: %r' % trailer)
        return b''
    data = sock_file.read(size)
    if len(data) != size:
        raise EOFError('truncated chunk: expected %d, got %d' % (size, len(data)))
    crlf = sock_file.read(2)
    if crlf != b'\r\n':
        raise AssertionError('chunk body missing CRLF: %r' % crlf)
    return data


def read_all_chunks(sock_file):
    out = bytearray()
    while True:
        chunk = read_chunk(sock_file)
        if not chunk:
            return bytes(out)
        out.extend(chunk)


class FakeAvccEncoder:
    """Minimal AvccEncoder double so stream.avcc tests run deterministically without ffmpeg."""

    def __init__(self, initial_items=()):
        self.id = 'fake01'
        self.subs = []
        self.done = threading.Event()
        self.watch = False
        self.lock = threading.Lock()
        self.initial_items = list(initial_items)
        self.left = []

    def join(self):
        sub = V._Sub(mid=False)
        for item in self.initial_items:
            sub.q.put_nowait(item)
        with self.lock:
            self.subs.append(sub)
        return sub

    def push(self, item):
        with self.lock:
            for sub in list(self.subs):
                sub.q.put_nowait(item)

    def leave(self, sub):
        with self.lock:
            if sub in self.subs:
                self.subs.remove(sub)
            self.left.append(sub)


def make_reverse_proxy(upstream_host, upstream_port):
    """HTTP/1.1 reverse proxy: flushes Transfer-Encoding: chunked responses immediately,
    and buffers close-delimited HTTP/1.1 responses until EOF (matching cloudflared/Cloudflare)."""

    class ProxyHandler(BaseHTTPRequestHandler):
        protocol_version = 'HTTP/1.1'

        def log_message(self, fmt, *a):
            pass

        def do_GET(self):
            up = socket.create_connection((upstream_host, upstream_port), timeout=5)
            up.settimeout(5)
            up_file = up.makefile('rb')
            try:
                req_lines = [
                    'GET %s HTTP/1.1' % self.path,
                    'Host: %s:%d' % (upstream_host, upstream_port),
                    'Connection: close',
                ]
                for hdr in ('Authorization', 'Cookie', 'Accept'):
                    val = self.headers.get(hdr)
                    if val:
                        req_lines.append('%s: %s' % (hdr, val))
                up.sendall(('\r\n'.join(req_lines) + '\r\n\r\n').encode('latin-1'))
                status_line, hdrs = read_http_head(up_file)
                code = int(status_line.split()[1])
                self.send_response(code)
                for k, v in hdrs.items():
                    if k not in ('connection', 'transfer-encoding', 'content-length'):
                        self.send_header(k, v)
                is_chunked = 'chunked' in hdrs.get('transfer-encoding', '').lower()
                if is_chunked:
                    self.send_header('Transfer-Encoding', 'chunked')
                    self.send_header('Connection', 'close')
                    self.end_headers()
                    self.wfile.flush()
                    self.close_connection = True
                    while True:
                        chunk = read_chunk(up_file)
                        if not chunk:
                            self.wfile.write(b'0\r\n\r\n')
                            self.wfile.flush()
                            break
                        self.wfile.write(('%x\r\n' % len(chunk)).encode('ascii') + chunk + b'\r\n')
                        self.wfile.flush()
                elif 'content-length' in hdrs:
                    body = up_file.read(int(hdrs['content-length']))
                    self.send_header('Content-Length', str(len(body)))
                    self.send_header('Connection', 'close')
                    self.end_headers()
                    self.wfile.write(body)
                    self.wfile.flush()
                    self.close_connection = True
                else:
                    # Close-delimited HTTP/1.1 without Transfer-Encoding: buffer until upstream EOF!
                    body = up_file.read()
                    self.send_header('Content-Length', str(len(body)))
                    self.send_header('Connection', 'close')
                    self.end_headers()
                    self.wfile.write(body)
                    self.wfile.flush()
                    self.close_connection = True
            except OSError:
                self.close_connection = True
            finally:
                up_file.close()
                up.close()

    class ProxyServer(ThreadingHTTPServer):
        daemon_threads = True

    srv = ProxyServer(('127.0.0.1', 0), ProxyHandler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


@unittest.skipIf(V.jpeg_encoder() is None, 'Pillow not installed')
class ProxyStreamingAndSlots(unittest.TestCase):
    def setUp(self):
        self.state = Path(scratch_dir(self.addCleanup, prefix='fl-view-proxy-'))
        self.run_dir = self.state / 'run1'
        self.frames = self.run_dir / 'frames'
        fake_frames(self.frames)
        with (self.frames / 'display.present').open('r+b') as fh:
            fh.seek(24)
            fh.write(struct.pack('<Q', time.monotonic_ns()))
        self.dev_dir = self.state / 'devices' / 'd1'
        self.dev_dir.mkdir(parents=True)
        now = time.time()
        self.session = {
            'id': 'sid-proxy-1',
            'state': 'ready',
            'frames': str(self.frames),
            'run': str(self.run_dir),
            'bound_end': now + 300,
            't_up': now - 5,
            'app': {'app_name': 'Hello'},
        }
        self._write_session()
        self.tok = 'p' * 43
        self.view = V.View(self.state, self.tok, '127.0.0.1', 0, True, fps=30, max_viewers=2, cli_fn=lambda *a, **k: (0, {}))

        class S(ThreadingHTTPServer):
            daemon_threads = True

        self.srv = S(('127.0.0.1', 0), V.make_handler(self.view))
        self.view.port = self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)

        self.proxy = make_reverse_proxy('127.0.0.1', self.view.port)
        self.addCleanup(self.proxy.server_close)
        self.addCleanup(self.proxy.shutdown)

    def _write_session(self, **updates):
        self.session.update(updates)
        tmp = self.dev_dir / 'session.json.tmp'
        tmp.write_text(json.dumps(self.session))
        tmp.replace(self.dev_dir / 'session.json')

    def _raw_open(self, path, port=None, version='HTTP/1.1', headers=None):
        port = port or self.view.port
        s = socket.create_connection(('127.0.0.1', port), timeout=5)
        s.settimeout(5)
        self.addCleanup(s.close)
        hdrs = {'Host': '127.0.0.1:%d' % port, 'Authorization': 'Bearer ' + self.tok}
        if headers:
            hdrs.update(headers)
        lines = ['GET %s %s' % (path, version)] + ['%s: %s' % (k, v) for k, v in hdrs.items()]
        s.sendall(('\r\n'.join(lines) + '\r\n\r\n').encode('latin-1'))
        f = s.makefile('rb')
        self.addCleanup(f.close)
        status, resp_hdrs = read_http_head(f)
        return s, f, status, resp_hdrs

    def _close_raw(self, s, f):
        f.close()
        s.close()

    def _wait_viewers(self, expected, timeout=2.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self.view.viewers.get('d1', 0) == expected:
                return
            time.sleep(0.02)
        self.assertEqual(self.view.viewers.get('d1', 0), expected)

    def test_events_chunked_framing_padding_proxy_flush_and_clean_eof(self):
        # Connect through the HTTP/1.1 reverse proxy (which buffers close-delimited responses until EOF).
        t0 = time.monotonic()
        s, f, status, hdrs = self._raw_open('/v1/devices/d1/events', port=self.proxy.server_address[1])
        self.assertIn(b' 200 ', status)
        self.assertEqual(hdrs.get('transfer-encoding'), 'chunked')
        self.assertEqual(hdrs.get('x-accel-buffering'), 'no')
        self.assertIn('no-store', hdrs.get('cache-control', ''))
        self.assertIn('no-transform', hdrs.get('cache-control', ''))

        # First chunk is the >=2 KiB SSE proxy-flush comment + retry directive, arriving immediately.
        first = read_chunk(f)
        self.assertLess(time.monotonic() - t0, 1.0)
        self.assertTrue(first.startswith(b':'))
        self.assertGreaterEqual(len(first), 2048)
        self.assertIn(b'retry: 1000\n\n', first)

        # Next chunk is event: session, arriving immediately while stream stays open.
        buf = b''
        while b'event: session\n' not in buf:
            buf += read_chunk(f)
        self.assertLess(time.monotonic() - t0, 1.5)
        self.assertIn(b'"state":"ready"', buf)

        # Force clean server-side exit (token rotated) -> must terminate with exact RFC 9112 0\r\n\r\n chunk!
        self.view.token = V.Credential(token='z' * 43)
        tail = read_all_chunks(f)
        self.assertIsInstance(tail, bytes)
        self._close_raw(s, f)

    def test_avcc_chunked_framing_through_proxy_and_clean_eof(self):
        enc = FakeAvccEncoder([
            (4, b'\xff\xd8seed-jpeg\xff\xd9', (1, time.time())),
            (1, b'\x01\x42\x00\x1e', None),
            (2, b'\x00\x00\x00\x04key!', (1, time.time())),
        ])
        self.view.avcc = True
        with mock.patch.object(self.view, 'avcc_join', return_value=(enc, enc.join())):
            t0 = time.monotonic()
            s, f, status, hdrs = self._raw_open('/v1/devices/d1/stream.avcc?meta=1', port=self.proxy.server_address[1])
            self.assertIn(b' 200 ', status)
            self.assertEqual(hdrs.get('transfer-encoding'), 'chunked')
            self.assertEqual(hdrs.get('x-accel-buffering'), 'no')
            self.assertIn('no-transform', hdrs.get('cache-control', ''))

            # Read envelopes live through the proxy before closing.
            got = bytearray()
            for _ in range(3):
                got.extend(read_chunk(f))
            self.assertLess(time.monotonic() - t0, 1.0)

            # Parse envelopes out of the decoded chunk payload.
            tags, off = [], 0
            while off + 4 <= len(got):
                size, = struct.unpack('>I', got[off:off + 4])
                tags.append(got[off + 4])
                off += 4 + size
            self.assertEqual(off, len(got))
            self.assertEqual(tags, [V.FRAME_META, 4, 1, V.FRAME_META, 2])

            # Clean encoder shutdown must emit final 0\r\n\r\n chunk.
            enc.done.set()
            enc.push(None)
            self.assertEqual(read_all_chunks(f), b'')
            self._close_raw(s, f)
        self._wait_viewers(0)

    def test_mjpeg_chunked_framing_through_proxy_both_modes_and_clean_eof(self):
        # 1. meta=1 binary envelope mode through reverse proxy
        t0 = time.monotonic()
        s, f, status, hdrs = self._raw_open('/v1/devices/d1/stream.mjpeg?meta=1&fps=15', port=self.proxy.server_address[1])
        self.assertIn(b' 200 ', status)
        self.assertEqual(hdrs.get('transfer-encoding'), 'chunked')
        self.assertEqual(hdrs.get('x-accel-buffering'), 'no')
        self.assertIn('no-transform', hdrs.get('cache-control', ''))
        chunk = read_chunk(f)
        self.assertLess(time.monotonic() - t0, 1.0)
        size1, = struct.unpack('>I', chunk[:4])
        self.assertEqual(chunk[4], V.FRAME_META)
        off = 4 + size1
        size2, = struct.unpack('>I', chunk[off:off + 4])
        self.assertEqual(chunk[off + 4], 4)
        self.assertTrue(chunk[off + 5:off + 7].startswith(b'\xff\xd8'))

        # Bump device generation -> clean exit with exact 0\r\n\r\n final chunk.
        self.view.gen['d1'] = self.view.gen.get('d1', 0) + 1
        read_all_chunks(f)
        self._close_raw(s, f)
        self._wait_viewers(0)

        # 2. Classic multipart/x-mixed-replace mode through reverse proxy
        t0 = time.monotonic()
        s2, f2, status2, hdrs2 = self._raw_open('/v1/devices/d1/stream.mjpeg?fps=15', port=self.proxy.server_address[1])
        self.assertIn(b' 200 ', status2)
        self.assertEqual(hdrs2.get('transfer-encoding'), 'chunked')
        self.assertIn('multipart/x-mixed-replace', hdrs2.get('content-type', ''))
        part = read_chunk(f2)
        self.assertLess(time.monotonic() - t0, 1.0)
        self.assertTrue(part.startswith(b'--frame\r\n'))
        self.assertIn(b'\xff\xd8', part)
        self.view.gen['d1'] = self.view.gen.get('d1', 0) + 1
        read_all_chunks(f2)
        self._close_raw(s2, f2)
        self._wait_viewers(0)

    def test_http10_clients_fall_back_to_raw_unchunked_streams(self):
        # /events over HTTP/1.0
        s, f, status, hdrs = self._raw_open('/v1/devices/d1/events', version='HTTP/1.0')
        self.assertIn(b' 200 ', status)
        self.assertNotIn('transfer-encoding', hdrs)
        line = f.readline()
        self.assertTrue(line.startswith(b':'))
        self._close_raw(s, f)

        # /stream.mjpeg over HTTP/1.0
        s2, f2, status2, hdrs2 = self._raw_open('/v1/devices/d1/stream.mjpeg?fps=15', version='HTTP/1.0')
        self.assertIn(b' 200 ', status2)
        self.assertNotIn('transfer-encoding', hdrs2)
        self.assertEqual(f2.readline(), b'--frame\r\n')
        self._close_raw(s2, f2)

        # /stream.avcc over HTTP/1.0
        enc = FakeAvccEncoder([(4, b'\xff\xd8raw10\xff\xd9', None)])
        self.view.avcc = True
        with mock.patch.object(self.view, 'avcc_join', return_value=(enc, enc.join())):
            s3, f3, status3, hdrs3 = self._raw_open('/v1/devices/d1/stream.avcc', version='HTTP/1.0')
            self.assertIn(b' 200 ', status3)
            self.assertNotIn('transfer-encoding', hdrs3)
            size, tag = struct.unpack('>IB', f3.read(5))
            self.assertEqual(tag, 4)
            self.assertEqual(f3.read(size - 1), b'\xff\xd8raw10\xff\xd9')
            self._close_raw(s3, f3)
        self._wait_viewers(0)

    def test_same_tab_reconnect_supersedes_slot_and_distinct_tabs_enforce_max_viewers(self):
        tab_a = 'a' * 32
        tab_b = 'b' * 32
        tab_c = 'c' * 32

        # Same tab reconnects 6 times on stream.mjpeg while previous sockets stay open (max_viewers=2).
        held = []
        for _ in range(6):
            s, f, status, hdrs = self._raw_open('/v1/devices/d1/stream.mjpeg?meta=1&fps=15&viewer=' + tab_a)
            self.assertIn(b' 200 ', status)
            self.assertEqual(hdrs.get('transfer-encoding'), 'chunked')
            chunk = read_chunk(f)
            self.assertTrue(chunk)
            if held:
                # Previous stream for the same tab must terminate cleanly with 0\r\n\r\n!
                _, prev_f = held[-1]
                read_all_chunks(prev_f)
            held.append((s, f))
            self.assertEqual(self.view.viewers.get('d1'), 1)

        # Second distinct tab takes the 2nd slot (max_viewers=2).
        sb, fb, status_b, _ = self._raw_open('/v1/devices/d1/stream.mjpeg?meta=1&fps=15&viewer=' + tab_b)
        self.assertIn(b' 200 ', status_b)
        self.assertTrue(read_chunk(fb))
        self.assertEqual(self.view.viewers.get('d1'), 2)

        # Third distinct tab AND anonymous stream both hit 429 too-many-viewers.
        for path in ('/v1/devices/d1/stream.mjpeg?meta=1&viewer=' + tab_c, '/v1/devices/d1/stream.mjpeg?meta=1'):
            sc, fc, status_c, hdrs_c = self._raw_open(path)
            self.assertIn(b' 429 ', status_c)
            body = json.loads(fc.read(int(hdrs_c['content-length'])))
            self.assertEqual(body['error'], 'too-many-viewers')
            self._close_raw(sc, fc)

        # Tab A reconnecting AGAIN still succeeds (supersedes its own slot), leaving Tab B alive!
        sa_new, fa_new, status_a2, _ = self._raw_open('/v1/devices/d1/stream.mjpeg?meta=1&fps=15&viewer=' + tab_a)
        self.assertIn(b' 200 ', status_a2)
        self.assertTrue(read_chunk(fa_new))
        read_all_chunks(held[-1][1])   # Tab A's old stream ended cleanly
        self.assertEqual(self.view.viewers.get('d1'), 2)
        # Tab B still receives keepalive frames untouched.
        self.assertTrue(read_chunk(fb))

        # Visitor cannot evict owner's slot even if it passes the exact same tabId string!
        key, _ = V.visitor_add(self.state, 'd1', 3600, session=self.session['id'])
        _, cookie = self.view.visitors.redeem(key)
        sv, fv, status_v, hdrs_v = self._raw_open(
            '/v1/devices/d1/stream.mjpeg?meta=1&viewer=' + tab_a,
            headers={'Authorization': '', 'Cookie': 'flvisit=' + cookie},
        )
        self.assertIn(b' 429 ', status_v)
        self._close_raw(sv, fv)

        # Close remaining streams -> slot count and viewer_tabs return to 0 / empty.
        for s, f in held:
            self._close_raw(s, f)
        self._close_raw(sa_new, fa_new)
        self._close_raw(sb, fb)
        self._wait_viewers(0)
        self.assertEqual(self.view.viewer_tabs, {})

    def test_same_tab_avcc_reconnect_and_fallback_to_mjpeg_evicts_avcc(self):
        tab_a = '1' * 32
        self.view.max_viewers = 1
        self.view.avcc = True
        enc = FakeAvccEncoder([(4, b'\xff\xd8avcc-seed\xff\xd9', (1, time.time()))])

        def join_fake(*a, **k):
            return enc, enc.join()

        with mock.patch.object(self.view, 'avcc_join', side_effect=join_fake):
            s1, f1, st1, _ = self._raw_open('/v1/devices/d1/stream.avcc?meta=1&viewer=' + tab_a)
            self.assertIn(b' 200 ', st1)
            self.assertTrue(read_chunk(f1))
            self.assertEqual(self.view.viewers.get('d1'), 1)

            # Same tab reconnects AVCC -> supersedes first AVCC stream even with max_viewers=1.
            s2, f2, st2, _ = self._raw_open('/v1/devices/d1/stream.avcc?meta=1&viewer=' + tab_a)
            self.assertIn(b' 200 ', st2)
            self.assertTrue(read_chunk(f2))
            self.assertEqual(read_all_chunks(f1), b'')
            self.assertEqual(self.view.viewers.get('d1'), 1)

            # Same tab falls back from AVCC to MJPEG -> supersedes AVCC stream cleanly!
            s3, f3, st3, _ = self._raw_open('/v1/devices/d1/stream.mjpeg?meta=1&fps=15&viewer=' + tab_a)
            self.assertIn(b' 200 ', st3)
            self.assertTrue(read_chunk(f3))
            self.assertEqual(read_all_chunks(f2), b'')
            self.assertEqual(self.view.viewers.get('d1'), 1)

            self._close_raw(s1, f1)
            self._close_raw(s2, f2)
            self._close_raw(s3, f3)
        self._wait_viewers(0)
        self.assertEqual(len(enc.subs), 0)
        self.assertEqual(self.view.viewer_tabs, {})


if __name__ == '__main__':
    unittest.main()
