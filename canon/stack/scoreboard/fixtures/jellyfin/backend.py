#!/usr/bin/env python3
"""Jellyfin local backend fixture for Swiftfin (lab 4 turn 31, L4-0127), founder-approved 2026-11-09 with a throwaway user.

  backend.py up | down | status
  backend.py has-played [--wait S]   (ok when the server recorded the seeded user starting playback: activity entry,
                                       now-playing session or saved position; polled up to S s, default 15)

up:   a fresh WORK (mode 0700):
      - media: two short clips made here with jellyfin-ffmpeg (test pattern and colour bars with a tone, H.264 + AAC MP4).
        Nothing is downloaded.
      - Jellyfin (official linux-arm64 tarball, checked against the repository's SHA-256) on http://127.0.0.1:8096 only:
        network.xml pins LocalNetworkAddresses to 127.0.0.1 before the first start (IPv6, UPnP, auto-discovery and remote
        access off), no web client, no plugin repositories, every internet metadata and image fetcher off.
      - the outbound guard (fixtures/_lib/netguard.c, LD_PRELOAD): every non-loopback connection and every DNS packet is
        refused and counted. The fixture stops the server if the guard is not mapped in it.
      - one throwaway user through the setup-wizard API (random name and password), written only to WORK/secrets.json
        (0600) with the admin token, for `type: {"secret": ...}` steps and the scrub.
down: stops the server by its recorded PID (exact argv) and deletes WORK.

Prints one JSON line. Credentials are never printed."""
import argparse, json, os, secrets, shutil, signal, socket, subprocess, sys, time, urllib.error, urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / '_lib'))
import guard  # noqa: E402

HOME = Path.home()
D_WORK = HOME / '.cache/frostline-fixtures/jellyfin'
D_JF = HOME / '.local/opt/jellyfin-12.4'
D_FF = HOME / '.local/opt/jellyfin-ffmpeg-7.1.4-3'
PORT = 8096
API = 'http://127.0.0.1:%d' % PORT
TITLES = [('Frostline Test Pattern', 'testsrc2=size=640x360:rate=30', 'sine=frequency=440'),
          ('Frostline Color Bars', 'smptehdbars=size=640x360:rate=30', 'sine=frequency=660')]
NETWORK_XML = """<?xml version="1.0" encoding="utf-8"?>
<NetworkConfiguration xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" xmlns:xsd="http://www.w3.org/2001/XMLSchema">
  <LocalNetworkAddresses><string>127.0.0.1</string></LocalNetworkAddresses>
  <EnableIPv4>true</EnableIPv4>
  <EnableIPv6>false</EnableIPv6>
  <EnableUPnP>false</EnableUPnP>
  <AutoDiscovery>false</AutoDiscovery>
  <EnableRemoteAccess>false</EnableRemoteAccess>
  <EnableHttps>false</EnableHttps>
  <InternalHttpPort>%d</InternalHttpPort>
</NetworkConfiguration>
""" % PORT


def out(**kw):
    print(json.dumps(kw), flush=True)
    return 0 if kw.get('ok') else 1


def alive(pid):
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def port_free(port):
    s = socket.socket()
    s.settimeout(1)
    try:
        s.connect(('127.0.0.1', port))
        return False
    except OSError:
        return True
    finally:
        s.close()


def stop(work):
    try:
        pid = json.loads((work / 'state.json').read_text()).get('pid')
    except (OSError, ValueError):
        pid = None
    if pid and alive(pid):
        try:
            argv = Path('/proc/%d/cmdline' % pid).read_bytes()
        except OSError:
            argv = b''
        if b'jellyfin' in argv and str(work).encode() in argv:   # exact process: our binary with our data dir
            os.kill(pid, signal.SIGTERM)
            for _ in range(150):
                if not alive(pid):
                    break
                time.sleep(0.1)
            if alive(pid):
                os.kill(pid, signal.SIGKILL)
            return pid
    return None


def auth_header(token=None):
    h = 'MediaBrowser Client="frostline-fixture", Device="lab4", DeviceId="frostline-fixture", Version="1.0"'
    return h + (', Token="%s"' % token if token else '')


