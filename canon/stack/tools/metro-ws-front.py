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

canon4.37.8.3 (lab 5 r28, canon MEASURED): the upstream is asked with Connection: close, and a rewritten answer goes
out de-chunked with a Content-Length. Before, every request through this front waited for Metro's keep-alive to run out
(MEASURED 6.03 s /status, 6.09 s HEAD /, 6.06 s GET / including the front's hop) and the Expo dev launcher gives up on
a server that slow; separately, Metro sends these answers chunked, and a rewritten body kept its chunked framing while
its chunk sizes no longer matched the rewritten data (and a Content-Length was added beside Transfer-Encoding), so the
Expo manifest reached the dev launcher cut short and it stayed on the launcher. The relay frames the answer by the
upstream's close already, so these two are the whole fix.


Lab-3 diagnostic front for the React Native packager host (RCT_jsLocation). The lab's Metro route
(metro-cache-proxy on 127.0.0.1:18081) is plain HTTP with Connection: close and cannot carry a WebSocket
upgrade, so RCTPackagerConnection's /message socket fails (502) and RCTReconnectingWebSocket's reconnect
chains multiply. This front:
  * answers a WebSocket upgrade (any path) with 101 and then holds the connection open, answering ping with
    pong and close with close; no packager messages are sent (an idle Metro /message channel) except on
    /__frostline/reload;
  * relays every other request to 127.0.0.1:UPSTREAM_PORT (the unchanged proxy); text/JSON/JS/multipart
    responses (the Expo manifest, bundle) have 127.0.0.1:UPSTREAM_PORT rewritten to 127.0.0.1:LISTEN_PORT so the
    bundle host, and with it the packager host the app reconnects to, stays on this front (Content-Length fixed).
One log line per connection: time, kind (ws|http), request line, bytes relayed or frames seen.
"""
import base64, gzip, hashlib, json, os, socket, sys, threading, time, zlib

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
         'http_rewritten': 0, 'passthrough_js': 0, 'errors': 0, 'gzip_sent': 0, 'reload_sent': 0}
BUNDLE_SHA256 = {'9650f59cb99b7977c581a77ee20270f31584db87147adc080c0d2cde682bd058'}
GZIP = os.environ.get('FRONT_GZIP', '1') == '1'
GZ_CACHE = os.path.join(os.environ.get('FROSTLINE_STATE') or '/run/ios-linux-lab-1000', 'tmp/frostline-canon3-gz')   # canon4.10 H13
gz_lock = threading.Lock()
MESSAGE_SOCKETS = {}   # conn -> send lock, for /message sockets held open
ms_lock = threading.Lock()


def log(line, force=False):
    with log_lock:
        if STATS['lines'] >= LOG_CAP and not force:
            STATS['dropped'] += 1
            return
        STATS['lines'] += 1
        with open(LOG, 'a') as f:
            f.write('%.3f %s\n' % (time.time(), line))


def stats():
    with log_lock:
        snap = dict(STATS)
    log('stats ' + ' '.join('%s=%d' % kv for kv in sorted(snap.items())), force=True)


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
            meta = json.load(open(side))
            data = open(path, 'rb').read()
            if meta.get('raw_sha256') != digest or hashlib.sha256(data).hexdigest() != meta.get('gz_sha256'):
                data = None
        except (OSError, ValueError, AttributeError):
            data = None
        if data is None:
            data = gzip.compress(body, compresslevel=6, mtime=0)
            if hashlib.sha256(gzip.decompress(data)).hexdigest() != digest:
                return None, digest
            try:
                os.makedirs(GZ_CACHE, exist_ok=True)
                tmp = path + '.%d.tmp' % os.getpid()
                open(tmp, 'wb').write(data)
                os.rename(tmp, path)
                open(tmp, 'w').write(json.dumps({'raw_sha256': digest, 'gz_sha256': hashlib.sha256(data).hexdigest(),
                                                 'raw_bytes': len(body), 'gz_bytes': len(data)}))
                os.rename(tmp, side)
            except OSError:
                pass
    return data, digest


def dechunk(body):
    """the payload of a COMPLETE chunked body, or None when the framing is not: every chunk's data is followed by its
    CRLF, the terminating zero chunk is followed by the trailer section's blank line (trailers are consumed and not
    replayed), and nothing is left over."""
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
        off = end + 2
        if size == 0:
            while True:                       # the trailer section: header lines, then the blank line that ends it
                end = body.find(b'\r\n', off)
                if end < 0:
                    return None
                if end == off:
                    return b''.join(out) if body[end + 2:] == b'' else None
                off = end + 2
        if size < 0 or off + size + 2 > len(body) or body[off + size:off + size + 2] != b'\r\n':
            return None
        out.append(body[off:off + size])
        off += size + 2


def request_head(head):
    """the request as sent upstream: the same lines, with Connection: close (Metro then ends the answer by closing, so
    nothing waits for its keep-alive)"""
    lines = [l for l in head.split(b'\r\n') if not l.lower().startswith((b'connection:', b'keep-alive:', b'proxy-connection:'))]
    return b'\r\n'.join(lines + [b'Connection: close']) + b'\r\n\r\n'


def handle(conn):
    first = b'?'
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
            body = json.dumps({'reload_sent': sent, 'message_sockets': held}).encode()
            conn.sendall(b'HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nConnection: close\r\nContent-Length: %d\r\n\r\n'
                         % len(body) + body)
            log('reload sent=%d held=%d' % (sent, held), force=True)
            return
        log('http-start %s' % first.decode('latin-1')[:200])
        up = socket.create_connection((UPSTREAM_HOST, UPSTREAM), timeout=600)
        rhead = request_head(head)
        up.sendall(rhead + rest)
        counter = [len(rhead) + len(rest), 0]
        t = threading.Thread(target=relay, args=(conn, up, counter, 0), daemon=True)
        t.start()
        chunks = []
        while True:
            chunk = up.recv(1 << 20)
            if not chunk:
                break
            chunks.append(chunk)
        resp = b''.join(chunks)
        del chunks
        rhead, sep, body = resp.partition(b'\r\n\r\n')
        rewritten = 0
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
            elif any(k in ctype for k in (b'text/', b'json', b'multipart')):
                old_host, new_host = b'%s:%d' % (UPSTREAM_HOST.encode(), UPSTREAM), b'127.0.0.1:%d' % LISTEN
                chunked = any(l.lower().startswith(b'transfer-encoding:') and b'chunked' in l.lower() for l in hl[1:])
                payload = dechunk(body) if chunked else body
                rewritten = payload.count(old_host) if payload is not None else 0
                if rewritten:
                    body = payload.replace(old_host, new_host)
                    hl = [l for l in hl if not l.lower().startswith((b'content-length:', b'transfer-encoding:'))] + \
                         [b'Content-Length: %d' % len(body)]
                    resp = b'\r\n'.join(hl) + b'\r\n\r\n' + body
                elif chunked and payload is None:
                    note += ' rewrite-skipped=incomplete-chunked'
        log('http-upstream %s bytes=%d' % (first.decode('latin-1')[:120], len(resp)))
        conn.sendall(resp)
        if b'.bundle' in path and b'role=' not in path and sep and body and rhead.split(b' ', 2)[1:2] == [b'200']:
            log('bundle-ok bytes=%d' % len(body))
        counter[1] = len(resp)
        try:
            conn.shutdown(socket.SHUT_WR)
        except OSError:
            pass
        t.join(5)
        up.close()
        with log_lock:
            STATS['http'] += 1; STATS['http_rewritten'] += 1 if rewritten else 0
        log('http %s up=%d down=%d host-rewrites=%d%s' % (first.decode('latin-1')[:200], counter[0], counter[1], rewritten, note))
    except OSError as e:
        with log_lock:
            STATS['errors'] += 1
        log('error %s %s' % (first.decode('latin-1')[:120], e))
    finally:
        conn.close()


def main():
    global LISTEN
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
    port_file = os.environ.get('FRONT_PORT_FILE')
    if port_file:
        with open(port_file + '.tmp', 'w') as f:
            f.write('%d\n' % LISTEN)
        os.rename(port_file + '.tmp', port_file)
    log('listen %d upstream %d seconds %d gzip %d' % (LISTEN, UPSTREAM, SECONDS, GZIP), force=True)
    next_stats = time.time() + 60
    deadline = time.time() + SECONDS
    srv.settimeout(1.0)
    while time.time() < deadline:
        if time.time() >= next_stats:
            stats(); next_stats += 60
        try:
            c, _ = srv.accept()
        except socket.timeout:
            continue
        threading.Thread(target=handle, args=(c,), daemon=True).start()
    stats()
    log('deadline', force=True)


if __name__ == '__main__':
    main()
