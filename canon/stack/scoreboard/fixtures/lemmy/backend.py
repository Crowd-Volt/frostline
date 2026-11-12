#!/usr/bin/env python3
"""Lemmy local backend fixture for Mlem and Voyager (wave 4, lab 4 turn 45, L4-0144). Lab-local, throwaway accounts only
(the founder's approval for GoToSocial/Jellyfin covers it, 2026-11-10).

  backend.py up | down | status
  backend.py has-comment TEXT [--wait S]   ok when the seeded user's comment containing TEXT is on the server
  backend.py has-vote [--wait S]           ok when the seeded user has upvoted any seeded post
  backend.py subscribed [--wait S]         ok when the seeded user follows the seeded community

up:   a fresh WORK (0700):
      - PostgreSQL 16 (user-local, as tapledger) in WORK/pgdata on 127.0.0.1:5435 only, random password;
      - lemmy_server 0.19.21 (the dessalines/lemmy arm64 image's binary, pulled by digest; ~/.local/opt/lemmy-0.19.21) on
        127.0.0.1:8536, hostname "127.0.0.2" (L4-0152), federation off (the default; set again through the API), no pict-rs, no email;
        the outbound guard (netguard.c, LD_PRELOAD) refuses every non-loopback connection and DNS packet;
      - a TLS front (tlsfront.py) with a lab-only CA (labca.make; CA key deleted after signing) on https://127.0.0.2 (port 443,
        bound by bindlow on its own loopback address since L4-0152: GoToSocial has 127.0.0.1:443) for apps that build https URLs and accept no port (Voyager: hostname with a dot, https only). The CA is
        returned as trust_roots (run.py adds it to the device user trust store for the run). Plain http://localhost:8536 also
        works (Mlem turns "localhost:PORT" into http);
      - seed (idempotent: WORK is recreated every up): the admin from Lemmy's first-start setup, one throwaway user, the
        community "wave4" (the user is not subscribed), 3 posts and 1 comment by the admin. Registration is closed again
        after the user is made; rate limits are raised so the seed and one app run fit.
      Credentials (user, password; admin password) only in WORK/secrets.json (0600).
down: stops lemmy, the front and PostgreSQL by recorded PID (exact argv), deletes WORK.
Prints one JSON line. Credentials are never printed."""
import argparse, json, os, subprocess, sys, time, urllib.error
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / '_lib'))
import fx  # noqa: E402
import guard  # noqa: E402
import labca  # noqa: E402

HOME = Path.home()
D_WORK = HOME / '.cache/frostline-fixtures/lemmy'
D_LEMMY = HOME / '.local/opt/lemmy-0.19.21'
BINDLOW = HOME / '.local/opt/fl-bindlow/bindlow'
PORT, PGPORT, TLS_PORT = 8536, 5435, 443
# lab 4 L4-0152: the TLS front (and Lemmy's hostname) on its own loopback address, so Lemmy and GoToSocial (127.0.0.1:443) run in one
# pass. Voyager/Mlem type this host. FROSTLINE_LEMMY_HOST=127.0.0.1 is the old single-fixture setup (bindlow before L4-0152).
TLS_HOST = os.environ.get('FROSTLINE_LEMMY_HOST', '127.0.0.2')
API = 'http://127.0.0.1:%d' % PORT
LIB = Path(__file__).resolve().parent.parent / '_lib'
POSTS = [('Hello from the Frostline lab', 'The first seeded post of wave 4. Open it to see the comment thread.'),
         ('Second seeded post', 'A second post so the feed has more than one row.'),
         ('Third seeded post', 'A third post for scrolling.')]


def call(method, path, body=None, jwt=None, timeout=30):
    h = {'Authorization': 'Bearer ' + jwt} if jwt else {}
    return fx.http_json(method, API + path, body, h, timeout)[0]


def stop_all(work):
    st = fx.read_state(work)
    stopped = []
    if fx.stop_exact(st.get('front_pid'), 'tlsfront.py', str(work)):
        stopped.append('front')
    if fx.stop_exact(st.get('pid'), 'lemmy_server'):
        stopped.append('lemmy')
    if fx.pg_down(work):
        stopped.append('postgres')
    return stopped


