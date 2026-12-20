#!/usr/bin/env python3
"""live_smoke.py: an end-to-end check of a running canvas server (review/live/live.py), over its HTTP surface only.

    live_smoke.py URL --token-file FILE [--device NAME] [--scene] [--drive] [--timeout S]

It needs no browser and no node, only python3, so it runs on a lab or a kit box (canary-lite, once the kit ships live.py) as well
as here. Each check prints one line, PASS or FAIL, and the exit code is 0 only when all of them pass:

  devices    GET /v1/devices answers with the device (NAME, else the first one), and says scene true when --scene asks for it
  frames     the device's stream carries a picture: a frames record with a JPEG or PNG body and its size
  scene      (--scene) the stream carries the device's scene from its start: a HELLO with a size, then a SNAPSHOT
  canvaskit  (--scene) canvaskit.js and the wasm's gzipped pieces are served under their pins, and are the pinned bytes
  drive      (--drive) take the device's input lease, tap the status bar (scrolls a list to its top, changes nothing else),
             see the tap answered on the stream as an input that went, and give the device back; a second lease is then free

The browser-level smoke (a real page over a link with delay and loss) is review/tests/link/smoke-ck.mjs, run under rig.sh.
"""
from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / 'live'))
import live  # noqa: E402  (its pins and piece size; nothing of it runs here)


