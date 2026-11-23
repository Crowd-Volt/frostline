"""lab 5 r23/r24 (review 13 T1/T2/I4; review 15 N1, N2, N4, N5): the supervisor's death and the whole-range guard, with
the real nft, in a throwaway user+network namespace.   unshare -rn python3 -I fwd_guard_ns.py <canon/stack/tools> <scratch>
Prints one JSON object. A stand-in agent replaces frostline.py; nothing outside the namespace is touched."""
import json
import os
import re
import signal
import socket
import struct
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

FL.CHECK_S = 1                          # the tick is 1 s here; the product uses 5
FW = FL.Firewall(lock=str(SCR / 'fwd.lock'))
SVC = Namespace(pw_dir='/', pw_name='root', pw_uid=0, pw_gid=0)
AGENT = SCR / 'agent.py'
AGENT.write_text('''
import os, signal, socket, sys
lfd, cfd = map(int, os.environ['FROSTLINE_FORWARD_FDS'].split())
l = socket.socket(fileno=lfd); c = socket.socket(fileno=cfd)
c.sendall(b'R'); c.makefile('r').readline(); c.close()
open(sys.argv[1], 'w').write(str(os.getpid()))
signal.signal(signal.SIGTERM, lambda *a: sys.exit(0))
while True:
    s, _ = l.accept(); s.sendall(b'AGENT'); s.settimeout(5)
    try:
        s.recv(1)
    except OSError:
        pass
    s.close()
''')
# N5 (review 15): the real forward agent has no SIGTERM handler, so a member's stop ends it by signal; this stand-in does
# the same, and the why it records has to say the stop was the member's, not a crash.
AGENT_TERM = SCR / 'agent-term.py'
AGENT_TERM.write_text('''
import os, socket, sys
lfd, cfd = map(int, os.environ['FROSTLINE_FORWARD_FDS'].split())
l = socket.socket(fileno=lfd); c = socket.socket(fileno=cfd)
c.sendall(b'R'); c.makefile('r').readline(); c.close()
open(sys.argv[1], 'w').write(str(os.getpid()))
while True:
    s, _ = l.accept(); s.sendall(b'AGENT'); s.settimeout(5)
    try:
        s.recv(1)
    except OSError:
        pass
    s.close()
''')
out = {}


def nft(*a, inp=None):
    return subprocess.run(['nft', *a], input=inp, capture_output=True, text=True).stdout


def table():
    return nft('list', 'table', 'ip', FL.TABLE)


def guards():
    return [ln.strip() for ln in table().splitlines() if ('comment "%s"' % FL.GUARD) in ln]


def rules_left():
    return [ln.strip()[:100] for ln in table().splitlines() if 'fwd:' in ln]


def dial(addr, port, timeout=2):
    c = socket.socket()
    c.settimeout(timeout)
    try:
        c.connect((addr, port))
        return c.recv(16).decode() or '(closed)'
    except OSError as e:
        return 'FAILS (%s)' % (e.strerror or type(e).__name__)
    finally:
        c.close()


def udp_dial(addr, port):
    c = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    c.settimeout(1.5)
    try:
        c.sendto(b'x', (addr, port))
        return c.recv(16).decode()
    except OSError as e:
        return 'FAILS (%s)' % (e.strerror or type(e).__name__)
    finally:
        c.close()


