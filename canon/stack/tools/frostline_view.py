#!/usr/bin/env python3
"""frostline_view.py (lab 4 L4-0202, canon 4.36): `frostline view`, watch and touch this host's devices from a browser.

The host side of the remote device host contract in the 11-13 design study (DESIGN-t3code-device-panel.md section 3,
option (c)). Phase 1 (L4-0202): MJPEG and buffered touch. Phase 2 (lab 4 t76, L4-0207): an H.264 stream in serve-sim's AVCC
envelopes (the kit's ffmpeg, libx264 ultrafast/zerolatency, one encoder per stream, released when the viewer goes), a live
finger (begin/move/end reach the app as they arrive, as partial injector plans), HID keys and typed text without a CLI
round trip, and a viewer that lists and switches devices. Lab 4 t77: one shared H.264 encoder per device (L4-0214; a joining
viewer decodes at once from the cached group of pictures), named free slots instead of every old session (L4-0213), and
rotate / back on the input socket and the page (L4-0216). T3 Code's Device panel drives this server as a remote host.

  frostline view                         serve on 127.0.0.1:7447 (loopback); watch over  ssh -L 7447:127.0.0.1:7447 BOX
  frostline view --listen 100.x.y.z:7447   another address (a Tailscale IP): explicit, token still required
  frostline view --new-token             a new token, printed once on a terminal (only its hash is kept)
  frostline view --new-token --token-file F   the same, into a new mode-600 file (no terminal needed)
  frostline view --public-origin https://live.example.com --public-page https://example.com/ --trust-proxy cloudflare
                                         behind a tunnel (cloudflared) that keeps Host: that one name is accepted too
  frostline view visitor add --device d1 --expires 3d --label NAME --out F   a private link for one invited visitor

Routes (every /v1 route needs the token: `Authorization: Bearer TOKEN`, or the cookie POST /v1/login sets):
  GET  /                                  the viewer page (static; it asks for the token, or reads it from #t=...)
  POST /v1/login                          bearer -> an HttpOnly SameSite=Strict cookie (for <img> and WebSocket)
  GET  /visit                             the page for an invited visitor (#k=KEY); framable only by --public-page
  POST /v1/visit                          {key} -> a visitor cookie for the key's one device (lab 4 t89): only that device's
                                          screenshot, streams, input and attach, /v1/host and its /v1/devices row; one
                                          browser per key at a time (409 until --visitor-idle passes); 429 after 10 failures
  GET  /v1/host                           name, version, contract 2, stream and input capabilities
  GET  /v1/devices                        the devices (sessions on this host, plus a free slot to open)
  POST /v1/devices/{id}/open              {app?, appearance?} -> 202 {opId}; GET /v1/ops/{opId} for progress
  POST /v1/devices/{id}/attach            200 when the session is live
  POST /v1/devices/{id}/close             {shutdown: bool}: shutdown ends the session (frostline down); else drops viewers
  GET  /v1/devices/{id}/screenshot.png    the upright PNG (frostline screenshot -)
  GET  /v1/devices/{id}/stream.avcc       H.264 in serve-sim envelopes (u32 BE length incl. tag, u8 tag, payload): 4 JPEG seed,
                                          1 avcC, 2 keyframe, 3 delta (AVCC NAL units); only presented frames (?fps= cap,
                                          default 60), the newest frame again every 1 s (keepalive); one encoder per device
                                          shared by its viewers, a joiner gets the seed + avcC + cached keyframe and deltas
  GET  /v1/devices/{id}/stream.mjpeg      multipart JPEG, one part per frame DisplayHost presented (?fps= cap, default 30)
  WS   /v1/devices/{id}/input             serve-sim tagged input: 0x03 touch, 0x04 button (back; home/lock refused), 0x06 key,
                                          0x07 orientation (frostline rotate, then a new 0x82), (0x10 text: Frostline extension);
                                          ?touch=live (default) streams the finger, ?touch=buffered is phase 1
  GET  /v1/devices/{id}/agent             the pinned CLI launcher for agents
  GET  /v1/stats                          per-stream frames and bytes (measurement)

Security: loopback by default; any other --listen is explicit, 0.0.0.0/:: is refused without --i-understand-public. One random
256-bit token, shown once on a terminal (at creation and --new-token) and never stored: STATE/view/token.sha256 (0600) keeps only
its hash (lab 4 L4-0233), compared in constant time; the login cookie is an HMAC under a key that lives only in the viewer process
(a restart logs browsers out). On loopback the Host header must be a loopback name (DNS rebinding). Cookie-authenticated POSTs and
WebSockets must come from this origin. No exec, file or install routes: app install stays `frostline add` / `push-file`. Input
is never logged. Opening, closing, screenshots and buffered input are CLI calls (stack/tools/frostline.py), so the CLI's
rules hold for them. Live touch, HID keys and HID-typable text write injector plans directly (the CLI's own plan protocol:
STATE/input.lock, the session's plan counter, frostline-input-plan-N.bin), so they skip the per-call CLI start (about 200 ms)
and the session transcript; the plans and results are deleted once the injector has run them.
"""
import argparse
import contextlib
import base64
import hashlib
import hmac
import io
import ipaddress
import json
import mmap
import math
import os
import queue
import re
import secrets
import signal
import socket
import stat
import struct
import subprocess
import sys
import threading
import tempfile
import time
import uuid
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

HERE = Path(__file__).resolve().parent
CLI = HERE / 'frostline.py'
sys.path.insert(0, str(HERE))
import frostline_config as FC   # noqa: E402
import frostline_devices as DEV   # noqa: E402

CONTRACT = 2
DEFAULT_LISTEN = '127.0.0.1:7447'
SCREEN = (402, 874)
MAGIC = 0x52504c46   # 'FLPR' (frostline_record.HDR)
HDR = struct.Struct('<IIQQQddIIII')
WS_GUID = '258EAFA5-E914-47DA-95CA-C5AB0DC85B11'
MAX_VIEWERS = 4
TAP_SLOP_PT = 10.0
LIVE_MOVE_MS = 8          # live finger: at most one move plan per 8 ms (the injector polls every 2 ms while active)
LIVE_MIN_HOLD_MS = 40     # a begin+end with no moves becomes a press of at least this long
AVCC_FPS = 60
KEEPALIVE_S = 1.0
WATCH_RETENTION_S = 3600
WATCH_INTERVAL_S = 0.5
READ_WRITE_TIMEOUT_S = 2.0
NO_SESSION_GIVEN = object()
FRAME_META = 5
WATCH_SNAPSHOT = 'viewer-last-frame.bin'
WATCH_CLIP = 'viewer-clip.mkv'
STEP_FRAME_LIMIT = 80
CLIP_BYTES_LIMIT = 32 * 1024 * 1024
REOPEN_CHECK_S = 0.25   # how often a waiting FrameSource looks for frame files a relaunch replaced
AVCC_GOP = 300            # L4-0214: a keyframe at least every 300 frames, so a joining viewer's cache stays short
AVCC_SUB_QUEUE = 400      # envelopes a viewer may lag before it is dropped (it reconnects from the cache)
AVCC_JOIN_GOP = 30        # a joiner gets the cached GOP when it is this short; else the encoder restarts (an IDR for all)
# HID keyboard usages (page 0x07) -> frostline key names (frostline.py KEYS)
# L4-0216: serve-sim's 0x04 buttons this host can press, mapped to CLI commands. Frostline has no SpringBoard, so `home`,
# `lock` and `app_switcher` do nothing on its devices (an HID consumer Menu key reaches the app and changes nothing) and
# are refused; `back` (a Frostline extension: the CLI's one-step navigation back) is the hardware-like button it has.
BUTTONS = {'back': ['back']}
ORIENTATIONS = {'portrait': 'portrait', 'portrait_upside_down': 'upside-down', 'landscape_left': 'landscape-left',
                'landscape_right': 'landscape-right'}   # serve-sim's 0x07 names -> `frostline rotate`
HID_NAMES = {40: 'return', 41: 'escape', 42: 'backspace', 43: 'tab', 44: 'space', 79: 'right', 80: 'left', 81: 'down', 82: 'up',
             74: 'home', 75: 'pageup', 76: 'forwarddelete', 77: 'end', 78: 'pagedown'}
HID_NAMES.update({4 + i: chr(ord('a') + i) for i in range(26)})
HID_NAMES.update({30 + i: str((i + 1) % 10) for i in range(10)})
HID_NAMES.update({57 + i: 'f%d' % i for i in range(1, 13)})


def log(*a):
    print('frostline-view', time.strftime('%H:%M:%S'), *a, file=sys.stderr, flush=True)


def kit_version():
    home = Path(os.environ.get('FROSTLINE_HOME') or HERE.parents[1])
    rel = FC.kit_release(home)
    return rel.split()[-1] if rel else '0'


# ------------------------------------------------------------------------------------------------ token and listen rules

def control_name(tab):
    import frostline_users as USERS
    user = USERS.caller()
    return ('Viewer ' + tab[:6]) if not user else ('%s (viewer %s)' % (user, tab[:6]))


def view_dir(state):
    """lab 4 L4-0224: STATE/view; on a multi-user box each member's own STATE/view/users/<caller>/ (their own token: the
    shared token would let a member drive every device through a viewer an admin started)"""
    import frostline_users as USERS
    who = USERS.caller()
    if who is not None and USERS.multi_user():
        return Path(state) / 'view' / 'users' / who
    return Path(state) / 'view'


def free_names(n):
    """lab 4 DOGFOOD-1 #3: the stopped devices a viewer offers to open: on a shared box the member's own (bob, bob-2 ...;
    shared d1..dN are refused to members there), else d1..dN"""
    import frostline_users as USERS
    who = USERS.caller()
    if who is not None and USERS.multi_user():
        return USERS.own_devices(who)[:max(1, n)]
    return ['d%d' % i for i in range(1, n + 1)]


def input_refused(state, dev):
    """lab 4 L4-0228 (#438 review H2): live input writes plans straight into the device's folder, past the CLI's ownership
    check, so the same check runs here: (message, next) when this viewer's member may not drive DEV, else None"""
    import frostline_users as USERS
    who = USERS.caller()
    if who is None or not USERS.multi_user():
        return None
    name = None if dev == 'solo' else dev
    return USERS.device_check('input', name, Path(state) / 'devices' / dev if name else None, who, True, USERS.is_admin(who))


def member_port_range(n=20):
    """L4-0232 (team decision b): on a shared box each member's viewer gets its own port: 7448 + (uid mod 1000), then the
    next free ones (N tries). None for the service user / single-user boxes (7447 as before)."""
    import pwd
    import frostline_users as USERS
    who = USERS.caller()
    if who is None or not USERS.multi_user():
        return None
    try:
        uid = pwd.getpwnam(who).pw_uid
    except KeyError:
        return None
    base = 7448 + uid % 1000
    return [base + k for k in range(n)]


def token_path(state):
    """lab 4 L4-0233 (#438 second review N2): the token's sha256, never the token. Every member's code runs as the service user
    and can read the state, so a usable token on disk was another member's live input; a hash is not."""
    return view_dir(state) / 'token.sha256'


def minted_path(state):
    """lab 4 L4-0244 (#438 review #4 R5): the digest of the token this kit minted. Kits before it wrote token.sha256 alone, also
    when they converted a plaintext token any member's code could have copied; a hash without this mark is rotated on a team box."""
    return view_dir(state) / 'token.minted'


def legacy_token_path(state):
    return view_dir(state) / 'token'


def digest(token):
    return hashlib.sha256(token.encode()).hexdigest()


def _write_private(p, text):
    tmp = p.with_name('.%s.%d' % (p.name, os.getpid()))
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, 'w') as f:
        f.write(text + '\n')
    os.replace(tmp, p)


def _shared_box():
    """True on a team box (frostline_users.multi_user: the frostline-users group exists)"""
    try:
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        import frostline_users
        return bool(frostline_users.multi_user())
    except Exception:
        return False


def ensure_token(state, rotate=False):
    """(token, created): a new token (returned once, to be shown once) when there is none or ROTATE, else (None, False). Only
    its hash is written (0600, in a 0700 folder); a hash file anyone else can read is refused. A plaintext token file from an
    older kit is turned into its hash and removed (that token keeps working; --new-token shows a new one); on a team box it
    is removed and a new token made instead (L4-0240)."""
    p = token_path(state)
    p.parent.mkdir(parents=True, exist_ok=True)
    os.chmod(p.parent, 0o700)   # this one directory only
    old = legacy_token_path(state)
    if old.exists() and not p.exists() and not rotate and _shared_box():
        # lab 4 L4-0240 (#438 review #3 R5): on a shared box any member's code could have copied the plaintext file before the
        # upgrade, so it is not kept as the credential: removed, and a new token is made (shown once, like --new-token)
        old.unlink()
    if old.exists() and not p.exists() and not rotate:
        tok = old.read_text().strip()
        if len(tok) >= 32:
            _write_private(p, digest(tok))
        old.unlink()
    elif old.exists():
        old.unlink()
    if p.exists() and not rotate and _shared_box():
        try:
            mark = minted_path(state).read_text().strip()
        except OSError:
            mark = None
        if mark != p.read_text().strip():   # L4-0244 (review #4 R5): a hash an older kit wrote (maybe of a copied token)
            rotate = True
    if p.exists() and not rotate:
        st = p.stat()
        if st.st_mode & 0o077:
            raise SystemExit('frostline view: %s is mode %o; it must be 600 (chmod 600 it, or frostline view --new-token)' %
                             (p, st.st_mode & 0o777))
        if len(p.read_text().strip()) == 64:
            return None, False
    tok = secrets.token_urlsafe(32)   # 256 bits
    _write_private(p, digest(tok))
    _write_private(minted_path(state), digest(tok))   # L4-0244: minted by this kit (a crash before this line only rotates again)
    return tok, True


class Credential:
    """the stored token hash (re-read when the file changes, so `frostline view --new-token` on a terminal also rotates a running
    viewer) and the cookie key, random per viewer process and never written anywhere"""

    def __init__(self, path=None, token=None):
        self.path, self.fixed = path, (digest(token) if token else None)
        self.key = secrets.token_bytes(32)
        self._seen, self._digest = None, None

    def digest(self):
        if self.fixed:
            return self.fixed
        try:
            st = os.stat(self.path)
            if (st.st_ino, st.st_mtime_ns, st.st_size) != self._seen:
                self._digest = Path(self.path).read_text().strip()
                self._seen = (st.st_ino, st.st_mtime_ns, st.st_size)
        except OSError:
            return None
        return self._digest if self._digest and len(self._digest) == 64 else None

    def bearer_ok(self, token):
        d = self.digest()
        return bool(d) and hmac.compare_digest(digest(token).encode(), d.encode())

    def cookie(self):
        return hmac.new(self.key, b'frostline-view-cookie-v2:' + (self.digest() or '').encode(), hashlib.sha256).hexdigest()


def parse_listen(text, public_ok=False):
    """'HOST:PORT' -> (host, port, loopback). Wildcard addresses need public_ok; names other than localhost are refused (bind
    to an address you can name: the loopback, a Tailscale or LAN IP)."""
    m = re.fullmatch(r'\[?([0-9A-Za-z.:-]+?)\]?:(\d{1,5})', text or '')
    if not m:
        raise ValueError('--listen HOST:PORT (for example 127.0.0.1:7447)')
    host, port = m.group(1), int(m.group(2))
    if not 0 < port < 65536:
        raise ValueError('port out of range')
    if host == 'localhost':
        host = '127.0.0.1'
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        raise ValueError('--listen takes an IP address, not a name (%s)' % host)
    if ip.is_unspecified and not public_ok:
        raise ValueError('refusing %s (every interface): pass a specific address, or --i-understand-public' % host)
    return host, port, ip.is_loopback


LOOPBACK_HOSTS = ('127.0.0.1', 'localhost', '[::1]')


def host_ok(header, port, loopback, public=()):
    """DNS rebinding: on loopback, the Host header must name the loopback. lab 4 t89: or exactly one of PUBLIC, the names given
    with --public-origin (a tunnel that keeps the browser's Host, e.g. cloudflared): any other name is still refused."""
    h = (header or '').strip().lower()
    if h and h in public:
        return True
    if not loopback:
        return True
    return any(h == '%s:%d' % (n, port) or h == n for n in LOOPBACK_HOSTS)


# ------------------------------------------------------------------------------------------------ invited visitors (lab 4 t89)

VISITOR_IDLE_S = 900
FAIL_WINDOW_S, FAIL_MAX = 300, 10


class VisitError(Exception):
    def __init__(self, code, error, message=''):
        super().__init__(message or error)
        self.code, self.error, self.message = code, error, message


def visitors_path(state):
    return view_dir(state) / 'visitors.json'


def _load_visitors(state):
    p = visitors_path(state)
    try:
        st = p.stat()
    except OSError:
        return []
    if st.st_mode & 0o077:
        raise SystemExit('frostline view: %s is mode %o; it must be 600' % (p, st.st_mode & 0o777))
    try:
        return list(json.loads(p.read_text()).get('visitors') or [])
    except (OSError, ValueError):
        return []


def _save_visitors(state, recs):
    p = visitors_path(state)
    p.parent.mkdir(parents=True, exist_ok=True)
    os.chmod(p.parent, 0o700)
    _write_private(p, json.dumps({'visitors': recs}, indent=1))