def call(method, path, body=None, token=None, timeout=30, wait_503=90):
    """One API call. Jellyfin answers 503 while it is still starting (after /System/Info/Public already answers) and drops
    connections while it rebinds after the setup wizard: retry both."""
    end = time.time() + wait_503
    while True:
        try:
            return _call(method, path, body, token, timeout)
        except urllib.error.HTTPError as e:
            if e.code != 503 or time.time() > end:
                raise
            time.sleep(1)
        except (ConnectionError, urllib.error.URLError):   # the listener is rebound after the setup wizard
            if time.time() > end:
                raise
            time.sleep(1)


def _call(method, path, body=None, token=None, timeout=30):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(API + path, data=data, method=method,
                                 headers={'Content-Type': 'application/json', 'Accept': 'application/json',
                                          'Authorization': auth_header(token)})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        raw = r.read()
    return json.loads(raw) if raw.strip() else None


def make_media(work, ff):
    root = work / 'media' / 'Movies'
    for title, video, audio in TITLES:
        d = root / ('%s (2026)' % title)
        d.mkdir(parents=True)
        subprocess.run([str(ff / 'ffmpeg'), '-hide_banner', '-loglevel', 'error', '-f', 'lavfi', '-i', video, '-f', 'lavfi',
                        '-i', audio, '-t', '20', '-c:v', 'libx264', '-profile:v', 'main', '-pix_fmt', 'yuv420p', '-preset',
                        'veryfast', '-c:a', 'aac', '-b:a', '96k', '-shortest', '-movflags', '+faststart',
                        '-metadata', 'title=%s' % title, str(d / ('%s (2026).mp4' % title))], check=True, timeout=300)
    return root