def up(a):
    work = Path(a.work)
    if not (D_LEMMY / 'lemmy_server').is_file():
        return fx.out(ok=False, error='lemmy_server missing under %s' % D_LEMMY)
    if a.tls and not BINDLOW.is_file():
        return fx.out(ok=False, error='bindlow missing (%s); see fixtures/_lib/bindlow.c' % BINDLOW)
    stop_all(work)
    for h, p in [('127.0.0.1', PORT), ('127.0.0.1', PGPORT)] + ([(TLS_HOST, TLS_PORT)] if a.tls else []):
        if not fx.port_free(p, h):
            return fx.out(ok=False, error='%s:%d is busy' % (h, p))
    t = time.time()
    work = fx.fresh_work(work)
    try:
        pgpw, pgpid = fx.pg_up(work, PGPORT, 'lemmy', 'lemmy')
    except RuntimeError as e:
        stop_all(work)
        return fx.out(ok=False, error=str(e))
    admin, admin_pw = fx.new_user('labadmin'), fx.new_password()
    user, pw = fx.new_user('frosty'), fx.new_password()
    cfg = work / 'lemmy.hjson'
    fd = os.open(cfg, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, 'w') as f:
        f.write(json.dumps({'hostname': TLS_HOST, 'bind': '127.0.0.1', 'port': PORT, 'tls_enabled': True,
                            'setup': {'admin_username': admin, 'admin_password': admin_pw, 'site_name': 'Frostline Lab'}}, indent=1))
    so = guard.build(work)
    env = guard.guarded_env(work, so, {k: v for k, v in os.environ.items() if k in ('PATH', 'LANG', 'HOME', 'USER', 'TZ')})
    env.update(LEMMY_CONFIG_LOCATION=str(cfg), LEMMY_DATABASE_URL='postgres://lemmy:%s@127.0.0.1:%d/lemmy' % (pgpw, PGPORT),
               LD_LIBRARY_PATH=str(fx.PG_LIB), RUST_LOG='warn')
    log = open(work / 'server.log', 'ab')
    p = subprocess.Popen([str(D_LEMMY / 'lemmy_server')], cwd=work, env=env, stdout=log, stderr=subprocess.STDOUT,
                         stdin=subprocess.DEVNULL, start_new_session=True)
    fx.write_state(work, pid=p.pid, pg_pid=pgpid, started=time.time())
    if not fx.wait_http(API + '/api/v3/site', 180, p):
        stop_all(work)
        return fx.out(ok=False, error='lemmy did not answer /api/v3/site within 180 s (WORK/server.log)')
    if not guard.loaded(p.pid, so):
        stop_all(work)
        return fx.out(ok=False, error='outbound guard not loaded in lemmy; stopped')
    step = None
    try:
        step = 'admin-login'
        ajwt = call('POST', '/api/v3/user/login', {'username_or_email': admin, 'password': admin_pw})['jwt']
        limits = {k: 9999 for k in ('rate_limit_message', 'rate_limit_post', 'rate_limit_register', 'rate_limit_image',
                                    'rate_limit_comment', 'rate_limit_search')}
        limits.update({k: 60 for k in ('rate_limit_message_per_second', 'rate_limit_post_per_second', 'rate_limit_register_per_second',
                                       'rate_limit_image_per_second', 'rate_limit_comment_per_second', 'rate_limit_search_per_second')})
        step = 'edit-site'
        call('PUT', '/api/v3/site', dict(limits, registration_mode='Open', captcha_enabled=False, require_email_verification=False,
                                         federation_enabled=False, default_post_listing_type='Local', application_question=None),
             ajwt)
        step = 'register'
        reg = call('POST', '/api/v3/user/register', {'username': user, 'password': pw, 'password_verify': pw, 'show_nsfw': False})
        if not reg.get('jwt'):
            raise ValueError('register returned no jwt')
        step = 'close-registration'
        call('PUT', '/api/v3/site', {'registration_mode': 'Closed'}, ajwt)
        step = 'community'
        cid = call('POST', '/api/v3/community', {'name': 'wave4', 'title': 'Wave 4', 'description': 'Seeded by the Frostline lab fixture.'},
                   ajwt)['community_view']['community']['id']
        pids = []
        for title, body in POSTS:
            step = 'post'
            pids.append(call('POST', '/api/v3/post', {'name': title, 'body': body, 'community_id': cid}, ajwt)['post_view']['post']['id'])
        step = 'comment'
        call('POST', '/api/v3/comment', {'content': 'Seeded comment from the lab admin.', 'post_id': pids[0]}, ajwt)
    except (OSError, ValueError, KeyError, TypeError) as e:
        if not os.environ.get('FROSTLINE_FIXTURE_KEEP'):
            stop_all(work)
        return fx.out(ok=False, error='seed step %s failed: %s %s' % (step, type(e).__name__, getattr(e, 'code', '')))
    sp = fx.write_secrets(work, {'username': user, 'password': pw, 'admin_username': admin, 'admin_password': admin_pw,
                                 'admin_jwt': ajwt, 'user_jwt': reg['jwt']})
    fx.write_state(work, community_id=cid, post_ids=pids)
    front = None
    if a.tls:
        labca.make(work, ips=sorted({'127.0.0.1', TLS_HOST}))
        flog = open(work / 'front.log', 'ab')
        bind = str(TLS_PORT) if TLS_HOST == '127.0.0.1' else '%s:%d' % (TLS_HOST, TLS_PORT)   # L4-0152
        front = subprocess.Popen([str(BINDLOW), bind, sys.executable, '-I', str(LIB / 'tlsfront.py'), str(work), str(PORT),
                                  '--fd', '3'], stdout=flog, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, start_new_session=True)
        fx.write_state(work, front_pid=front.pid)
        ok = False
        for _ in range(50):
            if front.poll() is not None:
                break
            try:
                import ssl
                import urllib.request
                ctx = ssl.create_default_context(cafile=str(work / 'ca.pem'))
                with urllib.request.urlopen('https://%s/api/v3/site' % TLS_HOST, context=ctx, timeout=5) as r:
                    ok = r.status == 200
                break
            except OSError:
                time.sleep(0.2)
        if not ok:
            stop_all(work)
            return fx.out(ok=False, error='TLS front on %s:%d did not serve /api/v3/site (WORK/front.log; a bindlow older than L4-0152 binds 127.0.0.1 only: rebuild it, or FROSTLINE_LEMMY_HOST=127.0.0.1)' % (TLS_HOST, TLS_PORT))
    ports = (PORT, PGPORT) + ((TLS_PORT,) if a.tls else ())
    listen = fx.listeners(ports)
    if not fx.loopback_only(listen):
        stop_all(work)
        return fx.out(ok=False, error='listens beyond loopback: %s; stopped' % listen)
    try:
        version = call('GET', '/api/v3/site').get('version')
    except (OSError, ValueError):
        version = None
    return fx.out(ok=True, api='https://' + TLS_HOST if a.tls else API, tls_host=TLS_HOST, api_http='http://localhost:%d' % PORT, listen=listen,
                  secrets=str(sp), trust_roots=[str(work / 'ca.pem')] if a.tls else [], version=version, community='wave4',
                  posts=len(pids), guard_loaded=True, blocked=guard.blocked(work), seconds=round(time.time() - t, 1))


