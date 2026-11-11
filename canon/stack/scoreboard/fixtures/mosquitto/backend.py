#!/usr/bin/env python3
"""MQTT broker for MQTTAnalyzer (wave 5, lab 4 turn 48, L4-0147).

  backend.py up | down | status
  backend.py has-message TOPIC [TEXT]   ok when the broker carried a publish on TOPIC (whose payload contains TEXT)

up:   a fresh WORK (0700); Eclipse Mosquitto 2.0.18 (Ubuntu noble arm64 .debs, `apt-get download` + `dpkg -x` into
      ~/.local/opt/mosquitto-2.0.18, sha256s in DEBS.sha256; no system install) with one listener, 127.0.0.1:1883, plain MQTT,
      anonymous (loopback only, no accounts), persistence off. A recorder (mosquitto_sub -v -t '#') logs every publish to
      WORK/messages.log; the publisher sends retained `wave5/temp` = `21.5` and `wave5/status` = `online` at up and then
      `wave5/temp` every 5 s (the "pump" child of this file).
down: stops the pump, the recorder and the broker by recorded PID (exact argv) and deletes WORK.
No secrets (anonymous broker on loopback). No mDNS/UDP (the broker binds TCP only; checked at up). Prints one JSON line."""
import argparse, os, shutil, subprocess, sys, time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / '_lib'))
import fx  # noqa: E402

HOME = Path.home()
D_WORK = HOME / '.cache/frostline-fixtures/mosquitto'
OPT = HOME / '.local/opt/mosquitto-2.0.18'
BROKER = OPT / 'usr/sbin/mosquitto'
PUB = OPT / 'usr/bin/mosquitto_pub'
SUB = OPT / 'usr/bin/mosquitto_sub'
PORT = 1883
RETAINED = [('wave5/temp', '21.5'), ('wave5/status', 'online')]


def env():
    lib = OPT / 'usr/lib/aarch64-linux-gnu'
    return dict(os.environ, LD_LIBRARY_PATH=':'.join(x for x in (str(lib), os.environ.get('LD_LIBRARY_PATH', '')) if x))


def pub(topic, payload, retain=True):
    return subprocess.run([str(PUB), '-h', '127.0.0.1', '-p', str(PORT), '-i', 'frostline-fixture-pub', '-t', topic, '-m', payload]
                          + (['-r'] if retain else []), env=env(), capture_output=True, timeout=15).returncode == 0


def up(a):
    work = Path(a.work)
    if not BROKER.is_file():
        return fx.out(ok=False, error='no mosquitto at %s (see the docstring)' % BROKER)
    _stop(work)
    if not fx.port_free(PORT):
        return fx.out(ok=False, error='127.0.0.1:%d is busy' % PORT)
    t = time.time()
    work = fx.fresh_work(work)
    conf = work / 'mosquitto.conf'
    conf.write_text('listener %d 127.0.0.1\nallow_anonymous true\npersistence false\nlog_dest file %s\nlog_type error\nlog_type warning\n'
                    'log_type notice\nlog_type information\nconnection_messages true\n' % (PORT, work / 'broker.log'))
    b = subprocess.Popen([str(BROKER), '-c', str(conf)], env=env(), stdout=subprocess.DEVNULL, stderr=open(work / 'broker.err', 'wb'),
                         stdin=subprocess.DEVNULL, start_new_session=True, cwd=str(work))
    fx.write_state(work, broker=b.pid)
    for _ in range(50):
        if not fx.port_free(PORT) or b.poll() is not None:
            break
        time.sleep(0.1)
    if fx.port_free(PORT):
        _stop(work)
        return fx.out(ok=False, error='broker did not listen (rc %s)' % b.poll())
    rec = subprocess.Popen([str(SUB), '-h', '127.0.0.1', '-p', str(PORT), '-i', 'frostline-fixture-rec', '-v', '-t', '#'], env=env(),
                           stdout=open(work / 'messages.log', 'ab', buffering=0), stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL,
                           start_new_session=True, cwd=str(work))
    fx.write_state(work, recorder=rec.pid)
    time.sleep(0.5)
    ok_pub = all(pub(t_, p_) for t_, p_ in RETAINED)
    pump = subprocess.Popen([sys.executable, '-I', str(Path(__file__).resolve()), '_pump', '--work', str(work)], stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL, start_new_session=True, cwd=str(work))
    fx.write_state(work, pump=pump.pid)
    time.sleep(1.0)
    lst = fx.listeners([PORT])
    udp = fx.udp_sockets([b.pid])
    if not fx.loopback_only(lst) or udp:
        _stop(work)
        return fx.out(ok=False, error='broker not loopback-only', listen=lst, udp=udp)
    seen = (work / 'messages.log').read_text(errors='replace')
    return fx.out(ok=ok_pub and 'wave5/temp 21.5' in seen, mqtt='mqtt://127.0.0.1:%d' % PORT, listen=lst, udp=udp, retained=[x[0] for x in RETAINED],
                  recorder_saw_retained='wave5/temp 21.5' in seen, seconds=round(time.time() - t, 1))


def pump(a):
    """the periodic publisher: wave5/temp every 5 s (retained), until stopped"""
    while True:
        time.sleep(5)
        pub('wave5/temp', '21.5')


def _stop(work):
    st = fx.read_state(work)
    return [fx.stop_exact(st.get('pump'), '_pump', str(work)), fx.stop_exact(st.get('recorder'), 'mosquitto_sub', 'frostline-fixture-rec'),
            fx.stop_exact(st.get('broker'), 'mosquitto', str(work / 'mosquitto.conf'))]


def down(a):
    work = Path(a.work)
    stopped = _stop(work)
    shutil.rmtree(work, ignore_errors=True)
    return fx.out(ok=True, stopped=stopped, data_deleted=not work.exists(), port_free=fx.port_free(PORT))


def status(a):
    st = fx.read_state(Path(a.work))
    return fx.out(ok=fx.alive(st.get('broker')) and not fx.port_free(PORT), pids=st)


def has_message(a):
    """`mosquitto_sub -v` lines are 'TOPIC PAYLOAD'; the fixture's own client ids never publish on other topics"""
    try:
        lines = (Path(a.work) / 'messages.log').read_text(errors='replace').splitlines()
    except OSError:
        return fx.out(ok=False, error='no message log (fixture not up?)')
    hits = [l for l in lines if l.split(' ', 1)[0] == a.topic and (a.text is None or a.text in l.split(' ', 1)[-1])]
    return fx.out(ok=bool(hits), topic=a.topic, matches=len(hits), last=hits[-1][:200] if hits else None, messages=len(lines))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('cmd', choices=['up', 'down', 'status', 'has-message', '_pump'])
    ap.add_argument('topic', nargs='?')
    ap.add_argument('text', nargs='?')
    ap.add_argument('--work', default=str(D_WORK))
    a = ap.parse_args()
    if a.cmd == 'has-message' and not a.topic:
        ap.error('has-message TOPIC [TEXT]')
    return {'up': up, 'down': down, 'status': status, 'has-message': has_message, '_pump': pump}[a.cmd](a)


if __name__ == '__main__':
    sys.exit(main())