def _cksum(data):
    if len(data) % 2:
        data += b'\0'
    total = sum(struct.unpack('!%dH' % (len(data) // 2), data))
    total = (total >> 16) + (total & 0xffff)
    total += total >> 16
    return (~total) & 0xffff


ICMP_ID, ICMP_PAYLOAD = 0x5a5a, b'frostline-guard-review15'


def icmp_squat(addr):
    """an unmarked raw ICMP socket bound to a device address (needs CAP_NET_RAW; root in this namespace has it)"""
    s = socket.socket(socket.AF_INET, socket.SOCK_RAW, socket.IPPROTO_ICMP)
    s.bind((addr, 0))
    s.settimeout(0.4)
    return s


def icmp_echo(addr, s):
    """one echo request to addr, then what the raw socket got: RECEIVED or DROPPED (TimeoutError)"""
    hdr = struct.pack('!BBHHH', 8, 0, 0, ICMP_ID, 1)
    pkt = struct.pack('!BBHHH', 8, 0, _cksum(hdr + ICMP_PAYLOAD), ICMP_ID, 1) + ICMP_PAYLOAD
    t = socket.socket(socket.AF_INET, socket.SOCK_RAW, socket.IPPROTO_ICMP)
    try:
        t.sendto(pkt, (addr, 0))
    finally:
        t.close()
    end = time.time() + 1.2
    while time.time() < end:
        try:
            data, _peer = s.recvfrom(2048)
        except (socket.timeout, OSError):
            break
        if len(data) >= 28 and data[20] == 8 and struct.unpack('!H', data[24:26])[0] == ICMP_ID:
            return 'RECEIVED'
    return 'DROPPED (TimeoutError)'


class Server:
    """a stand-in for a squatter: it answers whatever reaches it (so 'nothing' is measured, not assumed)"""
    def __init__(self, tag, addr, port, mark=False, udp=False):
        self.stop, self.tag, self.received = threading.Event(), tag, 0
        if udp:
            self.s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        else:
            self.s = socket.socket()
            self.s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        if mark:
            self.s.setsockopt(socket.SOL_SOCKET, socket.SO_MARK, FL.SOCKET_MARK)
        self.s.bind((addr, port))
        if not udp:
            self.s.listen(8)
        self.s.settimeout(0.1)
        threading.Thread(target=self.run, daemon=True).start()

    def run(self):
        while not self.stop.is_set():
            try:
                if self.s.type == socket.SOCK_DGRAM:
                    _d, peer = self.s.recvfrom(16)
                    self.received += 1
                    self.s.sendto(self.tag, peer)
                else:
                    c, _ = self.s.accept()
                    self.received += 1
                    c.sendall(self.tag)
                    c.close()
            except socket.timeout:
                pass
            except OSError:
                return

    def close(self):
        self.stop.set()
        time.sleep(0.15)
        self.s.close()


def squat(tag, addr, port, **kw):
    try:
        return Server(tag, addr, port, **kw)
    except OSError as e:
        return 'NO BIND (%s)' % (e.strerror or type(e).__name__)


def alive(pid):
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def start(device, port, fid, agent=AGENT):
    """fork a supervisor (as the real one: the agent gets PDEATHSIG); returns (sup pid, agent pid, addr, high)"""
    st = SCR / ('state-' + device)
    addr = F.device_address(str(st / 'frostline-agent'), device)
    ready = SCR / ('ready-' + fid)
    if ready.exists():
        ready.unlink()
    pid = os.fork()
    if pid == 0:
        def launch(env, fds):
            return subprocess.Popen([sys.executable, '-I', str(agent), str(ready)], env=dict(os.environ, **env),
                                    pass_fds=fds, preexec_fn=FL._pdeathsig, start_new_session=True)
        try:
            FL.supervise(st, SVC, 'm1', Namespace(device=device, id=fid, port=port, name=None), 1001, fw=FW, launch=launch,
                         note=lambda w: open(SCR / ('note-' + fid), 'w').write(w))
        finally:
            os._exit(0)
    t0 = time.time()
    while not ready.exists() and time.time() - t0 < 10:
        time.sleep(0.05)
    time.sleep(0.2)
    m = re.search(r'dnat to %s:(\d+)' % re.escape(addr), table())
    return pid, int(ready.read_text()), addr, int(m.group(1)) if m else None


def wait_rules_gone(frag, timeout=5):
    t0 = time.time()
    while time.time() - t0 < timeout and any(frag in ln for ln in rules_left()):
        time.sleep(0.05)
    return round(time.time() - t0, 3)


# -- S0 the boot unit on a box that ran an earlier head: an old frostline_fwd table and the r22 layout (T2/S4/I4)
nft('-f', '-', inp='''add table ip %s
add table ip %s
add chain ip %s fwd_nat { type nat hook output priority -100; policy accept; }
add chain ip %s fwd_guard { type filter hook output priority 0; policy accept; }
''' % (FL.OLD_TABLE, FL.TABLE, FL.TABLE, FL.TABLE))
out['s0_old_layout_seen'] = [t for t in nft('list', 'tables').split() if 'frostline' in t]
a0 = F.device_address(str(SCR / 'state-s0' / 'frostline-agent'), 's0')

# review 15 N1: this layout is what an admin's flush leaves with no forward live. A squatter on the device's port gets
# the device's dial -- and the guard unit's command (or its two-minute timer) has to take that away again.
sq1 = squat(b'N1-UNGUARDED', a0, 8083)
out['n1_idle_squat_bind'] = 'BOUND' if not isinstance(sq1, str) else sq1
out['n1_idle_dial_unguarded'] = dial(a0, 8083)
out['n1_idle_got_unguarded'] = sq1.received if not isinstance(sq1, str) else None

# review 15 N2: the kernel's socket lookup only resolves TCP and UDP, so an unmarked raw ICMP socket was reachable;
# with the guard up it must get nothing.
icmp0 = icmp_squat(a0)
out['n2_icmp_unguarded'] = icmp_echo(a0, icmp0)

_real_firewall = FL.Firewall
FL.Firewall = lambda *a, **k: FW     # the module function, on the scratch lock of this namespace
out['guard_up_rc'] = FL.guard_up()
out['s0_tables_after'] = [t for t in nft('list', 'tables').split() if 'frostline' in t]
out['s0_guard_rules'] = guards()
out['n1_idle_dial_guarded'] = dial(a0, 8083)                # re-armed: the squatter is unreachable
out['n1_idle_got_guarded'] = sq1.received if not isinstance(sq1, str) else None
out['n2_icmp_guarded'] = icmp_echo(a0, icmp0)               # dropped outright: no socket lookup involved
out['n2_icmp_got'] = 0 if out['n2_icmp_guarded'].startswith('DROPPED') else 1
icmp0.close()
out['guard_up_again_rc'] = FL.guard_up()
FL.Firewall = _real_firewall
out['s0_guard_count'] = len(guards())
sq0 = squat(b'OTHER-ACCOUNT', a0, 8081)
out['boot_squat_bind'] = 'BOUND' if not isinstance(sq0, str) else sq0
out['boot_squat_tcp'] = dial(a0, 8081)                     # unmarked listener: refused
udp0 = squat(b'UDP-GOT', a0, 5353, udp=True)
out['boot_squat_udp'] = udp_dial(a0, 5353)                 # unmarked UDP: dropped
mk0 = squat(b'MARKED', a0, 8082, mark=True)
out['boot_marked_tcp'] = dial(a0, 8082)                    # a marked listener is admitted
out['boot_squat_got'] = sq0.received if not isinstance(sq0, str) else None
out['boot_udp_got'] = udp0.received if not isinstance(udp0, str) else None
for s in (sq0, udp0, mk0, sq1):
    if not isinstance(s, str):
        s.close()

# -- S1 SIGKILL: rules stay and the port is freed, but the guard refuses whoever takes it (T1b)
sup, ag, addr, high = start('s1', 8443, 's1')
out['s1_live_dial'] = dial(addr, 8443)
os.kill(sup, signal.SIGKILL)
os.waitpid(sup, 0)
time.sleep(0.3)
out['s1_agent_alive'] = alive(ag)
out['s1_rules_left'] = len(rules_left())
sq = squat(b'OTHER-ACCOUNT', '0.0.0.0', high)
out['s1_squat_high_bind'] = 'BOUND' if not isinstance(sq, str) else sq
out['s1_dead_dial_port'] = dial(addr, 8443)                # the stale DNAT sends it to the squatter: refused
out['s1_dead_dial_high'] = dial(addr, high)
out['s1_squat_got'] = sq.received if not isinstance(sq, str) else None
if not isinstance(sq, str):
    sq.close()
dead = [x[2] for x in FW.rules() if x[2].startswith('fwd:')]
if dead:
    FW.deactivate(dead[0])                                  # the sweep the next forward does
out['s1_swept'] = len(rules_left())

# -- S2 SIGUSR1 (what sudo relays from the member): clean shutdown (T1a)
sup, ag, addr, high = start('s2', 8444, 's2')
os.kill(sup, signal.SIGUSR1)
out['s2_wait_status'] = os.waitpid(sup, 0)[1]
out['s2_rules_gone_after_s'] = wait_rules_gone('dport 8444 dnat')
out['s2_agent_alive'] = alive(ag)
out['s2_rules_left'] = len(rules_left())
sq = squat(b'OTHER-ACCOUNT', addr, 8444)
out['s2_squat_device_port'] = dial(addr, 8444)
out['s2_squat_got'] = sq.received if not isinstance(sq, str) else None
if not isinstance(sq, str):
    sq.close()

# -- S3 SIGTSTP is ignored: the supervisor still cleans up when its agent dies (T1a)
sup, ag, addr, high = start('s3', 8445, 's3')
os.kill(sup, signal.SIGTSTP)
time.sleep(0.2)
os.kill(ag, signal.SIGKILL)
out['s3_rules_gone_after_s'] = wait_rules_gone('dport 8445 dnat')
os.waitpid(sup, 0)
out['s3_rules_left'] = len(rules_left())

# -- S4 an nftables reload mid-forward: the tick re-asserts the guard and ends the forward visibly (T2/R8)
sup, ag, addr, high = start('s4', 8446, 's4')
nft('flush', 'ruleset')
note = SCR / 'note-s4'
t0 = time.time()
while not note.exists() and time.time() - t0 < 10:
    time.sleep(0.05)
out['s4_ended_after_s'] = round(time.time() - t0, 2)
out['s4_wait_status'] = os.waitpid(sup, 0)[1]
out['s4_note'] = note.read_text().strip() if note.exists() else None
out['s4_guard_back'] = len(guards())
out['s4_rules_left'] = len(rules_left())
sq = squat(b'OTHER-ACCOUNT', addr, 8446)
out['s4_squat_device_port'] = dial(addr, 8446)
out['s4_squat_got'] = sq.received if not isinstance(sq, str) else None
if not isinstance(sq, str):
    sq.close()

# -- S5 after all that, a new forward still works and the range still carries exactly one guard
sup, ag, addr, high = start('s5', 8447, 's5')
out['s5_live_dial'] = dial(addr, 8447)
out['s5_guard_count'] = len(guards())
os.kill(ag, signal.SIGKILL)
out['s5_rules_gone_after_s'] = wait_rules_gone('dport 8447 dnat')
os.waitpid(sup, 0)     # N4 (review 15): the supervisor writes the note after removing the rule; wait for it first
out['s5_note'] = (SCR / 'note-s5').read_text().strip() if (SCR / 'note-s5').exists() else None

# -- S6 N5 (review 15): a member's stop signal ends the agent by SIGTERM; the recorded why says it was a stop, not a crash
sup, ag, addr, high = start('s6', 8448, 's6', agent=AGENT_TERM)
out['s6_live_dial'] = dial(addr, 8448)
os.kill(sup, signal.SIGUSR2)                  # one of the signals sudo relays from the member
out['s6_rules_gone_after_s'] = wait_rules_gone('dport 8448 dnat')
os.waitpid(sup, 0)
out['s6_note'] = (SCR / 'note-s6').read_text().strip() if (SCR / 'note-s6').exists() else None

# -- S8 review 16: the ruleset watcher (guard-monitor, nft netlink events) re-asserts the guard at once after a flush
stop_ev = threading.Event()
watcher = threading.Thread(target=FL.monitor, args=(stop_ev, FW), daemon=True)
watcher.start()
time.sleep(0.5)                                # the watcher re-asserts at start (the guard is already there: quiet)
nft('flush', 'ruleset')
t0 = time.time()
while time.time() - t0 < 5 and len(guards()) != FL.GUARD_RULES:
    time.sleep(0.02)
out['s8_guard_back_s'] = round(time.time() - t0, 3)
out['s8_guard_count'] = len(guards())
sq8 = squat(b'WATCHER', a0, 8085)
out['s8_squat_bind'] = 'BOUND' if not isinstance(sq8, str) else sq8
out['s8_dial'] = dial(a0, 8085)
out['s8_got'] = sq8.received if not isinstance(sq8, str) else None
if not isinstance(sq8, str):
    sq8.close()
stop_ev.set()
watcher.join(10)                               # its `nft monitor` is ended, not left behind when this script exits
out['s8_watcher_ended'] = not watcher.is_alive()
print(json.dumps(out))
