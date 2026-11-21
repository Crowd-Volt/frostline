"""lab 5 r22 (review 10 R2/R3/R5/P1): the forward supervisor with the real nft, in a throwaway user+network namespace.
    unshare -rn python3 -I fwd_lifetime_ns.py <canon/stack/tools> <scratch dir>
Prints one JSON object. A stand-in agent (it only says 'AGENT' to every connection) replaces frostline.py; nothing outside
the namespace is touched."""
import json
import os
import signal
import socket
import subprocess
import sys
import threading
import time
from argparse import Namespace
from pathlib import Path

T, SCR = sys.argv[1], Path(sys.argv[2])
sys.path.insert(0, T)
assert os.getuid() == 0 and open('/proc/self/uid_map').read().split()[1] != '0', 'run under unshare -rn'
subprocess.run(['ip', 'link', 'set', 'lo', 'up'], check=True)
import frostline_forward as F          # noqa: E402
import frostline_forward_lease as FL   # noqa: E402

FW = FL.Firewall(lock=str(SCR / 'fwd.lock'))
AGENT = SCR / 'agent.py'
AGENT.write_text('''
import json, os, socket, sys
lfd, cfd = map(int, os.environ['FROSTLINE_FORWARD_FDS'].split())
l = socket.socket(fileno=lfd); c = socket.socket(fileno=cfd)
c.sendall(b'R'); reply = c.makefile('r').readline(); c.close()
open(sys.argv[1], 'w').write(reply)
while True:
    s, _ = l.accept(); s.sendall(b'AGENT'); s.settimeout(5)
    try:
        s.recv(1)   # the device closes first: no TIME_WAIT is left on the listener's port
    except OSError:
        pass
    s.close()
''')
out = {}


def nft_table():
    return subprocess.run(['nft', 'list', 'table', 'ip', FL.TABLE], capture_output=True, text=True).stdout


def dial(addr, port):
    c = socket.socket()
    c.settimeout(2)
    try:
        c.connect((addr, port))
        return c.recv(16).decode() or '(closed)'
    except OSError as e:
        return 'FAILS (%s)' % (e.strerror or type(e).__name__)
    finally:
        c.close()


def squat(addr, port):
    s = socket.socket()
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        s.bind((addr, port))
        s.listen(8)
        s.setblocking(False)
        return s
    except OSError as e:
        s.close()
        return 'FAILS (%s)' % e.strerror


def got(s):
    try:
        s.accept()
        return 'RECEIVED A CONNECTION'
    except BlockingIOError:
        return 'nothing'


