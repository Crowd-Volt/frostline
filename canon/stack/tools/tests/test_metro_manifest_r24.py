"""lab 5 r24 (review 16/17): the front's held manifest, strict.

A held copy is served only to a request identical in the request line, the full query and every header that is not
hop-by-hop or measured client identity (expo-dev-client-id, user-agent, accept-language, accept-encoding - see
metro-ws-front.py; the per-install id and UA are unknowable before the launcher's first request). One differing expo-*
header is a different variant; credentialed requests are never served or held. The hold is tied to the Metro instance
(project fields; Metro's id/createdAt are per-request and are not identity), `ready` is only for a parsed manifest with
a launchAsset, and any drop clears it. Requests are raw sockets so every header is exact."""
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
# the priming request: must stay in step with metro-ws-front.py's MANIFEST_REQUEST
DEV = {'expo-platform': 'ios', 'accept': 'application/expo+json,application/json'}
DEVICE_EXTRAS = {'expo-dev-client-id': 'F4B0E316-365A-4BAD-8AEA-9D041818725C', 'user-agent': 'fwdrn/1 CFNetwork/3600',
                 'accept-language': 'en-US,en;q=0.9', 'accept-encoding': 'gzip, deflate'}


class FakeMetro:
    """the Expo manifest for one project (mutable); counts `/`; can restart on the same port"""
    def __init__(self, port=0, delay=0.0):
        self.project = {'id': 'proj-a', 'slug': 'fwdrn-a', 'launch': '/index.ts.bundle?platform=ios&dev=true'}
        self.mode = 'manifest'      # manifest | bare | html | empty
        self.sign_response = False  # a signature header on the RESPONSE (Expo signs the manifest MIME part)
        self.pad = 0                # extra bytes in the manifest body (the revalidation budget test)
        self.status = 200
        self.delay = delay
        self.manifest_hits = 0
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
        return json.dumps({'id': 'per-request-%d' % self.manifest_hits, 'createdAt': 'per-request',
                           'runtimeVersion': 'exposdk:55.0.0',
                           'extra': {'expoClient': {'id': p['id'], 'slug': p['slug']}},
                           'launchAsset': {'url': root + p['launch']}}).encode()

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
            path = line.split(b' ')[1] if line.count(b' ') >= 2 else b'/'
            if path == b'/status':
                body = b'packager-status:running'
                c.sendall(b'HTTP/1.1 200 OK\r\nContent-Type: text/plain\r\nConnection: close\r\nContent-Length: %d\r\n\r\n' % len(body) + body)
            elif path.split(b'?')[0] == b'/':
                self.manifest_hits += 1
                if self.delay:
                    time.sleep(self.delay)
                if self.status != 200:
                    c.sendall(b'HTTP/1.1 %d nope\r\nConnection: close\r\nContent-Length: 2\r\n\r\nno' % self.status)
                elif self.mode == 'empty':
                    c.sendall(b'HTTP/1.1 200 OK\r\nContent-Type: application/expo+json\r\nConnection: close\r\nContent-Length: 0\r\n\r\n')
                elif self.mode == 'html':
                    body = b'<html>not a manifest</html>'
                    c.sendall(b'HTTP/1.1 200 OK\r\nContent-Type: text/html\r\nConnection: close\r\nContent-Length: %d\r\n\r\n' % len(body) + body)
                elif self.mode == 'bare':
                    body = json.dumps({'packager': 'bare', 'note': 'no launchAsset'}).encode()
                    c.sendall(b'HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nConnection: close\r\nContent-Length: %d\r\n\r\n' % len(body) + body)
                else:
                    body = self.manifest_body(head) + (b' ' * self.pad)
                    sig = b'Expo-Signature: sig="test", keyid="test"\r\n' if self.sign_response else b''
                    c.sendall(b'HTTP/1.1 200 OK\r\nContent-Type: application/expo+json\r\n' + sig + b'Connection: close\r\nContent-Length: %d\r\n\r\n' % len(body) + body)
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
    def start(self, upstream_port, extra_env=None, health=None):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.port = free_port()
        LAST_UPSTREAM_PORT[0] = upstream_port
        self.log = os.path.join(self.tmp.name, 'front.log')
        self.ready = os.path.join(self.tmp.name, 'ready.json')
        env = dict(os.environ, FROSTLINE_STATE=self.tmp.name, FRONT_READY_FILE=self.ready)
        if health is not None:
            env['FRONT_HEALTH_S'] = str(health)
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

    def ready_state(self, timeout=15):
        end = time.time() + timeout
        last = None
        while time.time() < end:
            try:
                d = json.load(open(self.ready))
                last = d
                if d.get('state') in ('ready', 'plain', 'failed', 'waiting'):
                    return d
            except (OSError, ValueError):
                pass
            time.sleep(0.05)
        self.fail('no ready state: %r' % last)

    def wait_ready(self, state='ready', timeout=15):
        end = time.time() + timeout
        while time.time() < end:
            try:
                d = json.load(open(self.ready))
                if d.get('state') == state:
                    return d
            except (OSError, ValueError):
                pass
            time.sleep(0.05)
        self.fail('ready never became %s: %s' % (state, open(self.ready).read() if os.path.exists(self.ready) else '(no file)'))

    def wait_hits(self, metro, n, timeout=8):
        end = time.time() + timeout
        while time.time() < end and metro.manifest_hits < n:
            time.sleep(0.05)
        return metro.manifest_hits

    def wait_log(self, text, timeout=8):
        """the background revalidation has finished (its log line is last); a loaded box must not race the count"""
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