@contextlib.contextmanager
def _visitor_lock(state):
    import fcntl
    directory = view_dir(state)
    directory.mkdir(mode=0o700, exist_ok=True, parents=True)
    with (directory / 'visitors.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def visitor_add(state, device, expires_s, label='', now=None, session=None, control=False, member=None):
    """(key, record): a new visitor key for DEVICE, valid EXPIRES_S seconds. Only the key's hash is stored; the key is
    returned once."""
    if not VALID_DEV.fullmatch(device or ''):
        raise ValueError('bad device %r' % device)
    if not 60 <= expires_s <= 30 * 86400:
        raise ValueError('expiry must be between 1 minute and 30 days')
    now = time.time() if now is None else now
    key = None if member else secrets.token_urlsafe(24)
    rec = {'id': secrets.token_hex(4), 'device': device, 'label': str(label)[:80],
           'created': now, 'expires': now + expires_s}
    if member:
        import pwd
        import frostline_users as USERS
        if not session or not USERS.in_group(member, USERS.USERS_GROUP):
            raise ValueError('choose a team member and a live device session')
        path = Path(state) / ('session.json' if device == 'solo' else f'devices/{device}/session.json')
        try:
            source = json.loads(path.read_text())
        except (OSError, ValueError):
            raise ValueError('open the device before sharing it') from None
        actor, _ = USERS.read_actor()
        if not actor or source.get('id') != session or USERS.device_owner(state, device, source) != actor:
            raise ValueError('named sharing requires a session with a member owner')
        try:
            rec.update(member=member, member_uid=pwd.getpwnam(member).pw_uid)
        except KeyError:
            raise ValueError('unknown team member') from None
    else:
        rec['hash'] = digest(key)
    if session:
        rec.update(session=session, control=control)
    with _visitor_lock(state):
        recs = [r for r in _load_visitors(state) if r.get('expires', 0) > now]
        recs.append(rec)
        _save_visitors(state, recs)
    return key, rec



def share_session(state, device):
    """In team mode only the active session's owner can grant its reads."""
    import frostline_users as USERS
    if not USERS.multi_user():
        return None
    path = Path(state) / 'session.json' if device == 'solo' else Path(state) / 'devices' / device / 'session.json'
    try:
        current = json.loads(path.read_text())
    except (OSError, ValueError):
        raise ValueError('open the device before sharing it') from None
    actor, service = USERS.read_actor()
    owner = USERS.device_owner(state, device, current)
    if not actor or (owner != actor and not (owner is None and service)):
        raise ValueError('only the device owner can share this session')
    if current.get('state') != 'ready' or not current.get('id'):
        raise ValueError('open the device before sharing it')
    return current['id']

def visitor_revoke(state, vid):
    with _visitor_lock(state):
        recs = _load_visitors(state)
        keep = [r for r in recs if r.get('id') != vid]
        _save_visitors(state, keep)
    return len(recs) - len(keep)


class Visitors:
    """Invited visitors (lab 4 t89): each key is bound to one device and an expiry. A redeemed key gives one browser a session
    cookie; a second browser cannot redeem it while that session is active (VISITOR_IDLE_S without a request frees it), so a
    forwarded link cannot take the device over. Records are re-read when the file changes (visitor add/revoke while running)."""

    def __init__(self, state, idle=VISITOR_IDLE_S, key=None):
        self.state, self.idle = state, idle
        self.key = key or secrets.token_bytes(32)
        self.active = {}   # visitor id -> {'sid', 'last', 'open'}: open = the session's connections in progress
        self.lock = threading.Lock()

    def records(self):
        return {r['id']: r for r in _load_visitors(self.state) if r.get('id') and r.get('hash')}

    def _mac(self, vid, sid):
        return hmac.new(self.key, ('frostline-visit-v1:%s:%s' % (vid, sid)).encode(), hashlib.sha256).hexdigest()

    def redeem(self, key, now=None):
        """(record, cookie value) for a valid key, else VisitError"""
        now = time.time() if now is None else now
        d = digest(key or '')
        rec = next((r for r in self.records().values() if hmac.compare_digest(r['hash'].encode(), d.encode())), None)
        if rec is None:
            raise VisitError(401, 'bad-key', 'this link is not valid')
        if rec.get('expires', 0) <= now:
            raise VisitError(410, 'expired', 'this link has expired')
        with self.lock:
            cur = self.active.get(rec['id'])
            if cur and (cur['open'] > 0 or now - cur['last'] < self.idle):   # a stream or input socket in progress is activity
                raise VisitError(409, 'in-use', 'this link is already in use in another browser')
            sid = secrets.token_hex(8)
            self.active[rec['id']] = {'sid': sid, 'last': now, 'open': 0}
        return rec, '%s.%s.%s' % (rec['id'], sid, self._mac(rec['id'], sid))

    def session(self, headers, now=None):
        """the visitor record of a valid flvisit cookie (and it counts as activity), else None"""
        now = time.time() if now is None else now
        for part in (headers.get('Cookie') or '').split(';'):
            k, _, v = part.strip().partition('=')
            if k != 'flvisit':
                continue
            vid, _, rest = v.partition('.')
            sid, _, mac = rest.partition('.')
            if not (vid and sid and mac) or not hmac.compare_digest(mac.encode(), self._mac(vid, sid).encode()):
                return None
            rec = self.records().get(vid)
            if rec is None or rec.get('expires', 0) <= now:
                return None
            with self.lock:
                cur = self.active.get(vid)
                if not cur or cur['sid'] != sid or (cur['open'] == 0 and now - cur['last'] >= self.idle):
                    return None
                cur['last'] = now
            return dict(rec, sid=sid)
        return None

    def hold(self, vid, sid, delta):
        """count a connection of this session in progress (+1) or ended (-1): a long stream or input socket is activity"""
        with self.lock:
            cur = self.active.get(vid)
            if cur and cur['sid'] == sid:
                cur['open'] = max(0, cur['open'] + delta)
                cur['last'] = time.time()


VISITOR_LEAVES = ('screenshot.png', 'stream.mjpeg', 'stream.avcc', 'events', 'last-frame.jpg')


def cookie_value(cred):
    return cred.cookie()


def authorized(headers, cred):
    """('bearer'|'cookie'|None). CRED: a Credential (a token string is taken as one, for tests)"""
    if isinstance(cred, str):
        cred = Credential(token=cred)
    auth = headers.get('Authorization') or ''
    if auth.startswith('Bearer ') and cred.bearer_ok(auth[7:].strip()):
        return 'bearer'
    if cred.digest() is None:
        return None
    for part in (headers.get('Cookie') or '').split(';'):
        k, _, v = part.strip().partition('=')
        if k == 'flview' and hmac.compare_digest(v.encode(), cred.cookie().encode()):
            return 'cookie'
    return None


def same_origin(headers):
    """a cookie-authenticated POST or WebSocket must come from this page (CSRF / cross-site WebSocket)"""
    origin = headers.get('Origin')
    if origin is None:
        return True   # not a browser cross-origin request (curl, the T3 server)
    return urlsplit(origin).netloc.lower() == (headers.get('Host') or '').lower()


# ------------------------------------------------------------------------------------------------ CLI calls

def private_clip_dir(folder):
    path = Path(folder)
    try:
        info = path.lstat()
    except OSError:
        return False
    return (path.parent == Path(tempfile.gettempdir()) and path.name.startswith('frostline-view-clip-')
            and stat.S_ISDIR(info.st_mode) and info.st_uid == os.geteuid() and not (info.st_mode & 0o077))


def cli(args, binary=False, timeout=600, generation=None):
    env = dict(os.environ, OS_ACTIVITY_MODE='disable', FROSTLINE_OUTPUT='json')
    env.pop(CONTROL_ENV, None)
    if generation:
        env[CONTROL_ENV] = generation
    env.pop('FROSTLINE_GATED', None)   # lab 4 L4-0224: each call is checked for the account that started the viewer
    p = subprocess.run([sys.executable, '-B', str(CLI)] + [str(x) for x in args], capture_output=True, timeout=timeout, env=env,
                       stdin=subprocess.DEVNULL)
    if binary:
        return p.returncode, p.stdout, p.stderr.decode('utf-8', 'replace')
    out = p.stdout.decode('utf-8', 'replace').strip()
    try:
        return p.returncode, json.loads(out.splitlines()[-1]) if out else {}
    except ValueError:
        return p.returncode, {'ok': False, 'error': 'cli', 'message': out[-500:]}


def cli_has(command, _cache={}):
    """whether this kit's CLI has a subcommand (rotate arrives with lab 2 C170)"""
    if command not in _cache:
        try:
            _cache[command] = ("add_parser('%s'" % command).encode() in CLI.read_bytes()
        except OSError:
            _cache[command] = False
    return _cache[command]


def pre(dev):
    return [] if dev == 'solo' else ['--device', dev]


VALID_DEV = re.compile(r'[0-9A-Za-z-]{1,32}')


# ------------------------------------------------------------------------------------------------ touch -> one CLI plan

def touch_plan(samples, size):
    """buffered touch (phase 1): samples [(t_s, nx, ny)] normalised 0..1 from begin to end -> CLI argv (+ the multitouch JSON).
    A short, still press is a tap (its own hold); a longer still one a long press; anything that moved is replayed as one
    finger path through multitouch, with its own timing."""
    if not samples:
        return None, None
    w, h = size
    pts = [(t, min(max(x, 0.0), 1.0) * w, min(max(y, 0.0), 1.0) * h) for t, x, y in samples]
    t0 = pts[0][0]
    dur_ms = max(0, int(round((pts[-1][0] - t0) * 1000)))
    x0, y0 = pts[0][1], pts[0][2]
    moved = max(((x - x0) ** 2 + (y - y0) ** 2) ** 0.5 for _, x, y in pts)
    if moved < TAP_SLOP_PT:
        return ['tap', round(x0, 1), round(y0, 1), '--hold', max(40, min(dur_ms, 20000))], None
    finger = []
    for t, x, y in pts:
        ms = int(round((t - t0) * 1000))
        if finger and ms <= finger[-1][0]:
            ms = finger[-1][0] + 1
        finger.append([ms, round(x, 1), round(y, 1)])
    if len(finger) > 600:   # keep the plan small: every k-th sample plus the last
        k = len(finger) // 300 + 1
        finger = finger[::k] + ([finger[-1]] if (len(finger) - 1) % k else [])
    return ['multitouch'], {'fingers': [finger], 'frame_ms': 16}


# ------------------------------------------------------------------------------------------------ frames

def jpeg_encoder():
    try:
        from PIL import Image
    except ImportError:
        return None

    def enc(raw, w, h, q):
        im = Image.frombuffer('RGBA', (w, h), raw, 'raw', 'RGBA', 0, 1).convert('RGB')
        b = io.BytesIO()
        im.save(b, 'JPEG', quality=q)
        return b.getvalue()
    return enc


def upright(data, w, h, orientation):
    if orientation == 1:
        return data, w, h
    px = memoryview(data).cast('I')
    if orientation == 3:
        return b''.join(px[w - 1 - y::w].tobytes() for y in range(w)), h, w
    if orientation == 4:
        return b''.join(px[y::w][::-1].tobytes() for y in range(w)), h, w
    return px[::-1].tobytes(), w, h


def orientation_at(fr):
    if os.environ.get('FROSTLINE_INTERFACE_COORDS', '1') == '0':
        return 1
    try:
        v = int((Path(fr) / 'scene-orientation').read_text().split()[0])
        return v if v in (1, 2, 3, 4) else 1
    except (OSError, ValueError, IndexError):
        return 1


class FrameSource:
    """untorn presented frames from FRAMES/display.present + display.rgba (frostline_record's equal-even-seq rule). next()
    returns (count, raw, w, h) for a frame newer than `after`, or None at the deadline. Kits without the present record:
    the framebuffer is hashed at the poll rate (every distinct frame is new)."""

    def __init__(self, frames_dir, clock=None):
        self.fr = Path(frames_dir)
        self.clock = clock
        self._open()
        self._last_hash = None
        self._fake = 0
        self._checked = time.monotonic()
        self._reopened = False
        self.presented_at = None

    def _open(self):
        hp = self.fr / 'display.present'
        with contextlib.ExitStack() as opened:
            hf = hm = first = None
            with contextlib.suppress(OSError, ValueError):
                hfile = opened.enter_context(hp.open('rb'))
                raw = hfile.read(HDR.size)
                if len(raw) == HDR.size:
                    header = HDR.unpack(raw)
                    if header[:2] == (MAGIC, 1) and header[7] and header[8]:
                        hm = opened.enter_context(mmap.mmap(hfile.fileno(), HDR.size, prot=mmap.PROT_READ))
                        hf, first = hfile, header
                if hf is None:
                    hfile.close()
            w, h = (first[7], first[8]) if first else SCREEN
            n = w * h * 4
            fbf = opened.enter_context((self.fr / 'display.rgba').open('rb'))
            fb = opened.enter_context(mmap.mmap(fbf.fileno(), n, prot=mmap.PROT_READ))
            st = os.fstat(fbf.fileno())
            self.fb, self._fbf, self.hm, self._hf = fb, fbf, hm, hf
            self.w, self.h, self.n, self._ident = w, h, n, (st.st_dev, st.st_ino)
            opened.pop_all()

    def _present_header_ready(self):
        if self.hm is not None:
            return False
        with contextlib.suppress(OSError):
            with (self.fr / 'display.present').open('rb') as f:
                raw = f.read(HDR.size)
            if len(raw) == HDR.size:
                header = HDR.unpack(raw)
                return header[:2] == (MAGIC, 1) and bool(header[7] and header[8])
        return False

    def _replaced(self):
        """lab 4 t3-laptop: `frostline relaunch` archives the frame files and the new DisplayHost writes new ones under the
        same names, so a source opened before it kept showing the old process's last picture (T3's Device panel froze after
        every rebuild). Checked at most every REOPEN_CHECK_S while no new frame arrives."""
        now = time.monotonic()
        if now - self._checked < REOPEN_CHECK_S:
            return False
        self._checked = now
        try:
            st = os.stat(self.fr / 'display.rgba')
        except OSError:   # between the archive and the new DisplayHost: keep the old picture
            return False
        return (st.st_dev, st.st_ino) != self._ident or self._present_header_ready()

    def _reopen(self):
        old = (self.fb, self._fbf, self.hm, self._hf, self.w, self.h, self.n, self._ident)
        try:
            self._open()
        except (OSError, ValueError):   # the new files are not complete yet (size, header): try again next check
            self.fb, self._fbf, self.hm, self._hf, self.w, self.h, self.n, self._ident = old
            return False
        for x in old[:4]:
            try:
                if x is not None:
                    x.close()
            except (OSError, ValueError):
                pass
        self._last_hash = None
        self._reopened = True
        return True

    def close(self):
        for x in (self.fb, self._fbf, self.hm, self._hf):
            try:
                if x is not None:
                    x.close()
            except (OSError, ValueError):
                pass

    def next(self, after, deadline, poll=0.002, cancel=None):
        while time.monotonic() < deadline:
            if cancel is not None and cancel.is_set():
                return None
            if self._replaced():
                self._reopen()
            if self.hm is not None:
                s1, c, present_ns = struct.unpack_from('<QQQ', self.hm, 8)
                if not c or s1 & 1 or (c == after and not self._reopened):
                    time.sleep(poll)
                    continue
                data = self.fb[:self.n]
                if struct.unpack_from('<Q', self.hm, 8)[0] != s1:
                    continue   # torn
                self._reopened = False   # the new process's first frame goes out even when its count equals the old one
                self.presented_at = wall_present_time(present_ns, self.clock)
                return c, data, self.w, self.h
            data = self.fb[:self.n]
            hsh = hashlib.blake2b(data, digest_size=8).digest()
            if hsh != self._last_hash:
                self._last_hash = hsh
                self._fake += 1
                self.presented_at = None
                return self._fake, data, self.w, self.h
            time.sleep(0.03)
        return None


WATCH_ACTIONS = frozenset(('up', 'down', 'tap', 'tap-label', 'double-tap', 'hold', 'swipe', 'pinch', 'scroll', 'key',
                           'type', 'clear-text', 'back', 'rotate', 'appearance', 'relaunch', 'flow', 'test'))
POINT_ACTIONS = frozenset(('tap', 'tap-label', 'double-tap'))
WATCH_BOOT = ('launch_start', 'darlingserver', 'app_proc', 'first_frame', 'home_ready')


def _number(n):
    return isinstance(n, (int, float)) and not isinstance(n, bool) and math.isfinite(n)


def _coords(v, count):
    if isinstance(v, (list, tuple)) and len(v) == count and all(_number(n) for n in v):
        return v
    return None


def watch_action(line, seq):
    """Project the transcript onto an allowlist. Never send argv, typed values, field contents or raw errors."""
    try:
        row = json.loads(line)
        r = row['result']
        verb, t = r.get('cmd'), row.get('t')
    except (KeyError, ValueError, AttributeError, TypeError):
        return None
    if not isinstance(verb, str) or verb not in WATCH_ACTIONS or not _number(t):
        return None
    point = None
    label = None
    orientation = row.get('orientation') or r.get('orientation')
    orientation = orientation if orientation in (1, 2, 3, 4) else None
    if verb in POINT_ACTIONS:
        raw_point = _coords(r.get('tap'), 2)
        point = _coords([r.get('x'), r.get('y')], 2)
        if raw_point:
            x, y = raw_point
            point = {2: (SCREEN[0] - x, SCREEN[1] - y), 3: (y, SCREEN[0] - x),
                     4: (SCREEN[1] - y, x)}.get(orientation, raw_point)
        # Only a label returned by a resolved-target result. Do not echo the caller's search or a secure field.
        value = r.get('text') if r.get('via') == 'label' else r.get('label')
        if isinstance(value, str) and not r.get('secure'):
            from frostline_report import scrub_text
            label = scrub_text(value)[:160]
    error = r.get('error')
    return {'seq': seq, 't': t, 'verb': verb, 'label': label, 'point': point,
            'frame': _coords(r.get('frame'), 4) if verb in POINT_ACTIONS else None,
            'orientation': orientation, 'ok': r.get('ok', True) is True,
            'ms': r.get('ms') if _number(r.get('ms')) else None,
            'error': error if isinstance(error, str) and re.fullmatch(r'[a-z][a-z0-9-]{0,47}', error) else None,
            'by': 'agent'}


class ActionTail:
    def __init__(self):
        self.path, self.offset, self.last = None, 0, None

    def read(self, run):
        self.actions(run)
        return self.last

    def actions(self, run):
        rows = []
        if not run:
            return rows
        path = Path(run) / 'agent-calls.jsonl'
        try:
            with path.open('rb') as fh:
                size = os.fstat(fh.fileno()).st_size
                if self.path != path or size < self.offset:
                    self.path, self.offset, self.last = path, 0, None
                # Initial attach and a burst of commands are bounded. Skip a partial row at the start of the window.
                if size - self.offset > 256 * 1024:
                    fh.seek(size - 256 * 1024 - 1)
                    if fh.read(1) != b'\n':
                        fh.readline(256 * 1024)
                    self.offset = fh.tell()
                fh.seek(self.offset)
                for line in fh.read(size - self.offset).splitlines(keepends=True):
                    if not line.endswith(b'\n'):
                        break
                    self.offset += len(line)
                    action = watch_action(line, self.offset)
                    if action:
                        self.last = action
                        rows.append(action)
        except OSError:
            pass
        return rows


def watch_clock(session):
    """The runtime presents in device monotonic time. Scaled sessions publish a host/device epoch."""
    n = (session.get('time_scale') or {}).get('n', 1)
    if n <= 1:
        return None
    epoch = None
    if session.get('app_run'):
        with contextlib.suppress(OSError, ValueError, KeyError, TypeError):
            launch = json.loads((Path(session['app_run']) / 'result.json').read_text())
            epoch = int(launch['time_scale']['epoch_monotonic_ns'])
    return n, epoch


def wall_present_time(present_ns, clock):
    if not present_ns:
        return None
    if clock:
        n, epoch = clock
        if epoch is None:
            return None
        present_ns = epoch + (present_ns - epoch) * n
    age = time.monotonic() - present_ns / 1e9
    return time.time() - max(0, age) if age >= -0.1 else None


def watch_frame_meta(seq, presented_at):
    return {'seq': seq, 'presentedAt': presented_at, 'sentAt': time.time()}


def frame_jpeg(frames, encode, quality, clock=None):
    if not frames or not encode:
        return None
    with contextlib.suppress(OSError, ValueError):
        src = FrameSource(frames, clock)
        try:
            frame = src.next(None, time.monotonic() + 0.05)
            if frame:
                seq, raw, w, h = frame
                data, width, height = upright(raw, w, h, orientation_at(frames))
                return watch_frame_meta(seq, src.presented_at), encode(data, width, height, quality)
        finally:
            src.close()
    return None


def save_watch_frame(frames, run):
    """Keep one private, atomically replaced JPEG before the runtime removes the device's frame directory."""
    session = {}
    with contextlib.suppress(OSError, ValueError):
        session = json.loads((Path(run) / 'session.json').read_text())
    frame = frame_jpeg(frames, jpeg_encoder(), 70, watch_clock(session))
    if frame:
        with tempfile.NamedTemporaryFile(dir=run, prefix='.viewer-frame-', delete=False) as out:
            tmp = Path(out.name)
            try:
                out.write(json.dumps(frame[0]).encode() + b'\n' + frame[1])
                out.flush()
                os.replace(tmp, Path(run) / WATCH_SNAPSHOT)
            finally:
                tmp.unlink(missing_ok=True)


def read_watch_frame(run):
    if run:
        with contextlib.suppress(OSError, ValueError):
            with (Path(run) / WATCH_SNAPSHOT).open('rb') as saved:
                meta = json.loads(saved.readline(1024))
                jpg = saved.read(16 * 1024 * 1024 + 1)
            if jpg.startswith(b'\xff\xd8') and len(jpg) <= 16 * 1024 * 1024:
                return meta, jpg
    return None


def watch_boot(s, app, frame_exists):
    boot = {k: s['boot'][k] for k in WATCH_BOOT if _number((s.get('boot') or {}).get(k))}
    if s.get('state') in ('starting', 'launching', 'relaunching') and s.get('run') and s.get('t_up'):
        marks = F().phases(Path(s['run']) / 'run')
        t = marks.get('launch-start')
        if t:
            boot['launch_start'] = round(t - s['t_up'], 2)
            simulator = F().timeline(Path(s['run']) / 'run').get('darlingserver')
            if simulator:
                boot['darlingserver'] = round(simulator - s['t_up'], 2)
        if app.get('alive') and 'app_proc' not in boot:
            boot['app_proc'] = round(app['t'] - s['t_up'], 2)
    return dict(boot, has_frame=frame_exists)


class WatchApp:
    def __init__(self):
        self.last = None

    def read(self, s, now):
        if not s.get('frames'):
            return self.last
        pid = None
        with contextlib.suppress(OSError, ValueError):
            pid = int((Path(s['frames']) / 'client-pid.txt').read_text())
        if pid and F()._pid_running(pid) and not FRU_below(s, pid):   # lab 3 v163: the receipt is device-written
            pid = None
        last = self.last or {}
        pid = pid or last.get('pid')
        alive = bool(pid and F()._pid_running(pid))
        if pid is None:
            return {'pid': None, 'alive': False, 't': now, 'exit': None, 'restarted': False}
        if pid == last.get('pid') and alive == last.get('alive'):
            return last
        restarted = bool(alive and last and (pid != last['pid'] or not last['alive']))
        self.last = {'pid': pid, 'alive': alive, 't': now, 'exit': None if alive and not restarted else 'exited',
                     'restarted': restarted}
        return self.last


# ------------------------------------------------------------------------------------------------ live input (phase 2)

_F = None


def F():
    """frostline.py as a module (step builders, HID tables, to_display), loaded once on first live input"""
    global _F
    if _F is None:
        import importlib
        _F = importlib.import_module('frostline')
    return _F


def FRU_below(s, pid):
    """frostline_runs.below_session: the kernel places PID below this session's runner"""
    import importlib
    return importlib.import_module('frostline_runs').below_session(s, pid)


CONTROL_IDLE_S = 60
CONTROL_VIEWER = re.compile(r'[a-f0-9]{32}')
CONTROL_ENV = 'FROSTLINE_VIEW_LEASE'


class ControlRefused(Exception):
    def __init__(self, error, message, **details):
        super().__init__(message)
        self.result = dict(ok=False, error=error, message=message, **details)


class ControlLease:
    """Session-scoped control, shared by the viewer and separate CLI processes.

    The control lock precedes the native input lock. A transfer releases any
    open touch or HID keys on the same native FIFO before admitting new input.
    Status readers use an atomic snapshot and never wait for an input command.
    """

    def __init__(self, directory, session, device=None, clock=time.time):
        self.directory, self.session, self.device = Path(directory), session, device
        self.path, self.clock = self.directory / 'control.json', clock

    def _agent(self, now, reason):
        return {'holder': 'agent', 'since': now, 'reason': reason}

    def _load(self):
        try:
            data = json.loads(self.path.read_text())
        except FileNotFoundError:
            data = {}
        if data.get('session') == self.session['id']:
            return data
        return {'session': self.session['id'], 'lease': self._agent(self.session.get('t_up') or self.clock(), 'default'),
                'watchers': {}}

    def _save(self, data):
        with tempfile.NamedTemporaryFile(mode='w', dir=self.directory, prefix='.control-', delete=False) as tmp:
            path = Path(tmp.name)
            try:
                json.dump(data, tmp, separators=(',', ':'))
                tmp.close()
                path.replace(self.path)
            finally:
                path.unlink(missing_ok=True)

    @contextlib.contextmanager
    def _lock(self, blocking=True, deadline=None):
        """deadline (a time.monotonic() instant): wait for the lock only until then, then TimeoutError (the device control socket's
        calls share one deadline for every lock they take)"""
        import fcntl
        self.directory.mkdir(parents=True, exist_ok=True)
        with (self.directory / 'control.lock').open('a') as lock:
            try:
                if deadline is None:
                    fcntl.flock(lock, fcntl.LOCK_EX | (0 if blocking else fcntl.LOCK_NB))
                else:
                    while True:
                        try:
                            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                            break
                        except BlockingIOError:
                            if time.monotonic() >= deadline:
                                raise TimeoutError('the device control lock is busy') from None
                            time.sleep(0.005)
            except BlockingIOError:
                yield False
                return
            # A delayed WebSocket or CLI from a previous launch cannot write
            # over the next launch's lease in the same slot.
            session_file = self.directory / 'session.json'
            if session_file.is_file():
                current = json.loads(session_file.read_text())
                if current.get('id') != self.session['id'] or current.get('state') in ('ended', 'failed', 'stopping'):
                    if blocking:
                        raise ControlRefused('no-session', 'The device session ended or changed.')
                    yield False
                    return
            yield True

    def _current(self, data, now):
        lease = data['lease']
        if lease['holder'] == 'viewer' and lease['idleExpiresAt'] <= now:
            return self._agent(lease['idleExpiresAt'], 'idle')
        return lease

    def _release(self, old):
        if not old.get('touch') and not old.get('keys'):
            return
        f = F()
        steps = [f.step(f.STEP_UP, *old['touch'])] if old.get('touch') else []
        for usage in old.get('keys', []):
            steps.extend(key_plan(usage, False))
        try:
            write_live_plan(self.directory, self.session, steps)
        except FileNotFoundError:
            if Path(self.session['frames']).is_dir():
                raise

    def _transfer(self, data, lease):
        self._release(data['lease'])
        data['lease'] = lease
        self._save(data)

    def _fresh(self, data, now):
        lease = self._current(data, now)
        if lease is not data['lease']:
            self._transfer(data, lease)
        return lease

    @staticmethod
    def _viewer(tab, name, now, reason):
        return {'holder': 'viewer', 'viewer': tab, 'name': name, 'since': now, 'reason': reason,
                'lastInput': None, 'idleExpiresAt': now + CONTROL_IDLE_S, 'generation': uuid.uuid4().hex}

    def _public(self, lease, tab, now, allowed):
        keys = ('holder', 'name', 'since', 'reason', 'lastInput', 'idleExpiresAt')
        return dict({k: lease[k] for k in keys if k in lease}, session=self.session['id'],
                    yours=bool(tab and tab == lease.get('viewer')), canTake=allowed and not self.session.get('xct'), serverNow=now)

    def status(self, tab=None, allowed=False):
        now, data = self.clock(), self._load()
        lease = self._current(data, now)
        if lease is not data['lease']:
            with self._lock(blocking=False) as locked:
                if locked:
                    now, data = self.clock(), self._load()
                    lease = self._fresh(data, now)
        return self._public(lease, tab, now, allowed)

    def presence(self, tab, name, connection, connected=True):
        with self._lock(blocking=False) as locked:
            if not locked:
                return
            data, now = self._load(), self.clock()
            watchers = {key: value for key, value in data['watchers'].items() if value['until'] > now}
            if connected:
                if len(watchers) >= 32 and tab not in watchers:
                    return
                watchers[tab] = {'name': name, 'connection': connection, 'until': now + 12}
            elif watchers.get(tab, {}).get('connection') == connection:
                del watchers[tab]
            if watchers != data['watchers']:
                data['watchers'] = watchers
                self._save(data)

    def change(self, action, tab=None, name=None, replace=False):
        if action == ('take' if tab else 'give') and self.session.get('xct'):
            raise ControlRefused('test-has-control', 'XCTest is driving this device. Control becomes available after the test.')
        with self._lock():
            data, now = self._load(), self.clock()
            lease = self._fresh(data, now)
            yours = tab and tab == lease.get('viewer')
            if tab and action == 'take' and not yours:
                occupied = lease['holder'] == 'viewer'
                if occupied and not replace:
                    raise ControlRefused('viewer-has-control', 'Another viewer has control.')
                self._transfer(data, self._viewer(tab, name, now, 'viewer-override' if occupied else 'taken'))
            elif tab and action in ('give', 'renew'):
                if not yours:
                    raise ControlRefused('agent-has-control', 'This viewer no longer has control.')
                if action == 'give':
                    self._transfer(data, self._agent(now, 'given'))
                else:
                    lease['idleExpiresAt'] = now + CONTROL_IDLE_S
                    self._save(data)
            elif not tab and action == 'take' and lease['holder'] == 'viewer':
                self._transfer(data, self._agent(now, 'override'))
            elif not tab and action == 'give' and lease['holder'] == 'agent':
                watching = [(key, val) for key, val in data['watchers'].items() if val['until'] > now]
                if not watching:
                    raise ControlRefused('no-viewer', 'Nobody who can drive is watching this device. Open its viewer first.')
                target, info = max(watching, key=lambda item: item[1]['until'])
                self._transfer(data, self._viewer(target, info['name'], now, 'offered'))
            return self._public(data['lease'], tab, now, bool(tab))

    def _admit(self, lease, now, generation):
        if generation:
            if generation != lease.get('generation'):
                raise ControlRefused('agent-has-control', 'This viewer no longer has control.')
        elif lease['holder'] == 'viewer':
            remaining = max(0, math.ceil(lease['idleExpiresAt'] - now))
            since = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(lease['since']))
            command = 'frostline' + (' --device ' + self.device if self.device and self.device != 'solo' else '') + ' control take'
            raise ControlRefused('human-has-control',
                                 '%s has control since %s. Idle hand-back in %d s. To take it back, run %s.' %
                                 (lease['name'], since, remaining, command),
                                 holder=lease['name'], since=since, idle_remaining_s=remaining, next=command)

    def check(self, generation=None):
        now = self.clock()
        self._admit(self._current(self._load(), now), now, generation)

    def viewer_generation(self, tab, implicit_name=None):
        now = self.clock()
        lease = self._current(self._load(), now)
        if tab == lease.get('viewer'):
            return lease['generation']
        if implicit_name and lease['holder'] == 'agent':
            self.change('take', tab, implicit_name)
            lease = self._current(self._load(), self.clock())
            if tab == lease.get('viewer'):
                return lease['generation']
        raise ControlRefused('agent-has-control', 'Take control before sending input.')

    @contextlib.contextmanager
    def input(self, generation=None, steps=None, deadline=None):
        self.check(generation)
        with self._lock(deadline=deadline):
            data, now = self._load(), self.clock()
            lease = self._fresh(data, now)
            self._admit(lease, now, generation)
            if generation:
                lease['lastInput'] = now
                lease['idleExpiresAt'] = now + CONTROL_IDLE_S
                if steps:
                    self._held(lease, steps)
                self._save(data)
            yield

    @staticmethod
    def _held(lease, steps):
        f = F()
        keys = set(lease.get('keys', []))
        for packet in steps:
            kind, _, x, y, _, usage = struct.unpack('<IIddII', packet)
            if kind in (f.STEP_DOWN, f.STEP_MOVE):
                lease['touch'] = [x, y]
            elif kind == f.STEP_UP:
                lease.pop('touch', None)
            elif kind == f.STEP_KEY_DOWN:
                keys.add(usage)
            elif kind == f.STEP_KEY_UP:
                keys.discard(usage)
        lease['keys'] = sorted(keys)