def one(port, device):
    st = SCR / ('state-%d' % port)
    addr = F.device_address(str(st / 'frostline-agent'), device)
    pre = squat(addr, port) if port >= 1024 else None     # P1: somebody bound the device's port first
    box = {}
    notes = []
    ready = SCR / ('ready-%d' % port)

    def launch(fds_env, pass_fds):
        box['p'] = subprocess.Popen([sys.executable, '-I', str(AGENT), str(ready)], env=dict(os.environ, **fds_env), pass_fds=pass_fds)
        return box['p']
    r = {'addr': addr, 'port': port}

    def scenario():
        t0 = time.time()
        while not ready.exists() and time.time() - t0 < 10:
            time.sleep(0.05)
        r['activation_reply'] = ready.read_text().strip()
        import re
        m = re.search(r'dnat to %s:(\d+)' % re.escape(addr), nft_table())
        if not m:
            r['table'] = nft_table()
            box['p'].kill()
            box['killed_at'] = time.time()
            return
        high = int(m.group(1))
        r['live_dial_port'] = dial(addr, port)
        hs = squat(addr, high)
        r['live_squat_high'] = hs if isinstance(hs, str) else 'BOUND'
        if pre is not None:
            r['live_presquatter_got'] = got(pre)
        try:
            FW.activate(1001, addr, port, 40000, os.getpid(), F._pid_start(os.getpid()))
            r['live_second_rule'] = 'ADDED'
        except FL.Refused as e:
            r['live_second_rule'] = 'refused %s' % e.kind
        r['high'] = high
        box['p'].send_signal(signal.SIGKILL)
        box['killed_at'] = time.time()
    th = threading.Thread(target=scenario)
    th.start()
    rc = FL.supervise(st, Namespace(pw_dir='/', pw_name='root', pw_uid=0, pw_gid=0), 'm1', Namespace(device=device, id='f%d' % port, port=port, name=None),
                      1001, fw=FW, launch=launch, note=notes.append)
    r['rules_gone_after_s'] = round(time.time() - box['killed_at'], 3)
    th.join()
    r['supervise_rc'] = rc
    r['note'] = notes
    r['rules_left'] = [ln.strip() for ln in nft_table().splitlines() if 'fwd:' in ln]
    r['dead_ss'] = subprocess.run(['ss', '-tanpH', 'sport = :%d' % r['high']], capture_output=True, text=True).stdout.strip()[:600]
    sq = squat(addr, r['high'])
    r['dead_squat_high'] = 'BOUND' if not isinstance(sq, str) else sq
    r['dead_dial_port'] = dial(addr, port)
    r['dead_dial_high'] = dial(addr, r['high'])
    r['dead_squatter_high_got'] = got(sq) if not isinstance(sq, str) else None
    if pre is not None:
        r['dead_presquatter_got'] = got(pre)
    # recovery: a new forward of the same device and port works while both squatters stay bound
    ready.unlink()
    box2 = {}

    def launch2(fds_env, pass_fds):
        box2['p'] = subprocess.Popen([sys.executable, '-I', str(AGENT), str(ready)], env=dict(os.environ, **fds_env), pass_fds=pass_fds)
        return box2['p']

    def scenario2():
        t0 = time.time()
        while not ready.exists() and time.time() - t0 < 10:
            time.sleep(0.05)
        r['recovered_dial_port'] = dial(addr, port)
        box2['p'].kill()
    th = threading.Thread(target=scenario2)
    th.start()
    FL.supervise(st, Namespace(pw_dir='/', pw_name='root', pw_uid=0, pw_gid=0), 'm1', Namespace(device=device, id='g%d' % port, port=port, name=None),
                 1001, fw=FW, launch=launch2, note=notes.append)
    th.join()
    if not isinstance(sq, str):
        r['recovered_squatter_high_got'] = got(sq)
        sq.close()
    if pre is not None:
        r['recovered_presquatter_got'] = got(pre)
        pre.close()
    return r


out['high_port'] = one(8081, 'a')
out['low_port'] = one(443, 'b')
# R5: per member cap, box cap above it; R3: a live forward's address and port cannot be taken by another rule
caps = []
for i in range(FL.MEMBER_CAP + 1):
    try:
        FW.activate(1001, '127.150.9.%d' % (i + 1), 443, 41000 + i, os.getpid(), F._pid_start(os.getpid()))
        caps.append('ok')
    except FL.Refused as e:
        caps.append(e.kind)
out['member_a_caps'] = caps
try:
    FW.activate(1002, '127.150.9.1', 443, 42000, os.getpid(), F._pid_start(os.getpid()))
    out['member_b_same_addr_port'] = 'ADDED'
except FL.Refused as e:
    out['member_b_same_addr_port'] = 'refused %s' % e.kind
try:
    FW.activate(1002, '127.150.10.1', 443, 42001, os.getpid(), F._pid_start(os.getpid()))
    out['member_b_own'] = 'ok'
except FL.Refused as e:
    out['member_b_own'] = 'refused %s' % e.kind
# a rule whose supervisor died is swept by the next activation
pid = os.fork()
if pid == 0:
    os._exit(0)
os.waitpid(pid, 0)
FW.activate(1003, '127.150.11.1', 80, 43000, pid, '12345')            # a dead supervisor's rule (pid gone)
FW.activate(1003, '127.150.11.2', 80, 43001, os.getpid(), F._pid_start(os.getpid()))
out['stale_rule_swept'] = 'fwd:1003:127.150.11.1:' not in nft_table() and 'fwd:1003:127.150.11.2:' in nft_table()
print(json.dumps(out))
