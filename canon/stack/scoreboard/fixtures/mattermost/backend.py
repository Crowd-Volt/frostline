#!/usr/bin/env python3
"""Mattermost local backend fixture for the Mattermost app (wave 4, lab 4 turn 45, L4-0144). Lab-local, two throwaway users.

  backend.py up | down | status
  backend.py has-post TEXT [--wait S]      ok when the seeded app user posted a message containing TEXT
  backend.py has-reaction [--wait S]       ok when the seeded app user reacted to any post
  backend.py peer-post TEXT                the second user posts TEXT in Town Square (to check live updates over the websocket)

up:   a fresh WORK (0700):
      - PostgreSQL 16 (user-local) in WORK/pgdata on 127.0.0.1:5436 only, random password;
      - Mattermost server 12.0.2 (official linux-arm64 tarball, ~/.local/opt/mattermost-12.0.2; sha256 recorded in BACKENDS.md) with
        its config in WORK/config.json (the install dir is not written), on http://127.0.0.1:8065 only. Plugins, marketplace,
        telemetry (diagnostics), security-fix alerts, notices, push and email off; open server on for the seeded team.
        Mattermost is a static Go binary, so the LD_PRELOAD guard cannot reach it: up and down report its non-loopback TCP
        connections (fx.foreign_conns), and up fails if there is any.
      - seed (WORK is recreated every up): the first user "labadmin…" (system admin, the peer), the app user "frosty…", the team
        "wave4" (both members; Town Square and Off-Topic), and one welcome post by the peer in Town Square.
      Credentials only in WORK/secrets.json (0600).
down: stops Mattermost and PostgreSQL by recorded PID (exact argv), deletes WORK.
Prints one JSON line. Credentials are never printed."""
import argparse, json, os, shutil, subprocess, sys, time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / '_lib'))
import fx  # noqa: E402

HOME = Path.home()
D_WORK = HOME / '.cache/frostline-fixtures/mattermost'
D_MM = HOME / '.local/opt/mattermost-12.0.2'
PORT, PGPORT = 8065, 5436
API = 'http://127.0.0.1:%d' % PORT
WELCOME = 'Welcome to the wave 4 lab team.'


def config(work, pgpw):
    return {
        'ServiceSettings': {'SiteURL': API, 'ListenAddress': '127.0.0.1:%d' % PORT, 'EnableLocalMode': False,
                            'EnableSecurityFixAlert': False, 'EnableDeveloper': False, 'EnableOnboardingFlow': False,
                            'EnableAPIUserDeletion': True, 'EnableUserAccessTokens': False, 'EnableInsecureOutgoingConnections': False,
                            'AllowedUntrustedInternalConnections': '', 'EnableGifPicker': False, 'EnableLinkPreviews': False,
                            'EnablePermalinkPreviews': False, 'EnableCustomEmoji': False},
        'SqlSettings': {'DriverName': 'postgres',
                        'DataSource': 'postgres://mmuser:%s@127.0.0.1:%d/mattermost?sslmode=disable&connect_timeout=10' % (pgpw, PGPORT)},
        'LogSettings': {'EnableConsole': True, 'ConsoleLevel': 'ERROR', 'EnableFile': False, 'EnableDiagnostics': False,
                        'EnableSentry': False},
        'NotificationLogSettings': {'EnableConsole': False, 'EnableFile': False},
        'FileSettings': {'Directory': str(work / 'data') + '/', 'EnablePublicLink': False},
        'PluginSettings': {'Enable': False, 'EnableUploads': False, 'EnableMarketplace': False, 'EnableRemoteMarketplace': False,
                           'AutomaticPrepackagedPlugins': False, 'Directory': str(work / 'plugins'),
                           'ClientDirectory': str(work / 'client-plugins'), 'EnableHealthCheck': False},
        'AnnouncementSettings': {'AdminNoticesEnabled': False, 'UserNoticesEnabled': False},
        'EmailSettings': {'SendEmailNotifications': False, 'RequireEmailVerification': False, 'SendPushNotifications': False,
                          'PushNotificationServer': '', 'EnableSignUpWithEmail': True, 'EnableSignInWithEmail': True,
                          'EnableSignInWithUsername': True},
        'TeamSettings': {'EnableOpenServer': True, 'EnableUserCreation': True},
        'RateLimitSettings': {'Enable': False},
        'ImageProxySettings': {'Enable': False},
        'ExperimentalSettings': {'EnableAppBar': False},
        'MetricsSettings': {'Enable': False},
        'CloudSettings': {},
        'GuestAccountsSettings': {'Enable': False},
    }


