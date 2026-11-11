#!/usr/bin/env python3
"""openHAB server for the openHAB iOS app (wave 5, lab 4 turn 48, L4-0147).

  backend.py up | down | status
  backend.py item-state ITEM STATE      ok when the item's state is STATE (e.g. Lab_Light ON after the app's toggle)

Install (user-local, turn 48): Eclipse Temurin JRE 21.0.13+9 aarch64 (checked against its release .sha256.txt) in
~/.local/opt/jre-21.0.13, and openhab-5.2.4.tar.gz (GitHub release, sha256 3c776a78...) unpacked in ~/.local/opt/openhab-5.2.4.
The install directory is never written: each up copies conf/ and userdata/ into a fresh WORK (0700).

up:   WORK/conf with our own model (no add-ons, no bindings, no things): items/wave5.items and sitemaps/wave5.sitemap
      ("Wave 5 Lab": Frame "Lab" with Switch Lab_Light, Text Lab_Temperature 21.5 °C, Slider Lab_Dimmer 40);
      services/addons.cfg package=minimal, remote=false (no add-on repository is contacted);
      openHAB on http://127.0.0.1:8080 (OPENHAB_HTTP_ADDRESS=127.0.0.1; HTTPS on 127.0.0.1:8443; the Karaf console on 127.0.0.1:8101),
      anonymous REST as openHAB's default (no account is created). The outbound guard (netguard.c, LD_PRELOAD into the JVM) refuses
      every non-loopback connection, every DNS packet, and (FROSTLINE_FIXTURE_LOOPBACK_BIND=1) every non-loopback bind: openHAB's
      mDNS/UPnP discovery would otherwise bind *:5353 / *:1900. up fails when a non-loopback listener or any UDP 5353 socket remains.
      The item states are set through the REST API once the sitemap answers.
down: stops the JVM by its recorded PID (exact argv) and deletes WORK.
No secrets. Prints one JSON line."""
import argparse, json, os, shutil, signal, subprocess, sys, time, urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / '_lib'))
import fx  # noqa: E402
import guard  # noqa: E402

HOME = Path.home()
D_WORK = HOME / '.cache/frostline-fixtures/openhab'
OH = HOME / '.local/opt/openhab-5.2.4'
JRE = HOME / '.local/opt/jre-21.0.13'
PORT, HTTPS_PORT = 8080, 8443
API = 'http://127.0.0.1:%d/rest' % PORT
ITEMS = '''Switch Lab_Light "Lab Light" <light>
Number:Temperature Lab_Temperature "Temperature [%.1f °C]" <temperature>
Dimmer Lab_Dimmer "Lab Dimmer [%d %%]" <slider>
'''
SITEMAP = '''sitemap wave5 label="Wave 5 Lab" {
    Frame label="Lab" {
        Switch item=Lab_Light
        Text item=Lab_Temperature
        Slider item=Lab_Dimmer
    }
}
'''
STATES = [('Lab_Light', 'OFF'), ('Lab_Temperature', '21.5 °C'), ('Lab_Dimmer', '40')]


def put_state(item, state):
    req = urllib.request.Request('%s/items/%s/state' % (API, item), data=state.encode(), method='PUT', headers={'Content-Type': 'text/plain'})
    with urllib.request.urlopen(req, timeout=20) as r:
        return r.status


def get_item(item):
    with urllib.request.urlopen('%s/items/%s' % (API, item), timeout=20) as r:
        return json.loads(r.read())