class Smoke:
    def __init__(self, base: str, token: str, timeout: float = 30.0, out=print):
        self.base, self.token, self.timeout, self.out = base.rstrip('/'), token, timeout, out
        self.failed: list[str] = []

    def check(self, name: str, ok: bool, detail: str) -> bool:
        self.out('%s %s: %s' % ('PASS' if ok else 'FAIL', name, detail))
        if not ok:
            self.failed.append(name)
        return ok

    def call(self, method: str, path: str, body: dict | None = None, auth: bool = True) -> tuple[int, bytes]:
        req = urllib.request.Request(self.base + path, method=method, data=json.dumps(body).encode() if body is not None else None,
                                     headers={**({'Authorization': 'Bearer ' + self.token} if auth else {}),
                                              **({'Content-Type': 'application/json'} if body is not None else {})})
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as r:
                return r.status, r.read()
        except urllib.error.HTTPError as e:
            return e.code, e.read()

    def records(self, query: str, until, during=None) -> list[tuple[dict, bytes]]:
        """the stream's records until until(records) is true, or the timeout; during(records) runs once, after the first record"""
        got: list[tuple[dict, bytes]] = []
        req = urllib.request.Request(self.base + '/v1/stream?d=' + query, headers={'Authorization': 'Bearer ' + self.token})
        end = time.monotonic() + self.timeout
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as r:
                while time.monotonic() < end and not until(got):
                    line = r.readline()
                    if not line:
                        break
                    head = json.loads(line)
                    got.append((head, r.read(head['bytes']) if head.get('bytes') else b''))
                    if during and len(got) == 1:
                        during(got)
        except (OSError, ValueError) as e:   # a timeout or an end mid-record: what came is judged
            got.append(({'error': str(e)}, b''))
        return got

    def devices(self, name: str | None, scene: bool) -> str | None:
        code, body = self.call('GET', '/v1/devices')
        reply = json.loads(body) if code == 200 else {}
        names = [d.get('name') for d in reply.get('devices') or []]
        pick = name if name in names else (names[0] if names and not name else None)
        self.check('devices', pick is not None and (not scene or reply.get('scene') is True),
                   '%d: %s; scene %s' % (code, ', '.join(map(str, names)) or 'none', reply.get('scene')))
        return pick

    def frames(self, name: str):
        got = self.records(name + ':frames', lambda g: any(h.get('source') == 'frames' and b for h, b in g))
        pic = next(((h, b) for h, b in got if h.get('source') == 'frames' and b), None)
        ok = pic is not None and pic[1][:2] in (b'\xff\xd8', b'\x89P') and int(pic[0].get('w') or 0) > 0 and int(pic[0].get('h') or 0) > 0
        self.check('frames', ok, 'a %s picture %sx%s' % ('JPEG' if pic and pic[1][:2] == b'\xff\xd8' else 'PNG' if pic else 'no',
                                                         pic[0].get('w') if pic else '-', pic[0].get('h') if pic else '-'))

    def scene(self, name: str):
        def seen(g):
            hello = next((i for i, (h, _) in enumerate(g) if h.get('source') == 'scene' and 'scene' in h), None)
            return hello is not None and any(h.get('source') == 'scene' and (h.get('tag') == 'snapshot' or 'checkpoint' in h)
                                             for h, _ in g[hello + 1:])
        got = self.records(name + ':scene', seen)
        hello = next((h for h, _ in got if h.get('source') == 'scene' and 'scene' in h), {})
        self.check('scene', seen(got) and int(hello.get('w') or 0) > 0,
                   'HELLO %sx%s, then %d scene records' % (hello.get('w'), hello.get('h'), sum(h.get('source') == 'scene' for h, _ in got)))

    def canvaskit(self, pins: dict[str, str]):
        js = self.get('/canvaskit/%s/canvaskit.js' % pins['canvaskit.js'][:12])
        pieces, n = [], 0
        while n < 1000:
            b = self.get('/canvaskit/%s/%d.gz' % (pins['canvaskit.wasm'][:12], n))
            if b is None:
                break
            pieces.append(b)
            n += 1
            if len(b) < live.CANVASKIT_PIECE:
                break
        try:
            wasm = gzip.decompress(b''.join(pieces)) if pieces else b''
        except (OSError, EOFError):
            wasm = b''
        sha = lambda b: hashlib.sha256(b).hexdigest()   # noqa: E731
        self.check('canvaskit', js is not None and sha(js) == pins['canvaskit.js'] and sha(wasm) == pins['canvaskit.wasm'],
                   'canvaskit.js %s; wasm from %d pieces %s' % ('pinned' if js and sha(js) == pins['canvaskit.js'] else 'NOT the pin',
                                                                n, 'pinned' if wasm and sha(wasm) == pins['canvaskit.wasm'] else 'NOT the pin'))

    def get(self, path: str) -> bytes | None:
        try:
            with urllib.request.urlopen(urllib.request.Request(self.base + path), timeout=self.timeout) as r:
                return r.read()
        except urllib.error.HTTPError:
            return None

    def drive(self, name: str):
        code, body = self.call('POST', '/v1/d/%s/lease' % name, {})
        lease = json.loads(body).get('lease') if code == 200 else None
        if not self.check('drive', lease is not None, 'lease %d' % code) or lease is None:
            return
        sent = {}

        def tap(_):
            sent['code'] = self.call('POST', '/v1/d/%s/input' % name, {'lease': lease, 'kind': 'tap', 'x': 200, 'y': 14})[0]
        got = self.records(name + ':frames', lambda g: any(h.get('source') == 'input' and 'ok' in h for h, _ in g), during=tap)
        went = next((h for h, _ in got if h.get('source') == 'input' and 'ok' in h), {})
        code, body = self.call('DELETE', '/v1/d/%s/lease' % name, {'lease': lease, 'note': 'live_smoke: tapped the status bar'})
        again, again_body = self.call('POST', '/v1/d/%s/lease' % name, {})
        if again == 200:
            self.call('DELETE', '/v1/d/%s/lease' % name, {'lease': json.loads(again_body)['lease']})
        self.check('drive', sent.get('code') == 202 and went.get('ok') is True and went.get('kind') == 'tap' and code == 200 and again == 200,
                   'tap %s, answered %s, given back %d, free again %d' % (sent.get('code'), went.get('ok'), code, again))


def main(argv: list[str] | None = None, out=print) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    ap.add_argument('url')
    ap.add_argument('--token-file', required=True)
    ap.add_argument('--device')
    ap.add_argument('--scene', action='store_true', help='the server runs with --scene and --canvaskit')
    ap.add_argument('--drive', action='store_true', help='take over the device for one tap, then give it back')
    ap.add_argument('--timeout', type=float, default=30.0)
    a = ap.parse_args(argv)
    s = Smoke(a.url, Path(a.token_file).read_text().strip(), a.timeout, out)
    return run(s, a.device, a.scene, a.drive)


def run(s: Smoke, device: str | None, scene: bool, drive: bool, pins: dict[str, str] | None = None) -> int:
    name = s.devices(device, scene)
    if name is not None:
        s.frames(name)
        if scene:
            s.scene(name)
            s.canvaskit(pins or live.CANVASKIT_SHA256)
        if drive:
            s.drive(name)
    s.out('SMOKE %s' % ('PASS' if not s.failed else 'FAIL: ' + ', '.join(s.failed)))
    return 1 if s.failed else 0


if __name__ == '__main__':
    sys.exit(main())
