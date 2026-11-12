#!/usr/bin/env python3
"""Home Assistant local backend fixture (demo mode) for the Home Assistant app (wave 4, lab 4 turn 45, L4-0144). Lab-local, one
throwaway owner.

  backend.py up | down | status
  backend.py prepare          once, with network: let HA install the requirements of this config into its venv (unguarded), then stop
  backend.py light-changed [--wait S]   ok when any demo light's state differs from its state at up (the app toggled it)

Install (user-local, turn 45): uv 0.13.7 (release tarball + .sha256), CPython 3.13 from uv, a venv ~/.local/opt/ha-venv with
homeassistant==2026.11.1 and home-assistant-frontend; `prepare` once.

up:   a fresh WORK/config (0700) with only `demo:`, `frontend:`, `http:` (127.0.0.1:8123), `auth`, `onboarding`, `config` (no
      default_config: no cloud, no zeroconf/ssdp/dhcp discovery, no analytics, no updater); `hass --skip-pip`; the outbound guard
      (netguard.c, LD_PRELOAD) refuses every non-loopback connection and DNS packet, and (FROSTLINE_FIXTURE_LOOPBACK_BIND=1) every
      bind beyond loopback: HA's mDNS otherwise binds *:5353, and the kit's private DNS-SD daemon then refuses every app launch on
      the host (MEASURED turn 45). up fails if HA still holds a non-loopback TCP listener or UDP socket. Onboarding is completed through its API: the
      owner (random name and password, only in WORK/secrets.json, 0600), core config, analytics off, integration step. The app
      then meets a finished server and shows the login form. The YAML http block is promoted from HA's pending trial to stable
      (L4-0154): unpromoted, HA reverts and exits 5 minutes after start.
down: stops HA by its recorded PID (exact argv) and deletes WORK.
Prints one JSON line. Credentials are never printed."""
import argparse, json, os, shutil, subprocess, sys, time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / '_lib'))
import fx  # noqa: E402
import guard  # noqa: E402

HOME = Path.home()
D_WORK = HOME / '.cache/frostline-fixtures/homeassistant'
VENV = HOME / '.local/opt/ha-venv'
PORT = 8123
API = 'http://127.0.0.1:%d' % PORT
CLIENT = API + '/'
CONFIG = """homeassistant:
  name: Frostline Lab
  latitude: 48.8566
  longitude: 2.3522
  elevation: 35
  unit_system: metric
  time_zone: UTC
  country: FR
  currency: EUR
http:
  server_host: 127.0.0.1
  server_port: %d
frontend:
config:
auth:
onboarding:
demo:
logger:
  default: warning
""" % PORT


# L4-0154 (t55, MEASURED: HA 2026.11 exited 5 min after every `up`, idle, no app: "Pending HTTP config was not confirmed within
# 0:05:00; reverting to the stable config and restarting"; with no supervisor the restart is an exit). The YAML `http:` block is
# migrated into the store as a *pending* trial that must be promoted (`http/config/promote`, admin websocket). `up` promotes it
# with the owner's token, through HA's own aiohttp (the venv), the token on stdin (never in argv), and checks nothing is pending.
PROMOTE = r"""
import asyncio, json, sys
import aiohttp
async def main():
    tok = json.loads(sys.stdin.read())['token']
    async with aiohttp.ClientSession() as s:
        async with s.ws_connect('ws://127.0.0.1:%d/api/websocket', timeout=30) as ws:
            await ws.receive_json()
            await ws.send_json({'type': 'auth', 'access_token': tok})
            if (await ws.receive_json()).get('type') != 'auth_ok':
                return print(json.dumps({'ok': False, 'error': 'auth'}))
            out = {}
            for i, t in ((1, 'http/config/promote'), (2, 'http/config')):
                await ws.send_json({'id': i, 'type': t})
                r = await ws.receive_json()
                out[t] = r.get('success'), (r.get('error') or {}).get('message'), r.get('result')
            cfg = out['http/config'][2] or {}
            print(json.dumps({'ok': bool(out['http/config'][0]) and cfg.get('pending') is None,
                              'promote': out['http/config/promote'][:2], 'pending': cfg.get('pending') is not None,
                              'revert_at': cfg.get('revert_at')}))
asyncio.run(main())
""" % PORT