class HeldManifest(Front):
    def test_the_device_manifest_is_answered_from_the_hold_and_revalidated_behind(self):
        m = FakeMetro()
        port = self.start(m.port)
        self.wait_ready('ready')
        self.assertEqual(m.manifest_hits, 1)                       # the front's own priming fetch
        t0 = time.time()
        head, body = request(port, self.device_headers())
        self.assertLess(time.time() - t0, 1.0)                     # at once: no Metro round trip
        self.assertEqual(json.loads(body)['extra']['expoClient']['slug'], 'fwdrn-a')
        self.assertGreaterEqual(self.wait_hits(m, 2), 2)           # ...and revalidated behind it
        self.assertTrue(self.wait_log('manifest revalidated'), 'the revalidation did not settle')
        # the answer's own line: the front writes it beside the revalidation, so it can come after that one's
        self.assertTrue(self.wait_log('the app got the held manifest'), 'the held answer was not said')
        before = m.manifest_hits
        head, body = request(port, self.device_headers())
        self.assertEqual(json.loads(body)['extra']['expoClient']['slug'], 'fwdrn-a')
        self.assertEqual(m.manifest_hits, before)                  # not another upstream request

    def test_one_differing_expo_header_is_a_different_variant(self):
        m = FakeMetro()
        port = self.start(m.port)
        self.wait_ready('ready')
        a = self.device_headers({'expo-updates-environment': 'a'})
        b = self.device_headers({'expo-updates-environment': 'b'})
        request(port, a)                                           # miss: relayed (and fetched ahead)
        request(port, b)                                           # its own miss: the other variant never served
        time.sleep(0.5)
        variants = {tuple(sorted((k, v) for k, v in (r['project'] or {}).items() if k == 'slug')) for r in self.held()['manifests']}
        self.assertGreaterEqual(len(self.held()['manifests']), 2)  # two variants held, one per client
        head, body = request(port, a)                              # both are instant afterwards
        self.assertEqual(json.loads(body)['extra']['expoClient']['slug'], 'fwdrn-a')

    def test_client_identity_headers_do_not_split_the_key(self):
        """the measured per-install headers (client id, UA, language, encoding) are exactly what the prime cannot know:
        they must not split the key, or the hold could never answer a first request (the deadline bug it exists for)"""
        m = FakeMetro()
        port = self.start(m.port)
        self.wait_ready('ready')
        _, body = request(port, dict(DEV))
        self.assertEqual(json.loads(body)['id'], 'per-request-1')  # the primed response
        self.assertTrue(self.wait_log('manifest revalidated'))
        headers = self.device_headers({'user-agent': 'another-device/9', 'expo-dev-client-id': 'other-uuid'})
        _, body = request(port, headers)
        self.assertEqual(json.loads(body)['id'], 'per-request-2')  # the revalidated response

    def test_a_credentialed_request_is_never_served_or_held(self):
        m = FakeMetro()
        port = self.start(m.port)
        self.wait_ready('ready')
        h = self.device_headers({'authorization': 'Bearer secret-token'})
        request(port, h)
        time.sleep(0.3)
        before = m.manifest_hits
        request(port, h)
        self.assertGreater(m.manifest_hits, before)                # relayed again: nothing was kept for it
        self.assertEqual(len(self.held()['manifests']), 1)         # only the priming copy, never a credentialed variant

    def test_the_hold_is_bounded_and_evicts_the_oldest(self):
        m = FakeMetro()
        port = self.start(m.port, extra_env={'FRONT_MANIFEST_MAX_VARIANTS': '2'})
        self.wait_ready('ready')
        for i in (1, 2, 3):
            h = self.device_headers({'expo-updates-environment': 'v%d' % i})
            request(port, h)
            time.sleep(0.2)
            request(port, h)
            time.sleep(0.3)
        held = self.held()['manifests']
        self.assertEqual(len(held), 2)                             # the budget
        self.assertIn('evicted', open(self.log).read())

    def test_ready_only_for_a_parsed_manifest_and_plain_for_a_bare_packager(self):
        m = FakeMetro()
        self.start(m.port)
        self.assertEqual(self.wait_ready('ready')['state'], 'ready')
        m2 = FakeMetro()
        m2.mode = 'bare'
        port = self.start(m2.port)
        d = self.wait_ready('plain')
        self.assertIn('not a manifest with a launchAsset', d['detail'])
        self.assertEqual(self.held()['manifests'], [])
        m3 = FakeMetro()
        m3.mode = 'html'
        self.start(m3.port)
        self.assertIn(self.wait_ready('failed')['state'], ('failed',))       # a 200 that is not a manifest is not ready
        m4 = FakeMetro()
        m4.mode = 'empty'
        self.start(m4.port)
        self.assertEqual(self.wait_ready('failed')['state'], 'failed')

    def test_metro_stopping_clears_the_hold_and_ready(self):
        m = FakeMetro()
        self.start(m.port, health=1)
        self.wait_ready('ready')
        time.sleep(1.6)                                            # the health loop sees Metro answering...
        m.stop()
        end = time.time() + 8
        while time.time() < end:
            d = self.ready_state()
            if d.get('state') == 'waiting' and not self.held().get('manifests'):
                break
            time.sleep(0.2)
        d = self.ready_state()
        self.assertEqual(d['state'], 'waiting')                    # ready does not outlive the copy
        self.assertEqual(self.held()['manifests'], [])
        self.assertIn('dropped', open(self.log).read())

    def test_a_signed_response_is_held_and_replayed_byte_for_byte(self):
        """r26 design change: the hold stores the exact response bytes Metro sent and replays them unchanged. There is no
        signature detection: a signed manifest replayed byte-for-byte to an identical request is as valid as when Metro
        sent it. The request-side bypass still keeps credentialed requests out of the hold."""
        m = FakeMetro()
        m.sign_response = True
        m.echo_host = True
        port = self.start(m.port, extra_env={'FRONT_PUBLIC_HOST': '127.9.9.9', 'FRONT_DEVICE_HOSTS': '127.9.9.9'})
        self.assertEqual(self.wait_ready('ready')['state'], 'ready')   # a signed answer is held like any other
        self.assertEqual(len(self.held()['manifests']), 1)
        req = self.device_headers()
        host = '127.9.9.9:%d' % m.port
        head, body = request(port, req, host=host)
        self.assertIn(b'Expo-Signature:', head)                     # the signature header goes out with the bytes
        self.assertIn(b':%d/index.ts.bundle' % m.port, body)        # the URL Metro wrote, untouched
        self.assertNotIn(b':%d/index.ts.bundle' % port, body)       # ...never the front's listen port
        self.assertTrue(self.wait_log('the app got the held manifest'))
        # a credential-bearing request is neither served nor held: it reaches Metro every time
        cred = self.device_headers({'proxy-authorization': 'Basic x'})
        before = m.manifest_hits
        request(port, cred, host=host)
        request(port, cred, host=host)
        self.assertGreaterEqual(m.manifest_hits, before + 2)
        self.assertEqual(len(self.held()['manifests']), 1)          # only the priming copy, never a credentialed variant

    def test_a_refresh_over_the_budget_drops_the_variant_and_resets_ready(self):
        m = FakeMetro()
        port = self.start(m.port, extra_env={'FRONT_MANIFEST_MAX_BODY': '4000'})
        self.wait_ready('ready')
        self.assertEqual(len(self.held()['manifests']), 1)
        m.pad = 8000                                               # the revalidation's body is over the per-copy cap
        request(port, self.device_headers())                       # served, and the revalidation behind it commits
        self.assertTrue(self.wait_log('over the hold budget'))
        end = time.time() + 8
        while time.time() < end:
            d = self.ready_state()
            if d.get('state') == 'waiting' and not self.held().get('manifests'):
                break
            time.sleep(0.2)
        self.assertEqual(self.ready_state()['state'], 'waiting')
        self.assertEqual(self.held()['manifests'], [])

    def test_metro_echoing_the_public_host_is_not_rewritten(self):
        """r26: the device-facing port equals Metro's port, so the URL Metro builds from the request's Host header plus
        its own port already names the device's address. The held bytes go out exactly as Metro sent them."""
        m = FakeMetro()
        m.echo_host = True
        port = self.start(m.port, extra_env={'FRONT_PUBLIC_HOST': '127.9.9.9', 'FRONT_DEVICE_HOSTS': '127.9.9.9'})
        self.wait_ready('ready')
        t0 = time.time()
        head, body = request(port, self.device_headers(), host='127.9.9.9:%d' % m.port)
        self.assertLess(time.time() - t0, 1.0)                     # served from the hold, no Metro round trip
        self.assertEqual(json.loads(body)['launchAsset']['url'],
                         'http://127.9.9.9:%d/index.ts.bundle?platform=ios&dev=true' % m.port)
        self.assertTrue(self.wait_log('the app got the held manifest'))

    def test_metro_dying_before_the_first_health_check_still_drops_the_hold(self):
        m = FakeMetro()
        port = self.start(m.port, health=2)
        self.wait_ready('ready')
        m.stop()                                                   # gone before the loop's first tick
        end = time.time() + 12
        while time.time() < end:
            d = self.ready_state()
            if d.get('state') == 'waiting' and not self.held().get('manifests'):
                break
            time.sleep(0.2)
        self.assertEqual(self.ready_state()['state'], 'waiting')
        self.assertEqual(self.held()['manifests'], [])
        self.assertIn('dropped', open(self.log).read())

    def test_a_changed_project_on_revalidation_drops_every_variant(self):
        m = FakeMetro()
        port = self.start(m.port)
        self.wait_ready('ready')
        m.project = {'id': 'proj-b', 'slug': 'fwdrn-b', 'launch': '/index.ts.bundle?platform=ios&dev=true&other=1'}
        _, body = request(port, self.device_headers())             # the held answer triggers revalidation against the new project
        self.assertEqual(json.loads(body)['extra']['expoClient']['id'], 'proj-a')
        end = time.time() + 8
        while time.time() < end:
            d = self.ready_state()
            if d.get('state') == 'waiting' and not self.held().get('manifests'):
                break
            time.sleep(0.2)
        self.assertEqual(self.ready_state()['state'], 'waiting')
        self.assertEqual(self.held()['manifests'], [])
        self.assertIn('different project or configuration', open(self.log).read())

    def test_a_fast_restart_with_the_same_project_is_indistinguishable_and_safe(self):
        """same port, same project fields, a fresh process: the next request may be served from the copy, and the
        revalidation behind it compares the project fields (equal) - the documented best-effort residual"""
        m = FakeMetro()
        port = self.start(m.port, health=1)
        self.wait_ready('ready')
        time.sleep(1.6)
        m.stop()
        time.sleep(1.0)
        m2 = FakeMetro(port=m.port)                                # same project
        head, body = request(port, self.device_headers())
        self.assertEqual(json.loads(body)['extra']['expoClient']['slug'], 'fwdrn-a')

    def test_a_signed_request_is_neither_held_nor_served_from_a_copy(self):
        m = FakeMetro()
        port = self.start(m.port)
        self.wait_ready('ready')
        h = self.device_headers({'expo-expect-signature': '1'})
        request(port, h)
        time.sleep(0.3)
        before = m.manifest_hits
        request(port, h)
        self.assertGreater(m.manifest_hits, before)
        self.assertEqual(len(self.held()['manifests']), 1)         # only the priming copy, never a signed variant

    def test_a_dead_metro_is_ready_failed_not_stuck_waiting(self):
        dead = free_port()
        self.start(dead)
        d = self.wait_ready('failed')
        self.assertIn('nothing answers', d['detail'])
        self.assertEqual(self.held()['manifests'], [])


