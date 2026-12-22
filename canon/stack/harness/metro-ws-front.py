#!/usr/bin/env python3
"""metro-ws-front.py LISTEN_PORT|FIRST-LAST UPSTREAM_PORT LOG [SECONDS]

lab 4 L4-0099: LISTEN may be a range FIRST-LAST. The front then binds the first port of the range it can bind (bind, then
use: no check-then-bind race between concurrent launches) and, once listening, writes that port to FRONT_PORT_FILE (a new
file, written then renamed) for run.sh. A single port behaves as before.

canon4 harness H01: lab 3 verdict13 build/metro-ws-stub2.py (sha256 5c54c04a) with three changes: JavaScript and
source-map bodies (the bundle) are relayed byte for byte, never rewritten, so the bundle sha256 is unchanged (lab 2
found the stock stub rewrites the bundle's sourceURL comments); the log is capped at LOG_CAP lines; a stats line is
written every 60 s. Never touches the shared 18081 proxy; it is only a client of it.

canon4.5 harness H07:
  * the upstream response is collected as a list of chunks and joined once (was bytes += chunk: quadratic; the 70 MB
    bundle took ~1.4 s through the front against 0.08 s from 18081, MEASURED);
  * gzip transport for the bundle (FRONT_GZIP=1, the canon default; FRONT_GZIP=0 = canon4.4 behaviour): when the
    request accepts gzip and the 200 bundle body's sha256 is one of BUNDLE_SHA256, the body goes out with
    Content-Encoding: gzip. The compressed copy is made once per bundle sha (GZ_CACHE/<sha>.gz) and is used only after
    it has been decompressed and re-hashed to that sha, so the bytes the app decodes are the bundle byte for byte. Any
    other body, or a request without gzip, is relayed unchanged;
  * "http-start" log lines (request received; upstream answered) so a launch's bundle fetch can be timed;
  * GET /__frostline/reload (loopback, this front only): sends React Native's packager reload message
    {"version":2,"method":"reload"} as one WebSocket text frame on every held /message socket (expo-dev-launcher's
    /message?role=ios carries the reload; ?rn=1 = the RN socket only) and answers JSON with the count. The frostline agent CLI uses it for restart-app (JS reload with the native stack kept warm).


lab 5 r18 (founder report 11-18: "Metro on any port other than 8081 failed to load"; MEASURED: the port was not the
cause, this front was, for every stock Metro on any port, 8081 included):
  * a chunked answer (what Metro sends) is taken apart and goes out with a Content-Length. Before, a Content-Length was
    added beside Transfer-Encoding: the Expo manifest reached the app cut short and the app stayed on the dev launcher;
  * the upstream is asked with Connection: close. Before, each request waited for Metro's keep-alive to run out (6.0 s
    per request, MEASURED);
  * a chunked JavaScript / bundle / multipart-progress answer is relayed as it arrives, not held until it is complete: a
    cold bundle that takes more than a minute keeps the app's download alive (progress parts reach it);
  * a WebSocket upgrade is carried to the upstream when the upstream takes it (a real Metro: Fast Refresh on /hot and
    the /message channel work through the front); the stub below stays for an upstream that cannot (the lab proxy);
  * an upstream that does not answer gets a 502 with one sentence that says so and what to run, and
    GET /__frostline/upstream (this front only) says whether the upstream answers now; `frostline up` and `status` show it.

lab 5 r19 (DJ trace audit 11-18, L5-1 / L5-2):
  * the front remembers what the app's last manifest and bundle requests came to (loading, loaded with bytes and seconds,
    failed with Metro's own message, or closed by the app before Metro finished) and answers it at GET /__frostline/app;
    `frostline up` reads it to decide whether the bundle loaded, and never says ok on a dev launcher or an error sheet;
  * each failure is also one row in FRONT_EVENTS_FILE (the run's metro-events.jsonl), which `frostline logs` shows: the dev
    launcher itself logs nothing when its start URL fails;
  * FRONT_PREWARM_FILE: before the app starts, the front asks Metro for the Expo manifest the way the dev client does and
    downloads the manifest's launchAsset url (the exact bundle variant the app will ask for), so the app's first request
    does not race a cold bundle. Progress (modules done / total, seconds) is written to that file for `frostline up`.

lab 5 r24 (root brief item 2; build stream FROM-build-metro-manifest-stall: the dev launcher's manifest deadline is
10 s; Metro's own manifest step measured 13.1 s cold AND 13.2 s repeat, in Expo's runtime-version subprocess, and warming
the bundle does not help):
  * the front now fetches the manifest itself, at start, with its own long deadline (FRONT_MANIFEST_FETCH_S, 90 s), holds
    it and answers a device manifest request from that copy AT ONCE, revalidating behind the answer
    (FRONT_MANIFEST_REVALIDATE_S, rate-limited);
  * review 16/17 (root's decision): a held copy is served only to a request identical in the request line, the full
    query and every request header that is not hop-by-hop or connection-specific - there is no guess-list of "headers
    that matter", so two clients that differ in one header (an expo-* header included) never get each other's manifest;
    anything else relays and is held under its own key. Host is part of the key and the priming fetch sends the address
    the device will dial (FRONT_PUBLIC_HOST). Credentialed (Authorization, Cookie) or signed
    (expo-expect-signature) requests are neither served from nor kept in the hold. The hold is capped
    (FRONT_MANIFEST_MAX_VARIANTS 24, FRONT_MANIFEST_MAX_BYTES 8 MiB, FRONT_MANIFEST_MAX_BODY 2 MiB), evicting the
    oldest;
  * review 18/20, r26 design change (root's decision): the hold stores the EXACT response bytes Metro sent for the
    exact request key and replays them unchanged. There is no multipart parsing, no signature detection and no MIME
    handling on the hold path; a signed manifest replayed byte-for-byte to an identical request is as valid as when
    Metro sent it. The request-side bypass still keeps credentialed requests (Authorization, Cookie,
    Proxy-Authorization and the signature-request headers) out of the hold. The transfer framing is normalized to a
    Content-Length (the stored body is de-chunked; a stored Transfer-Encoding is never replayed), and the priming
    fetch asks for Accept-Encoding: identity so the stored body is plain;
  * identity and restart: a copy records the stable project fields (launchAsset url, runtimeVersion, expoClient
    id/slug/name/version - MEASURED: Metro's manifest id/createdAt are regenerated per request, so they cannot decide
    identity). A revalidation whose project fields differ drops EVERY held copy; so does the /status transition to
    not-answering (a restarted Metro may serve a different project) and a copy is never served past
    FRONT_MANIFEST_SERVE_S (600 s staleness window). Whenever the hold is dropped, `ready` goes back to waiting;
  * FRONT_READY_FILE / GET /__frostline/ready: state ready only when the manifest body parses as a manifest WITH a
    launchAsset (held); `plain` when the upstream answered 200 without one (a bare packager: nothing to hold); `failed`
    for no/!200/unparseable answers; `waiting` before the fetch and whenever a dropped hold loses its copy. run.sh waits
    for a terminal state (METRO_READY_S, saying what it waits for) before the launcher opens; `frostline up` reports
    metro.ready.

Lab-3 diagnostic front for the React Native packager host (RCT_jsLocation). The lab's Metro route
(metro-cache-proxy on 127.0.0.1:18081) is plain HTTP with Connection: close and cannot carry a WebSocket
upgrade, so RCTPackagerConnection's /message socket fails (502) and RCTReconnectingWebSocket's reconnect
chains multiply. This front:
  * answers a WebSocket upgrade (any path) with 101 and then holds the connection open, answering ping with
    pong and close with close; no packager messages are sent (an idle Metro /message channel) except on
    /__frostline/reload;
  * relays every other request to 127.0.0.1:UPSTREAM_PORT (the unchanged proxy); bodies are never rewritten: the
    device-facing port equals Metro's port, so the URLs Metro writes already name the device's address (r26).
One log line per connection: time, kind (ws|http), request line, bytes relayed or frames seen.

Who may connect. Every listener is on loopback, which every account and every device app of the box reaches. The front
admits a connection, before it reads a byte of the request, only when the kernel's sock_diag (by the exact 4-tuple, no
privilege needed) says the socket at the other end belongs to this account, and its cgroup is this launch's device unit
(FROSTLINE_LAUNCH_UNIT) or lies outside every device unit (the account's shell, the runner, the frostline CLI). Another
account, another device of this account, and a peer the kernel does not name are closed unanswered. FRONT_DEVICE_HOSTS
names IPv4 loopback addresses only; anything else stops the front at start.
"""
import base64, errno, gzip, hashlib, ipaddress, json, os, re, select, socket, stat, struct, sys, threading, time, zlib

LISTEN_SPEC, LOG = sys.argv[1], sys.argv[3]
LISTEN = int(LISTEN_SPEC.split('-')[0])   # lab 4 L4-0101: the bound port once main() has bound one
# canon4.11 H13: UPSTREAM is PORT (127.0.0.1) or HOST:PORT (the app's own packager, frostline up --metro-url)
UPSTREAM_HOST, _, _p = sys.argv[2].rpartition(':')
UPSTREAM_HOST, UPSTREAM = UPSTREAM_HOST or '127.0.0.1', int(_p)
SECONDS = float(sys.argv[4]) if len(sys.argv) > 4 else 900.0
GUID = b'258EAFA5-E914-47DA-95CA-C5AB0DC85B11'
log_lock = threading.Lock()
LOG_CAP = 50000
STATS = {'lines': 0, 'dropped': 0, 'ws_open': 0, 'ws_active': 0, 'ws_frames': 0, 'http': 0,
         'passthrough_js': 0, 'errors': 0, 'gzip_sent': 0, 'reload_sent': 0,
         'streamed': 0, 'ws_relayed': 0, 'upstream_refused': 0, 'peer_refused': 0}