def promote_http_config(tok):
    try:
        p = subprocess.run([str(VENV / 'bin/python3'), '-I', '-c', PROMOTE], input=json.dumps({'token': tok}), capture_output=True,
                           text=True, timeout=60)
        return json.loads(p.stdout.strip().splitlines()[-1])
    except (subprocess.TimeoutExpired, ValueError, IndexError, OSError) as e:
        return {'ok': False, 'error': type(e).__name__}


def hass_cmd(cfg, skip_pip=True):
    return [str(VENV / 'bin/python3'), '-m', 'homeassistant', '--config', str(cfg)] + (['--skip-pip'] if skip_pip else [])


def stop_all(work):
    return fx.stop_exact(fx.read_state(work).get('pid'), 'homeassistant', str(work), grace=30)


def write_config(work):
    cfg = work / 'config'
    cfg.mkdir()
    (cfg / 'configuration.yaml').write_text(CONFIG)
    return cfg


def prepare(a):
    work = fx.fresh_work(Path(a.work))
    cfg = write_config(work)
    (cfg / 'configuration.yaml').write_text(CONFIG.replace('  default: warning', '  default: info'))
    log = open(work / 'prepare.log', 'ab')
    p = subprocess.Popen(hass_cmd(cfg, skip_pip=False), cwd=work, stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                         start_new_session=True)
    fx.write_state(work, pid=p.pid)
    # HA answers /api/onboarding long before the demo's platforms (and their pip requirements) are set up: wait for the bootstrap's
    # own "Home Assistant initialized" line (logged at info here only), then stop (MEASURED turn 45: stopping at the API left
    # haffmpeg, rf_protocols, ... missing and the demo had no lights)
    end, done = time.time() + 1200, False
    while time.time() < end and p.poll() is None:
        try:
            done = 'Home Assistant initialized' in (work / 'prepare.log').read_text(errors='replace')
        except OSError:
            pass
        if done:
            break
        time.sleep(2)
    stop_all(work)
    shutil.rmtree(work, ignore_errors=True)
    return fx.out(ok=done, prepared=done)