class Limits(Front):
    """r27 (root's fix list): `ready` must not outlive the last servable copy (expiry included; a store after a drop
    publishes it again), and the hold stays within its total byte budget across variants and refreshes."""

    def test_the_last_copy_expiring_removes_it_and_resets_ready(self):
        m = FakeMetro()
        self.start(m.port, extra_env={'FRONT_MANIFEST_SERVE_S': '1'}, health=1)
        self.wait_ready('ready')
        self.assertEqual(len(self.held()['manifests']), 1)
        end = time.time() + 8
        while time.time() < end:
            if self.held().get('manifests') == [] and self.ready_state().get('state') == 'waiting':
                break
            time.sleep(0.2)
        self.assertEqual(self.held()['manifests'], [])              # expired: REMOVED, not merely hidden
        self.assertEqual(self.ready_state()['state'], 'waiting')    # ready did not outlive the copy
        self.assertIn('expired', open(self.log).read())

    def test_a_store_after_a_drop_publishes_ready_again(self):
        m = FakeMetro()
        port = self.start(m.port, health=1)
        self.wait_ready('ready')
        time.sleep(1.6)                                             # the health loop sees Metro answering
        m.stop()
        end = time.time() + 8
        while time.time() < end and self.ready_state().get('state') != 'waiting':
            time.sleep(0.2)
        self.assertEqual(self.ready_state()['state'], 'waiting')
        FakeMetro(port=m.port)                                      # Metro comes back, same project
        request(port, self.device_headers())                        # relayed; the live answer is stored
        end = time.time() + 8
        while time.time() < end and self.ready_state().get('state') != 'ready':
            time.sleep(0.2)
        self.assertEqual(self.ready_state()['state'], 'ready')      # recovery publishes ready again
        self.assertEqual(len(self.held()['manifests']), 1)

    def test_the_hold_stays_within_the_total_budget_across_variants_and_refreshes(self):
        m = FakeMetro()
        m.pad = 3000                                                # every body ~3.25 KB against a 9 KB hold
        port = self.start(m.port, extra_env={'FRONT_MANIFEST_MAX_BYTES': '9000'})
        self.wait_ready('ready')
        for i in range(1, 5):                                       # four variants: insertion evicts to the budget
            h = self.device_headers({'expo-updates-environment': 'v%d' % i})
            request(port, h)
            time.sleep(0.4)
            request(port, h)
            time.sleep(0.4)
            total = sum(r['bytes'] for r in self.held()['manifests'])
            self.assertLessEqual(total, 9000, 'the hold exceeded its byte budget: %d' % total)
        m.pad = 6000                                                # refreshes come back larger; the accounting is at store
        for i in range(1, 5):
            h = self.device_headers({'expo-updates-environment': 'v%d' % i})
            request(port, h)                                        # served, the revalidation behind it commits or drops
            time.sleep(0.5)
        time.sleep(1.0)
        total = sum(r['bytes'] for r in self.held()['manifests'])
        self.assertLessEqual(total, 9000, 'concurrent refreshes exceeded the byte budget: %d' % total)

    def test_two_simultaneous_refreshes_never_exceed_the_budget(self):
        """r27 read fix: the budget test above is sequential. Two refreshes racing to store must still leave the total
        at or under the budget - sampled in a watcher while they are in flight, not only after."""
        m = FakeMetro()
        m.pad = 3000                                                # ~3.25 KB each: two fit in the 9 KB hold
        port = self.start(m.port, extra_env={'FRONT_MANIFEST_MAX_BYTES': '9000'})
        self.wait_ready('ready')
        for i in (1, 2):                                            # two variants stored
            h = self.device_headers({'expo-updates-environment': 'v%d' % i})
            request(port, h)
            time.sleep(0.3)
            request(port, h)
        m.pad = 6000                                                # each refresh alone ~6.25 KB; both ~12.5 KB > 9 KB
        overshoot, stop = [], threading.Event()

        def watch():
            while not stop.is_set():
                total = sum(r['bytes'] for r in self.held()['manifests'])
                if total > 9000:
                    overshoot.append(total)
                time.sleep(0.02)

        w = threading.Thread(target=watch, daemon=True)
        w.start()
        self.addCleanup(w.join, 10)                                 # last in, first out: stopped and joined before the folder goes
        self.addCleanup(stop.set)
        barrier, results = threading.Barrier(2), []

        def refresh(i):
            h = self.device_headers({'expo-updates-environment': 'v%d' % i})
            barrier.wait()
            head, _ = request(port, h)
            results.append(head)

        th = [threading.Thread(target=refresh, args=(i,)) for i in (1, 2)]
        for t in th:
            t.start()
        for t in th:
            t.join(30)
        time.sleep(1.5)                                             # let both revalidations commit behind the answers
        stop.set()
        w.join(10)                                                  # never still reading when the test's folder is removed
        self.assertEqual(len(results), 2)                           # both requests were served
        self.assertEqual(overshoot, [], 'simultaneous refreshes exceeded the byte budget: %s' % overshoot[:3])
        total = sum(r['bytes'] for r in self.held()['manifests'])
        self.assertLessEqual(total, 9000, 'simultaneous refreshes left %d held bytes' % total)


if __name__ == '__main__':
    unittest.main()