def call(method, path, body=None, token=None, timeout=30):
    h = {'Authorization': 'Bearer ' + token} if token else {}
    return fx.http_json(method, API + '/api/v4' + path, body, h, timeout)


def stop_all(work):
    st = fx.read_state(work)
    stopped = []
    if fx.stop_exact(st.get('pid'), 'mattermost', str(work), grace=30):
        stopped.append('mattermost')
    if fx.pg_down(work):
        stopped.append('postgres')
    return stopped


def up(a):
    work = Path(a.work)
    if not (D_MM / 'bin/mattermost').is_file():
        return fx.out(ok=False, error='mattermost missing under %s' % D_MM)
    stop_all(work)
    for p in (PORT, PGPORT):
        if not fx.port_free(p):
            return fx.out(ok=False, error='127.0.0.1:%d is busy' % p)
    t = time.time()
    work = fx.fresh_work(work)
    for n in ('data', 'plugins', 'client-plugins', 'logs'):
        (work / n).mkdir()
    try:
        pgpw, pgpid = fx.pg_up(work, PGPORT, 'mmuser', 'mattermost')
    except RuntimeError as e:
        stop_all(work)
        return fx.out(ok=False, error=str(e))
    cfg = work / 'config.json'
    fd = os.open(cfg, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, 'w') as f:
        json.dump(config(work, pgpw), f, indent=1)
    env = {k: v for k, v in os.environ.items() if k in ('PATH', 'LANG', 'HOME', 'USER', 'TZ')}
    env.update(MM_SERVICESETTINGS_ENABLELOCALMODE='false', MM_LOGSETTINGS_ENABLEDIAGNOSTICS='false', TMPDIR=str(work / 'data'))
    log = open(work / 'server.log', 'ab')
    p = subprocess.Popen([str(D_MM / 'bin/mattermost'), 'server', '--config', str(cfg)], cwd=D_MM, env=env, stdout=log,
                         stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, start_new_session=True)
    fx.write_state(work, pid=p.pid, pg_pid=pgpid, started=time.time())
    if not fx.wait_http(API + '/api/v4/system/ping', 240, p):
        stop_all(work)
        return fx.out(ok=False, error='mattermost did not answer /api/v4/system/ping within 240 s (WORK/server.log)')
    admin, admin_pw = fx.new_user('labadmin'), fx.new_password()
    user, pw = fx.new_user('frosty'), fx.new_password()
    step = None
    try:
        step = 'admin'
        call('POST', '/users', {'email': admin + '@lab.invalid', 'username': admin, 'password': admin_pw})
        step = 'admin-login'
        _, h = call('POST', '/users/login', {'login_id': admin, 'password': admin_pw})
        tok = h.get('Token') or h.get('token')
        step = 'user'
        uid = call('POST', '/users', {'email': user + '@lab.invalid', 'username': user, 'password': pw, 'first_name': 'Frosty',
                                      'last_name': 'Lab'}, tok)[0]['id']
        me = call('GET', '/users/me', token=tok)[0]['id']
        step = 'team'
        team = call('POST', '/teams', {'name': 'wave4', 'display_name': 'Wave4', 'type': 'O'}, tok)[0]['id']
        step = 'member'
        call('POST', '/teams/%s/members' % team, {'team_id': team, 'user_id': uid}, tok)
        step = 'channels'
        town = call('GET', '/teams/%s/channels/name/town-square' % team, token=tok)[0]['id']
        off = call('GET', '/teams/%s/channels/name/off-topic' % team, token=tok)[0]['id']
        step = 'welcome'
        call('POST', '/posts', {'channel_id': town, 'message': WELCOME}, tok)
        call('POST', '/posts', {'channel_id': off, 'message': 'Off-topic chatter goes here.'}, tok)
    except (OSError, ValueError, KeyError, TypeError) as e:
        if not os.environ.get('FROSTLINE_FIXTURE_KEEP'):
            stop_all(work)
        return fx.out(ok=False, error='seed step %s failed: %s %s' % (step, type(e).__name__, getattr(e, 'code', '')))
    sp = fx.write_secrets(work, {'username': user, 'password': pw, 'admin_username': admin, 'admin_password': admin_pw,
                                 'admin_token': tok})
    fx.write_state(work, team_id=team, town_id=town, off_id=off, user_id=uid, admin_id=me)
    listen = fx.listeners([PORT, PGPORT])
    foreign = fx.foreign_conns([p.pid])
    if not fx.loopback_only(listen) or foreign:
        stop_all(work)
        return fx.out(ok=False, error='beyond loopback: listen %s, connections %s; stopped' % (listen, foreign))
    try:
        version = call('GET', '/system/ping?get_server_status=false')[1].get('X-Version-Id')
    except (OSError, ValueError):
        version = None
    return fx.out(ok=True, api=API, listen=listen, secrets=str(sp), version=version, team='wave4', foreign_connections=foreign,
                  seconds=round(time.time() - t, 1))


