"""lab 5 r26 (root's decision): #809 holds and replays the exact bytes Metro sent.

No multipart parser, no signature detection and no MIME handling stands between Metro and the app. The hold stores the
response for the exact request key and replays it unchanged. The request-side bypass still keeps credentialed requests
(Authorization, Cookie, Proxy-Authorization and the signature-request headers) out of the hold. The fake Metro here
answers plain JSON or a real multipart/mixed body, including malformed framing; requests are raw sockets."""
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest

TOOLS = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..')
DEV = {'expo-platform': 'ios', 'accept': 'application/expo+json,application/json'}
DEVICE_EXTRAS = {'expo-dev-client-id': 'F4B0E316-365A-4BAD-8AEA-9D041818725C', 'user-agent': 'fwdrn/1 CFNetwork/3600',
                 'accept-language': 'en-US,en;q=0.9', 'accept-encoding': 'gzip, deflate'}
BOUNDARY = b'expofake-boundary'


class FakeMetro:
    """the Expo manifest for one project (mutable); counts `/`; can restart on the same port. r27: every response to `/`
    is recorded (self.sent_bodies, self.sent_responses) so a test can compare the front's reply against the exact
    UPSTREAM bytes, not against another front reply."""
    def __init__(self, port=0):
        self.project = {'id': 'proj-a', 'slug': 'fwdrn-a', 'launch': '/index.ts.bundle?platform=ios&dev=true'}
        self.mode = 'manifest'      # manifest | multipart | multipart-* | bare | truncated-cl | chunked-no-end | post-only
        self.sign_response = False  # a signature header on the RESPONSE (Expo signs the manifest MIME part)
        self.sign_part = None       # None | 'header' | 'separate' (multipart modes)
        self.boundary = BOUNDARY
        self.manifest_hits = 0
        self.pad = 0                # extra bytes in the manifest body (the budget tests)
        self.sent_bodies = []
        self.sent_responses = []
        self.s = socket.socket()
        self.s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        end = time.time() + 3
        while True:
            try:
                self.s.bind(('127.0.0.1', port))
                break
            except OSError:
                if time.time() > end:
                    raise
                time.sleep(0.1)
        self.s.listen(16)
        self.port = self.s.getsockname()[1]
        self.alive = True
        threading.Thread(target=self.loop, daemon=True).start()

    def loop(self):
        self.s.settimeout(0.5)
        while self.alive:
            try:
                c, _ = self.s.accept()
            except socket.timeout:
                continue
            except OSError:
                return
            threading.Thread(target=self.serve, args=(c,), daemon=True).start()

    echo_host = False   # like Metro: build the launchAsset host from the request's Host header, port from our own

    def manifest_body(self, headers=b''):
        p = self.project
        root = 'http://127.0.0.1:%d' % self.port
        if self.echo_host:
            m = __import__('re').search(rb'(?i)host: *([^:\r\n]+):?\d*\r', headers)
            if m:
                root = 'http://%s:%d' % (m.group(1).decode(), self.port)
        return json.dumps({'id': 'per-request-%d' % int(time.time() * 1000), 'createdAt': 'per-request',
                           'runtimeVersion': 'exposdk:55.0.0',
                           'extra': {'expoClient': {'id': p['id'], 'slug': p['slug']}},
                           'launchAsset': {'url': root + p['launch']}}).encode()

    def multipart_body(self, headers=b''):
        """a real multipart/mixed manifest: one expo+json part (+ a signature part)"""
        b = self.boundary
        body = (b'--' + b + b'\r\nContent-Type: application/expo+json\r\n'
                b'Content-Disposition: form-data; name="manifest"\r\n'
                + (b'Expo-Signature: sig="test", keyid="test"\r\n' if self.sign_part == 'header' else b'')
                + b'\r\n' + self.manifest_body(headers) + b'\r\n')
        if self.sign_part == 'separate':
            body += (b'--' + b + b'\r\nContent-Type: application/pkcs7-signature\r\n\r\nFAKESIG\r\n')
        return body + b'--' + b + b'--\r\n'

    def multipart_truncated(self, headers=b''):
        """a close boundary that never arrives"""
        return self.multipart_body(headers).rsplit(b'--' + self.boundary + b'--\r\n', 1)[0]

    def multipart_badheaders(self, headers=b''):
        """a part whose header block has a malformed header (no colon)"""
        b = self.boundary
        return (b'--' + b + b'\r\nContent-Type: application/expo+json\r\nBrokenHeader\r\n\r\n'
                + self.manifest_body(headers) + b'\r\n--' + b + b'--\r\n')

    def serve(self, c):
        try:
            data = b''
            while b'\r\n\r\n' not in data:
                d = c.recv(65536)
                if not d:
                    return
                data += d
            head = data.split(b'\r\n\r\n', 1)[0]
            line = head.split(b'\r\n')[0]
            method = line.split(b' ')[0] if line.count(b' ') >= 2 else b'GET'
            path = line.split(b' ')[1] if line.count(b' ') >= 2 else b'/'
            if path == b'/status':
                body = b'packager-status:running'
                c.sendall(b'HTTP/1.1 200 OK\r\nContent-Type: text/plain\r\nConnection: close\r\nContent-Length: %d\r\n\r\n' % len(body) + body)
            elif path.split(b'?')[0] == b'/' and method == b'POST' and self.mode == 'post-only':
                # r27: a POST that receives a manifest-shaped 200 must never be held (the method rule)
                body = self.manifest_body(head)
                c.sendall(b'HTTP/1.1 200 OK\r\nContent-Type: application/expo+json\r\nConnection: close\r\nContent-Length: %d\r\n\r\n' % len(body) + body)
            elif path.split(b'?')[0] == b'/':
                self.manifest_hits += 1
                if self.mode == 'multipart':
                    body = self.multipart_body(head)
                    ctype = b'multipart/mixed; boundary=' + self.boundary
                elif self.mode == 'multipart-truncated':
                    body = self.multipart_truncated(head)
                    ctype = b'multipart/mixed; boundary=' + self.boundary
                elif self.mode == 'multipart-duplicate-boundary':
                    body = self.multipart_body(head)
                    ctype = b'multipart/mixed; boundary=' + self.boundary + b'; boundary=other'
                elif self.mode == 'multipart-badheaders':
                    body = self.multipart_badheaders(head)
                    ctype = b'multipart/mixed; boundary=' + self.boundary
                elif self.mode == 'multipart-noparts':
                    body = b'--' + self.boundary + b'--\r\n'
                    ctype = b'multipart/mixed; boundary=' + self.boundary
                elif self.mode == 'bare':
                    body = json.dumps({'packager': 'bare', 'note': 'no launchAsset'}).encode()
                    ctype = b'application/json'
                else:
                    body = self.manifest_body(head) + (b' ' * self.pad)
                    ctype = b'application/expo+json'
                sig = b'Expo-Signature: sig="test", keyid="test"\r\n' if self.sign_response else b''
                if self.mode == 'truncated-cl':
                    # r27: a declared Content-Length that does not match what is sent (a truncated response)
                    resp = b'HTTP/1.1 200 OK\r\nContent-Type: ' + ctype + b'\r\n' + sig + \
                        b'Connection: close\r\nContent-Length: %d\r\n\r\n' % (len(body) + 50) + body
                    self.sent_responses.append(resp)
                    c.sendall(resp)
                elif self.mode == 'chunked-no-end':
                    # r27: a chunked stream that ends without its terminating zero chunk
                    resp = b'HTTP/1.1 200 OK\r\nContent-Type: ' + ctype + b'\r\n' + sig + \
                        b'Connection: close\r\nTransfer-Encoding: chunked\r\n\r\n' + b'%x\r\n%s\r\n' % (len(body), body)
                    self.sent_responses.append(resp)
                    c.sendall(resp)
                else:
                    resp = b'HTTP/1.1 200 OK\r\nContent-Type: ' + ctype + b'\r\n' + sig + \
                        b'Connection: close\r\nContent-Length: %d\r\n\r\n' % len(body) + body
                    self.sent_bodies.append(body)
                    self.sent_responses.append(resp)
                    c.sendall(resp)
            else:
                c.sendall(b'HTTP/1.1 200 OK\r\nConnection: close\r\nContent-Length: 2\r\n\r\nok')
        except OSError:
            pass
        finally:
            c.close()

    def stop(self):
        self.alive = False
        try:
            self.s.close()
        except OSError:
            pass