def live_plan_context(directory, session):
    fr = Path(session['frames'])
    try:
        ctx = int((directory / ('context-%s.n' % session['id'])).read_text())
    except (OSError, ValueError):
        ctx = session.get('context') or F().context_id(fr)
        if not ctx:
            raise OSError('no CA context id yet')
        ctx = int(ctx)
    return ctx


def write_live_plan(directory, session, steps, ctx=None):
    import fcntl
    fr = Path(session['frames'])
    ctx = live_plan_context(directory, session) if ctx is None else ctx
    payload = struct.pack('<IIII', F().PLAN_MAGIC, 2, ctx, len(steps)) + b''.join(steps)
    cp = directory / ('plan-%s.n' % session['id'])
    fd = os.open(directory / 'input.lock', os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        try:
            n = int(cp.read_text())
        except (OSError, ValueError):
            n = 1
        while (fr / ('frostline-input-plan-%d.bin' % n)).exists():
            n += 1
        if not 1 <= n <= 2147483646:
            raise OSError('plan sequence exhausted; start a new session')
        pf = os.open(fr / ('frostline-input-plan-%d.bin' % n), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            os.write(pf, payload)
        finally:
            os.close(pf)
        tmp = cp.with_suffix('.tmp')
        tmp.write_text(str(n + 1))
        os.rename(tmp, cp)
    finally:
        os.close(fd)
    return n


class PlanWriter:
    """writes injector plans with the CLI's protocol (frostline.send_plan) without waiting for their results: the
    injector runs plan N, N+1, ... in order, so begin, moves and end arrive in order and as they happen. A reaper deletes
    each result (and counts aborts) so /frames stays bounded."""

    _budget_lock = threading.Lock()
    _device_pending = {}

    def _cancel_plan(self, n):
        """Atomic race with native admission: only the owner of .bin can rename it.
        A .taken plan is irrevocably admitted and stays budgeted until its result.
        """
        try:
            (self.fr / ('frostline-input-plan-%d.bin' % n)).rename(
                self.fr / ('frostline-input-plan-%d.cancel' % n))
            return True
        except FileNotFoundError:
            return False

    def _prune_budget(self):
        now = time.monotonic()
        pending = self._device_pending.setdefault(str(self.fr), {})
        for n, started in list(pending.items()):
            result = self.fr / ('frostline-plan-result-%d.json' % n)
            if result.exists():
                del pending[n]
            elif now - started >= 15:
                self._cancel_plan(n)
        return pending

    def __init__(self, dev_state, session):
        self.dir, self.s = Path(dev_state), session
        self.fr = Path(session['frames'])
        self.pending, self.lock = [], threading.Lock()
        self.written = self.done = self.aborts = 0
        self.closed = False
        self.on_limit = None
        self.lease = self.generation = None
        threading.Thread(target=self._reap, daemon=True).start()

    def write(self, steps):
        with self._budget_lock:
            pending = self._prune_budget()
            if len(pending) >= 32:
                if self.on_limit:
                    self.on_limit()
                raise OSError('pending plan limit')
            n = self._write(steps)
            pending[n] = time.monotonic()
            return n

    def _ctx(self):
        return live_plan_context(self.dir, self.s)

    def _write(self, steps):
        guard = self.lease.input(self.generation, steps) if self.lease else contextlib.nullcontext()
        with guard:
            F().expire_rows(self.s)
            n = write_live_plan(self.dir, self.s, steps, self._ctx())
        with self.lock:
            self.pending.append((n, time.monotonic()))
            self.written += 1
        return n

    def _reap(self):
        while True:
            with self._budget_lock:
                self._prune_budget()
            with self.lock:
                todo = list(self.pending)
                if self.closed and not todo:
                    return
            now = time.monotonic()
            keep = []
            for n, t in todo:
                rp = self.fr / ('frostline-plan-result-%d.json' % n)
                try:
                    st = json.loads(rp.read_text()).get('status')
                except (OSError, ValueError):
                    keep.append((n, t))
                    continue
                with self._budget_lock:
                    self._device_pending.get(str(self.fr), {}).pop(n, None)
                    rp.unlink(missing_ok=True)
                self.done += 1
                if st != 'done':
                    self.aborts += 1
            with self.lock:
                self.pending = keep + [p for p in self.pending if p not in todo]
            time.sleep(0.05)

    def close(self):
        with self.lock:
            self.closed = True


class LiveFinger:
    """one finger, streamed: begin -> a DOWN plan now; moves -> MOVE plans, the newest point at most every LIVE_MOVE_MS;
    end -> UP (after the rest of LIVE_MIN_HOLD_MS for a press with no moves). Points are 0..1 of the upright frame, mapped
    to interface points and then to the display (frostline.to_display), as `frostline tap` does."""

    def __init__(self, writer, orientation, size):
        self.w, self.o, self.size = writer, orientation, size
        self.cv = threading.Condition()
        self.down_at = None
        self.moved = False
        self.latest = None   # newest unsent move point (display coords)
        self.last = None     # last point sent
        self.ups = []
        self.stats = {'begins': 0, 'moves_in': 0, 'move_plans': 0, 'ends': 0}
        self.alive = True
        threading.Thread(target=self._mover, daemon=True).start()

    def _pt(self, nx, ny):
        iw, ih = self.size
        dw, dh = (ih, iw) if self.o in (3, 4) else (iw, ih)
        x = min(max(float(nx), 0.0), 0.9999) * iw
        y = min(max(float(ny), 0.0), 0.9999) * ih
        dx, dy = F().to_display(self.o, x, y, size=(dw, dh))
        return min(max(dx, 0.0), dw - 0.01), min(max(dy, 0.0), dh - 0.01)

    def begin(self, nx, ny):
        f = F()
        with self.cv:
            if self.down_at is not None and self.last:   # a begin without an end: lift the old finger first
                self.w.write([f.step(f.STEP_UP, self.last[0], self.last[1], 0)])
            p = self._pt(nx, ny)
            self.w.write([f.step(f.STEP_DOWN, p[0], p[1], 0)])
            self.down_at, self.last, self.latest, self.moved = time.monotonic(), p, None, False
            self.stats['begins'] += 1

    def move(self, nx, ny):
        with self.cv:
            if self.down_at is None:
                return
            p = self._pt(nx, ny)
            if p == self.last:
                return
            self.latest = p
            self.stats['moves_in'] += 1
            self.cv.notify()

    def _flush(self):
        f = F()
        p, self.latest = self.latest, None
        self.w.write([f.step(f.STEP_MOVE, p[0], p[1], 0)])
        self.last, self.moved = p, True
        self.stats['move_plans'] += 1

    def _mover(self):
        sent = 0.0
        while True:
            with self.cv:
                while self.alive and self.latest is None:
                    self.cv.wait(0.5)
                if not self.alive:
                    return
                wait = LIVE_MOVE_MS / 1000.0 - (time.monotonic() - sent)
                if wait > 0:
                    self.cv.wait(wait)
                if self.latest is not None and self.down_at is not None:
                    try:
                        self._flush()
                    except (OSError, ControlRefused) as e:
                        log('live move failed', type(e).__name__)
                    sent = time.monotonic()

    def end(self, nx, ny):
        f = F()
        with self.cv:
            if self.down_at is None:
                return
            p = self._pt(nx, ny)
            steps = []
            if self.latest is not None or (p != self.last and self.moved):
                steps.append(f.step(f.STEP_MOVE, p[0], p[1], 0))
            held = (time.monotonic() - self.down_at) * 1000
            if not self.moved and held < LIVE_MIN_HOLD_MS:
                steps.append(f.step(f.STEP_SLEEP, delay=int(LIVE_MIN_HOLD_MS - held)))
            steps.append(f.step(f.STEP_UP, p[0], p[1], 0))
            self.w.write(steps)
            self.down_at, self.latest, self.last = None, None, p
            self.stats['ends'] += 1

    def close(self):
        """the viewer went away mid-touch: lift the finger where it was"""
        with self.cv:
            if self.down_at is not None and self.last:
                try:
                    f = F()
                    self.w.write([f.step(f.STEP_UP, self.last[0], self.last[1], 0)])
                except (OSError, ControlRefused):
                    pass
            self.down_at, self.alive = None, False
            self.cv.notify()


def key_plan(usage, down):
    f = F()
    return [f.step(f.STEP_KEY_DOWN if down else f.STEP_KEY_UP, delay=0, arg=0x07, reserved=int(usage))]


# ------------------------------------------------------------------------------------------------ H.264 (phase 2)

def ffmpeg_path():
    import shutil
    p = os.environ.get('FROSTLINE_FFMPEG') or shutil.which('ffmpeg')
    return p if p and os.access(p, os.X_OK) else None


def ffmpeg_has_x264(ff, _cache={}):
    if ff not in _cache:
        try:
            out = subprocess.run([ff, '-hide_banner', '-encoders'], capture_output=True, timeout=20, stdin=subprocess.DEVNULL).stdout
            _cache[ff] = b' libx264 ' in out
        except (OSError, subprocess.SubprocessError):
            _cache[ff] = False
    return _cache[ff]


def x264_argv(ff, w, h, crf=28, gop=100000):
    """raw RGBA frames in, FLV out: FLV frames every packet with its size and carries the avcC (sequence header) and AVCC
    NAL units as they are, so no Annex-B scanning and no one-frame delay waiting for the next start code. ultrafast +
    zerolatency, one thread (one slice, no frame threads), no B-frames, a keyframe at the start and then every `gop` frames
    (the shared encoder, L4-0214, caches the group of pictures for viewers that join mid-stream)."""
    return [ff, '-hide_banner', '-loglevel', 'error', '-f', 'rawvideo', '-pix_fmt', 'rgba', '-s', '%dx%d' % (w, h),
            '-framerate', str(AVCC_FPS), '-i', 'pipe:0', '-an', '-c:v', 'libx264', '-preset', 'ultrafast', '-tune', 'zerolatency',
            '-profile:v', 'baseline', '-pix_fmt', 'yuv420p', '-crf', str(crf), '-g', str(gop), '-bf', '0', '-threads', '1',
            '-x264-params', 'scenecut=0:threads=1:sliced-threads=0', '-flush_packets', '1',
            '-flvflags', 'no_duration_filesize', '-f', 'flv', 'pipe:1']


def read_exact(f, n):
    b = b''
    while len(b) < n:
        c = f.read(n - len(b))
        if not c:
            return None
        b += c
    return b


def flv_packets(f):
    """yields ('config', avcC) | ('key', avcc) | ('delta', avcc) from an FLV byte stream of one H.264 track"""
    if read_exact(f, 13) is None:   # 9-byte header + PreviousTagSize0
        return
    while True:
        h = read_exact(f, 11)
        if h is None:
            return
        kind, size = h[0], int.from_bytes(h[1:4], 'big')
        body = read_exact(f, size + 4)
        if body is None:
            return
        body = body[:size]
        if kind != 9 or size < 5 or body[0] & 0x0f != 7:
            continue
        ptype = body[1]
        if ptype == 0:
            yield 'config', body[5:]
        elif ptype == 1:
            yield ('key' if body[0] >> 4 == 1 else 'delta'), body[5:]


def envelope(tag, payload):
    return struct.pack('>IB', len(payload) + 1, tag) + payload


# ------------------------------------------------------------------------------------------------ WebSocket (RFC 6455)

def ws_accept(key):
    return base64.b64encode(hashlib.sha1((key + WS_GUID).encode()).digest()).decode()


def ws_frame(payload, opcode=2):
    n = len(payload)
    head = bytes([0x80 | opcode])
    if n < 126:
        head += bytes([n])
    elif n < 65536:
        head += bytes([126]) + struct.pack('>H', n)
    else:
        head += bytes([127]) + struct.pack('>Q', n)
    return head + payload


def ws_read(rfile, limit=1 << 20):
    """Read one bounded masked message, validating frame state and exact lengths."""
    data, op0, count = bytearray(), None, 0
    bad = (8, struct.pack('>H', 1002) + b'invalid frame')
    excessive = (8, struct.pack('>H', 1009) + b'input too large')
    def exact(n):
        out = bytearray()
        while len(out) < n:
            part = rfile.read(n - len(out))
            if not part:
                raise EOFError
            out.extend(part)
        return bytes(out)
    try:
        while True:
            h = exact(2)
            fin, op, masked, n = h[0] & 128, h[0] & 15, h[1] & 128, h[1] & 127
            if h[0] & 112 or not masked or op not in (0, 1, 2, 8, 9, 10):
                return bad
            if n == 126:
                n = struct.unpack('>H', exact(2))[0]
            elif n == 127:
                n = struct.unpack('>Q', exact(8))[0]
            count += 1
            if op >= 8 and (not fin or n > 125):
                return bad
            if n + len(data) > limit or count > 128:
                return excessive
            mask, raw = exact(4), exact(n)
            payload = bytes(b ^ mask[i % 4] for i, b in enumerate(raw))
            if op >= 8:
                if op0 is not None:
                    return bad  # do not discard an unfinished fragmented message
                if op == 8:
                    if len(payload) == 1:
                        return bad
                    if payload:
                        code = struct.unpack('>H', payload[:2])[0]
                        if not (code in (1000, 1001, 1002, 1003, 1007, 1008, 1009, 1010, 1011, 1012, 1013, 1014) or 3000 <= code < 5000):
                            return bad
                        try:
                            payload[2:].decode('utf-8')
                        except UnicodeError:
                            return bad
                return op, payload
            if (op0 is None and op == 0) or (op0 is not None and op != 0):
                return bad
            if op0 is None:
                op0 = op
            data.extend(payload)
            if fin:
                return op0, bytes(data)
    except EOFError:
        return (None, b'') if not count else bad
    except OSError:
        return 8, struct.pack('>H', 1001) + b'input timed out or disconnected'


class InputBudget:
    def __init__(self):
        self.window, self.rate, self.begin, self.samples = None, 0, None, 0

    def check(self, tag, msg, now=None):
        now = time.monotonic() if now is None else now
        if not isinstance(msg, dict):
            raise ValueError('input must be an object')
        if self.window is None or now - self.window >= 1:
            self.window, self.rate = now, 0
        self.rate += 1
        if self.rate > 200:
            raise ValueError('input rate limit')
        if self.begin is not None and now - self.begin > 30:
            raise ValueError('gesture duration limit')
        if tag == 3:
            for axis in ('x', 'y'):
                if axis in msg:
                    raw = msg[axis]
                    if not isinstance(raw, (int, float)) or isinstance(raw, bool):
                        raise ValueError('touch coordinates must be numeric')
                    try:
                        value = float(raw)
                    except (TypeError, ValueError, OverflowError):
                        raise ValueError('touch coordinates must be finite numbers') from None
                    if not math.isfinite(value):
                        raise ValueError('touch coordinates must be finite')
                    msg[axis] = min(1.0, max(0.0, value))
            if msg.get('type') == 'begin':
                self.begin, self.samples = now, 0
            if self.begin is not None:
                self.samples += 1
                if self.samples > 2048:
                    raise ValueError('gesture samples limit')
            if msg.get('type') == 'end':
                self.begin = None


def valid_input_message(tag, msg):
    if tag == 0x03:
        return msg.get('type') in ('begin', 'move', 'end') and 'x' in msg and 'y' in msg
    if tag == 0x04:
        return isinstance(msg.get('button'), str) and msg['button'] in BUTTONS
    if tag == 0x06:
        return msg.get('type') in ('down', 'up') and type(msg.get('usage')) is int and 0 < msg['usage'] < 0xe8
    if tag == 0x07:
        return isinstance(msg.get('orientation'), str) and msg['orientation'] in ORIENTATIONS
    if tag == 0x10:
        return isinstance(msg.get('text'), str) and 0 < len(msg['text']) <= 2000
    return tag == 0x11 and isinstance(msg.get('down'), bool)


class InputQueue(queue.Queue):
    """A per-device backlog; stale actions are never replayed after a stalled injector."""
    def _purge(self):
        now = time.monotonic()
        with self.mutex:
            while self.queue and now - self.queue[0][0] >= 15:
                self.queue.popleft()
                self.unfinished_tasks -= 1
            self.not_full.notify_all()

    def put(self, item, block=True, timeout=None):
        self._purge()
        return super().put((time.monotonic(), item), block, timeout)

    def get(self, block=True, timeout=None):
        self._purge()
        return super().get(block, timeout)[1]


class WSSender:
    """Serialize writes and close once; pings keep an idle browser input alive."""
    def __init__(self, wfile, ping_interval=20):
        self.wfile, self.lock = wfile, threading.Lock()
        self.closed, self.stopped = False, threading.Event()
        self.ping_interval = ping_interval
        threading.Thread(target=self._ping, daemon=True).start()

    def _ping(self):
        while not self.stopped.wait(self.ping_interval):
            self.send(b'', 9)

    def send(self, payload, opcode=2):
        with self.lock:
            if self.closed:
                return
            if opcode == 8:
                self.closed = True
                self.stopped.set()
            try:
                self.wfile.write(ws_frame(payload, opcode))
                self.wfile.flush()
            except OSError:
                self.closed = True
                self.stopped.set()

    def stop(self):
        self.stopped.set()


class BoundedHTTPServer(ThreadingHTTPServer):
    """Bound threads and evict the oldest unfinished headers to admit new clients."""
    daemon_threads = True
    def __init__(self, *args, max_connections=64, max_pre_auth=None, per_client=4, pre_auth_timeout=5, **kw):
        self.admission = threading.BoundedSemaphore(max_connections)
        self.pre_auth = threading.BoundedSemaphore(max_pre_auth or max(1, max_connections // 4))
        self.admission_lock, self.requests, self.peers = threading.Lock(), {}, {}
        self.per_client, self.pre_auth_timeout = per_client, pre_auth_timeout
        self.last_connection_error = float('-inf')
        super().__init__(*args, **kw)

    def _drop_pre_auth(self, record):
        if record['pre_auth']:
            self.pre_auth.release()
            peer = record['peer']
            self.peers[peer] -= 1
            if not self.peers[peer]:
                del self.peers[peer]
            record['pre_auth'] = False

    def _expire_record(self, request, record):
        record['expired'] = True
        record['timer'].cancel()
        self._drop_pre_auth(record)
        try:
            request.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass

    def _expire(self, request):
        with self.admission_lock:
            record = self.requests.get(request)
            if record is not None and not record['authenticated']:
                self._expire_record(request, record)

    def authenticated(self, request):
        with self.admission_lock:
            record = self.requests.get(request)
            if record is None or record['expired']:
                return False
            record['authenticated'] = True
            record['timer'].cancel()
            self._drop_pre_auth(record)
            return True

    def _release(self, request):
        with self.admission_lock:
            record = self.requests.pop(request, None)
            if record is None:
                return
            record['timer'].cancel()
            self._drop_pre_auth(record)
            self.admission.release()

    def process_request(self, request, address):
        peer, evicted = address[0], False
        try:
            ip = ipaddress.ip_address(peer.split('%', 1)[0])
            loopback = (getattr(ip, 'ipv4_mapped', None) or ip).is_loopback
        except ValueError:
            loopback = False
        with self.admission_lock:
            capped_peer = not loopback and self.peers.get(peer, 0) >= self.per_client
            pre = False if capped_peer else self.pre_auth.acquire(blocking=False)
            if not pre:
                for old, record in self.requests.items():
                    if (not record['authenticated'] and not record['expired']
                            and (not capped_peer or record['peer'] == peer)):
                        self._expire_record(old, record)
                        evicted = True
                        break
                pre = self.pre_auth.acquire(blocking=False)
        # Expired handlers release their thread slots in finally. Wait briefly
        # outside the lock when eviction must free a total connection slot.
        admitted = pre and self.admission.acquire(timeout=.1 if evicted else 0)
        if not admitted:
            if pre:
                self.pre_auth.release()
            self.shutdown_request(request)
            return
        with self.admission_lock:
            self.peers[peer] = self.peers.get(peer, 0) + 1
            timer = threading.Timer(self.pre_auth_timeout, self._expire, args=(request,))
            timer.daemon = True
            self.requests[request] = dict(peer=peer, pre_auth=True, authenticated=False, expired=False, timer=timer)
            timer.start()
        request.settimeout(10)
        try:
            super().process_request(request, address)
        except BaseException:
            self._release(request)
            raise

    def process_request_thread(self, request, address):
        try:
            super().process_request_thread(request, address)
        finally:
            self._release(request)

    def handle_error(self, request, address):
        error = sys.exc_info()[1]
        if not isinstance(error, OSError):
            return super().handle_error(request, address)
        with self.admission_lock:
            now = time.monotonic()
            if now - self.last_connection_error >= 1:
                self.last_connection_error = now
                log('connection closed', type(error).__name__)


def tagged(tag, obj=None):
    return bytes([tag]) + (json.dumps(obj, separators=(',', ':')).encode() if obj is not None else b'')


# ------------------------------------------------------------------------------------------------ the server


class _Sub:
    def __init__(self, mid):
        self.q, self.mid, self.dropped = queue.Queue(AVCC_SUB_QUEUE), mid, False


class AvccEncoder:
    """lab 4 L4-0214: one H.264 encoder per device (and fps/crf), shared by its viewers. It reads the presented frames once,
    encodes them once and fans the envelopes out. A viewer joining a running encoder gets at once a JPEG seed of the newest
    frame, the avcC and the cached group of pictures (the last keyframe and every delta since; the encoder makes a keyframe
    at least every AVCC_GOP frames), so it decodes the current picture without waiting for a new keyframe. A viewer that
    falls AVCC_SUB_QUEUE envelopes behind is dropped (its client reconnects and starts from the cache). The encoder stops
    when its last viewer leaves (the viewer's stream notices a closed socket within 250 ms; the encoder within 100 ms more)."""

    def __init__(self, view, dev, session, fps, crf):
        self.view, self.dev, self.session, self.fps, self.crf = view, dev, session, fps, crf
        self.id = uuid.uuid4().hex[:6]
        self.src = FrameSource(session['frames'], watch_clock(session))
        self.subs, self.lock = [], threading.Lock()
        self.config, self.gop, self.raw_last, self.want_idr = None, [], None, False
        self.raw_meta = None
        self.watch = False
        self.done = threading.Event()
        self.stats = {'id': self.id, 'device': dev, 'fps_cap': fps, 'crf': crf, 'frames': 0, 'repeats': 0, 'packets': 0,
                      'keyframes': 0, 'encode_ms': 0.0, 'viewers_max': 0, 'joins': 0, 'mid_joins': 0, 'idr_requests': 0, 'drops': 0,
                      'started': time.time(), 'pid': None}
        self.gen = view.gen.get(dev, 0)

    def join(self):
        with self.lock:
            sub = _Sub(self.config is not None)
            if self.config is not None:
                raw = self.raw_last
                if raw is not None and self.view.enc:   # paints at once, before any decode
                    sub.q.put_nowait((4, self.view.enc(raw[0], raw[1], raw[2], self.view.quality), self.raw_meta))
                if len(self.gop) <= AVCC_JOIN_GOP:   # a short cache: the avcC, the keyframe and the deltas since
                    sub.q.put_nowait((1, self.config, None))
                    for item in self.gop:
                        sub.q.put_nowait(item)
                else:   # a long one would arrive as a burst a browser decoder resets on: ask the encoder for a new IDR
                    self.want_idr = True
                    self.stats['idr_requests'] += 1
                self.stats['mid_joins'] += 1
            self.subs.append(sub)
            self.stats['joins'] += 1
            self.stats['viewers_max'] = max(self.stats['viewers_max'], len(self.subs))
            return sub

    def leave(self, sub):
        with self.lock:
            if sub in self.subs:
                self.subs.remove(sub)

    def _out(self, tag, payload, meta=None):
        with self.lock:
            if tag == 1:
                self.config, self.gop = payload, []
            elif tag == 2:
                self.gop = [(2, payload, meta)]
            elif tag == 3 and self.gop:
                self.gop.append((3, payload, meta))
            for sub in list(self.subs):
                try:
                    sub.q.put_nowait((tag, payload, meta))
                except queue.Full:   # too far behind: drop it rather than stall everyone
                    self.subs.remove(sub)
                    sub.dropped = True
                    self.stats['drops'] += 1
                    try:
                        sub.q.get_nowait()
                        sub.q.put_nowait(None)
                    except (queue.Empty, queue.Full):
                        pass

    def run(self):
        st, view = self.stats, self.view
        procs, sent_at, replaced = [], deque(), set()

        def start(w, h):
            p = subprocess.Popen(x264_argv(view.ff, w, h, self.crf, gop=AVCC_GOP), stdin=subprocess.PIPE,
                                 stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, bufsize=0)
            procs.append(p)
            st['pid'] = p.pid
            return p

        def pump(p):
            try:
                for kind, payload in flv_packets(p.stdout):
                    if kind == 'config':
                        self._out(1, payload)
                        continue
                    t, meta = sent_at.popleft() if sent_at else (None, None)
                    if t is not None:
                        st['encode_ms'] += (time.monotonic() - t) * 1000
                    st['packets'] += 1
                    st['keyframes'] += kind == 'key'
                    self._out(2 if kind == 'key' else 3, payload, meta)
            except (OSError, ValueError):
                pass
            if p not in replaced:   # a replaced encoder (rotation, IDR request) ends quietly
                self.done.set()

        log('encoder', self.dev, self.id, 'start fps<=%g crf %d' % (self.fps, self.crf))
        try:
            proc, dims, last, last_push, pumper = None, None, None, 0.0, None
            interval = 1.0 / self.fps
            while not self.done.is_set() and view.gen.get(self.dev, 0) == self.gen:
                with self.lock:
                    if not self.subs:   # the last viewer left
                        break
                got = self.src.next(last, time.monotonic() + (0.0 if self.want_idr else 0.1))
                idr, self.want_idr = self.want_idr and proc is not None, False
                if got is None and idr and self.raw_last is not None:
                    raw, w, h = self.raw_last   # the newest frame again, as the first picture of the new encoder
                elif got is None:
                    if not view.live(self.dev):
                        break
                    if self.raw_last is None or proc is None or time.monotonic() - last_push < KEEPALIVE_S:
                        continue
                    raw, w, h = self.raw_last   # keepalive: the newest frame again (a skip-coded P frame)
                    st['repeats'] += 1
                else:
                    last, raw, w, h = got
                    wait = interval - (time.monotonic() - last_push)
                    if wait > 0:
                        time.sleep(wait)
                        more = self.src.next(last, time.monotonic() + 0.001)
                        if more:
                            last, raw, w, h = more
                    raw, w, h = upright(raw, w, h, orientation_at(self.session['frames']))
                    with self.lock:
                        self.raw_last = (raw, w, h)
                        self.raw_meta = (last, self.src.presented_at)
                    st['frames'] += 1
                if dims != (w, h) or idr:   # first frame, a rotation, or a joiner's IDR request: a new encoder (avcC + keyframe)
                    if proc:
                        replaced.add(proc)
                        proc.stdin.close()
                        proc.wait(5)
                        pumper.join(2)   # its last packets go out before the new avcC
                    if dims is None and view.enc:
                        self._out(4, view.enc(raw, w, h, view.quality), self.raw_meta)   # seed, painted before the first decode
                    proc, dims = start(w, h), (w, h)
                    pumper = threading.Thread(target=pump, args=(proc,), daemon=True)
                    pumper.start()
                sent_at.append((time.monotonic(), self.raw_meta))
                proc.stdin.write(raw)
                last_push = time.monotonic()
        except OSError:   # the encoder went away
            pass
        finally:
            self.done.set()
            with view.lock:
                if view.encoders.get(self.key) is self:
                    view.encoders.pop(self.key)
            with self.lock:
                for sub in self.subs:
                    try:
                        sub.q.put_nowait(None)
                    except queue.Full:
                        pass
                self.subs = []
            self.src.close()
            if self.watch and self.raw_last and view.enc:
                raw, w, h = self.raw_last
                try:
                    view.remember_watch_frame(self.dev, self.session['id'], watch_frame_meta(*self.raw_meta),
                                              view.enc(raw, w, h, view.quality))
                except (OSError, ValueError):
                    pass
            for p in procs:   # this encoder's own ffmpeg, by its Popen handle (exact PID)
                try:
                    p.stdin.close()
                except OSError:
                    pass
                try:
                    p.wait(3)
                except subprocess.TimeoutExpired:
                    p.kill()
                    p.wait(3)
            st['ended'] = time.time()
            log('encoder', self.dev, self.id, 'end: %d frames + %d repeats, %d keyframes, %d joins (%d mid-stream), max %d viewers, '
                'encode %.1f ms/frame' % (st['frames'], st['repeats'], st['keyframes'], st['joins'], st['mid_joins'],
                                          st['viewers_max'], st['encode_ms'] / max(1, st['packets'])))

class View:
    def __init__(self, state, token, host, port, loopback, fps=30, quality=70, max_viewers=MAX_VIEWERS, cli_fn=cli, slots=2,
                 rotate=None):
        self.state, self.host, self.port, self.loopback = Path(state), host, port, loopback
        self.token = token if isinstance(token, Credential) else Credential(token=token)   # L4-0233: a hash and a process key
        self.fps, self.quality, self.max_viewers, self.cli = fps, quality, max_viewers, cli_fn
        self.ops, self.lock = {}, threading.Lock()
        self.watch_last = {}
        self.watch_active = {}
        self.watch_orphans = {}
        self.hostname = socket.gethostname()
        self.viewers = {}   # device -> count
        self.viewer_tabs = {}   # (device, principal, tab) -> active stream slot
        self.inputs = {}    # device -> count
        self.gen = {}       # device -> generation (close drops viewers)
        self.stats = {}     # stream id -> {device, frames, bytes, started}
        self.workers = {}   # device -> input queue
        self.encoders = {}  # (device, fps, crf) -> AvccEncoder (L4-0214: one shared encoder per device)
        self.enc_stats = {}  # encoder id -> its stats (an hour of ended ones, for /v1/stats)
        self.enc = jpeg_encoder()
        self.version = kit_version()
        self.ff = ffmpeg_path()
        self.avcc = bool(self.ff) and ffmpeg_has_x264(self.ff)
        self.slots = max(1, min(16, int(slots)))
        self.rotate = cli_has('rotate') if rotate is None else bool(rotate)   # L4-0216: lab 2 C170's `frostline rotate`
        self.public = set()          # lab 4 t89: Host names allowed besides the loopback (--public-origin)
        self.secure = False          # the public origin is https: visitor cookies get Secure
        self.trust_proxy = None      # 'cloudflare': CF-Connecting-IP from a loopback peer names the client
        self.page_origin = None      # the public demo page that may frame /visit (--public-page)
        self.visitors = Visitors(self.state)
        self.fails = {}              # client -> [times of failed login/visit attempts]

    def failed(self, client, now=None):
        now = time.time() if now is None else now
        with self.lock:
            q = [t for t in self.fails.get(client, []) if now - t < FAIL_WINDOW_S] + [now]
            self.fails[client] = q

    def limited(self, client, now=None):
        now = time.time() if now is None else now
        with self.lock:
            return len([t for t in self.fails.get(client, []) if now - t < FAIL_WINDOW_S]) >= FAIL_MAX

    # sessions
    def session(self, dev):
        p = self.state / 'session.json' if dev == 'solo' else self.state / 'devices' / dev / 'session.json'
        try:
            return json.loads(p.read_text())
        except (OSError, ValueError):
            return None

    def dev_state(self, dev):
        return self.state if dev == 'solo' else self.state / 'devices' / dev

    def control(self, dev, session=None):
        s = session if session is not None else self.live(dev)
        return ControlLease(self.dev_state(dev), s, dev) if s and s.get('id') else None

    def control_cli(self, dev, args, generation, timeout=120):
        if generation and self.cli is cli:
            # The viewer has already checked membership; the CLI repeats it.
            import frostline_users as USERS
            who = USERS.caller()
            if args[0] != 'record' and who and USERS.multi_user() and USERS.is_admin(who):
                args = [*args, '--force']
            return self.cli(pre(dev) + args, timeout=timeout, generation=generation)
        return self.cli(pre(dev) + args, timeout=timeout)

    def live(self, dev):
        s = self.session(dev)
        return s if s and s.get('state') not in ('ended', 'failed') and s.get('frames') else None

    def devices(self, watch=False, read_denied=None):
        """lab 4 L4-0213: the live sessions, then the free slots d1..dN (--slots, default 2) as stopped devices to open. Ended
        and failed records are not listed (a host that ran many sessions listed every old one), and every device has its own
        name, since a client such as T3 Code shows the name as the title."""
        code, r = self.cli(['devices', '--all'] if watch else ['devices'])
        rows = []
        for d in (r.get('devices') or []) if code == 0 else []:
            did = d.get('device') or 'solo'
            device_name = (d.get('device_type') or {}).get('name')
            selected = self.session(did) if watch or read_denied else None
            if read_denied and read_denied(did, selected):
                continue
            if watch:
                if d.get('internal') or not VALID_DEV.fullmatch(did):
                    continue
                status, session = self.watch_session(did, (selected or {}).get('id'))
                if status['state'] != 'none' and (not read_denied or not read_denied(did, session)):
                    status_name = DEV.read_run_device(session)['name'] if session else device_name
                    row = self._row(did, status['state'] not in ('ended', 'failed'), status.get('app'), status['state'],
                                    device_name=status_name)
                    row.update(status)
                    allowed = not input_refused(self.state, did)
                    if row['booted'] and (lease := self.control(did, session)):
                        row['holder'] = lease.status(allowed=allowed)['holder']
                    row['canManage'] = allowed
                    prior = self.archived_session(did)
                    if prior and prior['id'] != status['session'] and (not read_denied or not read_denied(did, prior)):
                        history, source = self.watch_session(did, prior['id'])
                        if history.get('endedAt') and (not read_denied or not read_denied(did, source)):
                            row['lastEnded'] = history
                    rows.append(row)
                continue
            if d.get('internal') or d.get('state') in ('ended', 'failed', 'orphaned', None):
                continue
            if not read_denied or not selected or d.get('session') == selected.get('id'):
                rows.append(self._row(did, True, d.get('app'), d.get('state'), device_name=device_name))
        for name in free_names(self.slots):
            if read_denied and read_denied(name, self.session(name)):
                continue
            if not any(x['id'] == name for x in rows):
                rows.append(self._row(name, False, None, 'free'))
        return rows

    def available_apps(self):
        code, result = self.cli(['apps'], timeout=10)
        if code:
            return []
        return [{'name': 'settings', 'display': 'Settings'}] + [
            {'name': row['up'], 'display': row.get('display') or row['name']}
            for row in (result.get('apps') or []) if row.get('up') and row['up'] != 'settings']

    def step_frame(self, session, seq):
        return Path(session['run']) / 'viewer-steps' / ('%d.jpg' % seq)

    def remember_step(self, dev, session, step):
        if not session.get('run') or not session.get('frames'):
            return
        if not 0 <= time.time() - step['t'] - (step.get('ms') or 0) / 1000 <= 4:
            return
        target = self.step_frame(session, step['seq'])
        try:
            if target.exists() or target.parent.is_symlink():
                return
            cached = self.watch_last.get(dev)
            image = cached[1:] if cached and cached[0] == session['id'] else None
            if not image:
                image = frame_jpeg(session['frames'], self.enc, self.quality, watch_clock(session))
            if not image:
                return
            from PIL import Image
            with Image.open(io.BytesIO(image[1])) as shot:
                shot.thumbnail((280, 560))
                with self.lock:
                    target.parent.mkdir(mode=0o700, exist_ok=True)
                    if target.exists() or target.parent.is_symlink():
                        return
                    with tempfile.NamedTemporaryFile(dir=target.parent, suffix='.tmp') as output:
                        shot.save(output, 'JPEG', quality=65)
                        output.flush()
                        os.link(output.name, target)
                    for old in sorted(target.parent.glob('*.jpg'), key=lambda p: p.stat().st_mtime)[:-STEP_FRAME_LIMIT]:
                        old.unlink(missing_ok=True)
        except (OSError, ValueError, ImportError):
            pass

    def archived_session(self, dev):
        from frostline_users import read_owner
        folder = self.dev_state(dev)
        try:
            ref = json.loads((folder / 'viewer-ended.json').read_text())
            if ref.get('owner') != (read_owner(folder) if dev != 'solo' else None):
                return None
            run = json.loads((Path(ref['run']) / 'session.json').read_text())
            if run.get('id') == ref.get('session') and run.get('state') in ('ended', 'failed'):
                return run
        except (OSError, KeyError, ValueError):
            pass
        return None

    def watch_session(self, dev, selected=None):
        now = time.time()
        if dev in ('bgcache', 'bgls'):
            return {'state': 'none'}, None
        s = self.session(dev)
        if selected and (s or {}).get('id') != selected:
            s = self.archived_session(dev)
        if not s or not s.get('id') or (selected and s['id'] != selected):
            return {'state': 'none'}, None
        sid, state = s['id'], s.get('state')
        from frostline_runs import server_death
        death = server_death(s.get('app_run'))
        ended = s.get('ended')
        reason = s.get('reason') or ''
        bound = s.get('bound_end')
        if death:
            state, reason = 'failed', 'server-died'
            ended = ended or death.get('wall') or self.watch_end_time(dev, s)
        elif state in ('ended', 'failed'):
            if s.get('app_exited_before_ui') or 'app exited' in reason:
                reason = 'app-exited'
            if reason == 'app bound reached' and bound and (ended or now) < bound - 2:
                reason = 'simulator-stopped'
            if reason.startswith('app bound') or reason == 'bound':
                reason = 'bound'
            elif reason not in ('down', 'app-exited', 'server-died'):
                reason = 'simulator-stopped'
            ended = ended or self.watch_end_time(dev, s)
        elif ((s.get('supervisor_pid') and not F().supervisor_alive(s))
              or (not s.get('supervisor_pid') and now - (s.get('t_up') or now) > 600)):
            state, reason, ended = 'failed', 'simulator-stopped', self.watch_end_time(dev, s)
        if not ended:
            with self.lock:
                self.watch_active[dev] = sid
        if ended and now - ended >= WATCH_RETENTION_S:
            with self.lock:
                if self.watch_last.get(dev, (None,))[0] == sid:
                    self.watch_last.pop(dev, None)
                if self.watch_active.get(dev) == sid:
                    self.watch_active.pop(dev, None)
            return {'state': 'none'}, None
        if state not in ('ended', 'failed', 'ready', 'stopping'):
            state = 'starting'
        return {'session': sid, 'app': (s.get('app') or {}).get('app_name'),
                'screen': list(DEV.screen_size(s)),
                'state': state, 'reason': reason if ended else ('down' if state == 'stopping' else None),
                'endedAt': ended, 'startedAt': s.get('t_up'), 'boundEnd': bound,
                'remaining_s': max(0, round(bound - now, 1)) if bound and not ended else None,
                'lastFrame': ('/v1/devices/%s/last-frame.jpg?session=%s' % (dev, sid)) if ended and self.has_watch_frame(dev, s) else None}, s

    def watch_end_time(self, dev, s):
        # If the runner could not record an end time, prefer when this viewer first noticed the loss.
        with self.lock:
            record = self.watch_orphans.get(dev)
            if not record or record[0] != s['id']:
                path = self.dev_state(dev) / 'session.json'
                try:
                    seen = path.stat().st_mtime
                except OSError:
                    seen = time.time()
                if self.watch_active.get(dev) == s['id']:
                    seen = time.time()
                record = self.watch_orphans[dev] = (s['id'], seen)
            return record[1]

    def remember_watch_frame(self, dev, sid, meta, jpeg):
        with self.lock:
            prev = self.watch_last.get(dev)
            if prev and prev[0] != sid and (self.session(dev) or {}).get('id') != sid:
                return
            if not prev or prev[0] != sid or (prev[1].get('presentedAt') or 0) <= (meta.get('presentedAt') or 0):
                self.watch_last[dev] = sid, meta, jpeg

    def has_watch_frame(self, dev, s):
        cached = self.watch_last.get(dev)
        return bool((cached and cached[0] == s['id']) or (s.get('run') and (Path(s['run']) / WATCH_SNAPSHOT).is_file())
                    or (s.get('frames') and (Path(s['frames']) / 'display.rgba').is_file()))

    def watch_frame(self, dev, s):
        cached = self.watch_last.get(dev)
        frames = [read_watch_frame(s.get('run')), frame_jpeg(s.get('frames'), self.enc, self.quality, watch_clock(s)),
                  cached[1:] if cached and cached[0] == s['id'] else None]
        return max((frame for frame in frames if frame), key=lambda frame: frame[0].get('presentedAt') or 0, default=None)

    @staticmethod
    def _row(did, booted, app, state, device_name=None):
        label = device_name or DEV.DEFAULT_NAME
        return {'id': did, 'name': label if did == 'solo' else '%s (%s)' % (label, did), 'platform': 'ios',
                'version': '26', 'booted': booted, 'physical': False, 'app': app, 'state': state}

    def host_info(self):
        return {'name': 'frostline', 'version': self.version, 'contract': CONTRACT,
                'platforms': [{'platform': 'ios', 'available': True}],
                'stream': {'avcc': self.avcc, 'mjpeg': bool(self.enc), 'webrtc': False},
                'input': {'touch': True, 'keys': 'hid', 'text': True, 'buttons': list(BUTTONS), 'rotate': self.rotate,
                          'touchMode': 'live'},
                'agent': {'kind': 'cli'}, 'control': True, 'events': True, 'frameMeta': True, 'details': True}

    # ops
    def open(self, dev, body):
        app = body.get('app') or 'settings'
        if not isinstance(app, str) or app.startswith('-') or '\n' in app:
            raise ValueError('app is an added app name, "settings" or a .app path')
        args = pre(dev) + ['up', app]
        if body.get('appearance') in ('light', 'dark'):
            args += ['--appearance', body['appearance']]
        op = uuid.uuid4().hex[:12]
        with self.lock:
            self.ops[op] = {'opId': op, 'device': dev, 'state': 'starting', 'started': time.time()}

        def run():
            code, r = self.cli(args, timeout=900)
            candidate = self.session(dev)
            source = candidate if candidate and (candidate.get('id') == r.get('session') or
                                                  candidate.get('run') == r.get('run')) else None
            with self.lock:
                self.ops[op].update(state='ready' if code == 0 else 'failed', result=r, ended=time.time(), _source=source)
            log('open', dev, 'ready' if code == 0 else 'failed', '%.1fs' % (time.time() - self.ops[op]['started']))
        threading.Thread(target=run, daemon=True).start()
        log('open', dev, app if not app.startswith('/') else '(path)')
        return op

    def close(self, dev, shutdown):
        with self.lock:
            self.gen[dev] = self.gen.get(dev, 0) + 1
        log('close', dev, 'shutdown' if shutdown else 'viewers')
        if shutdown:
            code, r = self.cli(pre(dev) + ['down'], timeout=300)
            return code == 0, r
        return True, {'ok': True, 'dropped': True}

    def avcc_join(self, dev, session, fps, crf):
        """the running encoder for (dev, fps, crf), or a new one; returns (encoder, subscription)"""
        key = (dev, session['id'], fps, crf)
        with self.lock:
            enc = self.encoders.get(key)
            if enc is None or enc.done.is_set():
                enc = AvccEncoder(self, dev, session, fps, crf)
                enc.key = key
                self.encoders[key] = enc
                enc.stats['_source'] = session
                self.enc_stats[enc.id] = enc.stats
                for k in [k for k, v in self.enc_stats.items() if v.get('ended') and time.time() - v['ended'] > 3600]:
                    self.enc_stats.pop(k)
                sub = enc.join()
                threading.Thread(target=enc.run, daemon=True).start()
                return enc, sub
            return enc, enc.join()

    # input: one worker per device keeps actions in order
    def input_queue(self, dev):
        with self.lock:
            q = self.workers.get(dev)
            if q is None:
                q = self.workers[dev] = InputQueue(64)
                threading.Thread(target=self._input_worker, args=(dev, q), daemon=True).start()
            return q

    def _input_worker(self, dev, q):
        while True:
            item = q.get()
            argv, plan, reply = item[:3]
            generation = item[3] if len(item) == 4 else None
            path = None
            t0 = time.monotonic()
            try:
                if plan is not None:
                    d = self.state / 'view' / 'plans'
                    d.mkdir(parents=True, exist_ok=True)
                    path = d / ('mt-%s.json' % uuid.uuid4().hex[:8])
                    path.write_text(json.dumps(plan))
                    argv = argv + [str(path)]
                code, r = self.control_cli(dev, argv, generation)
            except Exception as e:   # never kill the worker
                code, r = 1, {'error': repr(e)[:200]}
            finally:
                if path:
                    path.unlink(missing_ok=True)
            if reply:
                result = {'ok': code == 0, 'cmd': argv[0], 'ms': round((time.monotonic() - t0) * 1000), 'error': r.get('error')}
                if argv[0] == 'back' and r.get('message'):
                    result['message'] = r['message']
                reply(result)


def make_handler(view):
    class H(BaseHTTPRequestHandler):
        protocol_version = 'HTTP/1.1'
        server_version = 'frostline-view'
        sys_version = ''
        visitor = None

        def setup(self):
            self.request.settimeout(10)
            self._vhold = None
            super().setup()

        def finish(self):
            if self._vhold:   # lab 4 t89: this visitor connection ended (see Visitors.hold)
                view.visitors.hold(*self._vhold, -1)
                self._vhold = None
            super().finish()

        def log_message(self, fmt, *a):   # never the query string or headers
            pass

        def _send(self, code, body=b'', ctype='application/json', headers=()):
            if code < 400 and getattr(self, '_content_source', None):
                if denied := self._read_denied(*self._content_source):
                    return self._err(403, 'permission', denied)
            if isinstance(body, (dict, list)):
                body = json.dumps(body, separators=(',', ':')).encode()
            elif isinstance(body, str):
                body = body.encode()
            self.send_response(code)
            self.send_header('Content-Type', ctype)
            self.send_header('Content-Length', str(len(body)))
            self.send_header('Cache-Control', 'no-store')
            self.send_header('X-Content-Type-Options', 'nosniff')
            for k, v in headers:
                self.send_header(k, v)
            self.end_headers()
            if self.command != 'HEAD':
                self.wfile.write(body)
            log(self.command, urlsplit(self.path).path, code)

        def _err(self, code, error, message=''):
            self._send(code, {'ok': False, 'error': error, 'message': message})

        def _client(self):
            peer = self.client_address[0] if self.client_address else ''
            if view.trust_proxy == 'cloudflare' and peer in ('127.0.0.1', '::1') and self.headers.get('CF-Connecting-IP'):
                return 'cf:' + self.headers.get('CF-Connecting-IP').strip()[:64]
            return peer

        def _visitor(self):
            rec = view.visitors.session(self.headers)
            if rec and rec.get('session') and rec['session'] != (view.session(rec['device']) or {}).get('id'):
                return None
            return rec

        def _visitor_can_drive(self, dev):
            return bool(self.visitor and self.visitor.get('control') and self.visitor['device'] == dev
                        and self.visitor.get('session') == (view.live(dev) or {}).get('id')
                        and not input_refused(view.state, dev))

        def _gate(self, state_changing):
            self.visitor = None
            self._content_source = None
            import frostline_users as USERS
            if USERS.multi_user() and USERS.read_actor()[0] is None:
                self._err(403, 'permission', 'Frostline could not resolve the account requesting this read.')
                return None
            if not host_ok(self.headers.get('Host'), view.port, view.loopback, view.public):
                self._err(421, 'bad-host', 'Host must be the loopback address')
                return None
            how = authorized(self.headers, view.token)
            if not how:
                rec = self._visitor()
                if rec is not None:
                    if state_changing and not same_origin(self.headers):
                        self._err(403, 'cross-origin')
                        return None
                    self.visitor = rec
                    if self._vhold is None:
                        self._vhold = (rec['id'], rec['sid'])
                        view.visitors.hold(rec['id'], rec['sid'], +1)
                    return 'visitor'
            if not how:
                watch = 'watch=1' in self.path or urlsplit(self.path).path.endswith(('/events', '/last-frame.jpg'))
                code = 410 if watch and 'flvisit=' in (self.headers.get('Cookie') or '') else 401
                self._err(code, 'expired' if code == 410 else 'unauthorized', 'Authorization: Bearer TOKEN (frostline view --new-token on a terminal), or POST /v1/login')
                return None
            if state_changing and how == 'cookie' and not same_origin(self.headers):
                self._err(403, 'cross-origin')
                return None
            if hasattr(self.server, 'authenticated') and not self.server.authenticated(self.connection):
                return None
            return how

        def _body(self):
            n = int(self.headers.get('Content-Length') or 0)
            if not 0 <= n <= 65536:
                raise ValueError('body too large')
            raw = self.rfile.read(n) if n else b''
            return json.loads(raw) if raw.strip() else {}

        def _route(self):
            parts = [p for p in urlsplit(self.path).path.split('/') if p]
            q = {k: v[-1] for k, v in parse_qs(urlsplit(self.path).query).items()}
            return parts, q

        def do_GET(self):
            parts, q = self._route()
            if not parts or parts in (['visit'], ['classic']):
                if not host_ok(self.headers.get('Host'), view.port, view.loopback, view.public):
                    return self._err(421, 'bad-host')
                # lab 4 t89: the owner page is never framed (clickjacking); /visit only by the demo page (--public-page)
                anc = view.page_origin if parts == ['visit'] and view.page_origin else "'none'"
                return self._send(200, PAGE if parts == ['classic'] else (HERE / 'frostline_watch.html').read_bytes(),
                                  'text/html; charset=utf-8',
                                  [('Content-Security-Policy', "default-src 'self'; img-src 'self' blob:; style-src 'unsafe-inline'; "
                                    "script-src 'unsafe-inline'; connect-src 'self'; frame-ancestors %s" % anc),
                                   ('Referrer-Policy', 'no-referrer')])
            if parts[0] != 'v1':
                return self._err(404, 'not-found')
            ws = (self.headers.get('Upgrade') or '').lower() == 'websocket'
            if not self._gate(state_changing=ws):
                return
            if parts[1:] == ['host']:
                host = view.host_info()
                if q.get('watch') == '1':
                    host.update(hostname=view.hostname, serverNow=time.time(), visitor=bool(self.visitor))
                    if self.visitor:
                        host.update(visitExpires=self.visitor['expires'], visitorControl=self._visitor_can_drive(self.visitor['device']))
                return self._send(200, host)
            if parts[1:] == ['devices']:
                devs = view.devices(watch=q.get('watch') == '1', read_denied=self._read_denied)
                if self.visitor:   # lab 4 t89: a visitor sees only its own device
                    devs = [{k: v for k, v in d.items() if k not in ('lastEnded', 'canManage', 'holder')}
                            for d in devs if d.get('id') == self.visitor['device']]
                return self._send(200, {'devices': devs})
            if self.visitor and not (
                    len(parts) == 4 and parts[1] == 'devices' and parts[2] == self.visitor['device']
                    and (parts[3] in VISITOR_LEAVES or (parts[3] == 'input' and self._visitor_can_drive(parts[2])))):
                return self._err(403, 'visitor-scope', 'an invited visitor sees only its own device')
            if parts[1:] == ['apps']:
                return self._send(200, {'apps': view.available_apps()})
            if parts[1:] == ['stats']:
                with view.lock:
                    streams, encoders = list(view.stats.values()), list(view.enc_stats.values())
                return self._send(200, {'streams': self._visible_stats(streams), 'encoders': self._visible_stats(encoders)})
            if len(parts) == 3 and parts[1] == 'ops':
                op = view.ops.get(parts[2])
                if not op:
                    return self._err(404, 'not-found')
                dev, source = op['device'], op.get('_source')
                self._content_source = (dev, source or view.session(dev))
                payload = {k: v for k, v in op.items() if k != '_source'}
                if not source:
                    import frostline_users as USERS
                    if USERS.multi_user() and not USERS.read_actor()[1]:
                        payload.pop('result', None)
                return self._send(200, payload)
            if len(parts) == 4 and parts[1] == 'devices':
                dev, leaf = parts[2], parts[3]
                if not VALID_DEV.fullmatch(dev):
                    return self._err(400, 'bad-device')
                if (self.visitor and leaf in ('events', 'last-frame.jpg') and q.get('session')
                        and q['session'] != (view.session(dev) or {}).get('id')):
                    return self._err(403, 'visitor-scope', 'an invited visitor only sees the current session')
                if leaf in ('session', 'steps', 'step-frame.jpg', 'tree', 'logs', 'stats', 'clip',
                            'events', 'last-frame.jpg', 'screenshot.png', 'stream.mjpeg', 'stream.avcc', 'control', 'input'):
                    status, selected = view.watch_session(dev, q.get('session'))
                    source = selected or view.session(dev)
                    if denied := self._read_denied(dev, source):
                        return self._err(403, 'permission', denied)
                    self._content_source = (dev, source)
                if leaf in ('session', 'steps', 'step-frame.jpg', 'tree', 'logs', 'stats', 'clip'):
                    return self._details(dev, leaf, q, status, selected)
                if leaf == 'events':
                    return self._events(dev, q.get('session'), q.get('viewer'))
                if leaf == 'control':
                    lease = view.control(dev, selected) if selected and selected.get('state') not in ('ended', 'failed') else None
                    if not lease:
                        return self._err(404, 'no-session')
                    tab = q.get('viewer')
                    allowed = not input_refused(view.state, dev)
                    return self._send(200, lease.status(tab if allowed else None, allowed))
                if leaf == 'last-frame.jpg':
                    frame = view.watch_frame(dev, selected) if status.get('lastFrame') else None
                    if not frame:
                        return self._err(404, 'no-frame')
                    return self._send(200, frame[1], 'image/jpeg',
                                      [('X-Frostline-Frame', json.dumps(frame[0], separators=(',', ':')))])
                if leaf == 'screenshot.png':
                    return self._screenshot(dev, q, selected)
                if leaf == 'stream.mjpeg':
                    return self._mjpeg(dev, q)
                if leaf == 'stream.avcc':
                    return self._avcc(dev, q)
                if leaf == 'input' and ws:
                    return self._input(dev, q, selected)
                if leaf == 'agent':
                    launcher = ['frostline'] + pre(dev)
                    return self._send(200, {'kind': 'cli', 'argv': launcher, 'transport': 'local' if view.loopback else 'ssh',
                                            'quickStart': 'Drive it with `%s`: screenshot, ui-tree, tap-label LABEL, tap X Y, '
                                                          'type TEXT, swipe X1 Y1 X2 Y2, key NAME, wait-for LABEL, wait-stable, '
                                                          'logs. Start with ui-tree.' % ' '.join(launcher)})
            return self._err(404, 'not-found')

        def _visible_stats(self, rows):
            return [{k: v for k, v in row.items() if k != '_source'} for row in rows
                    if not self._read_denied(row['device'], row.get('_source'))]

        def _screenshot(self, dev, q, session):
            native = q.get('native') == '1'
            if native and self.visitor:
                return self._err(403, 'permission', 'Use a member account to take native stills.')
            selected = q.get('session') or (session or {}).get('id')
            if selected and selected != (view.live(dev) or {}).get('id'):
                return self._err(409, 'no-session', 'The device session ended or changed.')
            args = ['screenshot', '-'] + (['--native', '--scale', '3'] if native else [])
            try:
                code, png, err = view.cli(pre(dev) + args, binary=True, timeout=60)
            except subprocess.TimeoutExpired:
                return self._err(504, 'timeout', 'The screenshot timed out.')
            if selected and selected != (view.live(dev) or {}).get('id'):
                return self._err(409, 'no-session', 'The device session ended or changed.')
            if code == 0 and png.startswith(b'\x89PNG'):
                return self._send(200, png, 'image/png')
            return self._err(409, 'no-frame', 'The screenshot is unavailable.' if self.visitor else err.strip()[-300:])

        def _details(self, dev, leaf, q, status, session):
            if self.visitor:
                return self._err(403, 'permission', 'Use a member account to open details.')
            if not session or not session.get('run'):
                return self._err(404, 'no-session', 'The device session ended or changed.')
            run = Path(session['run'])
            if denied := self._read_denied(dev, session):
                return self._err(403, 'permission', denied)
            try:
                if leaf == 'steps':
                    after = self._offset(q, 'after')
                    rows = ActionTail().actions(run)[-STEP_FRAME_LIMIT:]
                    rows = [dict(step, thumbnail=view.step_frame(session, step['seq']).is_file())
                            for step in rows if step['seq'] > after]
                    return self._send(200, {'steps': rows, 'clip': (run / WATCH_CLIP).is_file()})
                if leaf == 'step-frame.jpg':
                    frame = view.step_frame(session, self._offset(q, 'seq'))
                    return self._detail_file(frame, 'image/jpeg', 512 * 1024)
                if leaf == 'clip':
                    return self._detail_file(run / WATCH_CLIP, 'video/x-matroska', CLIP_BYTES_LIMIT)
                return self._inspect_cli(dev, leaf, q, status, session, run)
            except (ValueError, OverflowError):
                return self._err(400, 'usage', 'Use a nonnegative integer cursor.')
            except subprocess.TimeoutExpired:
                return self._err(504, 'timeout', 'The device did not answer in time.')

        @staticmethod
        def _offset(q, key):
            value = q.get(key, '0')
            if not re.fullmatch(r'[0-9]{1,18}', value):
                raise ValueError('invalid offset')
            return int(value)

        def _detail_file(self, path, ctype, limit):
            try:
                if path.parent.is_symlink():
                    return self._err(404, 'no-file')
                fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
                with os.fdopen(fd, 'rb') as file:
                    mode = os.fstat(file.fileno())
                    if not stat.S_ISREG(mode.st_mode) or mode.st_size > limit:
                        return self._err(404, 'no-file')
                    data = file.read(limit + 1)
            except OSError:
                return self._err(404, 'no-file')
            if len(data) > limit:
                return self._err(404, 'no-file')
            return self._send(200, data, ctype)

        def _inspect_cli(self, dev, leaf, q, status, session, run):
            from frostline_report import scrub_text
            ended = bool(status['endedAt'])
            if ended and leaf in ('tree', 'stats'):
                return self._err(409, 'ended', 'The device session ended.')
            commands = {'tree': ['ui-tree'], 'stats': ['stats', '--seconds', '1'],
                        'session': ['run', 'show', run.name], 'logs': ['logs', '--native', '--tail', '80']}
            args = commands[leaf]
            if leaf == 'logs':
                if ended:
                    args += ['--run=' + run.name]
                else:
                    if q.get('source') == 'js':
                        args[1] = '--js'
                    if 'cursor' in q:
                        args += ['--cursor=%d' % self._offset(q, 'cursor')]
            code, result = view.cli(pre(dev) + args, timeout=10)
            if not ended and session['id'] != (view.session(dev) or {}).get('id'):
                return self._err(409, 'no-session', 'The device session ended or changed.')
            if code:
                return self._err(409, 'unavailable', 'The device has no %s data yet.' % leaf)
            if leaf == 'tree':
                rows = []
                for node in (result.get('nodes') or [])[:500]:
                    label = node.get('label') or node.get('text')
                    if isinstance(label, str) and label and not node.get('secure') and node.get('vis') is not False:
                        rows.append({'label': scrub_text(label)[:160], 'role': node.get('cls'), 'frame': _coords(node.get('f'), 4)})
                return self._send(200, {'nodes': rows, 'orientation': result.get('orientation', 1)})
            if leaf == 'logs':
                lines = []
                for item in (result.get('lines') or [])[-80:]:
                    line = '%s · %s' % (item.get('level', 'log'), item.get('message', '')) if isinstance(item, dict) else item
                    if isinstance(line, str):
                        lines.append(scrub_text(line)[:2000])
                return self._send(200, {'lines': lines, 'cursor': result.get('cursor'),
                                        'runtimeLinesHidden': result.get('runtime_lines_hidden')})
            if leaf == 'stats':
                app = result.get('app') or {}
                return self._send(200, {'cpu': app.get('cpu_pct'), 'memory': app.get('rss_mb'),
                                        'screenChanges': (result.get('display') or {}).get('screen_changes_per_s'),
                                        'appFps': (result.get('app_fps') or {}).get('fps')})
            boot = result.get('boot') or {}
            return self._send(200, dict(status, kit=(result.get('kit') or {}).get('release'), run=result.get('run'),
                                       up_s=(result.get('times') or {}).get('up_s'), first_frame=boot.get('first_frame')))

        def do_POST(self):
            parts, q = self._route()
            if parts == ['v1', 'login']:
                if not host_ok(self.headers.get('Host'), view.port, view.loopback, view.public):
                    return self._err(421, 'bad-host')
                if view.limited(self._client()):   # lab 4 t89
                    return self._err(429, 'too-many-attempts', 'try again in a few minutes')
                if authorized(self.headers, view.token) != 'bearer':
                    view.failed(self._client())
                    return self._err(401, 'unauthorized')
                return self._send(200, {'ok': True}, headers=[('Set-Cookie', 'flview=%s; HttpOnly; SameSite=Strict; Path=/' %
                                                               cookie_value(view.token))])
            if parts == ['v1', 'visit']:   # lab 4 t89: an invited visitor's key -> a session for its one device
                if not host_ok(self.headers.get('Host'), view.port, view.loopback, view.public):
                    return self._err(421, 'bad-host')
                if not same_origin(self.headers):
                    return self._err(403, 'cross-origin')
                if view.limited(self._client()):
                    return self._err(429, 'too-many-attempts', 'try again in a few minutes')
                try:
                    rec, cookie = view.visitors.redeem(str(self._body().get('key') or ''))
                except ValueError as e:
                    return self._err(400, 'bad-body', str(e))
                except VisitError as e:
                    if e.code == 401:
                        view.failed(self._client())
                    return self._err(e.code, e.error, e.message)
                if rec.get('session') and rec['session'] != (view.session(rec['device']) or {}).get('id'):
                    return self._err(410, 'expired', 'The shared device session ended.')
                return self._send(200, {'ok': True, 'device': rec['device'], 'expires': rec['expires']},
                                  headers=[('Set-Cookie', 'flvisit=%s; HttpOnly; SameSite=Strict; Path=/%s' %
                                            (cookie, '; Secure' if view.secure else ''))])
            if not self._gate(state_changing=True):
                return
            if self.visitor and not (len(parts) == 4 and parts[:2] == ['v1', 'devices'] and parts[2] == self.visitor['device']
                                     and (parts[3] == 'attach' or (parts[3] in ('control', 'appearance', 'relaunch')
                                                                   and self._visitor_can_drive(parts[2])))):
                return self._err(403, 'visitor-scope', 'an invited visitor cannot open or close devices')
            try:
                body = self._body()
            except ValueError as e:
                return self._err(400, 'bad-body', str(e))
            if not isinstance(body, dict):
                return self._err(400, 'bad-body', 'Expected a JSON object.')
            if len(parts) == 4 and parts[:2] == ['v1', 'devices'] and VALID_DEV.fullmatch(parts[2]):
                dev, leaf = parts[2], parts[3]
                if leaf == 'share':
                    return self._share(dev, body)
                if leaf in ('control', 'appearance', 'relaunch', 'record'):
                    return self._viewer_action(dev, leaf, body)
                if leaf == 'open':
                    try:
                        return self._send(202, {'opId': view.open(dev, body)})
                    except ValueError as e:
                        return self._err(400, 'usage', str(e))
                if leaf == 'attach':
                    session = view.live(dev)
                    if denied := self._read_denied(dev, session or view.session(dev)):
                        return self._err(403, 'permission', denied)
                    self._content_source = (dev, session)
                    return self._send(200, {'ok': True}) if session else self._err(404, 'no-session')
                if leaf == 'close':
                    ok, r = view.close(dev, bool(body.get('shutdown')))
                    return self._send(200 if ok else 500, r)
            return self._err(404, 'not-found')

        def _share(self, dev, body):
            if self.visitor or input_refused(view.state, dev):
                return self._err(403, 'permission', 'Only the device owner or a box admin can share it.')
            status, session = view.watch_session(dev, body.get('session'))
            if not session or status['state'] != 'ready' or session['id'] != body.get('session'):
                return self._err(409, 'no-session', 'The device session ended or changed.')
            expiry, control = body.get('expires_s'), body.get('control', False)
            if type(expiry) is not int or type(control) is not bool:
                return self._err(400, 'usage', 'Use an expiry in seconds and a control setting.')
            try:
                if share_session(view.state, dev) not in (None, session['id']):
                    return self._err(409, 'no-session', 'The device session ended or changed.')
                key, rec = visitor_add(view.state, dev, expiry, session=session['id'], control=control)
            except ValueError as error:
                return self._err(400, 'usage', str(error))
            return self._send(201, {'url': '/visit#k=' + key, 'expires': rec['expires'], 'control': control})

        def _viewer_action(self, dev, leaf, body):
            if input_refused(view.state, dev):
                return self._err(403, 'permission', 'Only the device owner or a box admin can drive.')
            tab, action = body.get('viewer'), body.get('action')
            if not isinstance(tab, str) or not CONTROL_VIEWER.fullmatch(tab):
                return self._err(400, 'bad-viewer')
            session = view.live(dev)
            if denied := self._read_denied(dev, session or view.session(dev)):
                return self._err(403, 'permission', denied)
            self._content_source = (dev, session)
            lease = view.control(dev, session) if session else None
            if not lease or lease.session['id'] != body.get('session'):
                return self._err(409, 'no-session', 'The device session ended or changed.')
            try:
                if leaf == 'control':
                    if action not in ('take', 'give', 'renew'):
                        return self._err(400, 'usage', 'Choose take, give or renew.')
                    return self._send(200, dict(lease.change(action, tab, control_name(tab),
                                                          replace=authorized(self.headers, view.token) == 'bearer'), ok=True))
                generation = lease.viewer_generation(tab)
                if leaf == 'appearance':
                    if action not in ('light', 'dark'):
                        return self._err(400, 'usage', 'Choose light or dark.')
                    args = ['appearance', action]
                elif leaf == 'relaunch':
                    args = ['relaunch']
                else:
                    return self._record_clip(dev, lease, generation)
                code, result = view.control_cli(dev, args, generation)
                return self._send(200 if code == 0 else 409, result)
            except ControlRefused as error:
                return self._send(409, error.result)

        def _record_clip(self, dev, lease, generation):
            with tempfile.TemporaryDirectory(prefix='frostline-view-clip-') as folder:
                with lease.input(generation):
                    pass
                code, result = view.control_cli(dev, ['record', folder, '--seconds', 'wall:5s', '--video',
                                                      '--min-frames', '1', '--max-mb', '32'], generation)
                video = Path(folder) / 'video.mkv'
                if denied := self._read_denied(dev, lease.session):
                    return self._err(403, 'permission', denied)
                if code or not video.is_file() or video.stat().st_size > CLIP_BYTES_LIMIT:
                    return self._err(409, 'record-failed', result.get('message') or 'The recorder did not produce a clip.')
                data = video.read_bytes()
                if lease.session.get('run'):
                    with contextlib.suppress(OSError):
                        run = Path(lease.session['run'])
                        with tempfile.NamedTemporaryFile(dir=run, prefix='.viewer-clip-', delete=False) as clip:
                            saved = Path(clip.name)
                            try:
                                clip.write(data)
                                clip.flush()
                                saved.replace(run / WATCH_CLIP)
                            finally:
                                saved.unlink(missing_ok=True)
                return self._send(200, data, 'video/x-matroska')

        def _http_version(self):
            try:
                major, minor = (self.request_version or '').split('/', 1)[1].split('.', 1)
                return int(major), int(minor)
            except (IndexError, ValueError):
                return (1, 0)

        def _stream_headers(self, ctype, headers=()):
            chunked = self._http_version() >= (1, 1)
            self.send_response(200)
            self.send_header('Content-Type', ctype)
            self.send_header('Cache-Control', 'no-store, no-transform')
            self.send_header('X-Accel-Buffering', 'no')
            self.send_header('X-Content-Type-Options', 'nosniff')
            if chunked:
                self.send_header('Transfer-Encoding', 'chunked')
            self.send_header('Connection', 'close')
            for k, v in headers:
                self.send_header(k, v)
            self.end_headers()
            with contextlib.suppress(OSError, AttributeError):
                self.connection.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            self.wfile.flush()
            self.close_connection = True
            return chunked

        def _stream_write(self, chunked, data, flush=True):
            if not data:
                return
            if chunked:
                self.wfile.write(('%x\r\n' % len(data)).encode('ascii') + data + b'\r\n')
            else:
                self.wfile.write(data)
            if flush:
                self.wfile.flush()

        def _stream_end(self, chunked):
            if chunked:
                with contextlib.suppress(OSError):
                    self.wfile.write(b'0\r\n\r\n')
                    self.wfile.flush()

        def _read_denied(self, dev, session):
            import frostline_users as USERS
            return USERS.read_denial(view.state, dev, session, visitor=self.visitor)

        def _watch_authorized(self):
            if self.visitor:
                return self._visitor() is not None
            return bool(authorized(self.headers, view.token))

        def _events(self, dev, selected=None, tab=None):
            if self.command == 'HEAD':
                return self._send(200, ctype='text/event-stream')
            self.connection.settimeout(READ_WRITE_TIMEOUT_S)
            chunked = self._stream_headers('text/event-stream')
            tail, app = ActionTail(), WatchApp()
            previous, sent_app, seq, sid = None, None, None, None
            last_control, presence, presence_at = None, None, 0
            connection = uuid.uuid4().hex
            tab = tab if tab and CONTROL_VIEWER.fullmatch(tab) else None
            allowed = self._visitor_can_drive(dev) if self.visitor else not input_refused(view.state, dev)
            clean = True
            try:
                # 2 KiB SSE comment nudges reverse proxies to flush headers and the first event immediately.
                self._stream_write(chunked, b':' + b' ' * 2048 + b'\nretry: 1000\n\n')
                while not self._peer_gone() and self._watch_authorized():
                    now = time.time()
                    if self.visitor and selected and selected != (view.session(dev) or {}).get('id'):
                        break
                    status, s = view.watch_session(dev, selected)
                    if self._read_denied(dev, s):
                        break
                    self._content_source = (dev, s)
                    if status.get('session') != sid:
                        sid, tail, app = status.get('session'), ActionTail(), WatchApp()
                        sent_app, seq = None, None
                    process = None
                    if s:
                        active = status['state'] in ('ready', 'starting')
                        process = app.read(s, now) if active else None
                        status['boot'] = watch_boot(s, process or {}, bool(s.get('frames')
                                                    and (Path(s['frames']) / 'display.rgba').exists()))
                        if self.visitor and process and process.get('pid'):
                            status['appState'] = {k: process[k] for k in ('alive', 'restarted', 't')}
                    changed = status != previous
                    if changed:
                        self._event(chunked, 'session', status)
                        previous = status
                    if process and process.get('pid') and process != sent_app:
                        if not self.visitor:
                            self._event(chunked, 'app', process)
                        sent_app = process
                    if s and status['state'] in ('ready', 'starting') and (not self.visitor or allowed):
                        lease = view.control(dev, s)
                        if lease and tab and allowed and not self.visitor and (now >= presence_at or not presence or presence.session['id'] != s['id']):
                            lease.presence(tab, control_name(tab), connection)
                            presence, presence_at = lease, now + 5
                        control = lease.status(tab if allowed else None, allowed) if lease else None
                        if control:
                            key = {k: v for k, v in control.items() if k != 'serverNow'}
                            if key != last_control:
                                self._event(chunked, 'control', control)
                                last_control = key
                    action = tail.read(s.get('run')) if s and not input_refused(view.state, dev) else None
                    if action and action['seq'] != seq:
                        if not self.visitor and status['state'] == 'ready':
                            view.remember_step(dev, s, action)
                        self._event(chunked, 'action', action)
                        seq = action['seq']
                    elif not changed:
                        self._stream_write(chunked, b': ping\n\n')
                    time.sleep(WATCH_INTERVAL_S)
            except OSError:
                clean = False
            finally:
                if clean and chunked:
                    self._stream_end(chunked)
                if presence:
                    presence.presence(tab, None, connection, connected=False)

        def _event(self, chunked, kind, payload):
            if self._read_denied(*self._content_source):
                raise BrokenPipeError('stream share revoked')
            self._stream_write(chunked, ('event: %s\ndata: %s\n\n' % (
                kind, json.dumps(payload, ensure_ascii=True, separators=(',', ':')))).encode())

        # ---------------------------------------------------------------- stream bookkeeping
        def _stream_tab_key(self, dev, tab):
            if not tab or not CONTROL_VIEWER.fullmatch(tab):
                return None
            principal = ('visitor', self.visitor['id']) if self.visitor else 'owner'
            return (dev, principal, tab)

        def _stream_open(self, dev, kind, fps, tab=None, session=None):
            tab_key = self._stream_tab_key(dev, tab)
            evicted = None
            slot = None
            with view.lock:
                if tab_key is not None:
                    prev = view.viewer_tabs.pop(tab_key, None)
                    if prev is not None and not prev['released']:
                        prev['released'] = True
                        prev['cancel'].set()
                        view.viewers[dev] = max(0, view.viewers.get(dev, 1) - 1)
                        evicted = prev
                if view.viewers.get(dev, 0) < view.max_viewers:
                    view.viewers[dev] = view.viewers.get(dev, 0) + 1
                    sid = uuid.uuid4().hex[:8]
                    st = {'id': sid, 'device': dev, 'kind': kind, 'fps_cap': fps, 'frames': 0, 'repeats': 0, 'bytes': 0,
                          'started': time.time(), 'encode_ms': 0.0, '_source': session}
                    view.stats[sid] = st
                    slot = {'id': sid, 'device': dev, 'tab_key': tab_key, 'cancel': threading.Event(),
                            'released': False, 'stats': st, 'wake': None}
                    if tab_key is not None:
                        view.viewer_tabs[tab_key] = slot
                    for k in [k for k, v in view.stats.items() if v.get('ended') and time.time() - v['ended'] > 3600]:
                        view.stats.pop(k)   # keep an hour of ended streams for /v1/stats
            if evicted is not None and evicted['wake']:
                evicted['wake']()
            return slot

        def _stream_wake(self, slot, fn):
            with view.lock:
                slot['wake'] = fn
                cancelled = slot['cancel'].is_set()
            if cancelled:
                fn()

        def _stream_close(self, dev, slot):
            st = slot['stats']
            with view.lock:
                if not slot['released']:
                    slot['released'] = True
                    view.viewers[dev] = max(0, view.viewers.get(dev, 1) - 1)
                tab_key = slot.get('tab_key')
                if tab_key is not None and view.viewer_tabs.get(tab_key) is slot:
                    view.viewer_tabs.pop(tab_key, None)
                st['ended'] = time.time()
            el = max(1e-3, st['ended'] - st['started'])
            log('stream end', dev, st['id'], st['kind'], '%d frames + %d repeats, %.0f KB, %.1f s, %.1f KB/s, encode %.1f ms/frame' % (
                st['frames'], st['repeats'], st['bytes'] / 1024, el, st['bytes'] / 1024 / el, st['encode_ms'] / max(1, st['frames'])))

        # ---------------------------------------------------------------- H.264 in serve-sim AVCC envelopes
        def _avcc(self, dev, q):
            if not view.avcc:
                return self._err(501, 'no-encoder', 'stream.avcc needs ffmpeg with libx264 (FROSTLINE_FFMPEG); use stream.mjpeg')
            s = view.live(dev)
            if not s or (q.get('session') and q['session'] != s.get('id')):
                return self._err(404, 'no-session', 'open the device first')
            if denied := self._read_denied(dev, s):
                return self._err(403, 'permission', denied)
            try:
                fps = min(60.0, max(1.0, float(q.get('fps') or AVCC_FPS)))
                crf = min(40, max(18, int(q.get('crf') or 28)))
            except ValueError:
                return self._err(400, 'usage', 'fps and crf are numbers')
            slot = self._stream_open(dev, 'avcc', fps, q.get('viewer'), session=s)
            if slot is None:
                return self._err(429, 'too-many-viewers')
            st = slot['stats']
            try:
                enc, sub = view.avcc_join(dev, s, fps, crf)
            except (OSError, ValueError) as e:
                self._stream_close(dev, slot)
                return self._err(409, 'no-frames', 'the session has no readable frames yet (%s)' % type(e).__name__)
            st.update(encoder=enc.id, joined_mid_stream=sub.mid)

            def wake():
                try:
                    sub.q.put_nowait(None)
                except queue.Full:
                    pass

            self._stream_wake(slot, wake)
            chunked = False
            clean = True
            try:
                chunked = self._stream_headers('application/octet-stream')
                log('stream', dev, st['id'], 'avcc fps<=%g crf %d, encoder %s (%d viewers)' % (fps, crf, enc.id, len(enc.subs)))
                watch = q.get('meta') == '1'
                next_auth = 0
                if watch:
                    enc.watch = True
                self.connection.settimeout(READ_WRITE_TIMEOUT_S)
                while not slot['cancel'].is_set():
                    if time.monotonic() >= next_auth:
                        if not self._watch_authorized() or self._read_denied(dev, s):
                            break
                        next_auth = time.monotonic() + 1
                    try:
                        item = sub.q.get(timeout=0.25)
                    except queue.Empty:
                        if slot['cancel'].is_set() or self._peer_gone() or enc.done.is_set():
                            break
                        continue
                    if item is None or slot['cancel'].is_set():   # encoder ended, superseded, or viewer fell behind
                        break
                    if self._read_denied(dev, s):
                        break
                    tag, payload, meta = item
                    buf = envelope(tag, payload)
                    if meta and watch:
                        buf = envelope(FRAME_META, json.dumps(watch_frame_meta(*meta)).encode()) + buf
                    self._stream_write(chunked, buf)
                    st['bytes'] += len(payload) + 5
                    if tag in (2, 3):
                        st['frames'] += 1
            except OSError:   # the viewer went away
                clean = False
            finally:
                if clean and chunked:
                    self._stream_end(chunked)
                enc.leave(sub)
                self._stream_close(dev, slot)
        def _peer_gone(self):
            """the viewer closed its end (a stream body has no requests after it, so readable = EOF or junk)"""
            import select
            try:
                r, _, _ = select.select([self.connection], [], [], 0)
                return bool(r) and not self.connection.recv(1, socket.MSG_PEEK)
            except (OSError, ValueError):
                return True

        # ---------------------------------------------------------------- MJPEG
        def _mjpeg(self, dev, q):
            if not view.enc:
                return self._err(501, 'no-encoder', 'MJPEG needs Pillow (python3-pil)')
            s = view.live(dev)
            if not s or (q.get('session') and q['session'] != s.get('id')):
                return self._err(404, 'no-session', 'open the device first')
            if denied := self._read_denied(dev, s):
                return self._err(403, 'permission', denied)
            try:
                fps = min(60.0, max(1.0, float(q.get('fps') or view.fps)))
                quality = min(90, max(30, int(q.get('q') or view.quality)))
            except ValueError:
                return self._err(400, 'usage', 'fps and q are numbers')
            try:
                src = FrameSource(s['frames'], watch_clock(s))
            except (OSError, ValueError) as e:
                return self._err(409, 'no-frames', 'the session has no readable frames yet (%s)' % type(e).__name__)
            slot = self._stream_open(dev, 'mjpeg', fps, q.get('viewer'), session=s)
            if slot is None:
                src.close()
                return self._err(429, 'too-many-viewers')
            st = slot['stats']
            gen, sid = view.gen.get(dev, 0), st['id']
            meta_enabled = q.get('meta') == '1'
            chunked = False
            clean = True

            def part(jpeg, frame):
                if self._read_denied(dev, s):
                    raise BrokenPipeError('stream share revoked')
                if not meta_enabled:
                    return self._part(jpeg, chunked)
                self._stream_write(chunked, envelope(FRAME_META, json.dumps(watch_frame_meta(*frame)).encode()) + envelope(4, jpeg))

            try:
                chunked = self._stream_headers('application/octet-stream' if meta_enabled
                                               else 'multipart/x-mixed-replace; boundary=frame')
                log('stream', dev, sid, 'fps<=%g' % fps)
                last, jpg, last_sent, repeated = None, None, 0.0, True
                interval = 1.0 / fps
                frame = None
                self.connection.settimeout(READ_WRITE_TIMEOUT_S)
                next_auth = 0
                while view.gen.get(dev, 0) == gen and not slot['cancel'].is_set():
                    if (meta_enabled or self.visitor) and (self._peer_gone() or not self._watch_authorized()):
                        break
                    if time.monotonic() >= next_auth:
                        if self._peer_gone() or not self._watch_authorized() or self._read_denied(dev, s):
                            break
                        next_auth = time.monotonic() + 1
                    wait_until = time.monotonic() + (0.12 if not repeated else 1.0)
                    got = src.next(last, wait_until, cancel=slot['cancel'])
                    if slot['cancel'].is_set():
                        break
                    now = time.monotonic()
                    if got is None:
                        if jpg is None:
                            if (view.live(dev) or {}).get('id') != s['id']:
                                break
                            continue
                        if (view.live(dev) or {}).get('id') != s['id']:
                            break
                        # a browser paints a part when the next one starts: resend the newest frame once after 120 ms of quiet,
                        # then once a second (keepalive)
                        part(jpg, frame)
                        st['repeats'] += 1
                        st['bytes'] += len(jpg)
                        repeated = True
                        continue
                    last, raw, w, h = got
                    wait = interval - (now - last_sent)
                    if wait > 0:
                        if slot['cancel'].wait(wait):
                            break
                        # the newest presented frame after the cap's wait, not the one that woke us
                        more = src.next(last, time.monotonic() + 0.001, cancel=slot['cancel'])
                        if more:
                            last, raw, w, h = more
                    if slot['cancel'].is_set():
                        break
                    t0 = time.monotonic()
                    data, uw, uh = upright(raw, w, h, orientation_at(s['frames']))
                    jpg = view.enc(data, uw, uh, quality)
                    st['encode_ms'] += (time.monotonic() - t0) * 1000
                    frame = (last, src.presented_at)
                    if meta_enabled:
                        view.remember_watch_frame(dev, s['id'], watch_frame_meta(*frame), jpg)
                    part(jpg, frame)
                    last_sent = time.monotonic()
                    repeated = False
                    st['frames'] += 1
                    st['bytes'] += len(jpg)
            except OSError:   # the viewer went away
                clean = False
            finally:
                if clean and chunked:
                    self._stream_end(chunked)
                src.close()
                self._stream_close(dev, slot)

        def _part(self, jpg, chunked=False):
            self._stream_write(chunked, b'--frame\r\nContent-Type: image/jpeg\r\nContent-Length: %d\r\n\r\n' % len(jpg) + jpg + b'\r\n')

        # ---------------------------------------------------------------- input WebSocket
        def _input(self, dev, q, selected=NO_SESSION_GIVEN):
            with view.lock:
                count = view.inputs.get(dev, 0)
                if count < view.max_viewers:
                    view.inputs[dev] = count + 1
            if count >= view.max_viewers:
                return self._err(429, 'too-many-inputs')
            try:
                return self._input_open(dev, q, selected)
            except queue.Full:
                if getattr(self, '_ws_sender', None):
                    self._ws_sender.send(struct.pack('>H', 1008) + b'pending input limit', 8)
            finally:
                if getattr(self, '_ws_sender', None):
                    self._ws_sender.stop()
                with view.lock:
                    view.inputs[dev] = max(0, view.inputs.get(dev, 1) - 1)

        def _input_open(self, dev, q, s=NO_SESSION_GIVEN):
            if s is NO_SESSION_GIVEN:
                s = view.live(dev)
            if s and (s.get('state') in ('ended', 'failed') or not s.get('frames')):
                s = None
            key = self.headers.get('Sec-WebSocket-Key')
            if not key:
                return self._err(400, 'bad-upgrade')
            self.send_response(101)
            self.send_header('Upgrade', 'websocket')
            self.send_header('Connection', 'Upgrade')
            self.send_header('Sec-WebSocket-Accept', ws_accept(key))
            self.end_headers()
            self.close_connection = True
            log('input', dev, 'open')
            self.connection.settimeout(90)
            self._ws_sender = WSSender(self.wfile)
            send = self._ws_sender.send
            if not s:
                send(struct.pack('>H', 4001) + b'no session', 8)
                return
            refused = input_refused(view.state, dev)
            if refused:
                log('input', dev, 'refused (not this member\'s device)')
                send(struct.pack('>H', 4003) + refused[0].encode()[:120], 8)
                return
            o, size = screen_config(s, send)
            send(tagged(0x83))
            requested_tab = q.get('viewer')
            if ((self.visitor and not requested_tab) or (requested_tab and not CONTROL_VIEWER.fullmatch(requested_tab))):
                send(struct.pack('>H', 1008) + b'invalid viewer id', 8)
                return
            lease = view.control(dev, s)
            tab = requested_tab or uuid.uuid4().hex
            ack = q.get('ack') == '1'
            reply = (lambda r: send(tagged(0x90, r))) if ack else None
            iq = view.input_queue(dev)
            touch = []
            gen = view.gen.get(dev, 0)
            mode = 'buffered' if q.get('touch') == 'buffered' else 'live'
            writer = finger = None
            if mode == 'live':
                try:
                    writer = PlanWriter(view.dev_state(dev), s)
                    def exhausted():
                        send(struct.pack('>H', 1008) + b'pending plan limit', 8)
                        try:
                            self.connection.shutdown(socket.SHUT_RD)
                        except OSError:
                            pass
                    writer.on_limit = exhausted
                    finger = LiveFinger(writer, o, size)
                except Exception as e:   # no frostline module or state: buffered still works
                    log('live input unavailable', type(e).__name__)
                    mode = 'buffered'
            log('input', dev, mode)

            def live_call(fn, *args, what='touch'):
                t0 = time.monotonic()
                try:
                    fn(*args)
                    if reply and what != 'move':
                        reply({'ok': True, 'cmd': what, 'ms': round((time.monotonic() - t0) * 1000, 1), 'live': True})
                except ControlRefused as e:
                    send(tagged(0x90, e.result))
                except (OSError, ValueError, KeyError, TypeError) as e:
                    if reply:
                        reply({'ok': False, 'cmd': what, 'error': type(e).__name__, 'live': True})
            ctx = {'size': size, 'finger': finger, 'session': s, 'lease': lease, 'tab': tab,
                   'legacy': not requested_tab, 'generation': None}
            if writer:
                writer.lease = lease
            try:
                def authorized_input():
                    return self._watch_authorized() and not self._read_denied(dev, s)
                import frostline_users as USERS
                if not (self.visitor or USERS.multi_user()):
                    authorized_input = None   # one account: nothing changes while the socket is open
                self._input_loop(dev, gen, send, reply, iq, ctx, mode, writer, live_call, touch, authorized_input)
            finally:
                if ctx['finger']:
                    ctx['finger'].close()
                    writer.close()
                    log('input', dev, 'live', json.dumps(dict(ctx['finger'].stats, plans=writer.written, aborts=writer.aborts)))
            send(struct.pack('>H', 1000), 8)
            log('input', dev, 'closed')

        def _rotate(self, dev, name, send, reply, ctx):
            """L4-0216: 0x07 -> `frostline rotate` (waits for the interface to turn), then the new 0x82 screen config, so
            the client maps touches to the turned screen"""
            t0 = time.monotonic()
            code, r = view.control_cli(dev, ['rotate', name, '--wait', '3'], ctx['generation'], timeout=30)
            o, ctx['size'] = screen_config(ctx['session'], send)
            if ctx['finger'] is not None:   # a finger in the new orientation (the old one lifts if it was down)
                old = ctx['finger']
                old.close()
                ctx['finger'] = LiveFinger(old.w, o, ctx['size'])
                ctx['finger'].stats = old.stats
            log('input', dev, 'rotate', name, 'ok' if code == 0 else 'failed', r.get('interface'))
            if reply:
                reply({'ok': code == 0, 'cmd': 'rotate', 'ms': round((time.monotonic() - t0) * 1000), 'interface': r.get('interface'),
                       'error': r.get('error'), 'followed': r.get('followed')})

        def _input_loop(self, dev, gen, send, reply, iq, ctx, mode, writer, live_call, touch, authorized_input=None):
            budget = InputBudget()
            while view.gen.get(dev, 0) == gen:
                size, finger = ctx['size'], ctx['finger']
                op, payload = ws_read(self.rfile)
                if authorized_input and not authorized_input():
                    break
                if op is None or op == 8:
                    if op == 8:
                        send(payload or struct.pack('>H', 1000), 8)
                    break
                if op == 9:
                    try:
                        budget.check(0, {})
                    except ValueError as e:
                        send(struct.pack('>H', 1008) + str(e).encode(), 8)
                        break
                    send(payload, 10)
                    continue
                if op != 2 or not payload:
                    continue
                tag = payload[0]
                try:
                    msg = json.loads(payload[1:] or b'{}')
                except ValueError:
                    continue
                try:
                    budget.check(tag, msg)
                except ValueError as e:
                    code = 1007 if str(e).startswith('touch coordinates') else 1008
                    send(struct.pack('>H', code) + str(e).encode(), 8)
                    break
                if not valid_input_message(tag, msg):
                    if tag == 0x04 and reply:
                        reply({'ok': False, 'cmd': 'button', 'error': 'unsupported', 'button': str(msg.get('button'))[:20]})
                    continue
                lease = ctx['lease']
                if lease:
                    current = view.live(dev)
                    if not current or current.get('id') != lease.session['id'] or current.get('frames') != lease.session['frames']:
                        break
                    try:
                        previous = ctx['generation']
                        first_action = tag not in (3, 6) or msg.get('type') in ('begin', 'down')
                        implicit = control_name(ctx['tab']) if ctx['legacy'] and not previous and first_action else None
                        ctx['generation'] = lease.viewer_generation(ctx['tab'], implicit)
                        if writer:
                            writer.generation = ctx['generation']
                    except ControlRefused as e:
                        send(tagged(0x90, e.result))
                        if ctx['generation']:
                            break
                        continue
                generation = ctx['generation']
                if tag == 0x11 and writer:
                    f = F()
                    dsz = DEV.screen_size(ctx['session'])
                    start = f.to_display(orientation_at(ctx['session']['frames']), size[0] / 2, size[1] * 0.5, size=dsz)
                    end = f.to_display(orientation_at(ctx['session']['frames']), size[0] / 2, size[1] * (0.2 if msg['down'] else 0.8), size=dsz)
                    live_call(lambda: writer.write(f.plan_swipe(*start, *end, 200)), what='scroll')
                elif tag == 0x03:
                    kind = msg.get('type')
                    try:
                        pt = (time.monotonic(), float(msg['x']), float(msg['y']))
                    except (KeyError, TypeError, ValueError):
                        continue
                    if mode == 'live':
                        if kind in ('begin', 'move', 'end'):
                            live_call(getattr(finger, kind), pt[1], pt[2], what=kind)
                        continue
                    if kind == 'begin':
                        touch = [pt]
                    elif kind == 'move' and touch:
                        touch.append(pt)
                    elif kind == 'end' and touch:
                        touch.append(pt)
                        argv, plan = touch_plan([(t, x, y) for t, x, y in touch], size)
                        touch = []
                        if argv:
                            try:
                                iq.put_nowait((argv, plan, reply, generation))
                            except queue.Full:
                                raise
                elif tag == 0x06 and msg.get('type') in ('down', 'up'):
                    usage = msg.get('usage')
                    if not isinstance(usage, int) or not 0 < usage < 0xe8:
                        continue
                    if mode == 'live':   # serve-sim semantics: down and up are separate HID events
                        live_call(lambda u=usage, d=msg['type'] == 'down': writer.write(key_plan(u, d)), what='key')
                        continue
                    name = HID_NAMES.get(usage)
                    if name and msg['type'] == 'down':
                        iq.put_nowait((['key', name], None, reply, generation))
                elif tag == 0x07 and msg.get('orientation') in ORIENTATIONS:
                    if not view.rotate:
                        if reply:
                            reply({'ok': False, 'cmd': 'rotate', 'error': 'unsupported', 'message': 'this kit has no frostline rotate'})
                        continue
                    self._rotate(dev, ORIENTATIONS[msg['orientation']], send, reply, ctx)
                elif tag == 0x04 and isinstance(msg.get('button'), str):
                    argv = BUTTONS.get(msg['button'])
                    if argv is None:
                        log('input', dev, 'button unsupported', msg['button'][:20])
                        if reply:
                            reply({'ok': False, 'cmd': 'button', 'error': 'unsupported', 'button': msg['button'][:20]})
                        continue
                    try:
                        iq.put_nowait((list(argv), None, reply, generation))
                    except queue.Full:
                        pass
                elif tag == 0x10 and isinstance(msg.get('text'), str) and 0 < len(msg['text']) <= 2000:
                    keys = F().hid_keys(msg['text']) if mode == 'live' else None
                    if keys is not None:   # HID-typable: one plan now, no CLI start (no field check either)
                        live_call(lambda k=keys: [writer.write(F().plan_text_keys(k[i:i + 100], gap_ms=20))
                                                  for i in range(0, len(k), 100)], what='type')
                    else:
                        try:
                            iq.put_nowait((['type', msg['text']], None, reply, generation))
                        except queue.Full:
                            raise
    H.auth_token = view.token if view is not None else None
    return H


def screen_config(session, send):
    """sends serve-sim's 0x82 screen config (upright size and orientation); returns (orientation, size)"""
    o = orientation_at(session['frames'])
    base = DEV.screen_size(session)
    size = (base[1], base[0]) if o in (3, 4) else base
    send(tagged(0x82, {'width': size[0], 'height': size[1], 'orientation': {1: 'portrait', 2: 'portrait_upside_down',
                                                                             3: 'landscape_left', 4: 'landscape_right'}[o]}))
    return o, size


def write_status(state, info):
    p = view_dir(state) / 'status.json'
    tmp = p.with_name('.status.%d' % os.getpid())
    tmp.write_text(json.dumps(info))
    os.replace(tmp, p)
    return p


def _viewer_running(state):
    try:
        os.kill(int(json.loads((view_dir(state) / 'status.json').read_text()).get('pid')), 0)
        return True
    except (OSError, ValueError, TypeError):
        return False


def tty_print(text):
    """the token goes to the operator's terminal only: never to a pipe, a log or a service journal"""
    try:
        with open('/dev/tty', 'w') as t:
            t.write(text + '\n')
        return True
    except OSError:
        return False


def parse_origin(url):
    """'https://name[:port]' -> (origin, host header value); refuses paths, users, other schemes"""
    u = urlsplit(url or '')
    if u.scheme not in ('http', 'https') or not u.hostname or u.username or u.password or u.path not in ('', '/') or u.query \
            or u.fragment:
        raise ValueError('expected an origin like https://frostline-live.example.com, got %r' % url)
    netloc = u.netloc.lower()
    return '%s://%s' % (u.scheme, netloc), netloc


def parse_duration(s):
    m = re.fullmatch(r'\s*(\d+)\s*([smhd]?)\s*', s or '')
    if not m:
        raise ValueError('expected a duration like 3d, 12h, 30m: %r' % s)
    return int(m.group(1)) * {'': 1, 's': 1, 'm': 60, 'h': 3600, 'd': 86400}[m.group(2)]


def _write_new_private(path, text):
    """a new mode-600 file (refuses to replace one: the caller removes an old handover first)"""
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, 'w') as f:
        f.write(text + '\n')


def _iso(ts):
    return time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(ts))


def visitor_main(argv, state):
    """frostline view visitor add|list|revoke (lab 4 t89): keys for invited visitors, each bound to one device"""
    ap = argparse.ArgumentParser(prog='frostline view visitor', description='private links for invited visitors (one device each)')
    sub = ap.add_subparsers(dest='cmd', required=True)
    ad = sub.add_parser('add', help='a new visitor key for one device')
    ad.add_argument('--device', required=True)
    ad.add_argument('--expires', default='3d', help='how long the key works (default 3d; 1m..30d)')
    ad.add_argument('--label', default='', help='who it is for (shown in visitor list)')
    ad.add_argument('--member', help='share this live session with a named team member across CLI, MCP and viewer')
    ad.add_argument('--link', default=None, help='the page the visitor opens; the key goes after #k= (default: the running '
                    "viewer's --public-page, else its --public-origin + /visit)")
    out = ad.add_mutually_exclusive_group(required=True)
    out.add_argument('--out', help='write the link (with its key) to this new file, mode 600')
    out.add_argument('--json', action='store_true', help='print the link (with its key) as JSON on stdout (pipe it; never a terminal)')
    sub.add_parser('list', help='the keys (never the keys themselves): id, device, label, expiry')
    rv = sub.add_parser('revoke', help='end a key now (its visitor is logged out at the next request)')
    rv.add_argument('id')
    a = ap.parse_args(argv)
    if a.cmd == 'list':
        now = time.time()
        for r in _load_visitors(state):
            print('%s  %-6s  %-8s  %s  %s' % (r['id'], r['device'], 'expired' if r['expires'] <= now else 'active',
                                                _iso(r['expires']), r.get('member') or r.get('label', '')))
        return 0
    if a.cmd == 'revoke':
        n = visitor_revoke(state, a.id)
        print('revoked %s' % a.id if n else 'no visitor key %s' % a.id, file=sys.stderr)
        return 0 if n else 1
    if a.json and sys.stdout.isatty():
        print('frostline view visitor add: --json prints the key; pipe it (or use --out FILE)', file=sys.stderr)
        return 2
    link = a.link
    if link is None:
        try:
            st = json.loads((view_dir(state) / 'status.json').read_text())
        except (OSError, ValueError):
            st = {}
        link = st.get('public_page') or ((st.get('public_origin') or '') + '/visit' if st.get('public_origin') else None)
    try:
        if not VALID_DEV.fullmatch(a.device):
            raise ValueError('invalid device name')
        session = share_session(state, a.device)
        key, rec = visitor_add(state, a.device, parse_duration(a.expires), a.label, session=session, member=a.member)
    except ValueError as e:
        print('frostline view visitor add: %s' % e, file=sys.stderr)
        return 2
    doc = {'id': rec['id'], 'device': rec['device'], 'label': rec['label'], 'expires': _iso(rec['expires'])}
    if a.member:
        doc['member'] = a.member
    else:
        doc['key'] = key
    if link and key:
        doc['url'] = link.split('#')[0] + '#k=' + key
    text = json.dumps(doc, indent=1)
    if a.out:
        try:
            _write_new_private(a.out, text)
        except OSError as e:
            visitor_revoke(state, rec['id'])
            print('frostline view visitor add: cannot write %s: %s' % (a.out, e.strerror), file=sys.stderr)
            return 1
        print('visitor %s for %s until %s: link in %s (mode 600)' % (rec['id'], rec['device'], doc['expires'], a.out),
              file=sys.stderr)
    else:
        print(text, flush=True)
    return 0


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv[:1] == ['visitor']:
        return visitor_main(argv[1:], FC.resolve().agent)
    ap = argparse.ArgumentParser(prog='frostline view', description='watch and touch this host\'s devices from a browser')
    ap.add_argument('--listen', default=None, help='HOST:PORT (default 127.0.0.1:7447, loopback only; on a shared box each '
                    'member gets their own port, printed at start)')
    ap.add_argument('--i-understand-public', action='store_true', help='allow 0.0.0.0 / :: (every interface)')
    ap.add_argument('--fps', type=float, default=30, help='MJPEG frame cap (default 30; a client may ask less with ?fps=)')
    ap.add_argument('--quality', type=int, default=70, help='JPEG quality (default 70)')
    ap.add_argument('--max-viewers', type=int, default=MAX_VIEWERS)
    ap.add_argument('--slots', type=int, default=2, help='free devices listed to open (d1..dN, default 2)')
    ap.add_argument('--show-token', action='store_true', help=argparse.SUPPRESS)   # L4-0233: only a hash is kept: --new-token
    ap.add_argument('--new-token', action='store_true', help='a new token, printed once on a terminal (a running viewer takes it too); '
                    'only its hash is kept, so this is also how to see a token again')
    ap.add_argument('--token-file', default=None, help='with --new-token: write the token to this new file (mode 600) instead of '
                    'the terminal (a path the service user can write; on an installed box use --json)')
    ap.add_argument('--json', action='store_true', help='with --new-token: print {"token", "url"} on stdout, which must be a pipe '
                    'or file, e.g. (umask 077; frostline view --new-token --json > ~/view-token.json)')
    ap.add_argument('--public-origin', default=None, help='also answer to this name, e.g. https://frostline-live.example.com, '
                    'behind a tunnel that keeps the Host header (cloudflared); every other name is still refused (421)')
    ap.add_argument('--public-page', default=None, help='the public page that may frame /visit and that visitor links open, '
                    'e.g. https://frostline.example.com/')
    ap.add_argument('--trust-proxy', choices=('cloudflare',), default=None, help='count failed logins per CF-Connecting-IP '
                    '(only from a loopback peer: cloudflared on this box)')
    ap.add_argument('--visitor-idle', type=float, default=VISITOR_IDLE_S, help='seconds without a request before an invited '
                    "visitor's key can be used in another browser (default %d)" % VISITOR_IDLE_S)
    a = ap.parse_args(argv)
    try:
        pub = parse_origin(a.public_origin) if a.public_origin else None
        page = parse_origin(a.public_page)[0] if a.public_page else None
    except ValueError as e:
        print('frostline view: %s' % e, file=sys.stderr)
        return 2
    if (a.token_file or a.json) and not a.new_token:
        print('frostline view: --token-file and --json go with --new-token', file=sys.stderr)
        return 2
    if a.json and a.token_file:
        print('frostline view: --json or --token-file, not both', file=sys.stderr)
        return 2
    if a.json:   # lab 4 t89: the caller's shell makes the file (as the caller, with its umask): the installed route's handover
        if sys.stdout.isatty():
            print('frostline view: --json prints the token; send it to a file or pipe, not a terminal', file=sys.stderr)
            return 2
        state = FC.resolve().agent
        running = _viewer_running(state)
        tok, _ = ensure_token(state, rotate=True)
        try:
            url = json.loads((view_dir(state) / 'status.json').read_text()).get('url') if running else None
        except (OSError, ValueError):
            url = None
        print(json.dumps({'token': tok, 'url': url, 'running_viewer_takes_it': running}), flush=True)
        return 0
    state = FC.resolve().agent
    tf = token_path(state)
    if a.show_token:
        print('frostline view: the token is not stored (only its hash), so it cannot be shown again: frostline view --new-token '
              'on a terminal prints a new one', file=sys.stderr)
        return 2
    if a.new_token and a.token_file:   # lab 4 t89: a handover without a terminal (the old token stops working at once)
        try:
            fd = os.open(a.token_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        except OSError as e:
            print('frostline view: cannot create %s: %s (it must not exist yet)' % (a.token_file, e.strerror), file=sys.stderr)
            return 1
        tok, _ = ensure_token(state, rotate=True)
        with os.fdopen(fd, 'w') as f:
            f.write(tok + '\n')
        print('frostline view: a new token is in %s (mode 600)%s' % (a.token_file, '; the running viewer takes it now'
                                                                       if _viewer_running(state) else ''), file=sys.stderr)
        return 0
    if a.new_token and not (sys.stderr.isatty() or sys.stdout.isatty()):
        print('frostline view: --new-token prints the token once, on a terminal only (run it from an interactive shell)', file=sys.stderr)
        return 2
    if a.new_token and _viewer_running(state):
        tok, _ = ensure_token(state, rotate=True)
        tty_print('frostline view token (shown once, not stored; the running viewer takes it now):\n  %s' % tok)
        return 0
    member_ports = None
    if a.listen is None:
        a.listen = DEFAULT_LISTEN
        member_ports = member_port_range()   # L4-0232 (team decision b): a member's own port, the next free one if taken
    try:
        host, port, loopback = parse_listen(a.listen, a.i_understand_public)
    except ValueError as e:
        print('frostline view: %s' % e, file=sys.stderr)
        return 2
    token, created = ensure_token(state, rotate=a.new_token)
    if created:
        shown = (sys.stderr.isatty() or sys.stdout.isatty()) and tty_print('frostline view token (shown once, not stored):\n  %s' % token)
        if not shown:
            log('a new token was made but there is no terminal to show it: run frostline view --new-token from an interactive shell')
    token = None
    view = View(state, Credential(path=tf), host, port, loopback, fps=a.fps, quality=a.quality, max_viewers=a.max_viewers, slots=a.slots)
    if pub:
        view.public = {pub[1]}
        view.secure = pub[0].startswith('https:')
    view.page_origin = page
    view.trust_proxy = a.trust_proxy
    view.visitors.idle = a.visitor_idle
    fam = socket.AF_INET6 if ':' in host else socket.AF_INET

    class Server(BoundedHTTPServer):
        address_family = fam
        daemon_threads = True
        allow_reuse_address = True
    srv, err = None, None
    for cand in (member_ports or [port]):
        try:
            srv = Server((host, cand), make_handler(view))
            port = cand
            break
        except OSError as e:
            err = e
    if srv is None:
        print('frostline view: cannot listen on %s: %s' % ('%s:%s' % (host, '%d-%d' % (member_ports[0], member_ports[-1]))
                                                            if member_ports else a.listen, err.strerror), file=sys.stderr)
        return 1
    view.port = port
    url = 'http://%s:%d/' % ('[%s]' % host if fam == socket.AF_INET6 else host, srv.server_address[1])
    if member_ports:
        print(url, flush=True)   # L4-0232: the member's URL on stdout (their port is their own)
    sp = write_status(state, {'pid': os.getpid(), 'url': url, 'loopback': loopback, 'token_file': str(tf), 'started': time.time(),
                              'contract': CONTRACT, 'public_origin': pub[0] if pub else None,
                              'public_page': a.public_page if page else None})
    log('listening on', url, '(loopback only)' if loopback else '(NOT loopback: token required, keep it off the internet)')
    if loopback:
        log('watch from your laptop: ssh -L %d:127.0.0.1:%d THIS_HOST, then open http://127.0.0.1:%d/' % (port, port, port))

    def stop(*_):
        threading.Thread(target=srv.shutdown, daemon=True).start()
    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    try:
        srv.serve_forever(poll_interval=0.5)
    finally:
        srv.server_close()
        try:
            if json.loads(sp.read_text()).get('pid') == os.getpid():
                sp.unlink()
        except (OSError, ValueError):
            pass
        log('stopped')
    return 0


PAGE = r'''<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Frostline View</title>
<style>
:root{--bg:#f4f5f7;--fg:#1d2025;--muted:#5d6470;--card:#fff;--line:#e3e6ea;--accent:#2563eb;--ok:#15803d}
@media (prefers-color-scheme:dark){:root{--bg:#121417;--fg:#e8eaed;--muted:#9aa1ab;--card:#1c1f24;--line:#2a2e35;--accent:#60a5fa;--ok:#4ade80}}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--fg);font:14px/1.45 system-ui,sans-serif}
main{max-width:1000px;margin:0 auto;padding:16px;display:flex;gap:24px;flex-wrap:wrap}
.panel{flex:1 1 280px;min-width:0}
h1{font-size:18px;margin:0 0 12px}
.screen{flex:0 0 auto;position:relative;background:#000;border-radius:28px;padding:10px;box-shadow:0 8px 30px rgba(0,0,0,.25);touch-action:none;outline:none}
.screen:focus-visible{box-shadow:0 0 0 3px var(--accent),0 8px 30px rgba(0,0,0,.25)}
#cv,#img{display:block;width:min(402px,calc(100vw - 52px));aspect-ratio:402/874;border-radius:20px;user-select:none;-webkit-user-drag:none;cursor:crosshair;background:#111}
#img{display:none}
#hud{position:absolute;left:18px;bottom:18px;font:11px ui-monospace,monospace;color:#fff;background:rgba(0,0,0,.55);padding:2px 6px;border-radius:6px;pointer-events:none}
button,select,input{font:inherit;padding:6px 10px;border-radius:8px;border:1px solid var(--line);background:var(--card);color:var(--fg)}
button.primary{background:var(--accent);border-color:var(--accent);color:#fff}
.row{display:flex;gap:8px;margin:8px 0;flex-wrap:wrap;align-items:center}
#devs{display:flex;flex-direction:column;gap:6px;margin:8px 0}
.dev{display:flex;justify-content:space-between;align-items:center;gap:8px;padding:8px 10px;border-radius:10px;background:var(--card);border:1px solid var(--line);cursor:pointer}
.dev.on{border-color:var(--accent)}
.dev small{color:var(--muted)}
.dot{width:8px;height:8px;border-radius:50%;background:var(--muted);display:inline-block;margin-right:6px}
.dev.live .dot{background:var(--ok)}
#log{color:var(--muted);font-size:12px;white-space:pre-wrap;max-height:200px;overflow:auto}
.hint{color:var(--muted);font-size:12px}
</style></head><body><main>
<div class="screen" id="scr" tabindex="0" aria-label="device screen: click to focus, then type"><canvas id="cv" width="402" height="874"></canvas><img id="img" alt="" draggable="false"><div id="hud"></div></div>
<div class="panel"><h1>Frostline View</h1>
<div class="row" id="auth"><input id="tok" type="password" placeholder="token" autocomplete="off"><button class="primary" id="go">Connect</button></div>
<div id="devs"></div>
<div class="row"><input id="app" placeholder="app (added name, or settings)" value="settings" size="18"><button id="open">Open</button><button id="stop">Shut down</button><button id="refresh">Refresh</button></div>
<div class="row" id="hw"><button id="rot" title="turn the device (portrait, landscape left, upside down, landscape right)">Rotate</button></div>
<div class="row"><label>Stream <select id="fmt"><option value="avcc">H.264</option><option value="mjpeg">MJPEG</option></select></label></div>
<div class="row"><input id="txt" placeholder="type into the focused field"><button id="send">Type</button></div>
<p class="hint">Drag on the screen to scroll: the finger reaches the app as you move. Click the screen, then type: letters go in as typed, Return and Backspace as keys.</p>
<div id="log"></div></div></main>
<script>
const $=id=>document.getElementById(id),L=m=>{$('log').textContent=(new Date().toLocaleTimeString()+' '+m+'\n'+$('log').textContent).slice(0,4000)};
let host=null,ws=null,dev=null,size=[402,874],down=false,feed=null,list=[];
const enc=new TextEncoder(),cv=$('cv'),cx=cv.getContext('2d'),img=$('img');
const hud={frames:0,bytes:0,dec:0,t:performance.now(),mode:''};
setInterval(()=>{const dt=(performance.now()-hud.t)/1000;$('hud').textContent=!dev?'':hud.mode==='h264'?`${dev} · h264 · ${(hud.frames/dt).toFixed(0)} fps · ${(hud.bytes/1024/dt).toFixed(1)} KB/s · decode ${(hud.dec/Math.max(1,hud.frames)).toFixed(1)} ms`:`${dev} · mjpeg`;hud.frames=hud.bytes=hud.dec=0;hud.t=performance.now();},1000);
async function login(t){const r=await fetch('/v1/login',{method:'POST',headers:{Authorization:'Bearer '+t}});if(!r.ok)throw new Error('token refused');}
async function devices(){const r=await fetch('/v1/devices');if(!r.ok)throw new Error('auth');const j=await r.json();list=j.devices.sort((a,b)=>(b.booted-a.booted)||a.id.localeCompare(b.id));draw();
 if(!dev){const live=list.find(d=>d.booted);if(live)attach(live.id);else L('no live device: Open starts one');}}
function draw(){const box=$('devs');box.innerHTML='';const ids=new Set(list.map(d=>d.id));
 for(const d of list){const e=document.createElement('div');e.className='dev'+(d.booted?' live':'')+(d.id===dev?' on':'');
  e.innerHTML=`<span><span class="dot"></span><b></b> <small></small></span><small></small>`;e.querySelector('b').textContent=d.id;
  e.querySelectorAll('small')[0].textContent=d.booted?(d.app||'live'):'stopped';e.querySelectorAll('small')[1].textContent=d.id===dev?'watching':(d.booted?'watch':'');
  e.onclick=()=>{if(d.booted)attach(d.id);else{dev=null;release();sel=d.id;draw();L(d.id+' is stopped: Open starts it');}};box.appendChild(e);}
 let n=1;while(ids.has('d'+n))n++;const e=document.createElement('div');e.className='dev'+(sel==='d'+n&&!dev?' on':'');e.innerHTML='<span><span class="dot"></span><b>d'+n+'</b> <small>new device</small></span>';
 e.onclick=()=>{release();dev=null;sel='d'+n;draw();};box.appendChild(e);}
let sel=null;
function release(){if(feed){feed.abort();feed=null;}if(ws){ws.onclose=null;ws.close();ws=null;}img.removeAttribute('src');}
function attach(id){release();dev=id;sel=id;draw();hud.frames=hud.bytes=0;
 if($('fmt').value==='avcc'&&host&&host.stream.avcc&&'VideoDecoder' in window)h264(id);else mjpeg(id);
 ws=new WebSocket((location.protocol==='https:'?'wss://':'ws://')+location.host+'/v1/devices/'+id+'/input?ack=1');ws.binaryType='arraybuffer';
 ws.onmessage=e=>{const b=new Uint8Array(e.data);const j=b.length>1?JSON.parse(new TextDecoder().decode(b.slice(1))):null;
  if(b[0]===0x82){size=[j.width,j.height];orient=j.orientation;cv.style.aspectRatio=img.style.aspectRatio=j.width+'/'+j.height;cv.style.width=img.style.width='min('+j.width+'px,calc(100vw - 52px))';}else if(b[0]===0x90&&!j.ok){L(j.cmd+' failed '+(j.error||''));}
  else if(b[0]===0x90&&j.cmd==='rotate'){L('rotated: interface '+j.interface);}};
 ws.onclose=e=>L('input closed '+e.code);L('watching '+id);}
function mjpeg(id){hud.mode='mjpeg';cv.style.display='none';img.style.display='block';img.src='/v1/devices/'+id+'/stream.mjpeg?fps=30&_='+Date.now();}
function paint(f,w,h){if(cv.width!==w||cv.height!==h){cv.width=w;cv.height=h;}cx.drawImage(f,0,0,w,h);}
async function h264(id){hud.mode='h264';img.style.display='none';cv.style.display='block';const ac=new AbortController();feed=ac;
 let dec=null,ts=0,waitKey=true;const pend=[];
 const mk=()=>new VideoDecoder({output:f=>{const t0=pend.shift();if(t0)hud.dec+=performance.now()-t0;hud.frames++;paint(f,f.displayWidth,f.displayHeight);f.close();},error:e=>L('decoder '+e.message)});
 try{const r=await fetch('/v1/devices/'+id+'/stream.avcc?fps=60',{signal:ac.signal});if(!r.ok){L('h264 '+r.status+': MJPEG');return mjpeg(id);}
  const rd=r.body.getReader();let buf=new Uint8Array(0);
  for(;;){const {done,value}=await rd.read();if(done||ac.signal.aborted)break;hud.bytes+=value.length;const nb=new Uint8Array(buf.length+value.length);nb.set(buf);nb.set(value,buf.length);buf=nb;
   let off=0;while(buf.length-off>=4){const n=new DataView(buf.buffer,off,4).getUint32(0);if(buf.length-off-4<n)break;const tag=buf[off+4],p=buf.slice(off+5,off+4+n);off+=4+n;
    if(tag===4){createImageBitmap(new Blob([p],{type:'image/jpeg'})).then(b=>{paint(b,b.width,b.height);b.close();}).catch(()=>{});}
    else if(tag===1){const hx=x=>x.toString(16).padStart(2,'0');const cfg={codec:'avc1.'+hx(p[1])+hx(p[2])+hx(p[3]),description:p,optimizeForLatency:true};
     const ok=await VideoDecoder.isConfigSupported(cfg).then(x=>x.supported).catch(()=>false);if(!ok){L('no H.264 decoder: MJPEG');ac.abort();return mjpeg(id);}
     if(!dec||dec.state==='closed')dec=mk();dec.configure(cfg);waitKey=true;}
    else if((tag===2||tag===3)&&dec&&dec.state==='configured'){if(waitKey&&tag!==2)continue;waitKey=false;pend.push(performance.now());
     dec.decode(new EncodedVideoChunk({type:tag===2?'key':'delta',timestamp:ts,data:p}));ts+=16667;}}
   buf=buf.slice(off);}
 }catch(e){if(!ac.signal.aborted)L('stream '+e.message);}finally{if(dec&&dec.state!=='closed')dec.close();}}
function send(tag,obj){if(ws&&ws.readyState===1){const p=enc.encode(JSON.stringify(obj));const b=new Uint8Array(p.length+1);b[0]=tag;b.set(p,1);ws.send(b);}}
function pos(e){const r=(cv.style.display==='none'?img:cv).getBoundingClientRect();return{x:(e.clientX-r.left)/r.width,y:(e.clientY-r.top)/r.height};}
const S=$('scr');
S.addEventListener('pointerdown',e=>{down=true;S.focus();S.setPointerCapture(e.pointerId);send(3,{type:'begin',...pos(e)});e.preventDefault();});
S.addEventListener('pointermove',e=>{if(down)send(3,{type:'move',...pos(e)});});
const up=e=>{if(!down)return;down=false;send(3,{type:'end',...pos(e)});};S.addEventListener('pointerup',up);S.addEventListener('pointercancel',up);
const HID={Enter:40,Escape:41,Backspace:42,Tab:43,Delete:76,ArrowRight:79,ArrowLeft:80,ArrowDown:81,ArrowUp:82};
let tbuf='',tt=null;const flush=()=>{if(tbuf){send(0x10,{text:tbuf});tbuf='';}tt=null;};
S.addEventListener('keydown',e=>{if(e.metaKey||e.ctrlKey||e.altKey)return;const u=HID[e.key];
 if(u){flush();send(6,{type:'down',usage:u});e.preventDefault();return;}
 if(e.key.length===1){tbuf+=e.key;if(!tt)tt=setTimeout(flush,25);e.preventDefault();}});
S.addEventListener('keyup',e=>{const u=HID[e.key];if(u){send(6,{type:'up',usage:u});e.preventDefault();}});
S.addEventListener('paste',e=>{const t=e.clipboardData.getData('text');if(t){flush();send(0x10,{text:t.slice(0,2000)});}e.preventDefault();});
$('send').onclick=()=>{const t=$('txt').value;if(t){send(0x10,{text:t});$('txt').value='';}};
$('fmt').onchange=()=>{if(dev)attach(dev);};$('refresh').onclick=devices;
const ORI=['portrait','landscape_left','portrait_upside_down','landscape_right'];let orient='portrait';
$('rot').onclick=()=>{const n=ORI[(ORI.indexOf(orient)+1)%ORI.length];send(7,{orientation:n});L('rotate to '+n);};
function hw(){$('rot').disabled=!host.input.rotate;if(!host.input.rotate)$('rot').title='this kit has no frostline rotate (lab 2 C170)';
 for(const b of host.input.buttons||[]){const e=document.createElement('button');e.textContent=b[0].toUpperCase()+b.slice(1);e.onclick=()=>send(4,{button:b});$('hw').appendChild(e);}}
$('open').onclick=async()=>{const id=sel||dev||'d1';const r=await fetch('/v1/devices/'+id+'/open',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({app:$('app').value||'settings'})});
 const j=await r.json();if(!r.ok){L('open: '+(j.message||j.error));return;}L('opening '+id);const t=setInterval(async()=>{const o=await (await fetch('/v1/ops/'+j.opId)).json();
 if(o.state!=='starting'){clearInterval(t);L('open '+id+' '+o.state);await devices();if(o.state==='ready')attach(id);}},2000);};
$('stop').onclick=async()=>{if(!dev)return;const id=dev;release();dev=null;L('shutting down '+id);await fetch('/v1/devices/'+id+'/close',{method:'POST',headers:{'Content-Type':'application/json'},body:'{"shutdown":true}'});devices();};
async function start(){host=await (await fetch('/v1/host')).json();hw();if(!host.stream.avcc||!('VideoDecoder' in window))$('fmt').value='mjpeg';await devices();$('auth').style.display='none';}
$('go').onclick=async()=>{try{await login($('tok').value);await start();}catch(e){L(e.message);}};
(async()=>{const k=location.hash.match(/k=([^&]+)/);if(k){history.replaceState(null,'',location.pathname);
 for(const id of ['open','stop','app','auth'])if($(id))$(id).style.display='none';
 const r=await fetch('/v1/visit',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({key:decodeURIComponent(k[1])})});
 const j=await r.json().catch(()=>({}));if(!r.ok){const n=document.createElement('p');n.textContent=j.message||j.error||'this link is not valid';
 n.style.cssText='font:18px system-ui,sans-serif;padding:32px;text-align:center';document.body.replaceChildren(n);return;}L('welcome: your device is '+j.device);}
 const m=location.hash.match(/t=([^&]+)/);if(m){history.replaceState(null,'',location.pathname);try{await login(decodeURIComponent(m[1]));}catch(e){L(e.message);return;}}
 try{await start();}catch(e){L('enter the token (frostline view --new-token prints a new one)');}})();
</script></body></html>'''


if __name__ == '__main__':
    sys.exit(main())
