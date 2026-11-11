#!/usr/bin/env python3
"""Kodi JSON-RPC stub for Kodi Remote (wave 5, lab 4 turn 48, L4-0147).

  backend.py up | down | status
  backend.py player-active       ok when a player is active (the app sent Player.Open and no Player.Stop since)
  backend.py called METHOD       ok when the app called METHOD (e.g. Player.Open, Input.Up, VideoLibrary.GetMovies)

Kodi itself (under Xvfb) was judged too heavy for this round (wave 5 PLAN.md lists it as heavy, I). This is a stub of the
JSON-RPC v13 API (Kodi 21 "Omega") that Kodi Remote speaks: HTTP POST /jsonrpc on 127.0.0.1:8090 (basic auth accepted for any
user, the app's default user "kodi" with no password) and the raw TCP notification socket on 127.0.0.1:9090 (Player.OnPlay /
OnStop are pushed there). Every method answers: the known ones (JSONRPC.*, Application.*, System.*, XBMC.GetInfo*, the video
library with ONE movie "Frostline Sample" (2026, our labfiles clip), Player.*, Playlist.*, Input.*, GUI.*, Settings.*), and any
other method gets an empty result shaped by its name (Get<Things> -> {"<things>": [], "limits": ...}, else "OK"). Requested
"properties" are filled from the item or with empty defaults. The method names called go to WORK/calls.jsonl (no payloads).
No accounts, no secrets, nothing outbound (a stdlib HTTP server and a socket). Prints one JSON line."""
import argparse, json, shutil, socket, socketserver, subprocess, sys, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / '_lib'))
import fx  # noqa: E402

HOME = Path.home()
D_WORK = HOME / '.cache/frostline-fixtures/kodi'
PORT, TCP_PORT = 8090, 9090
MOVIE = {'movieid': 1, 'label': 'Frostline Sample', 'title': 'Frostline Sample', 'originaltitle': 'Frostline Sample', 'year': 2026,
         'file': 'http://127.0.0.1:18991/sample.mp4', 'runtime': 30, 'genre': ['Lab'], 'director': ['Frostline Lab'],
         'plot': 'Thirty seconds of colour bars and a tone, made for the Frostline lab.', 'plotoutline': 'Colour bars and a tone.',
         'tagline': 'A lab clip', 'rating': 7.0, 'userrating': 0, 'votes': '1', 'mpaa': '', 'studio': ['Frostline Lab'], 'country': [],
         'playcount': 0, 'lastplayed': '', 'dateadded': '2026-11-11 00:00:00', 'resume': {'position': 0, 'total': 0},
         'streamdetails': {'audio': [{'channels': 1, 'codec': 'aac', 'language': ''}], 'subtitle': [],
                           'video': [{'aspect': 1.7778, 'codec': 'h264', 'duration': 30, 'height': 360, 'width': 640}]},
         'thumbnail': '', 'fanart': '', 'art': {}, 'trailer': '', 'cast': [], 'set': '', 'setid': 0, 'sorttitle': '', 'tag': [],
         'imdbnumber': '', 'premiered': '2026-11-11', 'writer': [], 'top250': 0, 'type': 'movie'}
STATE = {'player': None, 'started': 0.0, 'volume': 80, 'muted': False}
LOCK = threading.Lock()
TCP_CLIENTS = []


def default_for(prop):
    if prop in ('art', 'resume', 'streamdetails', 'time', 'totaltime', 'uniqueid', 'ratings'):
        return {}
    if prop.endswith('s') or prop in ('genre', 'director', 'studio', 'country', 'writer', 'cast', 'tag'):
        return []
    if prop.endswith('id') or prop in ('year', 'runtime', 'playcount', 'rating', 'track', 'duration', 'episode', 'season'):
        return 0
    return ''


def fill(item, props):
    out = {k: item[k] for k in ('label', 'type', 'movieid', 'id') if k in item}
    for p in props or []:
        out[p] = item.get(p, default_for(p))
    return out