def up(a):
    work = Path(a.work)
    if not (OH / 'start.sh').is_file() or not (JRE / 'bin/java').is_file():
        return fx.out(ok=False, error='openHAB or the JRE is not installed (see the docstring)')
    fx.stop_exact(fx.read_state(work).get('pid'), 'java', str(work))
    for p in (PORT, HTTPS_PORT, 8101):
        if not fx.port_free(p):
            return fx.out(ok=False, error='127.0.0.1:%d is busy' % p)
    t = time.time()
    work = fx.fresh_work(work)
    shutil.copytree(OH / 'conf', work / 'conf')
    shutil.copytree(OH / 'userdata', work / 'userdata')
    (work / 'logs').mkdir()
    (work / 'conf/items/wave5.items').write_text(ITEMS)
    (work / 'conf/sitemaps/wave5.sitemap').write_text(SITEMAP)
    (work / 'conf/services/addons.cfg').write_text('package = minimal\nremote = false\n')
    so = guard.build(work)
    env = guard.guarded_env(work, so, dict(os.environ, JAVA_HOME=str(JRE), PATH='%s/bin:%s' % (JRE, os.environ.get('PATH', '')),
                                           OPENHAB_CONF=str(work / 'conf'), OPENHAB_USERDATA=str(work / 'userdata'),
                                           OPENHAB_LOGDIR=str(work / 'logs'), OPENHAB_HTTP_ADDRESS='127.0.0.1',
                                           OPENHAB_HTTP_PORT=str(PORT), OPENHAB_HTTPS_PORT=str(HTTPS_PORT),
                                           EXTRA_JAVA_OPTS='-Xmx768m -Djava.net.preferIPv4Stack=true -Duser.home=%s' % work,
                                           FROSTLINE_FIXTURE_LOOPBACK_BIND='1', HOME=str(work)))
    p = subprocess.Popen([str(OH / 'start.sh'), 'server'], cwd=str(work), env=env, stdout=open(work / 'server.log', 'ab'),
                         stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, start_new_session=True)
    fx.write_state(work, pid=p.pid)
    end = time.time() + float(a.wait)
    ready = False
    while time.time() < end and p.poll() is None:
        try:
            with urllib.request.urlopen('%s/sitemaps/wave5' % API, timeout=5) as r:
                ready = r.status == 200 and b'Lab_Light' in r.read()
        except OSError:
            ready = False
        if ready:
            break
        time.sleep(2)
    if not ready:
        _stop(work)
        return fx.out(ok=False, error='openHAB did not serve the wave5 sitemap in %ss (rc %s)' % (a.wait, p.poll()))
    # L4-0147: the sitemap answers before startup has settled ("Error installing boot features" with remote=false, then a model
    # reload; MEASURED: 1 of 3 starts dropped the REST API seconds after the first answer). Require 15 s of answers in a row.
    stable_since, end = time.time(), time.time() + 120
    while time.time() < end:
        try:
            get_item('Lab_Light')
        except OSError:
            stable_since = time.time()
        if time.time() - stable_since >= 15:
            break
        time.sleep(1)
    try:
        for item, state in STATES:
            put_state(item, state)
    except OSError as e:
        _stop(work)
        return fx.out(ok=False, error='setting item states failed: %s' % type(e).__name__)
    jvm = java_pid(p.pid, work, wait=10)
    fx.write_state(work, jvm=jvm)
    if not jvm or not guard.loaded(jvm, so):   # refuse to keep a server the outbound guard is not in
        _stop(work)
        return fx.out(ok=False, error='the outbound guard is not loaded in the JVM (pid %s)' % jvm)
    pids = [p.pid] + ([jvm] if jvm else [])
    lst = fx.listeners([PORT, HTTPS_PORT, 8101])
    udp = fx.udp_sockets(pids)
    bad_udp = [u for u in udp if u.endswith(':5353') or not fx.loopback_only([u])]
    if not fx.loopback_only(lst) or bad_udp:
        _stop(work)
        return fx.out(ok=False, error='openHAB not loopback-only', listen=lst, udp=udp)
    return fx.out(ok=True, api='http://127.0.0.1:%d' % PORT, sitemap='wave5', listen=lst, udp=udp, jvm=jvm,
                  guard_loaded=True, foreign=fx.foreign_conns(pids), seconds=round(time.time() - t, 1))


