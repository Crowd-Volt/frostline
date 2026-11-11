#!/usr/bin/env python3
"""Navidrome local backend fixture for Amperfy (wave 4, lab 4 turn 45, L4-0144). Lab-local, one throwaway admin.

  backend.py up | down | status
  backend.py has-played [--wait S]     ok when the server saw the seeded user stream or scrobble a track (now playing or play count)
  backend.py has-playlist NAME [--wait S]   ok when the seeded user owns a playlist named NAME

up:   a fresh WORK (0700):
      - music: 4 short tones generated here with jellyfin-ffmpeg (MP3, ID3 tags: artist "Frostline Lab", album "Wave4 Tones",
        tracks 1-4) plus a generated cover. Nothing is downloaded; the content is ours (CC0).
      - Navidrome 0.64.2 (official linux_arm64 tarball, checked against the release's checksums file) on http://127.0.0.1:4533
        only. External services off (Last.fm, Spotify, ListenBrainz, insights, update/news), sharing off.
        Navidrome is a static Go binary, so the LD_PRELOAD guard cannot reach it: up and down report its non-loopback TCP
        connections instead (fx.foreign_conns), and up fails if there is any.
      - one throwaway admin through /auth/createAdmin (random name and password, only in WORK/secrets.json, 0600); up waits
        until the scan has the 4 tracks.
down: stops Navidrome by its recorded PID (exact argv), deletes WORK.
Prints one JSON line. Credentials are never printed."""
import argparse, hashlib, json, os, secrets, shutil, subprocess, sys, time, urllib.parse
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / '_lib'))
import fx  # noqa: E402

HOME = Path.home()
D_WORK = HOME / '.cache/frostline-fixtures/navidrome'
D_ND = HOME / '.local/opt/navidrome-0.64.2'
PORT = 4533
API = 'http://127.0.0.1:%d' % PORT
TRACKS = [('Wave4 Tone A', 440), ('Wave4 Tone B', 523), ('Wave4 Tone C', 587), ('Wave4 Tone D', 659)]
ALBUM, ARTIST = 'Wave4 Tones', 'Frostline Lab'


def make_music(work, ff):
    d = work / 'music' / ARTIST / ALBUM
    d.mkdir(parents=True)
    for i, (title, hz) in enumerate(TRACKS, 1):
        subprocess.run([str(ff), '-hide_banner', '-loglevel', 'error', '-f', 'lavfi', '-i',
                        'sine=frequency=%d:sample_rate=44100:duration=45' % hz, '-af', 'volume=0.2', '-c:a', 'libmp3lame', '-b:a', '128k',
                        '-id3v2_version', '3', '-metadata', 'title=%s' % title, '-metadata', 'artist=%s' % ARTIST,
                        '-metadata', 'album_artist=%s' % ARTIST, '-metadata', 'album=%s' % ALBUM, '-metadata', 'track=%d/%d' % (i, len(TRACKS)),
                        '-metadata', 'date=2026', '-metadata', 'genre=Test', str(d / ('%02d %s.mp3' % (i, title)))], check=True, timeout=120)
    subprocess.run([str(ff), '-hide_banner', '-loglevel', 'error', '-f', 'lavfi', '-i', 'testsrc2=size=600x600', '-frames:v', '1',
                    str(d / 'cover.jpg')], check=True, timeout=60)
    return d


def subsonic(path, sec, **params):
    salt = secrets.token_hex(6)
    q = dict(params, u=sec['username'], t=hashlib.md5((sec['password'] + salt).encode()).hexdigest(), s=salt, v='1.16.1',
             c='frostline-fixture', f='json')
    r = fx.http_json('GET', API + '/rest/' + path + '?' + urllib.parse.urlencode(q))[0]['subsonic-response']
    if r.get('status') != 'ok':
        raise ValueError('subsonic %s: %s' % (path, (r.get('error') or {}).get('code')))
    return r


def stop_all(work):
    st = fx.read_state(work)
    return fx.stop_exact(st.get('pid'), 'navidrome')