def free_port():
    s = socket.socket()
    s.bind(('127.0.0.1', 0))
    p = s.getsockname()[1]
    s.close()
    return p


LAST_UPSTREAM_PORT = [None]   # the port the device dials: Metro's port, equal to the device-facing port (r26)


def request(port, headers=None, path=b'/', method=b'GET', host=None):
    """one raw request with exactly these headers (plus Host and Connection). The Host defaults to the device-facing
    port: Metro's port, as the device dials it in the r26 design (the front is reached through the same port)."""
    c = socket.create_connection(('127.0.0.1', port), timeout=15)
    lines = [b'%s %s HTTP/1.1' % (method, path),
             b'Host: %s' % ((host or '127.0.0.1:%d' % (LAST_UPSTREAM_PORT[0] or port)).encode())]
    for k, v in (headers or {}).items():
        lines.append(b'%s: %s' % (k.encode() if isinstance(k, str) else k, v.encode() if isinstance(v, str) else v))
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


class Front(unittest.TestCase):
    def start(self, upstream_port, extra_env=None):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.port = free_port()
        LAST_UPSTREAM_PORT[0] = upstream_port
        self.log = os.path.join(self.tmp.name, 'front.log')
        self.ready = os.path.join(self.tmp.name, 'ready.json')
        env = dict(os.environ, FROSTLINE_STATE=self.tmp.name, FRONT_READY_FILE=self.ready,
                   FRONT_MANIFEST_REVALIDATE_S='9999999999')   # keep the prime's bytes: no refresh behind the test
        env.update(extra_env or {})
        self.p = subprocess.Popen([sys.executable, '-B', os.path.join(TOOLS, '..', 'harness', 'metro-ws-front.py'), str(self.port),
                                   '127.0.0.1:%d' % upstream_port, self.log, '120'],
                                  env=env, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        self.addCleanup(lambda: (self.p.kill(), self.p.wait()))
        end = time.time() + 10
        while time.time() < end:
            try:
                socket.create_connection(('127.0.0.1', self.port), timeout=1).close()
                break
            except OSError:
                time.sleep(0.05)
        else:
            self.fail('the front did not start')
        return self.port

    def wait_ready(self, state='ready', timeout=15):
        end = time.time() + timeout
        last = None
        while time.time() < end:
            try:
                d = json.load(open(self.ready))
                last = d
                if d.get('state') == state:
                    return d
            except (OSError, ValueError):
                pass
            time.sleep(0.05)
        self.fail('ready never became %s: %r' % (state, last))

    def wait_log(self, text, timeout=10):
        end = time.time() + timeout
        while time.time() < end:
            try:
                if text in open(self.log).read():
                    return True
            except OSError:
                pass
            time.sleep(0.05)
        return False

    def device_headers(self, extra=None):
        h = dict(DEV)
        h.update(DEVICE_EXTRAS)
        h.update(extra or {})
        return h

    def held(self):
        try:
            with socket.create_connection(('127.0.0.1', self.port), timeout=5) as c:
                c.sendall(b'GET /__frostline/ready HTTP/1.1\r\nHost: x\r\nConnection: close\r\n\r\n')
                data = b''
                while True:
                    d = c.recv(65536)
                    if not d:
                        break
                    data += d
            return json.loads(data.partition(b'\r\n\r\n')[2])
        except (OSError, ValueError):
            return {}


class SignedBodies(Front):
    def test_a_signed_response_is_held_and_replayed_byte_for_byte(self):
        """r26: the outer signature header no longer vetoes the hold. The bytes Metro sent are stored and replayed."""
        m = FakeMetro()
        m.sign_response = True
        m.echo_host = True
        port = self.start(m.port, extra_env={'FRONT_PUBLIC_HOST': '127.9.9.9', 'FRONT_DEVICE_HOSTS': '127.9.9.9'})
        self.assertEqual(self.wait_ready('ready')['state'], 'ready')
        self.assertEqual(len(self.held()['manifests']), 1)
        host = '127.9.9.9:%d' % m.port
        head, body = request(port, self.device_headers(), host=host)
        self.assertIn(b'Expo-Signature:', head)
        self.assertIn(b'http://127.9.9.9:%d/index.ts.bundle' % m.port, body)
        self.assertEqual(body, m.sent_bodies[0])                    # the front's reply IS the upstream bytes
        self.assertTrue(self.wait_log('the app got the held manifest'))
        head2, body2 = request(port, self.device_headers(), host=host)
        self.assertEqual(body2, m.sent_bodies[0])                   # and the second reply is those same bytes

    def test_a_multipart_body_with_a_signed_part_is_held_and_replayed(self):
        """a multipart manifest with a signature header in a part, and one with a separate signature part: both are
        stored and replayed exactly; nothing parses the parts."""
        for sign_part in ('header', 'separate'):
            m = FakeMetro()
            m.mode = 'multipart'
            m.sign_part = sign_part
            m.echo_host = True
            port = self.start(m.port, extra_env={'FRONT_PUBLIC_HOST': '127.9.9.9', 'FRONT_DEVICE_HOSTS': '127.9.9.9'})
            self.assertEqual(self.wait_ready('ready')['state'], 'ready')
            host = '127.9.9.9:%d' % m.port
            head, body = request(port, self.device_headers(), host=host)
            self.assertIn(b'--' + BOUNDARY, body)
            self.assertIn(b'http://127.9.9.9:%d/index.ts.bundle' % m.port, body)
            if sign_part == 'header':
                self.assertIn(b'Expo-Signature:', body)
            else:
                self.assertIn(b'application/pkcs7-signature', body)
            self.assertEqual(body, m.sent_bodies[0])                # the front's reply IS the upstream bytes
            head2, body2 = request(port, self.device_headers(), host=host)
            self.assertEqual(body2, m.sent_bodies[0])

    def test_a_credentialed_request_bypasses_the_hold(self):
        """the request-side bypass survives the r26 change: credentials are neither served from nor kept in the hold."""
        m = FakeMetro()
        port = self.start(m.port)
        self.wait_ready('ready')
        h = self.device_headers({'proxy-authorization': 'Basic Zm9vOmJhcg=='})
        request(port, h)
        request(port, h)
        self.assertGreaterEqual(m.manifest_hits, 3)                 # the prime and two relays
        self.assertEqual(len(self.held()['manifests']), 1)


class MalformedFraming(Front):
    """no parser means malformed framing is just bytes: the response goes out exactly as Metro sent it."""

    def _round_trip(self, mode):
        m = FakeMetro()
        m.mode = mode
        port = self.start(m.port)
        d = self.wait_ready('ready')
        self.assertEqual(d['state'], 'ready')
        head, body = request(port, self.device_headers())
        head2, body2 = request(port, self.device_headers())
        self.assertEqual(body, body2)                               # the prime's bytes, replayed
        self.assertEqual(body, m.sent_bodies[0])                    # r27: and they ARE the upstream bytes
        self.assertIn(b'--' + BOUNDARY, body)
        self.assertIn(b'"launchAsset"', body)
        return head, body

    def test_a_truncated_multipart_body_is_replayed_byte_for_byte(self):
        head, body = self._round_trip('multipart-truncated')
        self.assertNotIn(b'--' + BOUNDARY + b'--', body)            # the close really is missing

    def test_a_duplicate_boundary_parameter_is_replayed_byte_for_byte(self):
        head, body = self._round_trip('multipart-duplicate-boundary')
        self.assertIn(b'boundary=other', head)                      # the conflicting parameter is not resolved

    def test_a_part_with_malformed_headers_is_replayed_byte_for_byte(self):
        head, body = self._round_trip('multipart-badheaders')
        self.assertIn(b'BrokenHeader', body)

    def test_a_body_with_no_parts_is_relayed_untouched(self):
        """a 200 that is not a manifest with a launchAsset is never held; the live relay still sends Metro's bytes."""
        m = FakeMetro()
        m.mode = 'multipart-noparts'
        port = self.start(m.port)
        self.assertEqual(self.wait_ready('failed')['state'], 'failed')
        self.assertEqual(self.held()['manifests'], [])
        head, body = request(port, self.device_headers())
        self.assertEqual(body, b'--' + BOUNDARY + b'--\r\n')


class Admission(Front):
    """r27 (root's fix list): a held entry must be a COMPLETE upstream response to the same method. A truncated body
    (Content-Length mismatch, a chunked stream that ended without its terminator) is never held, on the prime and on the
    live path; entries are complete GET representations; a HEAD may read a GET entry with the body omitted; a response
    to any other method is never held; a copy larger than the whole hold budget is never inserted."""

    def test_a_content_length_shortfall_is_never_held(self):
        m = FakeMetro()
        m.mode = 'truncated-cl'
        port = self.start(m.port)
        self.wait_ready('failed')                                   # the prime refused the incomplete answer
        self.assertEqual(self.held()['manifests'], [])
        before = m.manifest_hits
        n = len(m.sent_responses)
        head, body = request(port, self.device_headers())           # the live path: relayed as received, never held
        self.assertGreater(m.manifest_hits, before)
        self.assertEqual(self.held()['manifests'], [])
        # r27 read fix: the reply the client got IS the upstream's bytes (asserted, not assumed), from the one fetch
        # this relay caused.
        self.assertIn(b'200', head)
        self.assertGreaterEqual(len(m.sent_responses), n + 1)
        parts = [r.partition(b'\r\n\r\n')[2] for r in m.sent_responses[n:]]
        self.assertIn(body, parts)                                  # the relayed bytes ARE an upstream answer, untouched

    def test_a_chunked_stream_without_its_terminator_is_never_held(self):
        m = FakeMetro()
        m.mode = 'chunked-no-end'
        port = self.start(m.port)
        self.wait_ready('failed')
        self.assertEqual(self.held()['manifests'], [])
        before = m.manifest_hits
        n = len(m.sent_responses)
        head, body = request(port, self.device_headers())
        self.assertGreater(m.manifest_hits, before)
        self.assertEqual(self.held()['manifests'], [])
        # r27 read fix: the relayed chunked bytes are the upstream's own framing, untouched (never reframed here)
        self.assertIn(b'200', head)
        self.assertGreaterEqual(len(m.sent_responses), n + 1)
        parts = [r.partition(b'\r\n\r\n')[2] for r in m.sent_responses[n:]]
        self.assertIn(body, parts)                                  # the relayed bytes ARE an upstream answer, untouched

    def test_a_head_is_answered_from_the_get_entry_without_a_body(self):
        m = FakeMetro()
        port = self.start(m.port)
        self.wait_ready('ready')
        head, body = request(port, self.device_headers(), method=b'HEAD')
        self.assertIn(b'200', head)
        self.assertEqual(body, b'')                                 # no body on a HEAD
        cl = [l for l in head.split(b'\r\n') if l.lower().startswith(b'content-length:')]
        self.assertEqual(int(cl[0].split(b':', 1)[1]), len(m.sent_bodies[0]))   # the GET entry's own headers
        head2, body2 = request(port, self.device_headers())
        self.assertEqual(body2, m.sent_bodies[0])                   # the GET entry still serves its body
        self.assertEqual(len(self.held()['manifests']), 1)

    def test_a_post_response_is_never_held(self):
        m = FakeMetro()
        m.mode = 'post-only'
        port = self.start(m.port)
        self.wait_ready('ready')                                    # the prime's GET is answered normally
        self.assertEqual(len(self.held()['manifests']), 1)
        _, body = request(port, self.device_headers(), path=b'/', method=b'POST')
        self.assertIn(b'launchAsset', body)                         # the POST's own 200 went back...
        self.assertEqual(len(self.held()['manifests']), 1)          # ...and was never held

    def test_a_copy_over_the_whole_budget_is_never_inserted(self):
        m = FakeMetro()
        m.pad = 3000                                                # bigger than the whole hold budget below
        port = self.start(m.port, extra_env={'FRONT_MANIFEST_MAX_BYTES': '2500'})
        d = self.wait_ready('pass')                                 # a manifest we did not hold: it passes through
        self.assertIn('not held', d['detail'])
        self.assertEqual(self.held()['manifests'], [])
        _, body = request(port, self.device_headers())
        self.assertIn(b'launchAsset', body)                         # relayed untouched


if __name__ == '__main__':
    unittest.main()