def descendants(pid, depth=4):
    """PIDs below pid (children of children...), bounded; from /proc/PID/task/*/children"""
    out, level = [], [pid]
    for _ in range(depth):
        nxt = []
        for q in level:
            for t in Path('/proc/%d/task' % q).glob('*') if Path('/proc/%d/task' % q).is_dir() else []:
                try:
                    nxt += [int(x) for x in (t / 'children').read_text().split()]
                except OSError:
                    pass
        out += nxt
        level = nxt
    return out


def java_pid(pid, work=None, wait=0):
    """start.sh -> karaf (sh) -> java: the JVM whose argv holds our WORK (-Dopenhab.conf=WORK/conf), found among the launcher's
    descendants (L4-0147: one level was not enough in 1 of 2 starts, M). Polled up to `wait` s."""
    end = time.time() + wait
    while True:
        for q in [pid] + descendants(pid):
            try:
                argv = Path('/proc/%d/cmdline' % q).read_bytes()
            except OSError:
                continue
            if b'java' in argv.split(b'\0')[0] and (work is None or str(work).encode() in argv):
                return q
        if time.time() >= end:
            return None
        time.sleep(0.5)


def _stop(work):
    """L4-0147: runtime/bin/karaf (a shell loop) restarts the JVM when it exits (MEASURED: killing only the JVM left a new one
    running), so stop the karaf shells first (SIGKILL: a shell waiting on java; exact PIDs, argv checked), then the JVM, then the
    launcher. Every PID is the recorded one or a descendant of it, matched on its own argv."""
    st = fx.read_state(work)
    pid, jvm = st.get('pid'), st.get('jvm')
    tree = [pid] + descendants(pid) if pid and fx.alive(pid) else []
    shells = [q for q in tree if b'runtime/bin/karaf' in _argv(q) and q != jvm]
    jvms = sorted({q for q in tree + ([jvm] if jvm else []) if q and b'java' in _argv(q).split(b'\0')[0] and str(work).encode() in _argv(q)})
    for q in shells:
        try:
            os.kill(q, signal.SIGKILL)
        except OSError:
            pass
    stopped = [fx.stop_exact(q, 'java', str(work), grace=40) for q in jvms]
    if pid and fx.alive(pid):
        fx.stop_exact(pid, 'openhab-5.2.4', grace=10)
    return [x for x in stopped if x] or None


def _argv(q):
    try:
        return Path('/proc/%d/cmdline' % q).read_bytes()
    except (OSError, TypeError):
        return b''


def down(a):
    work = Path(a.work)
    try:
        blocked = guard.blocked(work)
    except Exception:  # noqa: BLE001
        blocked = None
    pid = _stop(work)
    shutil.rmtree(work, ignore_errors=True)
    return fx.out(ok=True, stopped=pid, data_deleted=not work.exists(), port_free=fx.port_free(PORT), blocked_outbound=blocked)


def status(a):
    st = fx.read_state(Path(a.work))
    return fx.out(ok=fx.alive(st.get('pid')) and not fx.port_free(PORT), pid=st.get('pid'))


def item_state(a):
    try:
        it = get_item(a.item)
    except OSError as e:
        return fx.out(ok=False, error='item %s: %s' % (a.item, type(e).__name__))
    return fx.out(ok=str(it.get('state')) == a.state, item=a.item, state=it.get('state'), want=a.state)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('cmd', choices=['up', 'down', 'status', 'item-state'])
    ap.add_argument('item', nargs='?')
    ap.add_argument('state', nargs='?')
    ap.add_argument('--work', default=str(D_WORK))
    ap.add_argument('--wait', default=240)
    a = ap.parse_args()
    if a.cmd == 'item-state' and not (a.item and a.state):
        ap.error('item-state ITEM STATE')
    return {'up': up, 'down': down, 'status': status, 'item-state': item_state}[a.cmd](a)


if __name__ == '__main__':
    sys.exit(main())