def up(a):
    work, jf, ff = Path(a.work), Path(a.jellyfin), Path(a.ffmpeg)
    if not (jf / 'jellyfin').is_file() or not (ff / 'ffmpeg').is_file():
        return out(ok=False, error='Jellyfin or jellyfin-ffmpeg missing under ~/.local/opt')
    stop(work)
    shutil.rmtree(work, ignore_errors=True)
    if not port_free(PORT):
        return out(ok=False, error='127.0.0.1:%d is busy' % PORT)
    t = time.time()
    work.mkdir(parents=True, mode=0o700)
    os.chmod(work, 0o700)
    for n in ('data', 'config', 'cache', 'log'):
        (work / n).mkdir()
    (work / 'config' / 'network.xml').write_text(NETWORK_XML)
    lib = make_media(work, ff)
    so = guard.build(work)
    env = guard.guarded_env(work, so, {k: v for k, v in os.environ.items() if k in ('PATH', 'LANG', 'HOME', 'USER', 'TZ')})
    env.update(DOTNET_CLI_TELEMETRY_OPTOUT='1', TMPDIR=str(work / 'cache'))
    log = open(work / 'server.log', 'ab')
    p = subprocess.Popen([str(jf / 'jellyfin'), '--datadir', str(work / 'data'), '--configdir', str(work / 'config'),
                          '--cachedir', str(work / 'cache'), '--logdir', str(work / 'log'), '--ffmpeg', str(ff / 'ffmpeg'),
                          '--nowebclient'], cwd=work, env=env, stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                         start_new_session=True)
    (work / 'state.json').write_text(json.dumps({'pid': p.pid, 'started': time.time()}))
    info = None
    for _ in range(360):
        if p.poll() is not None:
            return out(ok=False, error='Jellyfin exited (%s); see %s' % (p.returncode, work / 'server.log'))
        try:
            info = call('GET', '/System/Info/Public', timeout=5)
            break
        except (OSError, ValueError):
            time.sleep(0.5)
    if not info:
        stop(work)
        return out(ok=False, error='no /System/Info/Public within 180 s')
    if not guard.loaded(p.pid, so):
        stop(work)
        return out(ok=False, error='outbound guard not loaded in Jellyfin; stopped')
    listen = sorted({l.split()[3] for l in subprocess.run(['ss', '-ltnH'], capture_output=True, text=True).stdout.splitlines()
                     if l.split()[3].endswith(':%d' % PORT)})
    if any(not x.startswith('127.0.0.1:') for x in listen):
        stop(work)
        return out(ok=False, error='Jellyfin listens beyond loopback: %s; stopped' % listen)
    user = 'frosty' + secrets.token_hex(3)
    pw = 'Fl-' + secrets.token_urlsafe(15)
    step = None
    try:
        for step, m, path, body in (('configuration', 'POST', '/Startup/Configuration',
                                     {'UICulture': 'en-US', 'MetadataCountryCode': 'US', 'PreferredMetadataLanguage': 'en'}),
                                    ('first-user', 'GET', '/Startup/User', None),
                                    ('user', 'POST', '/Startup/User', {'Name': user, 'Password': pw}),
                                    ('remote-access', 'POST', '/Startup/RemoteAccess',
                                     {'EnableRemoteAccess': False, 'EnableAutomaticPortMapping': False}),
                                    ('complete', 'POST', '/Startup/Complete', None)):
            call(m, path, body)
        step = 'authenticate'
        auth = call('POST', '/Users/AuthenticateByName', {'Username': user, 'Pw': pw})
        token, uid = auth['AccessToken'], auth['User']['Id']
    except (OSError, ValueError, KeyError) as e:
        if not os.environ.get('FROSTLINE_FIXTURE_KEEP'):
            stop(work)
        return out(ok=False, error='setup wizard step %s failed: %s %s %s' % (step, type(e).__name__, getattr(e, 'code', ''),
                                                                           str(getattr(e, 'reason', ''))[:80]))
    sp = work / 'secrets.json'
    fd = os.open(sp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, 'w') as f:
        json.dump({'username': user, 'password': pw, 'admin_token': token}, f)
    (work / 'state.json').write_text(json.dumps({'pid': p.pid, 'started': time.time(), 'user_id': uid}))
    try:
        cfg = call('GET', '/System/Configuration', token=token)
        cfg.update(PluginRepositories=[], EnableMetrics=False, QuickConnectAvailable=False)
        call('POST', '/System/Configuration', cfg, token=token)
        opts = {'LibraryOptions': {'PathInfos': [{'Path': str(lib)}], 'EnableInternetProviders': False,
                                   'EnableRealtimeMonitor': False, 'EnableChapterImageExtraction': False,
                                   'ExtractChapterImagesDuringLibraryScan': False, 'SaveLocalMetadata': False,
                                   'MetadataSavers': [], 'TypeOptions': [{'Type': 'Movie', 'MetadataFetchers': [],
                                                                          'ImageFetchers': []}]}}
        call('POST', '/Library/VirtualFolders?name=Movies&collectionType=movies&refreshLibrary=false', opts, token=token)
        version = (call('GET', '/System/Info', token=token) or {}).get('Version')
    except (OSError, ValueError) as e:
        stop(work)
        return out(ok=False, error='library setup failed: %s' % type(e).__name__)
    items = []
    for k in range(120):
        if k % 30 == 0:   # the scan queued with the new folder can run before the folder is registered: ask again
            try:
                call('POST', '/Library/Refresh', token=token)
            except (OSError, ValueError):
                pass
        try:
            items = call('GET', '/Users/%s/Items?Recursive=true&IncludeItemTypes=Movie' % uid, token=token).get('Items') or []
        except (OSError, ValueError):
            items = []
        if len(items) >= len(TITLES):
            break
        time.sleep(1)
    return out(ok=len(items) >= len(TITLES), api=API, listen=listen, secrets=str(sp), version=version,
               items=sorted(i.get('Name') for i in items), guard_loaded=True, blocked=guard.blocked(work),
               seconds=round(time.time() - t, 1), error=None if len(items) >= len(TITLES) else 'library scan found %d items' % len(items))


def down(a):
    work = Path(a.work)
    blocked = guard.blocked(work)
    pid = stop(work)
    shutil.rmtree(work, ignore_errors=True)
    return out(ok=True, stopped=pid, data_deleted=not work.exists(), port_free=port_free(PORT), blocked_outbound=blocked)


def status(a):
    work = Path(a.work)
    try:
        pid = json.loads((work / 'state.json').read_text()).get('pid')
    except (OSError, ValueError):
        pid = None
    return out(ok=bool(pid and alive(pid)), pid=pid, port_free=port_free(PORT), blocked=guard.blocked(work))