BUNDLE_SHA256 = {'9650f59cb99b7977c581a77ee20270f31584db87147adc080c0d2cde682bd058'}
GZIP = os.environ.get('FRONT_GZIP', '1') == '1'
GZ_CACHE = os.path.join(os.path.dirname(os.path.abspath(LOG)), 'front-gzip-cache')
gz_lock = threading.Lock()
MESSAGE_SOCKETS = {}   # conn -> send lock, for /message sockets held open
RELAYED = {'message': 0}   # /message sockets carried to a real Metro (its own POST /reload reaches them)
UPSTREAM_STATE = {'answering': None, 'error': None, 'at': None}
ms_lock = threading.Lock()
APP = {'manifest': None, 'bundle': None, 'bundle_active': 0, 'prewarm': None}   # lab 5 r19: what the app's requests came to
EVENTS, EVENT_CAP = os.environ.get('FRONT_EVENTS_FILE'), 200
PREWARM_FILE = os.environ.get('FRONT_PREWARM_FILE')
PREWARM_S = float(os.environ.get('FRONT_PREWARM_S') or 600)
ev_lock = threading.Lock()
MANIFEST_WAIT_S = float(os.environ.get('FRONT_MANIFEST_WAIT_S') or 4)
EV = {'n': 0}
# lab 5 r24 (root brief item 2, build stream FROM-build-metro-manifest-stall): the front holds the manifest itself.
# A device manifest request is answered from the held copy at once and revalidated behind it; the copies are keyed by
# the request line plus the headers that select the manifest (every expo-* header and Accept, with platform, runtime
# version and expo-expect-signature as the equality selectors). No copy is ever served to a request with
# expo-expect-signature (a signed manifest is time-limited); a copy is dropped when Metro restarts (a /status transition
# to not-answering) or when a revalidation shows a different project on the same upstream.
MANIFESTS = {}        # key -> {'key','path','headers','head','body','at','project'}
REVALIDATING = {}     # key -> when the last revalidation of that key started
MAN_LOCK = threading.Lock()
MANIFEST_SERVE_S = float(os.environ.get('FRONT_MANIFEST_SERVE_S') or 600)      # the staleness window (seconds)
MANIFEST_REVALIDATE_S = float(os.environ.get('FRONT_MANIFEST_REVALIDATE_S') or 20)
MANIFEST_FETCH_S = float(os.environ.get('FRONT_MANIFEST_FETCH_S') or 90)       # the front's own (long) deadline
READY_FILE = os.environ.get('FRONT_READY_FILE')
READY = {'state': 'waiting', 'detail': 'the front has not fetched the manifest yet', 'at': None}
# r27 read fix (A1): a front that refuses at start (the device-facing port cannot equal Metro's port) sets this and
# ready stays failed - the prime/health threads must not overwrite the refusal with a later 'ready'.
REFUSED = False
FRONT_HEALTH_S = float(os.environ.get('FRONT_HEALTH_S') or 15)
FETCHING = {}         # key -> when the last background fetch for that key started
# lab 5 r24 (the one-call laptop loop): the host the app reaches this front at. On the box that is loopback; when the
# front runs on the laptop and the device reaches it through a `frostline net forward`, the client sets this to the device's
# forward ADDRESS, so the key's host and the priming fetch name the address the device dials.
PUBLIC_HOST = os.environ.get('FRONT_PUBLIC_HOST') or '127.0.0.1'