def up(a):
    work = Path(a.work)
    ff = fx.ffmpeg()
    if not (D_ND / 'navidrome').is_file() or not ff:
        return fx.out(ok=False, error='navidrome or ffmpeg missing under ~/.local/opt')
    stop_all(work)
    if not fx.port_free(PORT):
        return fx.out(ok=False, error='127.0.0.1:%d is busy' % PORT)
    t = time.time()
    work = fx.fresh_work(work)
    try:
        make_music(work, ff)
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as e:
        return fx.out(ok=False, error='media generation failed: %s' % type(e).__name__)
    for n in ('data', 'cache'):
        (work / n).mkdir()
    env = {k: v for k, v in os.environ.items() if k in ('PATH', 'LANG', 'HOME', 'USER', 'TZ')}
    env.update(ND_MUSICFOLDER=str(work / 'music'), ND_DATAFOLDER=str(work / 'data'), ND_CACHEFOLDER=str(work / 'cache'),
               ND_ADDRESS='127.0.0.1', ND_PORT=str(PORT), ND_LOGLEVEL='warn', ND_ENABLEEXTERNALSERVICES='false',
               ND_ENABLEINSIGHTSCOLLECTOR='false', ND_LASTFM_ENABLED='false', ND_LISTENBRAINZ_ENABLED='false', ND_SPOTIFY_ID='',
               ND_SPOTIFY_SECRET='', ND_ENABLESHARING='false', ND_SCANNER_SCHEDULE='0', ND_SCANNER_SCANONSTARTUP='true',
               ND_FFMPEGPATH=str(ff), ND_AUTOIMPORTPLAYLISTS='false', ND_ENABLEGRAVATAR='false', ND_UILOGINBACKGROUNDURL='')
    log = open(work / 'server.log', 'ab')
    p = subprocess.Popen([str(D_ND / 'navidrome')], cwd=work, env=env, stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                         start_new_session=True)
    fx.write_state(work, pid=p.pid, started=time.time())
    if not fx.wait_http(API + '/ping', 120, p):
        stop_all(work)
        return fx.out(ok=False, error='navidrome did not answer /ping within 120 s (WORK/server.log)')
    user, pw = fx.new_user('frosty'), fx.new_password()
    try:
        fx.http_json('POST', API + '/auth/createAdmin', {'username': user, 'password': pw})
    except OSError as e:
        stop_all(work)
        return fx.out(ok=False, error='createAdmin failed: %s %s' % (type(e).__name__, getattr(e, 'code', '')))
    sec = {'username': user, 'password': pw}
    sp = fx.write_secrets(work, sec)
    songs, err = 0, None
    for k in range(120):
        try:
            if k % 20 == 10:
                subsonic('startScan', sec)
            st = subsonic('getScanStatus', sec)['scanStatus']
            songs = st.get('count') or 0
            if not st.get('scanning') and songs >= len(TRACKS):
                break
        except (OSError, ValueError, KeyError) as e:
            err = 'scan status: %s' % type(e).__name__
        time.sleep(0.5)
    listen = fx.listeners([PORT])
    foreign = fx.foreign_conns([p.pid])
    if not fx.loopback_only(listen) or foreign:
        stop_all(work)
        return fx.out(ok=False, error='beyond loopback: listen %s, connections %s; stopped' % (listen, foreign))
    try:
        version = subsonic('ping', sec).get('serverVersion')
    except (OSError, ValueError):
        version = None
    ok = songs >= len(TRACKS)
    return fx.out(ok=ok, api=API, listen=listen, secrets=str(sp), version=version, songs=songs, album=ALBUM, foreign_connections=foreign,
                  seconds=round(time.time() - t, 1), error=None if ok else (err or 'scan found %d songs' % songs))


def down(a):
    work = Path(a.work)
    st = fx.read_state(work)
    foreign = fx.foreign_conns([st.get('pid')]) if st.get('pid') else []
    pid = stop_all(work)
    shutil.rmtree(work, ignore_errors=True)
    return fx.out(ok=True, stopped=pid, data_deleted=not work.exists(), port_free=fx.port_free(PORT), foreign_connections=foreign)


def status(a):
    st = fx.read_state(Path(a.work))
    return fx.out(ok=fx.alive(st.get('pid')), pid=st.get('pid'), foreign_connections=fx.foreign_conns([st.get('pid')]))


def _poll(a, check):
    try:
        sec = json.loads((Path(a.work) / 'secrets.json').read_text())
    except (OSError, ValueError):
        return fx.out(ok=False, error='fixture not up')
    t0, err, res = time.time(), None, None
    while True:
        try:
            res = check(sec)
            err = None
        except (OSError, ValueError, KeyError, TypeError) as e:
            err = 'query failed: %s' % type(e).__name__
        if res or time.time() - t0 >= a.wait:
            break
        time.sleep(1)
    return fx.out(ok=bool(res), waited_s=round(time.time() - t0, 1), error=err, **(res if isinstance(res, dict) else {}))


def has_played(a):
    def check(sec):
        now = (subsonic('getNowPlaying', sec).get('nowPlaying') or {}).get('entry') or []
        if now:
            return {'by': 'now_playing', 'titles': sorted({e.get('title') for e in now})}
        songs = (subsonic('search3', sec, query='', songCount=50).get('searchResult3') or {}).get('song') or []
        played = sorted(s.get('title') for s in songs if (s.get('playCount') or 0) > 0)
        return {'by': 'play_count', 'titles': played} if played else None
    return _poll(a, check)


def has_playlist(a):
    def check(sec):
        pls = (subsonic('getPlaylists', sec).get('playlists') or {}).get('playlist') or []
        hit = [p for p in pls if p.get('name', '').casefold() == a.name.casefold()]
        return {'songs': hit[0].get('songCount')} if hit else None
    return _poll(a, check)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('cmd', choices=['up', 'down', 'status', 'has-played', 'has-playlist'])
    ap.add_argument('name', nargs='?', default='')
    ap.add_argument('--work', default=str(D_WORK))
    ap.add_argument('--wait', type=float, default=15.0)
    a = ap.parse_args()
    return {'up': up, 'down': down, 'status': status, 'has-played': has_played, 'has-playlist': has_playlist}[a.cmd](a)


if __name__ == '__main__':
    sys.exit(main())