def hms(s):
    s = max(0, int(s))
    return {'hours': s // 3600, 'minutes': s // 60 % 60, 'seconds': s % 60, 'milliseconds': 0}


def notify(method, data):
    msg = json.dumps({'jsonrpc': '2.0', 'method': method, 'params': {'data': data, 'sender': 'xbmc'}}).encode()
    for c in list(TCP_CLIENTS):
        try:
            c.sendall(msg)
        except OSError:
            TCP_CLIENTS.remove(c)


def call(method, params):
    p = params or {}
    with LOCK:
        if method == 'JSONRPC.Ping':
            return 'pong'
        if method == 'JSONRPC.Version':
            return {'version': {'major': 13, 'minor': 5, 'patch': 0}}
        if method == 'JSONRPC.Permission':
            return {k: True for k in ('ControlGUI', 'ControlNotify', 'ControlPVR', 'ControlPlayback', 'ControlPower', 'ControlSystem',
                                      'ExecuteAddon', 'ManageAddon', 'ManagePVR', 'ReadData', 'RemoveData', 'UpdateData')}
        if method == 'Application.GetProperties':
            vals = {'version': {'major': 21, 'minor': 2, 'revision': '', 'tag': 'stable'}, 'name': 'Kodi', 'volume': STATE['volume'],
                    'muted': STATE['muted'], 'language': 'en_GB', 'sorttokens': []}
            return {k: vals.get(k, default_for(k)) for k in p.get('properties', vals.keys())}
        if method == 'Application.SetVolume':
            v = p.get('volume')
            STATE['volume'] = v if isinstance(v, int) else STATE['volume']
            return STATE['volume']
        if method == 'Application.SetMute':
            STATE['muted'] = not STATE['muted'] if p.get('mute') == 'toggle' else bool(p.get('mute'))
            return STATE['muted']
        if method == 'System.GetProperties':
            return {k: True for k in p.get('properties', ['canshutdown', 'cansuspend', 'canhibernate', 'canreboot'])}
        if method == 'XBMC.GetInfoBooleans':
            return {k: False for k in p.get('booleans', [])}
        if method == 'XBMC.GetInfoLabels':
            labels = {'System.FriendlyName': 'Frostline Lab Kodi', 'System.BuildVersion': '21.2 (21.2.0) Git:stable',
                      'System.KernelVersion': 'Linux', 'Network.MacAddress': '02:00:00:00:00:01'}
            return {k: labels.get(k, '') for k in p.get('labels', [])}
        if method == 'VideoLibrary.GetMovies':
            return {'movies': [fill(MOVIE, p.get('properties'))], 'limits': {'start': 0, 'end': 1, 'total': 1}}
        if method == 'VideoLibrary.GetMovieDetails':
            return {'moviedetails': fill(MOVIE, p.get('properties'))}
        if method == 'VideoLibrary.GetRecentlyAddedMovies':
            return {'movies': [fill(MOVIE, p.get('properties'))], 'limits': {'start': 0, 'end': 1, 'total': 1}}
        if method == 'Player.GetActivePlayers':
            return [{'playerid': 1, 'playertype': 'internal', 'type': 'video'}] if STATE['player'] else []
        if method == 'Player.GetPlayers':
            return [{'name': 'VideoPlayer', 'playercoreid': 'VideoPlayer', 'playsaudio': True, 'playsvideo': True, 'type': 'video'}]
        if method == 'Player.Open':
            STATE['player'], STATE['started'] = 1, time.time()
            notify('Player.OnPlay', {'item': {'id': 1, 'type': 'movie'}, 'player': {'playerid': 1, 'speed': 1}})
            return 'OK'
        if method == 'Player.Stop':
            STATE['player'] = None
            notify('Player.OnStop', {'end': False, 'item': {'id': 1, 'type': 'movie'}})
            return 'OK'
        if method == 'Player.PlayPause':
            return {'speed': 1 if STATE['player'] else 0}
        if method == 'Player.GetItem':
            return {'item': fill(MOVIE, p.get('properties')) if STATE['player'] else {'label': '', 'type': 'unknown'}}
        if method == 'Player.GetProperties':
            el = (time.time() - STATE['started']) % 30 if STATE['player'] else 0
            vals = {'time': hms(el), 'totaltime': hms(30 if STATE['player'] else 0), 'percentage': el / 30 * 100 if STATE['player'] else 0,
                    'speed': 1 if STATE['player'] else 0, 'position': 0, 'playlistid': 1, 'type': 'video', 'repeat': 'off',
                    'shuffled': False, 'partymode': False, 'canseek': True, 'live': False, 'currentaudiostream': {}, 'audiostreams': [],
                    'currentsubtitle': {}, 'subtitles': [], 'subtitleenabled': False}
            return {k: vals.get(k, default_for(k)) for k in p.get('properties', [])}
        if method == 'Playlist.GetPlaylists':
            return [{'playlistid': 0, 'type': 'audio'}, {'playlistid': 1, 'type': 'video'}, {'playlistid': 2, 'type': 'picture'}]
        if method == 'Playlist.GetItems':
            items = [fill(MOVIE, p.get('properties'))] if STATE['player'] else []
            return {'items': items, 'limits': {'start': 0, 'end': len(items), 'total': len(items)}}
        if method == 'GUI.GetProperties':
            return {'currentwindow': {'id': 10000, 'label': 'Home'}, 'fullscreen': False}
        if method == 'Settings.GetSettingValue':
            return {'value': False}
    # anything else: an empty result shaped by the method's name
    verb = method.split('.', 1)[-1]
    if verb.startswith('Get') and verb.endswith('s'):
        key = verb[3:].lower()
        return {key: [], 'limits': {'start': 0, 'end': 0, 'total': 0}}
    if verb.startswith('Get'):
        return {}
    return 'OK'


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, code, body, ctype='application/json'):
        self.send_response(code)
        self.send_header('Content-Type', ctype)
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path.startswith('/jsonrpc'):
            return self._send(200, b'{"description":"JSON-RPC API of XBMC","id":"http://xbmc.org/jsonrpc/ServiceDescription.json","version":"13.5.0"}')
        return self._send(404, b'', 'text/plain')

    def do_POST(self):
        if not self.path.startswith('/jsonrpc'):
            return self._send(404, b'', 'text/plain')
        n = int(self.headers.get('Content-Length') or 0)
        try:
            req = json.loads(self.rfile.read(n) or b'{}')
        except ValueError:
            return self._send(200, json.dumps({'jsonrpc': '2.0', 'error': {'code': -32700, 'message': 'Parse error.'}, 'id': None}).encode())
        batch = req if isinstance(req, list) else [req]
        res = []
        for r in batch:
            m = str(r.get('method', ''))
            with open(self.server.calls, 'a') as f:
                f.write(json.dumps({'t': round(time.time(), 2), 'method': m}) + '\n')
            res.append({'jsonrpc': '2.0', 'id': r.get('id'), 'result': call(m, r.get('params'))})
        return self._send(200, json.dumps(res if isinstance(req, list) else res[0]).encode())