def up(a):
    work = Path(a.work)
    if not (VENV / 'bin/python3').is_file():
        return fx.out(ok=False, error='Home Assistant venv missing (%s)' % VENV)
    stop_all(work)
    if not fx.port_free(PORT):
        return fx.out(ok=False, error='127.0.0.1:%d is busy' % PORT)
    t = time.time()
    work = fx.fresh_work(work)
    cfg = write_config(work)
    so = guard.build(work)
    env = guard.guarded_env(work, so, {k: v for k, v in os.environ.items() if k in ('PATH', 'LANG', 'HOME', 'USER', 'TZ')})
    env['FROSTLINE_FIXTURE_LOOPBACK_BIND'] = '1'   # L4-0144: HA's mDNS bound *:5353 and blocked the kit's DNS-SD daemon (every launch)
    log = open(work / 'server.log', 'ab')
    p = subprocess.Popen(hass_cmd(cfg), cwd=work, env=env, stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                         start_new_session=True)
    fx.write_state(work, pid=p.pid, started=time.time())
    if not fx.wait_http(API + '/api/onboarding', 240, p):
        stop_all(work)
        return fx.out(ok=False, error='Home Assistant did not answer /api/onboarding within 240 s (WORK/server.log)')
    if not guard.loaded(p.pid, so):
        stop_all(work)
        return fx.out(ok=False, error='outbound guard not loaded in Home Assistant; stopped')
    user, pw = fx.new_user('frosty'), fx.new_password()
    step = None
    try:
        step = 'owner'
        code = fx.http_json('POST', API + '/api/onboarding/users', {'client_id': CLIENT, 'name': 'Frosty Lab', 'username': user,
                                                                   'password': pw, 'language': 'en'})[0]['auth_code']
        step = 'token'
        tok = fx.http_json('POST', API + '/auth/token', {'grant_type': 'authorization_code', 'code': code, 'client_id': CLIENT},
                           form=True)[0]['access_token']
        h = {'Authorization': 'Bearer ' + tok}
        step = 'core_config'
        fx.http_json('POST', API + '/api/onboarding/core_config', {}, h)
        step = 'analytics'
        fx.http_json('POST', API + '/api/onboarding/analytics', {}, h)
        step = 'integration'
        fx.http_json('POST', API + '/api/onboarding/integration', {'client_id': CLIENT, 'redirect_uri': CLIENT + '?auth_callback=1'}, h)
        step = 'http_config'
        http_cfg = promote_http_config(tok)
        if not http_cfg.get('ok'):
            raise ValueError('http/config/promote: %s' % json.dumps(http_cfg)[:200])
        step = 'states'
        lights = {}
        for _ in range(60):
            states = fx.http_json('GET', API + '/api/states', headers=h)[0]
            lights = {s['entity_id']: s['state'] for s in states if s['entity_id'].startswith('light.')}
            if lights:
                break
            time.sleep(1)
    except (OSError, ValueError, KeyError, TypeError) as e:
        if not os.environ.get('FROSTLINE_FIXTURE_KEEP'):
            stop_all(work)
        return fx.out(ok=False, error='onboarding step %s failed: %s %s' % (step, type(e).__name__, getattr(e, 'code', '') or
                                                                              (str(e)[:200] if step == 'http_config' else '')))
    sp = fx.write_secrets(work, {'username': user, 'password': pw, 'token': tok})
    fx.write_state(work, lights=lights)
    listen = fx.listeners([PORT])
    udp = fx.udp_sockets([p.pid])
    if not fx.loopback_only(listen) or not fx.loopback_only(udp):
        stop_all(work)
        return fx.out(ok=False, error='beyond loopback: tcp %s, udp %s; stopped' % (listen, udp))
    return fx.out(ok=bool(lights), api=API, listen=listen, udp=udp, secrets=str(sp), lights=len(lights), guard_loaded=True,
                  http_config={k: http_cfg.get(k) for k in ('pending', 'revert_at', 'promote')},
                  blocked=guard.blocked(work), seconds=round(time.time() - t, 1), error=None if lights else 'no demo lights')


def down(a):
    work = Path(a.work)
    blocked = guard.blocked(work)
    pid = stop_all(work)
    shutil.rmtree(work, ignore_errors=True)
    return fx.out(ok=True, stopped=pid, data_deleted=not work.exists(), port_free=fx.port_free(PORT), blocked_outbound=blocked)


def status(a):
    st = fx.read_state(Path(a.work))
    # L4-0147: alive is not serving (t47-w4p3a: the app's "Could not connect to the server." both tries, server state unknown)
    serving = fx.alive(st.get('pid')) and fx.wait_http('http://127.0.0.1:%d/manifest.json' % PORT, 8, ok_codes=(200, 401, 404)) is not None
    return fx.out(ok=serving, alive=fx.alive(st.get('pid')), serving=serving, pid=st.get('pid'), blocked=guard.blocked(Path(a.work)))


def light_changed(a):
    work = Path(a.work)
    try:
        tok = json.loads((work / 'secrets.json').read_text())['token']
        before = fx.read_state(work)['lights']
    except (OSError, ValueError, KeyError):
        return fx.out(ok=False, error='fixture not up')
    t0, changed = time.time(), []
    while True:
        try:
            states = fx.http_json('GET', API + '/api/states', headers={'Authorization': 'Bearer ' + tok})[0]
            changed = sorted(s['entity_id'] for s in states if s['entity_id'] in before and s['state'] != before[s['entity_id']])
        except (OSError, ValueError):
            pass
        if changed or time.time() - t0 >= a.wait:
            break
        time.sleep(1)
    return fx.out(ok=bool(changed), changed=changed, waited_s=round(time.time() - t0, 1))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('cmd', choices=['up', 'down', 'status', 'prepare', 'light-changed'])
    ap.add_argument('--work', default=str(D_WORK))
    ap.add_argument('--wait', type=float, default=15.0)
    a = ap.parse_args()
    return {'up': up, 'down': down, 'status': status, 'prepare': prepare, 'light-changed': light_changed}[a.cmd](a)


if __name__ == '__main__':
    sys.exit(main())