def down(a):
    work = Path(a.work)
    blocked = guard.blocked(work)
    stopped = stop_all(work)
    import shutil
    shutil.rmtree(work, ignore_errors=True)
    return fx.out(ok=True, stopped=stopped, data_deleted=not work.exists(), pgdata_deleted=not (work / 'pgdata').exists(),
                  port_free=fx.port_free(PORT), blocked_outbound=blocked)


def status(a):
    work = Path(a.work)
    st = fx.read_state(work)
    return fx.out(ok=fx.alive(st.get('pid')), pid=st.get('pid'), front=fx.alive(st.get('front_pid')), blocked=guard.blocked(work))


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


def has_comment(a):
    def check(sec, st):
        for pid in st['post_ids']:
            cs = call('GET', '/api/v3/comment/list?post_id=%d&limit=50&type_=All' % pid, jwt=sec['admin_jwt'])['comments']
            hit = [c for c in cs if c['creator']['name'] == sec['username'] and a.text.casefold() in c['comment']['content'].casefold()]
            if hit:
                return {'post_index': st['post_ids'].index(pid)}
        return None
    return _poll(a, check)


def has_vote(a):
    def check(sec, st):
        for pid in st['post_ids']:
            pv = call('GET', '/api/v3/post?id=%d' % pid, jwt=sec['user_jwt'])['post_view']
            if pv.get('my_vote') == 1:
                return {'post_index': st['post_ids'].index(pid), 'score': pv['counts']['score']}
        return None
    return _poll(a, check)


def subscribed(a):
    def check(sec, st):
        cv = call('GET', '/api/v3/community?id=%d' % st['community_id'], jwt=sec['user_jwt'])['community_view']
        return {'subscribed': cv['subscribed']} if cv.get('subscribed') in ('Subscribed', 'Pending') else None
    return _poll(a, check)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('cmd', choices=['up', 'down', 'status', 'has-comment', 'has-vote', 'subscribed'])
    ap.add_argument('text', nargs='?', default='')
    ap.add_argument('--work', default=str(D_WORK))
    ap.add_argument('--no-tls', dest='tls', action='store_false', help='skip the https://127.0.0.2 front (port 443)')
    ap.add_argument('--wait', type=float, default=15.0)
    a = ap.parse_args()
    return {'up': up, 'down': down, 'status': status, 'has-comment': has_comment, 'has-vote': has_vote,
            'subscribed': subscribed}[a.cmd](a)


if __name__ == '__main__':
    sys.exit(main())