class TCP(socketserver.BaseRequestHandler):
    def handle(self):
        TCP_CLIENTS.append(self.request)
        try:
            while self.request.recv(4096):
                pass
        except OSError:
            pass
        finally:
            if self.request in TCP_CLIENTS:
                TCP_CLIENTS.remove(self.request)


def serve(a):
    work = Path(a.work)
    srv = ThreadingHTTPServer(('127.0.0.1', PORT), H)
    srv.calls = str(work / 'calls.jsonl')
    socketserver.ThreadingTCPServer.allow_reuse_address = True
    tcp = socketserver.ThreadingTCPServer(('127.0.0.1', TCP_PORT), TCP)
    threading.Thread(target=tcp.serve_forever, daemon=True).start()
    srv.serve_forever()


def up(a):
    work = Path(a.work)
    fx.stop_exact(fx.read_state(work).get('pid'), '_serve', str(work))
    for p in (PORT, TCP_PORT):
        if not fx.port_free(p):
            return fx.out(ok=False, error='127.0.0.1:%d is busy' % p)
    t = time.time()
    work = fx.fresh_work(work)
    (work / 'calls.jsonl').touch()
    p = subprocess.Popen([sys.executable, '-I', str(Path(__file__).resolve()), '_serve', '--work', str(work)], stdout=open(work / 'server.log', 'ab'),
                         stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, start_new_session=True, cwd=str(work))
    fx.write_state(work, pid=p.pid)
    if not fx.wait_http('http://127.0.0.1:%d/jsonrpc' % PORT, 15, p):
        fx.stop_exact(p.pid, '_serve', str(work))
        return fx.out(ok=False, error='stub did not start')
    r, _ = fx.http_json('POST', 'http://127.0.0.1:%d/jsonrpc' % PORT, {'jsonrpc': '2.0', 'id': 1, 'method': 'JSONRPC.Ping'})
    (work / 'calls.jsonl').write_text('')   # the self-test is not the app's call
    return fx.out(ok=isinstance(r, dict) and r.get('result') == 'pong', api='http://127.0.0.1:%d/jsonrpc' % PORT,
                  tcp='127.0.0.1:%d' % TCP_PORT, listen=fx.listeners([PORT, TCP_PORT]), seconds=round(time.time() - t, 1))


def down(a):
    work = Path(a.work)
    pid = fx.stop_exact(fx.read_state(work).get('pid'), '_serve', str(work))
    shutil.rmtree(work, ignore_errors=True)
    return fx.out(ok=True, stopped=pid, data_deleted=not work.exists(), port_free=fx.port_free(PORT) and fx.port_free(TCP_PORT))


def status(a):
    st = fx.read_state(Path(a.work))
    return fx.out(ok=fx.alive(st.get('pid')), pid=st.get('pid'))


def calls(a):
    try:
        return [json.loads(l)['method'] for l in (Path(a.work) / 'calls.jsonl').read_text().splitlines() if l.strip()]
    except (OSError, ValueError):
        return None


def player_active(a):
    c = calls(a)
    if c is None:
        return fx.out(ok=False, error='no call log (fixture not up?)')
    opened = [i for i, m in enumerate(c) if m == 'Player.Open']
    stopped = [i for i, m in enumerate(c) if m == 'Player.Stop']
    ok = bool(opened) and (not stopped or stopped[-1] < opened[-1])
    return fx.out(ok=ok, opens=len(opened), stops=len(stopped), calls=len(c))


def called(a):
    c = calls(a)
    if c is None:
        return fx.out(ok=False, error='no call log (fixture not up?)')
    return fx.out(ok=a.method in c, method=a.method, count=c.count(a.method), calls=len(c), distinct=sorted(set(c))[:40])


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('cmd', choices=['up', 'down', 'status', 'player-active', 'called', '_serve'])
    ap.add_argument('method', nargs='?')
    ap.add_argument('--work', default=str(D_WORK))
    a = ap.parse_args()
    if a.cmd == 'called' and not a.method:
        ap.error('called METHOD')
    return {'up': up, 'down': down, 'status': status, 'player-active': player_active, 'called': called, '_serve': serve}[a.cmd](a)


if __name__ == '__main__':
    sys.exit(main())