# Jellyfin's records of a playback the client reported (PlaybackStart / Progress / Stopped). Each needs the player to have
# started; none is written by browsing or by the item page's "Mark as played" button.
PLAY_ACTIVITY = ('VideoPlayback', 'AudioPlayback', 'VideoPlaybackStopped', 'AudioPlaybackStopped')


def _uid(x):
    return str(x or '').replace('-', '').lower()


def play_signals(token, uid):
    """One read of every place Jellyfin records playback, for the seeded user only. Returns (signals, detail):
    signals names the evidence that the client started playback, detail is diagnostics (never credentials).
    Played / PlayCount / LastPlayedDate are reported but never count: "Mark as played" sets them without playback."""
    log = call('GET', '/System/ActivityLog/Entries?limit=100', token=token, timeout=10, wait_503=5).get('Items') or []
    items = call('GET', '/Users/%s/Items?Recursive=true&IncludeItemTypes=Movie,Episode,Audio,Video&Fields=UserData' % uid,
                 token=token, timeout=10, wait_503=5).get('Items') or []
    sessions = call('GET', '/Sessions', token=token, timeout=10, wait_503=5) or []
    mine = lambda x: _uid(x.get('UserId')) in ('', _uid(uid))   # an entry without a UserId is still this server's only user
    plays = [e.get('Type') for e in log if e.get('Type') in PLAY_ACTIVITY and mine(e)]
    ud = {i.get('Name'): (i.get('UserData') or {}) for i in items}
    pos = {n: round((u.get('PlaybackPositionTicks') or 0) / 1e7, 1) for n, u in ud.items()}
    now = [(s.get('Client'), (s.get('NowPlayingItem') or {}).get('Name'),
            round(((s.get('PlayState') or {}).get('PositionTicks') or 0) / 1e7, 1))
           for s in sessions if s.get('NowPlayingItem') and mine(s)]
    signals = sorted(set(plays)) + (['now_playing'] if now else []) + (['position'] if any(v > 0 for v in pos.values()) else [])
    detail = dict(activity=plays, now_playing=now, position_s=pos,
                  played=[n for n, u in ud.items() if u.get('Played')],
                  play_count={n: u.get('PlayCount') for n, u in ud.items() if u.get('PlayCount')},
                  clients=sorted({s.get('Client') for s in sessions if s.get('Client') != 'frostline-fixture'}))
    return signals, detail


def has_played(a):
    """ok when the server holds any record of the seeded user starting playback: a playback activity entry (start or stop),
    a session with a now-playing item, or a saved position > 0. Polled up to --wait s (default 15): the client reports
    PlaybackStart only once its player runs, and the activity log is written after the report. Never ok on Played or PlayCount
    alone, and never ok when nothing was reported."""
    work = Path(a.work)
    try:
        st = json.loads((work / 'state.json').read_text())
        token = json.loads((work / 'secrets.json').read_text())['admin_token']
    except (OSError, ValueError, KeyError):
        return out(ok=False, error='fixture not up')
    t0, polls, err = time.time(), 0, None
    signals, detail = [], {}
    while True:
        polls += 1
        try:
            signals, detail = play_signals(token, st['user_id'])
            err = None
        except (OSError, ValueError, KeyError) as e:
            err = 'query failed: %s' % type(e).__name__
        if signals or time.time() - t0 >= a.wait:
            break
        time.sleep(1)
    return out(ok=bool(signals), by=signals, polls=polls, waited_s=round(time.time() - t0, 1), error=err, **detail)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('cmd', choices=['up', 'down', 'status', 'has-played'])
    ap.add_argument('--work', default=str(D_WORK))
    ap.add_argument('--jellyfin', default=str(D_JF))
    ap.add_argument('--ffmpeg', default=str(D_FF))
    ap.add_argument('--wait', type=float, default=15.0, help='has-played: poll the server up to this many seconds')
    a = ap.parse_args()
    return {'up': up, 'down': down, 'status': status, 'has-played': has_played}[a.cmd](a)


if __name__ == '__main__':
    sys.exit(main())
