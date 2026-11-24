#!/usr/bin/env python3
"""B10 RN proofs: a loopback packager that replays a Metro response cache (metro-cache-proxy-v2 layout: <sha256(key)>.meta/.body,
key "METHOD TARGET ae=identity") with a delay on chosen bundle requests. Operator-owned, on the proof box only (the device box starts
no packager). It answers GET /status itself and, like Metro, names the request's Host in the cached manifest (127.0.0.1:<cached port>).

rn-packager.py --port P --cache DIR [--cached-port 18081] [--bundle-delays S1,S2,...]
  --bundle-delays: seconds before answering the 1st, 2nd, ... request for a *.bundle path (the last value repeats). The cold
  fixture delays the first (the prewarm sees a bundle that takes over 60 s); the deferred fixture answers the prewarm at once and
  delays the app's own fetch, so its content comes after the native observer's content timeout.
"""
import argparse, hashlib, json, os, socket, sys, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ap = argparse.ArgumentParser(description=__doc__)
ap.add_argument('--port', type=int, required=True)
ap.add_argument('--cache', required=True)
ap.add_argument('--cached-port', type=int, default=18081)
ap.add_argument('--bundle-delays', default='0')
ap.add_argument('--log', default='')
a = ap.parse_args()
DELAYS = [float(x) for x in a.bundle_delays.split(',')]
OLD, NEW = b'127.0.0.1:%d' % a.cached_port, b'127.0.0.1:%d' % a.port
count = {'bundle': 0}
lock = threading.Lock()


def log(**kw):
    line = json.dumps(dict(t=round(time.time(), 3), port=a.port, **kw))
    print(line, flush=True)
    if a.log:
        with open(a.log, 'a') as f:
            f.write(line + '\n')


def entry(method, target):
    key = '%s %s ae=identity' % (method, target)
    d = hashlib.sha256(key.encode()).hexdigest()
    meta, body = os.path.join(a.cache, d + '.meta'), os.path.join(a.cache, d + '.body')
    if not (os.path.isfile(meta) and os.path.isfile(body)):
        return None
    return json.load(open(meta)), body


class H(BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'

    def log_message(self, *args):
        pass

    def answer(self, head_only):
        path = self.path
        if path.split('?')[0] in ('/status', '/status/'):
            body = b'packager-status:running'
            self.send_response(200); self.send_header('Content-Type', 'text/plain'); self.send_header('Content-Length', str(len(body)))
            self.send_header('Connection', 'close'); self.end_headers()
            if not head_only:
                self.wfile.write(body)
            log(req=path, status=200)
            return
        if self.headers.get('Upgrade', '').lower() == 'websocket':
            self.send_response(404); self.send_header('Content-Length', '0'); self.send_header('Connection', 'close'); self.end_headers()
            return
        e = entry('HEAD' if head_only else 'GET', path) or (entry('GET', path) if head_only else None)
        if e is None:
            self.send_response(404); self.send_header('Content-Length', '0'); self.send_header('Connection', 'close'); self.end_headers()
            log(req=path[:160], status=404, miss=True)
            return
        meta, body_path = e
        host = (self.headers.get('Host') or '').strip().encode() or NEW
        delay = 0.0
        if '.bundle' in path:
            with lock:
                n = count['bundle']; count['bundle'] += 1
            delay = DELAYS[min(n, len(DELAYS) - 1)]
            log(req=path[:120], bundle_request=n + 1, delay_s=delay)
            time.sleep(delay)
        body = open(body_path, 'rb').read()
        ctype = ''
        self.send_response(int(meta['status']))
        for k, vs in (meta.get('headers') or {}).items():
            if k.lower() in ('content-length', 'transfer-encoding', 'connection', 'date', 'keep-alive'):
                continue
            for v in (vs if isinstance(vs, list) else [vs]):
                v = v.replace(OLD.decode(), host.decode())
                if k.lower() == 'content-type':
                    ctype = v
                self.send_header(k, v)
        if 'javascript' not in ctype and len(body) < (4 << 20):
            body = body.replace(OLD, host)   # like Metro: the manifest (launchAsset, hostUri) names the Host the request used
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Connection', 'close')
        self.end_headers()
        if not head_only:
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                pass
        log(req=path[:120], status=meta['status'], bytes=len(body), delayed=delay)

    def do_GET(self):
        self.answer(False)

    def do_HEAD(self):
        self.answer(True)


srv = ThreadingHTTPServer(('127.0.0.1', a.port), H)
srv.daemon_threads = True
log(listening=True, cache=a.cache, delays=DELAYS)
srv.serve_forever()