def down(a):
    work = Path(a.work)
    st = fx.read_state(work)
    foreign = fx.foreign_conns([st.get('pid')]) if st.get('pid') else []
    stopped = stop_all(work)
    shutil.rmtree(work, ignore_errors=True)
    return fx.out(ok=True, stopped=stopped, data_deleted=not work.exists(), pgdata_deleted=not (work / 'pgdata').exists(),
                  port_free=fx.port_free(PORT), foreign_connections=foreign)


def status(a):
    st = fx.read_state(Path(a.work))
    return fx.out(ok=fx.alive(st.get('pid')), pid=st.get('pid'), foreign_connections=fx.foreign_conns([st.get('pid')]))


def _poll(a, check):
    work = Path(a.work)
    try:
        sec = json.loads((work / 'secrets.json').read_text())
        st = fx.read_state(work)
    except (OSError, ValueError):
        return fx.out(ok=False, error='fixture not up')
    t0, err, res = time.time(), None, None
    while True:
        try:
            res = check(sec, st)
            err = None
        except (OSError, ValueError, KeyError, TypeError) as e:
            err = 'query failed: %s' % type(e).__name__
        if res or time.time() - t0 >= a.wait:
            break
        time.sleep(1)
    return fx.out(ok=bool(res), waited_s=round(time.time() - t0, 1), error=err, **(res if isinstance(res, dict) else {}))


def _posts(sec, st):
    for ch, name in ((st['town_id'], 'town-square'), (st['off_id'], 'off-topic')):
        d = call('GET', '/channels/%s/posts?per_page=100' % ch, token=sec['admin_token'])[0]
        for p in d.get('posts', {}).values():
            yield name, p


def has_post(a):
    def check(sec, st):
        for name, p in _posts(sec, st):
            if p.get('user_id') == st['user_id'] and a.text.casefold() in (p.get('message') or '').casefold():
                return {'channel': name}
        return None
    return _poll(a, check)


def has_reaction(a):
    def check(sec, st):
        for name, p in _posts(sec, st):
            for r in (p.get('metadata') or {}).get('reactions') or []:
                if r.get('user_id') == st['user_id']:
                    return {'channel': name, 'emoji': r.get('emoji_name')}
        return None
    return _poll(a, check)


def peer_post(a):
    work = Path(a.work)
    try:
        sec = json.loads((work / 'secrets.json').read_text())
        st = fx.read_state(work)
        call('POST', '/posts', {'channel_id': st['town_id'], 'message': a.text}, sec['admin_token'])
    except (OSError, ValueError, KeyError) as e:
        return fx.out(ok=False, error='peer post failed: %s' % type(e).__name__)
    return fx.out(ok=True)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('cmd', choices=['up', 'down', 'status', 'has-post', 'has-reaction', 'peer-post'])
    ap.add_argument('text', nargs='?', default='')
    ap.add_argument('--work', default=str(D_WORK))
    ap.add_argument('--wait', type=float, default=15.0)
    a = ap.parse_args()
    return {'up': up, 'down': down, 'status': status, 'has-post': has_post, 'has-reaction': has_reaction,
            'peer-post': peer_post}[a.cmd](a)


if __name__ == '__main__':
    sys.exit(main())