def private_file(path: str, flags: int) -> int:
    fd = os.open(path, (flags & ~os.O_TRUNC) | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_nlink != 1:
            raise PermissionError(errno.EACCES, 'front files must be caller-owned regular files', path)
        if flags & os.O_WRONLY:
            os.fchmod(fd, 0o600)
        if flags & os.O_TRUNC:
            os.ftruncate(fd, 0)
        return fd
    except BaseException:
        os.close(fd)
        raise


def log(line, force=False):
    with log_lock:
        if STATS['lines'] >= LOG_CAP and not force:
            STATS['dropped'] += 1
            return
        STATS['lines'] += 1
        with open(LOG, 'a', opener=private_file) as f:
            f.write('%.3f %s\n' % (time.time(), line))


def stats():
    with log_lock:
        snap = dict(STATS)
    log('stats ' + ' '.join('%s=%d' % kv for kv in sorted(snap.items())), force=True)


# Who may connect (see the module text). The sock_diag request and answer are the Go front's (cli/rn PeerSocket, ParseDiag).
NETLINK_SOCK_DIAG = 4
SOCK_DIAG_BY_FAMILY = 20
INET_DIAG_CGROUP_ID = 21
DEVICE_UNIT_PREFIX = 'ios-linux-app-'   # every device tree runs in a unit whose cgroup component starts so (devicecg.Prefix)
KEEPER_UNIT_PREFIX = 'frostline-conditions-'   # it dials for a device from outside its unit (devicecg.KeeperPrefix)
DEVICE_UNIT_RE = re.compile(r'ios-linux-app-[0-9A-Za-z_.@-]{1,200}')
DEVICE_UNIT = ''        # main(): this launch's device unit (FROSTLINE_LAUNCH_UNIT); '' admits no device process
CGROUP_ROOT = '/sys/fs/cgroup'
CGROUP_PATHS = {}       # cgroup id -> its path under CGROUP_ROOT: a cgroup id is never reused, so a found path stays true
CGROUP_PATHS_CAP = 1024


def parse_diag(data):
    """(uid, cgroup id or None) from one inet_diag_msg answer, or None when it is not one"""
    if len(data) < 16 + 72:
        return None
    n, typ = struct.unpack_from('=IH', data, 0)
    if typ != SOCK_DIAG_BY_FAMILY:
        return None
    uid = struct.unpack_from('=I', data, 16 + 64)[0]
    cgid, off, end = None, 16 + 72, min(n, len(data))
    while off + 4 <= end:
        alen, atype = struct.unpack_from('=HH', data, off)
        if alen < 4:
            break
        if atype == INET_DIAG_CGROUP_ID and alen >= 12 and off + 12 <= len(data):
            cgid = struct.unpack_from('=Q', data, off + 4)[0]
        off += (alen + 3) & ~3
    return uid, cgid


ALL32 = (1 << 32) - 1   # sock_diag's ~0: no cookie, every state


def peer_socket(conn):
    """(uid, cgroup id or None) of the socket at the other end of a loopback TCP connection, from the kernel's sock_diag by
    the exact 4-tuple; None when the kernel does not answer"""
    try:
        lhost, lport = conn.getsockname()[:2]
        rhost, rport = conn.getpeername()[:2]
        sockid = (struct.pack('>HH', rport, lport) + socket.inet_aton(rhost) + bytes(12) + socket.inet_aton(lhost)
                  + bytes(12) + struct.pack('=III', 0, ALL32, ALL32))
        body = struct.pack('=BBBBI', socket.AF_INET, socket.IPPROTO_TCP, 0, 0, ALL32) + sockid
        msg = struct.pack('=IHHII', 16 + len(body), SOCK_DIAG_BY_FAMILY, 1, 1, 0) + body   # NLM_F_REQUEST, seq 1
        with socket.socket(socket.AF_NETLINK, socket.SOCK_RAW | socket.SOCK_CLOEXEC, NETLINK_SOCK_DIAG) as nl:
            nl.settimeout(2)
            nl.sendto(msg, (0, 0))
            data = nl.recv(65536)
    except (OSError, ValueError, struct.error):
        return None
    return parse_diag(data)


def cgroup_subdirs(path):
    """(inode, path) of each folder in a cgroup folder: the directory entries carry the inode, so nothing is stat'ed"""
    try:
        with os.scandir(path) as it:
            return [(e.inode(), e.path) for e in it if e.is_dir(follow_symlinks=False)]
    except OSError:
        return []


def cgroup_path(cgid):
    """the path under CGROUP_ROOT ('/' for the root) of the cgroup folder whose inode is cgid (cgroup v2: its id), or None.
    One walk per cgroup the front has not seen yet."""
    hit = CGROUP_PATHS.get(cgid)
    if hit is not None:
        return hit
    try:
        found = '/' if os.stat(CGROUP_ROOT).st_ino == cgid else None
    except OSError:
        return None
    stack = [CGROUP_ROOT]
    while stack and found is None:
        for ino, path in cgroup_subdirs(stack.pop()):
            if ino == cgid:
                found = path[len(CGROUP_ROOT):]
                break
            stack.append(path)
    if found is not None:
        if len(CGROUP_PATHS) >= CGROUP_PATHS_CAP:
            CGROUP_PATHS.clear()
        CGROUP_PATHS[cgid] = found
    return found


def peer_refusal(uid, cg_path, unit, my_uid):
    """why a peer socket of uid in cgroup cg_path may not use the front, or None when it may: it must be this account's
    (my_uid), in this launch's device unit or outside every device unit and every conditions keeper's"""
    if uid is None:
        return 'the kernel does not name the peer socket'
    if uid != my_uid:
        return 'the peer socket belongs to uid %d, not this account (uid %d)' % (uid, my_uid)
    if cg_path is None:
        return 'the peer socket\'s cgroup is not found'
    for part in cg_path.split('/'):
        if part.startswith(DEVICE_UNIT_PREFIX):   # the outermost device unit decides: anything below it is that device
            if unit and part in (unit, unit + '.service', unit + '.scope'):
                return None
            return 'the peer socket is in device unit %s, not this launch\'s (%s)' % (part, unit or 'none named')
        if part.startswith(KEEPER_UNIT_PREFIX):
            return 'the peer socket is of %s, which dials for a device' % part
    return None


def admission(conn):
    """peer_refusal for the connection's peer, from the kernel"""
    peer = peer_socket(conn)
    if peer is None:
        return peer_refusal(None, None, DEVICE_UNIT, os.getuid())
    uid, cgid = peer
    path = cgroup_path(cgid) if uid == os.getuid() and cgid is not None else None   # another account's peer walks nothing
    return peer_refusal(uid, path, DEVICE_UNIT, os.getuid())


def serve(conn):
    """one accepted connection: handle() it when its peer is admitted, else close it before reading anything. This guards the
    front only: the upstream it relays to (Metro, or the fixture packager, on 127.0.0.1) checks no peer (SECURITY.md)."""
    why = admission(conn)
    if why is not None:
        with log_lock:
            STATS['peer_refused'] += 1
        log('refused %s' % why)
        conn.close()
        return
    handle(conn)


def device_hosts(text):
    """the FRONT_DEVICE_HOSTS list; ValueError when one is not an IPv4 loopback address (a device-facing listener on any
    other address would face more than this box)"""
    hosts = [h for h in (text or '').replace(',', ' ').split() if h]
    for h in hosts:
        try:
            ok = ipaddress.IPv4Address(h).is_loopback
        except ValueError:
            ok = False
        if not ok:
            raise ValueError('FRONT_DEVICE_HOSTS names %r: only IPv4 loopback addresses (127.0.0.0/8) may face the device' % h)
    return hosts


def read_head(conn):
    data = b''
    while b'\r\n\r\n' not in data:
        chunk = conn.recv(65536)
        if not chunk:
            return None, data
        data += chunk
        if len(data) > 262144:
            return None, data
    head, _, rest = data.partition(b'\r\n\r\n')
    return head, rest


def recv_exact(conn, n, buf):
    while len(buf) < n:
        chunk = conn.recv(65536)
        if not chunk:
            return None
        buf += chunk
    return buf


def ws_text_frame(payload):
    n = len(payload)
    if n < 126:
        head = bytes([0x81, n])
    elif n < 65536:
        head = bytes([0x81, 126]) + n.to_bytes(2, 'big')
    else:
        head = bytes([0x81, 127]) + n.to_bytes(8, 'big')
    return head + payload


def websocket(conn, first_line, headers, rest):
    key = headers.get(b'sec-websocket-key', b'').strip()
    accept = base64.b64encode(hashlib.sha1(key + GUID).digest())
    conn.sendall(b'HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n'
                 b'Sec-WebSocket-Accept: ' + accept + b'\r\n\r\n')
    path = first_line.split(b' ')[1] if first_line.count(b' ') >= 2 else b''
    send_lock = threading.Lock()
    if path.startswith(b'/message'):
        with ms_lock:
            MESSAGE_SOCKETS[conn] = (send_lock, path)
    frames, buf = 0, rest
    try:
        while True:
            buf = recv_exact(conn, 2, buf)
            if buf is None:
                break
            op, ln = buf[0] & 0x0f, buf[1] & 0x7f
            masked, hl = buf[1] & 0x80, 2
            if ln == 126:
                buf = recv_exact(conn, 4, buf)
                if buf is None: break
                ln, hl = int.from_bytes(buf[2:4], 'big'), 4
            elif ln == 127:
                buf = recv_exact(conn, 10, buf)
                if buf is None: break
                ln, hl = int.from_bytes(buf[2:10], 'big'), 10
            total = hl + (4 if masked else 0) + ln
            buf = recv_exact(conn, total, buf)
            if buf is None:
                break
            mask = buf[hl:hl + 4] if masked else b'\0\0\0\0'
            payload = bytes(b ^ mask[i % 4] for i, b in enumerate(buf[hl + (4 if masked else 0):total]))
            buf = buf[total:]
            frames += 1
            if op == 0x9:
                with send_lock:
                    conn.sendall(bytes([0x8A, len(payload)]) + payload if len(payload) < 126 else b'\x8a\x00')
            elif op == 0x8:
                with send_lock:
                    conn.sendall(b'\x88\x02\x03\xe8')
                break
    finally:
        with ms_lock:
            MESSAGE_SOCKETS.pop(conn, None)
    return frames


def reload_all(everyone=True):
    """React Native's packager connection is the plain /message socket; /message?role=ios is expo-dev-launcher's. The
    app reloads through the dev launcher's socket (MEASURED c4.5-a4: the RN socket alone is ignored), so by default both
    get the reload; everyone=False (?rn=1) sends it on the RN socket only."""
    frame = ws_text_frame(json.dumps({'version': 2, 'method': 'reload'}).encode())
    with ms_lock:
        targets = [(c, lock) for c, (lock, path) in MESSAGE_SOCKETS.items() if everyone or path == b'/message']
    sent = 0
    for conn, lock in targets:
        try:
            with lock:
                conn.sendall(frame)
            sent += 1
        except OSError:
            pass
    with log_lock:
        STATS['reload_sent'] += sent
    return sent, len(targets)


def relay(src, dst, counter, idx):
    try:
        while True:
            chunk = src.recv(65536)
            if not chunk:
                if len(counter) > 2:
                    counter[2] = time.time()   # lab 5 r19: when the client ended its side
                break
            dst.sendall(chunk)
            counter[idx] += len(chunk)
    except OSError:
        pass
    finally:
        try:
            dst.shutdown(socket.SHUT_WR)
        except OSError:
            pass


def gzip_body(body):
    """the verified gzip copy of a bundle body, or None (unknown sha, or the round trip does not hash back)"""
    digest = hashlib.sha256(body).hexdigest()
    if digest not in BUNDLE_SHA256:
        return None, digest
    path = os.path.join(GZ_CACHE, digest + '.gz')
    side = path + '.json'   # {"raw_sha256", "gz_sha256"}, written only after a verified round trip
    with gz_lock:
        data = None
        try:
            with open(side, opener=private_file) as meta_file, open(path, 'rb', opener=private_file) as cache_file:
                meta = json.load(meta_file)
                data = cache_file.read()
            if meta.get('raw_sha256') != digest or hashlib.sha256(data).hexdigest() != meta.get('gz_sha256'):
                data = None
        except (OSError, ValueError, AttributeError):
            data = None
        if data is None:
            data = gzip.compress(body, compresslevel=6, mtime=0)
            if hashlib.sha256(gzip.decompress(data)).hexdigest() != digest:
                return None, digest
            try:
                os.makedirs(GZ_CACHE, mode=0o700, exist_ok=True)
                cache = os.stat(GZ_CACHE, follow_symlinks=False)
                if not stat.S_ISDIR(cache.st_mode) or cache.st_uid != os.geteuid() or stat.S_IMODE(cache.st_mode) != 0o700:
                    return data, digest
                tmp = path + '.%d.tmp' % os.getpid()
                with open(tmp, 'wb', opener=private_file) as compressed:
                    compressed.write(data)
                os.rename(tmp, path)
                with open(tmp, 'w', opener=private_file) as metadata:
                    json.dump({'raw_sha256': digest, 'gz_sha256': hashlib.sha256(data).hexdigest(),
                               'raw_bytes': len(body), 'gz_bytes': len(data)}, metadata)
                os.rename(tmp, side)
            except OSError:
                pass
    return data, digest


def event(level, message):
    """one row for `frostline logs` (the run's metro-events.jsonl): the app's own launcher logs nothing for these"""
    log('event %s %s' % (level, message), force=True)
    if not EVENTS:
        return
    with ev_lock:
        if EV['n'] >= EVENT_CAP:
            return
        EV['n'] += 1
        try:
            with open(EVENTS, 'a', opener=private_file) as f:
                f.write(json.dumps({'t': round(time.time(), 3), 'level': level, 'kind': 'metro', 'message': message[:1000]}) + '\n')
        except OSError:
            pass


def app_state():
    with log_lock:
        out = {k: (dict(v) if isinstance(v, dict) else v) for k, v in APP.items()}
    for k in ('manifest', 'bundle'):
        if out[k] and out[k].get('state') == 'loading':
            out[k]['seconds'] = round(time.time() - out[k]['started'], 1)
    out['upstream'] = upstream_name()
    out['upstream_answering'] = UPSTREAM_STATE['answering']
    return out


ANSI_RX = re.compile(r'\x1b\[[0-9;]*[A-Za-z]')


def metro_error_text(body):
    """Metro's own sentence from an error answer (JSON {"type", "message"}), or the first line of the body"""
    text = body[-8192:].decode('utf-8', 'replace') if isinstance(body, bytes) else str(body)
    i = text.find('{"')
    while i >= 0:
        try:
            d = json.loads(text[i:].rsplit('}', 1)[0] + '}')
            if isinstance(d, dict) and d.get('message'):   # Metro's sentence: no colour codes, no code frame
                msg = ' '.join(ANSI_RX.sub('', str(d['message'])).split('\n\n')[0].split())
                return ('%s: %s' % (d.get('type'), msg) if d.get('type') else msg)[:400]
        except ValueError:
            pass
        i = text.find('{"', i + 1)
    return ' '.join(text.strip().split())[:300]


class Track:
    """the life of one manifest or bundle request of the app, for /__frostline/app and the events file"""

    def __init__(self, kind, path):
        self.kind, self.open, self.t0 = kind, True, time.time()
        self.rec = {'state': 'loading', 'path': path.decode('latin-1')[:400], 'started': round(self.t0, 3)}
        with log_lock:
            APP[kind] = self.rec
            if kind == 'bundle':
                APP['bundle_active'] += 1
                pw = APP['prewarm'] or {}
        if kind == 'bundle' and pw.get('path') and pw['path'] != self.rec['path']:
            event('warn', 'the app asked Metro for a bundle variant that is not the one its manifest names (prewarmed: %s; asked: %s): '
                          'this one may be cold' % (pw['path'][:300], self.rec['path'][:300]))

    def end(self, state, error=None, **kw):
        if not self.open:
            return
        self.open = False
        secs = round(time.time() - self.t0, 1)
        with log_lock:
            self.rec.update(state=state, seconds=secs, **kw)
            if error:
                self.rec['error'] = error
            if self.kind == 'bundle':
                APP['bundle_active'] -= 1
        what = 'the JavaScript bundle' if self.kind == 'bundle' else 'the manifest'
        if state == 'loaded':
            if self.kind == 'bundle':
                event('info', 'the app loaded the JavaScript bundle from Metro at %s (%d bytes in %.1f s)' % (upstream_name(), kw.get('bytes') or 0, secs))
        else:
            event('error', 'the app did not get %s from Metro at %s: %s' % (what, upstream_name(), error or state))


# --------------------------------------------------------------------------------------------- the held manifest (r24)
# Review 16/17 (root's decision): a held copy is served only to a request identical in the request line, the full query
# and every request header that is not hop-by-hop or connection-specific. There is no guess-list of "headers that
# matter" beyond what is MEASURED to be client identity rather than representation: the dev launcher's per-install
# `expo-dev-client-id` and its `user-agent`/`accept-language`/`accept-encoding` are unknowable before that launcher's
# first request (lab-clean6 capture, inbox/lab5/r24/proof: `expo-platform: ios`, `expo-dev-client-id: <per-install uuid>`,
# `user-agent: fwdrn/1 CFNetwork/...`, `accept-language`, `accept-encoding`, `accept`); keeping them in the key would
# make the hold unable to answer ANY first request, which is the deadline bug the hold exists to fix. Everything else
# (a single differing expo-* header included) is part of the key, and requests that carry credentials (Authorization,
# Cookie) or ask for a signature are neither served from nor kept in the hold.
HOP = (b'connection', b'keep-alive', b'proxy-connection', b'te', b'trailer', b'transfer-encoding', b'upgrade')
CLIENT_IDENTITY = (b'expo-dev-client-id', b'user-agent', b'accept-language', b'accept-encoding')   # MEASURED, see above
MANIFEST_MAX_VARIANTS = int(os.environ.get('FRONT_MANIFEST_MAX_VARIANTS') or 24)
MANIFEST_MAX_BYTES = int(os.environ.get('FRONT_MANIFEST_MAX_BYTES') or 8 << 20)     # the whole hold
MANIFEST_MAX_BODY = int(os.environ.get('FRONT_MANIFEST_MAX_BODY') or 2 << 20)       # one copy


def manifest_key(path, headers):
    """the request line, the full query and every header that is neither hop-by-hop/connection-specific nor measured
    client identity. Host is part of it: the priming fetch sends the address the device itself will dial
    (FRONT_PUBLIC_HOST), so both name the same URL."""
    keep = tuple(sorted((k.lower(), v.strip()) for k, v in headers.items() if k not in HOP + CLIENT_IDENTITY))
    return (path, keep)


SIGNED_REQ = (b'authorization', b'cookie', b'proxy-authorization', b'signature', b'signature-input', b'expo-expect-signature')


def manifest_holdable(headers):
    """review 17: credentials and signatures on the REQUEST side are never served from or held (all the fields that can
    carry them, not only Authorization/Cookie/Expo-Expect-Signature)"""
    return not any(k in headers for k in SIGNED_REQ)


def manifest_admissible(headers, head, body):
    """the ONE hold-admission rule. The prime fetch (`store_manifest`) and the background revalidation both call it, so
    they cannot drift apart: a holdable request (no credentials or signature headers), a body inside the per-copy cap,
    and a JSON manifest with a launchAsset. The hold stores the exact response bytes; nothing is parsed for a signature,
    a MIME type or a multipart structure. Returns the parsed document, or None - and None always means never held."""
    if not manifest_holdable(headers) or not body or len(body) > MANIFEST_MAX_BODY:
        return None
    man = manifest_doc(body)
    if man is None or manifest_launch(man) is None:
        return None
    return man


def manifest_doc(body):
    """the parsed manifest document, or None: a JSON object (or the JSON part of a multipart body)."""
    if not body:
        return None
    try:
        text = body.decode('utf-8', 'replace')
        try:
            man = json.loads(text)
        except ValueError:
            i, j = text.find('{'), text.rfind('}')
            man = json.loads(text[i:j + 1]) if 0 <= i < j else None
    except (ValueError, AttributeError):
        return None
    return man if isinstance(man, dict) else None


def manifest_launch(man):
    url = ((man or {}).get('launchAsset') or {}).get('url')
    return url if isinstance(url, str) and '://' in url else None


def manifest_project(man):
    """the STABLE fields that say which project and configuration a manifest is for. MEASURED (lab-clean6, Metro, two
    requests 19 ms apart): `id` and `createdAt` are re-generated per request, so they cannot decide identity; these can.
    A revalidation whose project fields differ drops every held copy (a different project on the same upstream)."""
    url = manifest_launch(man) or ''
    ex = (man.get('extra') or {}).get('expoClient') or {}
    return {'launch': url, 'runtime': man.get('runtimeVersion'), 'id': ex.get('id'), 'slug': ex.get('slug'),
            'name': ex.get('name'), 'version': ex.get('version')}


def project_fingerprint(body):
    """the old name kept for the log/events: a short string of the project fields, or None"""
    man = manifest_doc(body)
    if man is None:
        return None
    p = manifest_project(man)
    return '|'.join([p['launch'].split('?', 1)[0], str(p['id'] or ''), str(p['slug'] or ''), str(p['runtime'] or '')])


def store_manifest(path, headers, head, body, peer=None):
    """hold a 200 answer for this request: only an admissible Expo manifest (manifest_admissible: a holdable request,
    no credentials or signature headers on it, inside the caps). r27: a copy larger than the WHOLE hold budget is never
    inserted (the old code protected the new key even when it alone exceeded the budget); eviction prunes the evicted
    keys' per-key bookkeeping; the insertion, the eviction and the accounting happen under ONE lock, at the moment of
    storing; and a store that leaves a servable copy publishes `ready` again (recovery after a drop)."""
    man = manifest_admissible(headers, head, body)
    if man is None or len(body) > MANIFEST_MAX_BYTES:
        return None
    key = manifest_key(path, headers)
    rec = {'key': key, 'path': path, 'headers': dict(headers), 'head': head, 'body': body, 'at': time.time(),
           'project': manifest_project(man), 'peer': peer or (UPSTREAM_HOST, UPSTREAM)}
    with MAN_LOCK:
        MANIFESTS[key] = rec
        dropped = []
        order = sorted(MANIFESTS.values(), key=lambda r: r['at'])
        total = sum(len(r['body']) for r in order)
        while order and (len(MANIFESTS) > MANIFEST_MAX_VARIANTS or total > MANIFEST_MAX_BYTES):
            victim = order.pop(0)
            total -= len(victim['body'])
            if victim['key'] != key:
                MANIFESTS.pop(victim['key'], None)
                FETCHING.pop(victim['key'], None)
                REVALIDATING.pop(victim['key'], None)
                dropped.append(victim)
    if dropped:
        event('info', 'the manifest hold is over its budget: evicted %d oldest variant(s) (%d held, %d bytes)'
              % (len(dropped), len(MANIFESTS), total))
    ready_publish_if_held()
    return rec


def ready_publish_if_held():
    """r27: `ready` is derived from the hold. Whenever a servable copy exists and the state is not already `ready`,
    publish it - a live or fetch-ahead store after a drop must not leave the launcher waiting on a copy that is there.
    The reverse direction is ready_refresh_after_hold_change()."""
    now = time.time()
    with MAN_LOCK:
        rec = None
        for r in MANIFESTS.values():
            if now - r['at'] <= MANIFEST_SERVE_S and (rec is None or r['at'] > rec['at']):
                rec = r
    if rec is None:
        return
    with log_lock:
        state = READY.get('state')
    if state != 'ready':
        ready_write('ready', 'the manifest is held (%d bytes; launchAsset %s)'
                    % (len(rec['body']), (manifest_launch(manifest_doc(rec['body'])) or '')[:120]), manifest_status=200)


def ready_refresh_after_hold_change():
    """r27: the other direction - a `ready` whose last servable copy expired, was evicted or was dropped goes back to
    `waiting` instead of outliving the copy (the next request asks Metro again)."""
    now = time.time()
    with MAN_LOCK:
        servable = any(now - r['at'] <= MANIFEST_SERVE_S for r in MANIFESTS.values())
    with log_lock:
        state = READY.get('state')
    if state == 'ready' and not servable:
        ready_write('waiting', 'the held manifest is no longer servable (expired or evicted); the next request asks Metro again')


def prune_manifests():
    """r27: remove copies past the staleness window (with their per-key bookkeeping) and settle `ready`. Called from the
    health loop and from find_manifest, so an expired copy is never served, never blocks a fetch-ahead, and never keeps
    `ready` alive."""
    now, pruned = time.time(), []
    with MAN_LOCK:
        for k in [k for k, r in MANIFESTS.items() if now - r['at'] > MANIFEST_SERVE_S]:
            MANIFESTS.pop(k, None)
            FETCHING.pop(k, None)
            REVALIDATING.pop(k, None)
            pruned.append(k)
    if pruned:
        log('manifest hold: pruned %d expired variant(s)' % len(pruned), force=True)
        ready_refresh_after_hold_change()
    return len(pruned)


def find_manifest(path, headers):
    """the copy for this request: the exact key only (see manifest_key). None when nothing fits, the copy is past the
    staleness window (r27: the expired record is REMOVED, not merely hidden), or the request carries credentials or asks
    for a signature. HEAD may be answered from the same entry with the body omitted (manifest_serve)."""
    if not manifest_holdable(headers):
        return None
    key = manifest_key(path, headers)
    now = time.time()
    expired = False
    with MAN_LOCK:
        rec = MANIFESTS.get(key)
        if rec is None:
            return None
        if now - rec['at'] > MANIFEST_SERVE_S:
            MANIFESTS.pop(key, None)
            FETCHING.pop(key, None)
            REVALIDATING.pop(key, None)
            expired = True
        else:
            return dict(rec)
    if expired:
        log('manifest hold: %s expired (age %.0f s); removed' % (path.decode('latin-1'), now - rec['at']), force=True)
        ready_refresh_after_hold_change()
    return None


def drop_all(reason, except_key=None):
    """a Metro restart or a different project: nothing held may outlive it, and `ready` must not outlive the copy.
    (Review 16/17: on any difference the revalidation or the health poll sees, drop everything held.)"""
    with MAN_LOCK:
        keys = [k for k in MANIFESTS if k != except_key]
        for k in keys:
            MANIFESTS.pop(k, None)
            FETCHING.pop(k, None)
            REVALIDATING.pop(k, None)
    if keys:
        event('warn', 'held manifests dropped (%d): %s' % (len(keys), reason))
    with log_lock:
        state = READY.get('state')
    if state == 'ready':
        ready_write('waiting', 'the held manifest was dropped (%s); the next request asks Metro again' % reason)


def manifest_headers_out(rec):
    """the held answer as it goes to the app: the SAME bytes Metro sent. The stored body is de-chunked and goes out with
    a Content-Length; a stored Transfer-Encoding is never replayed. The body is not rewritten: the device-facing port
    equals Metro's port, so the URLs Metro wrote already name the device's address."""
    body = rec['body']
    hl = [l for l in rec['head'].split(b'\r\n')
          if not l.lower().startswith((b'transfer-encoding:', b'content-length:', b'connection:', b'keep-alive:'))]
    return body, b'\r\n'.join(hl + [b'Content-Length: %d' % len(body), b'Connection: close']) + b'\r\n\r\n'


def revalidate_manifest(rec):
    """ask Metro for the same request again, behind the answer the app already got: the same project -> a fresh
    timestamp (and the new bytes, if Metro changed them); a different project/configuration -> every held copy is
    dropped (on any difference, nothing held may outlive it). The SAME admission rule as the prime fetch decides what
    may be committed. The hold stores the exact bytes; nothing is parsed for a signature or a MIME type. id/createdAt
    are per-request (MEASURED) and are not part of the identity. r27: the fetch is capped before it is buffered, the
    budget check and the replacement happen in ONE critical section (concurrent refreshes cannot jointly exceed the
    total), and a refreshed copy re-publishes `ready`."""
    def run():
        try:
            host = rec['headers'].get(b'host')
            pairs = [(k, v) for k, v in rec['headers'].items() if k not in HOP and k != b'accept-encoding']
            pairs.append((b'accept-encoding', b'identity'))
            status, head, body = upstream_get(rec['path'], pairs, MANIFEST_FETCH_S, host=host,
                                              max_bytes=MANIFEST_MAX_BODY + (1 << 16))
        except OSError as e:
            log('manifest revalidate: %s did not answer (%s); the held copy stands' % (upstream_name(), e.strerror or e), force=True)
            return
        if status != 200 or body is None:
            log('manifest revalidate: %s answered %s%s; the held copy stands'
                % (upstream_name(), status, ' with an incomplete response (bad framing or over the cap)' if body is None else ' without a manifest'), force=True)
            return
        if not body:
            log('manifest revalidate: %s answered %s without a manifest; the held copy stands' % (upstream_name(), status), force=True)
            return
        fresh = manifest_doc(body)
        if manifest_launch(fresh) is None:
            log('manifest revalidate: %s answered %s without a manifest; the held copy stands' % (upstream_name(), status), force=True)
            return
        fresh_project = manifest_project(fresh)
        with MAN_LOCK:
            cur = MANIFESTS.get(rec['key'])
            project_changed = cur is not None and cur['project'] != fresh_project
        if project_changed:
            drop_all('Metro now answers a different project or configuration at %s (%s)'
                     % (upstream_name(), json.dumps(fresh_project)[:240]))
            return
        man = manifest_admissible(rec['headers'], head, body)
        outcome = None
        with MAN_LOCK:
            cur = MANIFESTS.get(rec['key'])
            if cur is None:
                return
            others = sum(len(r['body']) for k, r in MANIFESTS.items() if k != rec['key'])
            if len(body) > MANIFEST_MAX_BODY or others + len(body) > MANIFEST_MAX_BYTES:
                MANIFESTS.pop(rec['key'], None)
                FETCHING.pop(rec['key'], None)
                outcome = 'over-budget'
            elif man is None:
                outcome = 'not-admitted'      # the held copy stands
            else:
                cur.update(head=head, body=body, at=time.time(), project=fresh_project)
                outcome = 'refreshed'
        if outcome == 'over-budget':
            event('warn', 'the refreshed manifest at %s is over the hold budget (%d bytes); the variant was dropped and ready reset'
                  % (upstream_name(), len(body)))
            with log_lock:
                was_ready = READY.get('state') == 'ready'
            if was_ready:
                ready_write('waiting', 'the refreshed manifest was over the hold budget; the next request asks Metro again')
            return
        if outcome == 'not-admitted':
            log('manifest revalidate: %s answered a manifest the hold does not admit; the held copy stands' % upstream_name(), force=True)
            return
        changed = body != rec['body']
        if changed:
            event('info', 'the held manifest was refreshed at %s: Metro answers it differently now (same project)' % upstream_name())
        log('manifest revalidated %s changed=%d' % (rec['path'].decode('latin-1'), changed), force=True)
        ready_publish_if_held()
    threading.Thread(target=run, daemon=True).start()


def kick_manifest_fetch(path, headers):
    """no copy for this request: fetch it with the device's own headers (the front's long deadline), so the launcher's
    next try and the one-call loop's ready state have it. The device's own request is relayed meanwhile, as before; a
    signed or credentialed request is not fetched ahead of itself."""
    if not manifest_holdable(headers):
        return
    key = manifest_key(path, headers)
    now = time.time()
    with MAN_LOCK:
        if key in MANIFESTS or now - FETCHING.get(key, 0) < 5:
            return
        FETCHING[key] = now

    def run():
        try:
            pairs = [(k, v) for k, v in headers.items() if k not in HOP and k != b'accept-encoding']
            pairs.append((b'accept-encoding', b'identity'))
            status, head, body = upstream_get(path, pairs, MANIFEST_FETCH_S, host=headers.get(b'host'),
                                              max_bytes=MANIFEST_MAX_BODY + (1 << 16))
            rec = store_manifest(path, headers, head, body) if (status == 200 and body is not None) else None
            if rec is not None:
                log('manifest fetched ahead for %s (%d bytes)' % (path.decode('latin-1'), len(body)), force=True)
            else:
                log('manifest fetch for %s: %s answered %s (nothing held)' % (path.decode('latin-1'), upstream_name(),
                    '%s with an incomplete response' % status if body is None and status == 200 else status), force=True)
        except OSError as e:
            log('manifest fetch for %s: %s did not answer (%s)' % (path.decode('latin-1'), upstream_name(), e.strerror or e), force=True)
    threading.Thread(target=run, daemon=True).start()


def manifest_serve(conn, first, headers):
    """the device's manifest request with a held copy: answer at once, revalidate behind it -> True when served.
    r27 method rule: entries are complete GET representations; a GET gets the stored body, a HEAD the SAME headers with
    the body omitted (the standard rule - a HEAD may be answered from a GET entry; no HEAD response is ever held)."""
    path = first.split(b' ')[1] if first.count(b' ') >= 2 else b'/'
    rec = find_manifest(path, headers)
    if rec is None:
        return False
    body, head = manifest_headers_out(rec)
    try:
        conn.sendall(head if first.startswith(b'HEAD') else head + body)
        conn.shutdown(socket.SHUT_WR)
    except OSError:
        pass
    now, due = time.time(), False
    with MAN_LOCK:
        due = now - REVALIDATING.get(rec['key'], 0) >= MANIFEST_REVALIDATE_S
        if due:
            REVALIDATING[rec['key']] = now
    if due:
        revalidate_manifest(rec)
    event('info', 'the app got the held manifest for %s at once (fetched %d s ago; Metro revalidated behind it)'
          % (upstream_name(), int(now - rec['at'])))
    return True


def manifest_wait_fallback(conn, up, first, headers):
    """lab 5 r19 (MEASURED DJ trace): expo-dev-launcher gives each request about 10 s. If Metro has not STARTED answering
    this request after MANIFEST_WAIT_S and a copy that fits its selectors is held, the app gets it now instead of giving
    up; not for a request that asks for a signature, and only inside the staleness window. r27: the same method rule as
    manifest_serve (GET body, HEAD headers only)."""
    if b'expo-expect-signature' in headers or first.split(b' ')[0] not in (b'GET', b'HEAD'):
        return False
    import select
    if select.select([up], [], [], MANIFEST_WAIT_S)[0]:
        return False
    path = first.split(b' ')[1] if first.count(b' ') >= 2 else b'/'
    rec = find_manifest(path, headers)
    if rec is None:
        return False
    body, head = manifest_headers_out(rec)
    try:
        conn.sendall(head if first.startswith(b'HEAD') else head + body)
        conn.shutdown(socket.SHUT_WR)
    except OSError:
        pass
    up.close()
    event('warn', 'Metro at %s had not answered the app manifest after %d s (the dev launcher gives up at about 10 s): the app got '
                  'the held copy fetched %d s ago. A manifest this slow usually means Metro is busy building a bundle'
          % (upstream_name(), MANIFEST_WAIT_S, int(time.time() - rec['at'])))
    return True


def manifests_public():
    with MAN_LOCK:
        return [{'path': r['path'].decode('latin-1'), 'at': round(r['at'], 3), 'age_s': round(time.time() - r['at'], 1),
                 'bytes': len(r['body']), 'project': r['project']} for r in MANIFESTS.values()]


def http_status(head):
    try:
        return int(head.split(b'\r\n', 1)[0].split(b' ')[1])
    except (IndexError, ValueError):
        return None


def prewarm_write(rec):
    if PREWARM_FILE:
        try:
            with open(PREWARM_FILE + '.tmp', 'w', opener=private_file) as f:
                f.write(json.dumps(rec) + '\n')
            os.rename(PREWARM_FILE + '.tmp', PREWARM_FILE)
        except OSError:
            pass
    with log_lock:
        APP['prewarm'] = dict(rec)


def ready_write(state, detail, **kw):
    """lab 5 r24: the front's ready signal. `ready` means the manifest is held (a request is answered at once) OR the
    upstream answered something that needs no holding (a bare packager); `waiting` and `failed` say what and why, and
    the one-call loop / frostline dev flow wait on it (bounded) before opening the launcher."""
    if REFUSED:
        return                       # r27 read fix (A1): a refused start keeps ready failed; nothing later may overwrite it
                                     # (a prime failure used to replace the refusal's reason - #906)
    rec = {'state': state, 'detail': detail, 'upstream': upstream_name(), 'at': round(time.time(), 3)}
    rec.update(kw)
    with log_lock:
        READY.update(rec)
    if READY_FILE:
        try:
            with open(READY_FILE + '.tmp', 'w', opener=private_file) as f:
                f.write(json.dumps(READY) + '\n')
            os.rename(READY_FILE + '.tmp', READY_FILE)
        except OSError:
            pass
    log('ready %s %s' % (state, json.dumps(rec)), force=True)


def _port_listeners(port, states=('0A',)):
    """r27 read fix (A2): who LISTENs on a TCP port on this box, best effort and bounded - the LISTEN rows of
    /proc/net/tcp{,6} for that port, then a /proc scan for the sockets' owning pid/comm. Used only on the failing path
    so the message can name the port, whether the holder is on the wildcard address, and what holds it."""
    inodes, wildcard = set(), False
    for name in ('/proc/net/tcp', '/proc/net/tcp6'):
        try:
            rows = open(name).read().splitlines()[1:]
        except OSError:
            continue
        for row in rows:
            f = row.split()
            if len(f) < 10 or f[3] not in states:
                continue
            addr, _, port_hex = f[1].partition(':')
            try:
                if int(port_hex, 16) != port:
                    continue
            except ValueError:
                continue
            inodes.add(f[9])
            if set(addr) == {'0'}:
                wildcard = True
    owners = []
    if inodes:
        for pid in os.listdir('/proc'):
            if not pid.isdigit():
                continue
            try:
                fds = os.listdir('/proc/%s/fd' % pid)
            except OSError:
                continue
            for fd in fds:
                try:
                    target = os.readlink('/proc/%s/fd/%s' % (pid, fd))
                except OSError:
                    continue
                if target.startswith('socket:[') and target[8:-1] in inodes:
                    try:
                        comm = open('/proc/%s/comm' % pid).read().strip()
                    except OSError:
                        comm = '?'
                    owners.append((int(pid), comm))
                    break
    return wildcard, owners


def health_loop():
    """lab 5 r24: a Metro that stops answering may come back as a different process (another project, another runtime).
    A check that does not answer - confirmed once, so a single busy blip does not drop the hold - drops every held copy,
    whether or not an earlier check saw Metro answering (a front whose first check already finds Metro gone must not
    keep the dead instance's manifest). The next request relays and re-primes through the fetch/store paths. r27: every
    tick also prunes copies past the staleness window, so `ready` never outlives the last servable copy."""
    last = None
    while True:
        time.sleep(FRONT_HEALTH_S)
        prune_manifests()
        try:
            ok = check_upstream().get('answering', False)
        except Exception:   # noqa: BLE001
            ok = False
        with MAN_LOCK:
            held = len(MANIFESTS)
        if not ok and held:
            time.sleep(1)      # confirm: one refused/timed-out check can be a busy blip
            try:
                again = check_upstream().get('answering', False)
            except Exception:   # noqa: BLE001
                again = False
            if not again:
                drop_all('Metro at %s stopped answering (a restarted Metro may serve a different project)' % upstream_name())
        last = ok


def upstream_get(path, headers, timeout, on_data=None, host=None, max_bytes=None):
    """GET path from the upstream: (status code, head bytes, body bytes or None when on_data took it). `host` is the Host
    header to send (the manifest fetches send the address the device itself will dial, so their keys match); a `host`
    pair in `headers` never doubles it. r27: a buffered body is only returned when its framing is COMPLETE - an
    over-`max_bytes` read, a chunked stream that ended without its terminator or with trailing bytes, and a body shorter
    or longer than its declared Content-Length all come back as None (never admissible for the hold), while the relay
    path (on_data) is untouched."""
    up = upstream_connect(timeout=timeout)
    try:
        pairs = [(k, v) for k, v in headers if k != b'host']
        up.sendall(b'GET ' + path + b' HTTP/1.1\r\nHost: ' + (host if isinstance(host, bytes) else (host or upstream_name()).encode()) + b'\r\n'
                   + b''.join(b'%s: %s\r\n' % kv for kv in pairs) + b'Connection: close\r\n\r\n')
        got = b''
        while b'\r\n\r\n' not in got and len(got) < 262144:
            chunk = up.recv(1 << 20)
            if not chunk:
                break
            got += chunk
        head, _, body = got.partition(b'\r\n\r\n')
        parts = [body]
        if on_data:
            on_data(body)
        while True:
            chunk = up.recv(1 << 20)
            if not chunk:
                break
            if on_data:
                on_data(chunk)
            else:
                parts.append(chunk)
                if max_bytes is not None and sum(len(p) for p in parts) > max_bytes:
                    return http_status(head), head, None
        if on_data:
            return http_status(head), head, None
        body = b''.join(parts)
        hl = head.lower()
        if b'transfer-encoding:' in hl and b'chunked' in hl.split(b'transfer-encoding:', 1)[1].split(b'\r\n', 1)[0]:
            plain = dechunk(body)
            if plain is None:
                return http_status(head), head, None
            body = plain
        else:
            declared = None
            for l in head.split(b'\r\n')[1:]:
                if l.lower().startswith(b'content-length:'):
                    try:
                        declared = int(l.split(b':', 1)[1].strip())
                    except ValueError:
                        declared = None
                    break
            if declared is not None and len(body) != declared:
                return http_status(head), head, None
        return http_status(head), head, body
    finally:
        up.close()


MANIFEST_REQUEST = (b'/', {b'expo-platform': b'ios', b'accept': b'application/expo+json,application/json', b'accept-encoding': b'identity'})


def manifest_start():
    """lab 5 r24 (root brief item 2; build stream FROM-build-metro-manifest-stall): fetch the manifest itself, with the
    front's own long deadline, hold it for the device's requests and mark ready. Then (lab 5 r19, when this front serves
    an app with its own Metro) request the manifest's exact launchAsset url once so the first device bundle request is
    warm. Never fails a launch."""
    t0 = time.time()
    rec = {'state': 'manifest', 'upstream': upstream_name(), 'started': round(t0, 3), 'seconds': 0.0}
    prewarm_write(rec)

    def finish(state, **kw):
        rec.update(state=state, seconds=round(time.time() - t0, 1), **kw)
        prewarm_write(rec)
        log('prewarm %s' % json.dumps(rec), force=True)

    path, hdrs = MANIFEST_REQUEST
    host = b'%s:%d' % (PUBLIC_HOST.encode(), UPSTREAM)     # the address the device itself dials: part of the request key
    try:
        status, head, body = upstream_get(path, sorted(hdrs.items()), MANIFEST_FETCH_S, host=host,
                                          max_bytes=MANIFEST_MAX_BODY + (1 << 16))
    except OSError as e:
        why = 'nothing answers at %s (%s)' % (upstream_name(), e.strerror or e)
        ready_write('failed', why)
        return finish('failed', error=why)
    if body is None:
        why = '%s answered the manifest with an incomplete response (bad framing or over the cap)' % upstream_name()
        ready_write('failed', why)
        return finish('failed', error=why)
    man = manifest_doc(body)
    url = manifest_launch(man)
    held = store_manifest(path, {**hdrs, b'host': host}, head, body) if (status == 200 and url) else None
    if status == 200 and url and held is not None:
        rec['manifest_seconds'] = round(time.time() - t0, 1)
        ready_write('ready', 'the manifest is held (%d bytes; launchAsset %s)' % (len(body), url[:120]), manifest_status=status)
    elif status == 200 and url:
        # a manifest we did NOT hold (over the budget): it passes through untouched; ready must not promise a copy
        # (review 17: ready is only for a currently servable entry)
        ready_write('pass', 'the manifest is not held (the hold budget): it passes through untouched; the launcher talks to %s directly'
                    % upstream_name(), manifest_status=status)
    elif status == 200 and man is not None:
        # a 200 whose body parses but is not a manifest with a launchAsset: a bare React Native packager (verified), or
        # something else JSON. Nothing is held, and `ready` says which (review 16/17: ready only for a parsed manifest).
        ready_write('plain', '%s answered 200 but not a manifest with a launchAsset (a bare React Native packager, or not Metro): nothing is held'
                    % upstream_name(), manifest_status=status)
        return finish('skipped', manifest_status=status,
                      reason='%s did not answer an Expo manifest with a launchAsset (a bare React Native packager, or not Metro): '
                             'nothing to prewarm, the app builds its bundle on first request' % upstream_name())
    else:
        ready_write('failed', '%s answered %s%s for the manifest' % (upstream_name(), status,
                    '' if status != 200 else ' with a body that is not a manifest'), manifest_status=status)
    if status != 200 or not url:
        return finish('skipped', manifest_status=status,
                      reason='%s answered %s for the manifest: nothing to prewarm' % (upstream_name(), status))
    if not PREWARM_FILE:   # the lab fixture route runs its own bundle precheck; the manifest hold above applies to it too
        return finish('done', bytes=0, status=200, note='manifest held; the bundle prewarm is off for this route')
    path = '/' + url.split('://', 1)[1].split('/', 1)[-1] if '/' in url.split('://', 1)[1] else '/'
    query = path.partition('?')[2]
    rec.update(state='bundling', url=url, path=path[:400],
               variant={k: v for k, _, v in (kv.partition('=') for kv in query.split('&')) if k.startswith(('transform.', 'unstable_', 'dev', 'minify', 'lazy'))})
    prewarm_write(rec)
    st = {'bytes': 0, 'tail': b'', 'inner': None, 'last': 0.0}

    def on_data(chunk):
        if time.time() - t0 > PREWARM_S:
            raise socket.timeout()
        st['bytes'] += len(chunk)
        st['tail'] = (st['tail'] + chunk)[-8192:]
        if st['inner'] is None:
            i = chunk.find(b'X-Http-Status: ')
            if i >= 0:
                try:
                    st['inner'] = int(chunk[i + 15:i + 18])
                except ValueError:
                    pass
            j = chunk.rfind(b'{"done":')
            if j >= 0:
                try:
                    d = json.loads(chunk[j:chunk.index(b'}', j) + 1])
                    rec.update(modules_done=d.get('done'), modules_total=d.get('total'))
                except ValueError:
                    pass
        now = time.time()
        if now - st['last'] >= 0.5:
            st['last'] = now
            rec.update(seconds=round(now - t0, 1), bytes=st['bytes'])
            prewarm_write(rec)

    try:
        status, head, _ = upstream_get(path.encode('latin-1'), [(b'Accept', b'multipart/mixed')], PREWARM_S, on_data)
    except socket.timeout:
        return finish('timeout', bytes=st['bytes'], error='Metro had not finished the bundle after %d s; the app waits for it itself' % PREWARM_S)
    except OSError as e:
        return finish('failed', bytes=st['bytes'], error='%s while Metro built the bundle' % (e.strerror or e))
    code = st['inner'] if st['inner'] is not None else status
    if code == 200:
        return finish('done', bytes=st['bytes'], status=200)
    finish('failed', bytes=st['bytes'], status=code, error='Metro answered %s for the bundle: %s' % (code, metro_error_text(st['tail'])))
    event('error', 'Metro at %s cannot build the bundle the app will ask for: %s' % (upstream_name(), rec['error']))


def upstream_name():
    return '%s:%d' % (UPSTREAM_HOST, UPSTREAM)


def note_upstream(ok, error=None):
    with log_lock:
        UPSTREAM_STATE.update(answering=ok, error=error, at=round(time.time(), 1))
        if not ok:
            STATS['upstream_refused'] += 1


def upstream_connect(timeout=600):
    try:
        up = socket.create_connection((UPSTREAM_HOST, UPSTREAM), timeout=10)
    except OSError as e:
        note_upstream(False, e.strerror or str(e))
        raise
    up.settimeout(timeout)
    note_upstream(True)
    return up


def check_upstream():
    """is Metro there now: {'upstream', 'answering', 'error', 'status'} from one GET /status"""
    out = {'upstream': upstream_name(), 'answering': False, 'error': None, 'status': None}
    try:
        up = upstream_connect(timeout=5)
    except OSError as e:
        out['error'] = 'nothing answers at %s (%s)' % (upstream_name(), e.strerror or e)
        return out
    try:
        up.sendall(b'GET /status HTTP/1.1\r\nHost: %s\r\nConnection: close\r\n\r\n' % upstream_name().encode())
        data = b''
        while len(data) < 4096:
            chunk = up.recv(4096)
            if not chunk:
                break
            data += chunk
        out['status'] = data.split(b'\r\n', 1)[0].decode('latin-1')[:80]
        out['answering'] = data.startswith(b'HTTP/')
        out['packager'] = b'packager-status:running' in data
        if not out['answering']:
            out['error'] = '%s accepted the connection but did not answer HTTP' % upstream_name()
    except OSError as e:
        out['error'] = '%s did not answer (%s)' % (upstream_name(), e.strerror or e)
    finally:
        up.close()
    return out


def dechunk(body):
    """the payload of a COMPLETE chunked body, or None when the framing is not: every chunk's data is followed by its
    CRLF, the terminating zero chunk is followed by the trailer section's blank line (trailers are consumed and not
    replayed), and nothing is left over. r27: the old decoder skipped delimiters without checking them, stopped at the
    zero size without consuming trailers, and silently returned a prefix of a truncated stream - none of that is
    admissible for the hold."""
    out, off = [], 0
    while True:
        end = body.find(b'\r\n', off)
        if end < 0:
            return None
        field = body[off:end].split(b';')[0].strip()
        try:
            size = int(field, 16)
        except ValueError:
            return None
        if size < 0:
            return None
        off = end + 2
        if size == 0:
            while True:                       # the trailer section: header lines, then the blank line that ends it
                end = body.find(b'\r\n', off)
                if end < 0:
                    return None
                if end == off:
                    return b''.join(out) if body[end + 2:] == b'' else None
                off = end + 2
        if off + size + 2 > len(body) or body[off + size:off + size + 2] != b'\r\n':
            return None
        out.append(body[off:off + size])
        off += size + 2


def request_head(head):
    """the request as sent upstream: the same lines, with Connection: close (Metro then ends the answer by closing, so
    nothing waits for its keep-alive)"""
    lines = [l for l in head.split(b'\r\n') if not l.lower().startswith((b'connection:', b'keep-alive:', b'proxy-connection:'))]
    return b'\r\n'.join(lines + [b'Connection: close']) + b'\r\n\r\n'


def ws_relay(conn, head, rest, first):
    """carry a WebSocket to the upstream when it takes the upgrade; False when it does not (then the stub answers)"""
    try:
        up = upstream_connect()
    except OSError:
        return False
    try:
        up.sendall(head + b'\r\n\r\n' + rest)
        up.settimeout(10)
        rhead, body = read_head(up)
        if rhead is None or not rhead.split(b'\r\n')[0].split(b' ')[1:2] == [b'101']:
            up.close()
            return False
        up.settimeout(None)
    except (OSError, IndexError):
        up.close()
        return False
    path = first.split(b' ')[1] if first.count(b' ') >= 2 else b''
    is_message = path.startswith(b'/message')
    with log_lock:
        STATS['ws_relayed'] += 1
        RELAYED['message'] += 1 if is_message else 0
    counter = [0, 0]
    try:
        # A client can request a reload as soon as it receives the upgrade.
        try:
            conn.sendall(rhead + b'\r\n\r\n' + body)
        except OSError:
            return False
        t = threading.Thread(target=relay, args=(conn, up, counter, 0), daemon=True)
        t.start()
        relay(up, conn, counter, 1)
        t.join(5)
    finally:
        up.close()
        with log_lock:
            RELAYED['message'] -= 1 if is_message else 0
    log('ws relayed %s up=%d down=%d' % (first.decode('latin-1')[:120], counter[0], counter[1]))
    return True


def upstream_reload():
    """a real Metro reloads its own clients: POST /reload"""
    try:
        up = upstream_connect(timeout=10)
        up.sendall(b'POST /reload HTTP/1.1\r\nHost: %s\r\nContent-Length: 0\r\nConnection: close\r\n\r\n' % upstream_name().encode())
        ok = up.recv(64).split(b' ')[1:2] == [b'200']
        up.close()
        return ok
    except OSError:
        return False


def refuse_502(conn, why):
    body = ('Frostline Metro front: %s. Start Metro there (npx expo start --dev-client --port %d), or launch with the address '
            'Metro really listens on: frostline up APP --metro-url HOST:PORT\n' % (why, UPSTREAM)).encode()
    try:
        conn.sendall(b'HTTP/1.1 502 Bad Gateway\r\nContent-Type: text/plain; charset=utf-8\r\nConnection: close\r\nContent-Length: %d\r\n\r\n'
                     % len(body) + body)
    except OSError:
        pass


def handle(conn):
    first = b'?'
    track = None
    try:
        head, rest = read_head(conn)
        if head is None:
            log('drop no-request bytes=%d' % len(rest))
            return
        lines = head.split(b'\r\n')
        first = lines[0]
        headers = {}
        for l in lines[1:]:
            k, _, v = l.partition(b':')
            headers[k.strip().lower()] = v.strip()
        if b'websocket' in headers.get(b'upgrade', b'').lower():
            with log_lock:
                STATS['ws_open'] += 1; STATS['ws_active'] += 1
            log('ws open %s' % first.decode('latin-1')[:200])
            try:
                if ws_relay(conn, head, rest, first):
                    return
                frames = websocket(conn, first, headers, rest)
            finally:
                with log_lock:
                    STATS['ws_active'] -= 1
            with log_lock:
                STATS['ws_frames'] += frames
            log('ws close %s frames=%d' % (first.decode('latin-1')[:120], frames))
            return
        path = first.split(b' ')[1] if first.count(b' ') >= 2 else b''
        if path in (b'/__frostline/reload', b'/__frostline/reload?rn=1'):
            sent, held = reload_all(not path.endswith(b'rn=1'))
            with log_lock:
                relayed = RELAYED['message']
            if relayed and upstream_reload():      # sockets carried to a real Metro: it sends the reload itself
                sent, held = sent + relayed, held + relayed
            body = json.dumps({'reload_sent': sent, 'message_sockets': held}).encode()
            conn.sendall(b'HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nConnection: close\r\nContent-Length: %d\r\n\r\n'
                         % len(body) + body)
            log('reload sent=%d held=%d' % (sent, held), force=True)
            return
        if path == b'/__frostline/ready':
            with log_lock:
                ready = dict(READY)
            ready['manifests'] = manifests_public()
            ready['prewarm'] = (APP.get('prewarm') or None)
            body = json.dumps(ready).encode()
            conn.sendall(b'HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nConnection: close\r\nContent-Length: %d\r\n\r\n'
                         % len(body) + body)
            return
        if path in (b'/__frostline/upstream', b'/__frostline/app'):
            body = json.dumps(dict(check_upstream(), app=app_state()) if path.endswith(b'upstream') else app_state()).encode()
            conn.sendall(b'HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nConnection: close\r\nContent-Length: %d\r\n\r\n'
                         % len(body) + body)
            return
        log('http-start %s' % first.decode('latin-1')[:200])
        if b'.bundle' in path or path.split(b'?')[0] == b'/':   # lab 5 r19: the app's manifest and bundle requests are remembered
            track = Track('bundle' if b'.bundle' in path else 'manifest', path)
        if track and track.kind == 'manifest' and first.split(b' ')[0] in (b'GET', b'HEAD') and manifest_serve(conn, first, headers):
            track.end('loaded', status=200, from_manifest_copy=True)   # lab 5 r24: held copy, answered at once
            return
        try:
            up = upstream_connect()
        except OSError as e:
            why = 'nothing answers at %s (%s)' % (upstream_name(), e.strerror or e)
            if track:
                track.end('failed', error=why)
            refuse_502(conn, why)
            raise
        up.sendall(request_head(head) + rest)
        if track and track.kind == 'manifest' and first.split(b' ')[0] in (b'GET', b'HEAD'):
            # r27: only GET/HEAD may trigger a fetch-ahead (the fetch itself is a GET; a later HEAD may read it)
            kick_manifest_fetch(path, headers)
            if manifest_wait_fallback(conn, up, first, headers):
                track.end('loaded', status=200, from_manifest_copy=True)
                return
        counter = [len(head) + 4 + len(rest), 0, None]
        t = threading.Thread(target=relay, args=(conn, up, counter, 0), daemon=True)
        t.start()
        chunks, got = [], b''
        while b'\r\n\r\n' not in got and len(got) < 262144:   # the answer's head first: it decides relay-as-it-arrives or hold
            chunk = up.recv(1 << 20)
            if not chunk:
                break
            chunks.append(chunk)
            got += chunk
        h0 = got.partition(b'\r\n\r\n')[0].lower()
        chunked = b'transfer-encoding:' in h0 and b'chunked' in h0.split(b'transfer-encoding:', 1)[1].split(b'\r\n', 1)[0]
        js = b'javascript' in h0 or b'.bundle' in path or b'.map' in path
        if chunked and js and b'\r\n\r\n' in got:
            # lab 5 r18: a real Metro's bundle (and its multipart progress): relayed as it arrives, byte for byte
            sent, inner, tail, gone = 0, None, b'', None
            try:
                while True:
                    if got:
                        if track and inner is None:
                            i = got.find(b'X-Http-Status: ')   # a multipart answer: the status of the bundle part
                            if i >= 0 and got[i + 15:i + 18].isdigit():
                                inner = int(got[i + 15:i + 18])
                        if track:
                            tail = (tail + got)[-8192:]
                        try:
                            conn.sendall(got)
                        except OSError as e:
                            gone = e
                            raise
                        sent += len(got)
                    got = up.recv(1 << 20)
                    if not got:
                        break
            finally:
                up.close()
                if track:
                    code = inner if inner is not None else http_status(h0)
                    if gone is not None or (counter[2] and time.time() - counter[2] > 0.5):
                        track.end('failed', bytes=sent, closed_by_app=True,
                                  error='the app closed the download after %.1f s, before Metro had finished it (%d bytes sent)'
                                        % ((counter[2] or time.time()) - track.t0, sent))
                    elif code == 200:
                        track.end('loaded', bytes=sent, status=200)
                    else:
                        track.end('failed', bytes=sent, status=code, error='Metro answered %s: %s' % (code, metro_error_text(tail)))
            try:
                conn.shutdown(socket.SHUT_WR)
            except OSError:
                pass
            t.join(5)
            with log_lock:
                STATS['http'] += 1; STATS['passthrough_js'] += 1; STATS['streamed'] += 1
            log('http-upstream %s bytes=%d' % (first.decode('latin-1')[:120], sent))
            log('http %s up=%d down=%d streamed' % (first.decode('latin-1')[:200], counter[0], sent))
            return
        while True:
            chunk = up.recv(1 << 20)
            if not chunk:
                break
            chunks.append(chunk)
        resp = b''.join(chunks)
        del chunks, got
        rhead, sep, body = resp.partition(b'\r\n\r\n')
        framing_complete = True
        if sep and chunked:
            plain = dechunk(body)
            if plain is None:
                framing_complete = False      # r27: an incomplete chunked answer is served as received but never held
            else:
                body = plain
                rhead = b'\r\n'.join([l for l in rhead.split(b'\r\n') if not l.lower().startswith((b'transfer-encoding:', b'content-length:'))]
                                     + [b'Content-Length: %d' % len(body)])
                resp = rhead + b'\r\n\r\n' + body
        elif sep:
            declared = None
            for l in rhead.split(b'\r\n')[1:]:
                if l.lower().startswith(b'content-length:'):
                    try:
                        declared = int(l.split(b':', 1)[1].strip())
                    except ValueError:
                        declared = None
                    break
            if declared is not None and len(body) != declared:
                framing_complete = False      # a body shorter/longer than its Content-Length is truncated: never held
        if (track and track.kind == 'manifest' and framing_complete and sep and http_status(rhead) == 200 and body
                and first.split(b' ')[0] == b'GET'):
            store_manifest(path, headers, rhead, body)   # r27: hold the exact bytes of a COMPLETE GET answer only
        note = ''
        if sep:
            hl = rhead.split(b'\r\n')
            ctype = b''.join(l.split(b':', 1)[1].strip().lower() for l in hl[1:] if l.lower().startswith(b'content-type:'))
            passthrough = b'javascript' in ctype or b'.bundle' in path or b'.map' in path
            if passthrough:
                with log_lock:
                    STATS['passthrough_js'] += 1
                accepts = b'gzip' in headers.get(b'accept-encoding', b'').lower()
                encoded = any(l.lower().startswith(b'content-encoding:') for l in hl[1:])
                if GZIP and accepts and not encoded and b'.bundle' in path and hl[0].split(b' ')[1:2] == [b'200']:
                    data, digest = gzip_body(body)
                    if data is not None:
                        hl = [l for l in hl if not l.lower().startswith(b'content-length:')] + \
                             [b'Content-Encoding: gzip', b'Content-Length: %d' % len(data)]
                        resp = b'\r\n'.join(hl) + b'\r\n\r\n' + data
                        note = ' gzip sha=%s raw=%d gz=%d' % (digest[:16], len(body), len(data))
                        with log_lock:
                            STATS['gzip_sent'] += 1
                    else:
                        note = ' gzip-skipped sha=%s' % digest[:16]
        log('http-upstream %s bytes=%d' % (first.decode('latin-1')[:120], len(resp)))
        if track:
            code = http_status(rhead)
            if code != 200:
                track.end('failed', status=code, error=('Metro answered %s: %s' % (code, metro_error_text(body))) if sep
                          else '%s closed the connection without an answer' % upstream_name())
            elif counter[2] and time.time() - counter[2] > 0.5:
                track.end('failed', closed_by_app=True, error='the app closed the request after %.1f s, before Metro had answered'
                                                                 % (counter[2] - track.t0))
        conn.sendall(resp)
        if b'.bundle' in path and b'role=' not in path and sep and body and rhead.split(b' ', 2)[1:2] == [b'200']:
            log('bundle-ok bytes=%d' % len(body))
        counter[1] = len(resp)
        if track:
            track.end('loaded', bytes=len(resp), status=200)
        try:
            conn.shutdown(socket.SHUT_WR)
        except OSError:
            pass
        t.join(5)
        up.close()
        with log_lock:
            STATS['http'] += 1
        log('http %s up=%d down=%d%s' % (first.decode('latin-1')[:200], counter[0], counter[1], note))
    except OSError as e:
        with log_lock:
            STATS['errors'] += 1
        log('error %s %s' % (first.decode('latin-1')[:120], e))
        if track:
            track.end('failed', closed_by_app=True, error='the connection to the app ended first (%s)' % (e.strerror or e))
    finally:
        if track:
            track.end('failed', error='the request ended without an answer')
        conn.close()


def accept_loop(s):
    """serve one listener until the process ends. The management socket keeps the deadline in main(); a device-facing
    listener lives exactly as long as the front (its teardown is the front's own death - the runner kills the process)."""
    s.settimeout(1.0)
    while True:
        try:
            c, _ = s.accept()
        except socket.timeout:
            continue
        except OSError:
            return
        threading.Thread(target=serve, args=(c,), daemon=True).start()


def main():
    global LISTEN, PUBLIC_HOST, REFUSED, DEVICE_UNIT
    try:   # before any bind: a device-facing address that is not loopback never listens
        want_device = device_hosts(os.environ.get('FRONT_DEVICE_HOSTS'))
    except ValueError as e:
        log(str(e), force=True)
        sys.exit(8)
    DEVICE_UNIT = os.environ.get('FROSTLINE_LAUNCH_UNIT') or ''
    if DEVICE_UNIT and not DEVICE_UNIT_RE.fullmatch(DEVICE_UNIT):
        log('FROSTLINE_LAUNCH_UNIT is not a launch unit name: %r' % DEVICE_UNIT, force=True)
        sys.exit(8)
    first, _, last = LISTEN_SPEC.partition('-')
    ports = range(int(first), int(last or first) + 1)
    assert 1024 < ports[0] and ports[-1] < 65536 and len(ports) <= 64 and UPSTREAM not in ports, LISTEN_SPEC
    srv = None
    for port in ports:   # lab 4 L4-0099: bind, then use. SO_REUSEADDR never lets a second listener share a port.
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            s.bind(('127.0.0.1', port))
            s.listen(128)
        except OSError:
            s.close()
            continue
        srv, LISTEN = s, port
        break
    if srv is None:
        log('no free port in %s' % LISTEN_SPEC, force=True)
        sys.exit(8)
    # r27 (root's decision, the no-rewrite design): the device-facing port equals Metro's port. FRONT_DEVICE_HOSTS names
    # the loopback aliases the front may face the device on; the first free one is bound AT THE UPSTREAM PORT (a
    # different address than Metro's, so the assert above stays valid for the management socket, and no firewall rule is
    # needed). The chosen host becomes the public host: the prime sends HOST:UPSTREAM, the device dials the same
    # authority, and Metro's URLs (its host header plus its own port) already name it. FRONT_DEVICE_FILE carries the
    # chosen HOST:UPSTREAM back to the runner.
    device_srvs = []
    # r27 read fix (A1): a front told to face the device through an authority whose port is not Metro's cannot
    # hold-match - the prime's Host is PUBLIC_HOST:UPSTREAM while the device dials PUBLIC_HOST:<its forward port>, so
    # the key never matches and the hold is silent. The laptop one-call loop (`frostline net forward` / `rn up`,
    # #791) maps fport -> fport today; on the integration patch it maps device port = Metro's port and declares it as
    # FRONT_DEVICE_PORT (the port the device really dials). Refuse exactly when the declared/inferred device port is
    # not Metro's port; a later prime must not clear the refusal (REFUSED).
    declared = os.environ.get('FRONT_DEVICE_PORT')
    if declared is not None:
        mismatch = declared != str(UPSTREAM)
    else:
        mismatch = bool(os.environ.get('FRONT_PUBLIC_HOST')) and not want_device and LISTEN != UPSTREAM
    if mismatch:
        ready_write('failed', 'the device-facing port must equal Metro\'s port: this front listens on %d while Metro '
                    'is at %s (device-facing port declared as %s) and no FRONT_DEVICE_HOSTS alias was given, so the '
                    'device\'s requests can never match the prime\'s Host - the laptop one-call loop must add its '
                    'forward as device port = Metro\'s port and declare it as FRONT_DEVICE_PORT=Metro\'s port'
                    % (LISTEN, upstream_name(), declared if declared is not None else 'not declared'),
                    device_facing=False)
        REFUSED = True   # after the refusal's own write: nothing later (a prime `failed` included) may replace it
    if want_device:
        last_err = None
        for host in want_device:
            s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                s.bind((host, UPSTREAM))
                s.listen(128)
            except OSError as e:
                last_err = e
                s.close()
                continue
            device_srvs.append(s)
            PUBLIC_HOST = host
            break
        if not device_srvs:
            # r27 read fix (A2): say the specific reason, not a generic one, and what to do. A wildcard listener at
            # the upstream port blocks every loopback alias (an EADDRINUSE on a listening socket ignores SO_REUSEADDR).
            wildcard, owners = _port_listeners(UPSTREAM)
            who = (' (held by pid %d %s)' % owners[0]) if owners else ''
            errdesc = 'no bind error' if last_err is None else ('%s (errno %d %s)' % (
                last_err.strerror or last_err, last_err.errno or 0, errno.errorcode.get(last_err.errno, '?')))
            if wildcard:
                msg = ('something is listening on ALL interfaces at port %d%s: a wildcard listener makes every '
                       'loopback alias bind fail - start Metro bound to localhost (--host localhost or 127.0.0.1), '
                       'or pick another Metro port and pass it with --metro-url (last bind: %s)'
                       % (UPSTREAM, who, errdesc))
            else:
                msg = ('every device-facing address of %r failed to bind at the upstream port %d%s; another launch '
                       'of the same Metro may hold the aliases (frostline device list / frostline down), or set '
                       'FRONT_DEVICE_HOSTS to a free alias and retry (last bind: %s)'
                       % (want_device, UPSTREAM, who, errdesc))
            log(msg, force=True)
            sys.exit(8)
        if os.environ.get('FRONT_PUBLIC_HOST') and os.environ['FRONT_PUBLIC_HOST'] != PUBLIC_HOST:
            log('the device-facing host %s takes the public host over FRONT_PUBLIC_HOST=%s'
                % (PUBLIC_HOST, os.environ['FRONT_PUBLIC_HOST']))
        dev_file = os.environ.get('FRONT_DEVICE_FILE')
        if dev_file:
            with open(dev_file + '.tmp', 'w', opener=private_file) as f:
                f.write('%s:%d\n' % (PUBLIC_HOST, UPSTREAM))
            os.rename(dev_file + '.tmp', dev_file)
    port_file = os.environ.get('FRONT_PORT_FILE')
    if port_file:
        with open(port_file + '.tmp', 'w', opener=private_file) as f:
            f.write('%d\n' % LISTEN)
        os.rename(port_file + '.tmp', port_file)
    log('listen %d upstream %d%s seconds %d gzip %d device-unit %s'
        % (LISTEN, UPSTREAM, ' device %s:%d' % (PUBLIC_HOST, UPSTREAM) if device_srvs else '', SECONDS, GZIP,
           DEVICE_UNIT or 'none'), force=True)
    for s in device_srvs:
        threading.Thread(target=accept_loop, args=(s,), daemon=True).start()
    threading.Thread(target=manifest_start, daemon=True).start()   # lab 5 r24: hold the manifest, then prewarm its launchAsset
    threading.Thread(target=health_loop, daemon=True).start()      # lab 5 r24: drop held copies when Metro restarts
    next_stats = time.time() + 60
    deadline = time.time() + SECONDS
    lease = os.environ.get('FRONT_LEASE_FD')
    lease_fd = int(lease) if lease is not None else None
    watched = [srv, lease_fd] if lease_fd is not None else [srv]
    with srv:
        while time.time() < deadline:
            if time.time() >= next_stats:
                stats()
                next_stats += 60
            ready, _, _ = select.select(watched, [], [], 1)
            if lease_fd in ready:
                log('forward ended', force=True)
                break
            if srv in ready:
                c, _ = srv.accept()
                threading.Thread(target=serve, args=(c,), daemon=True).start()
    stats()


if __name__ == '__main__':
    main()
