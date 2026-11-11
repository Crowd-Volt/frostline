#!/usr/bin/env python3
"""killrun.py [--list] SIGNAL ROOT [ROOT..]: signal exactly one launch's processes (canon4.1 H03).

A process belongs to the launch when one of its whole argv tokens equals a ROOT or starts with ROOT + "/" (ROOTs are
the launch's private paths: the dn-XXXX prefix, its dn-XXXX directory, its arm-dnssd task7-dn-XXXX build), or when it
descends from such a process (the app and daemons that DisplayHost clones), or (lab 3 v53 L3-0299) when its environment holds
exactly __mldr_vchroot=ROOT: every Darwin process of a device carries its device prefix there, including a base-layer daemon
(argv .../RuntimeRoot/usr/libexec/pkd) that was orphaned. No name or pattern matching. Without
--list it signals clients before their RPC servers, waits up to 20 s per phase, and prints any live survivor (exit 1 if one is left)."""
import os, signal, sys, time
args = sys.argv[1:]
# canon4.10 H13: --state DIR names an installed box's state root; accepted only when DIR is a 0700 directory owned by the
# sudo caller (so the root cannot be widened to someone else's paths); else /etc/frostline/state (install.sh); else the lab.
_STATE_ARG = None
if args[:1] == ['--state']:
    import stat as _st
    _d = os.path.realpath(args[1]); _s = os.stat(_d)
    assert _d != '/' and _st.S_ISDIR(_s.st_mode) and _st.S_IMODE(_s.st_mode) == 0o700 and \
        _s.st_uid == int(os.environ.get('SUDO_UID', os.getuid())), 'refused --state ' + _d
    _STATE_ARG, args = _d, args[2:]
LIST = args[:1] == ['--list']
if LIST:
    args = args[1:]
sig = getattr(signal, 'SIG' + args[0]) if not LIST else None
# canon4.10 H13: an installed box names its state root in /etc/frostline/state (install.sh; sudo drops the environment)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import frostline_config as FC   # noqa: E402  canon4.11 H13: one resolver
_STATE = (_STATE_ARG or str(FC.resolve(export=False).state)).rstrip('/')
roots = [r.rstrip('/') for r in args[1:] if r.startswith(_STATE + '/') and r.count('/') >= _STATE.count('/') + 1]
assert roots, 'no launch roots'
def _sudo_chain(pid):
    """self plus the consecutive sudo processes above it (Ubuntu 24.04's sudo use_pty forks a monitor:
    sudo -> sudo -> killrun; the outer sudo's argv names the roots and was reported as a leftover)."""
    out = {pid}
    while True:
        try:
            pid = int(open('/proc/%d/stat' % pid).read().rsplit(')', 1)[1].split()[1])
            comm = open('/proc/%d/comm' % pid).read().strip()
        except (OSError, IndexError, ValueError):
            break
        if comm != 'sudo' or pid <= 1:
            break
        out.add(pid)
    return out


me = _sudo_chain(os.getpid())   # devx (was: {pid, ppid})


VCHROOT = {b'__mldr_vchroot=' + r.encode() for r in roots}   # lab 3 v53 L3-0299: whole-entry equality


def device_env(p):
    try:
        return any(e in VCHROOT for e in open('/proc/%s/environ' % p, 'rb').read().split(b'\0'))
    except OSError:
        return False


def scan():
    procs = {}
    for p in os.listdir('/proc'):
        if not p.isdigit():
            continue
        try:
            argv = open('/proc/%s/cmdline' % p, 'rb').read().split(b'\0')[:-1]
            ppid = int(open('/proc/%s/stat' % p).read().rsplit(')', 1)[1].split()[1])
        except (OSError, IndexError, ValueError):
            continue
        procs[int(p)] = ([a.decode(errors='replace') for a in argv], ppid)
    own = {p for p, (argv, _) in procs.items()
           if any(t == r or t.startswith(r + '/') for t in argv for r in roots) or device_env(p)}
    grew = True
    while grew:
        grew = False
        for p, (_, ppid) in procs.items():
            if ppid in own and p not in own:
                own.add(p); grew = True
    return {p: procs[p][0] for p in own if p not in me}


found = scan()
for p, argv in sorted(found.items()):
    print('%s %d %s' % ('owned' if LIST else args[0], p, ' '.join(argv)[:160]))
if LIST:
    sys.exit(0)
def live(pid):
    try:
        state = open('/proc/%d/stat' % pid).read().rsplit(')', 1)[1].split()[0]
        return state not in ('Z', 'X')
    except (OSError, IndexError):
        return False


def signal_and_wait(pids):
    for pid in pids:
        try:
            os.kill(pid, sig)
        except ProcessLookupError:
            pass
    deadline = time.monotonic() + 20
    left = {pid for pid in pids if live(pid)}
    while left and time.monotonic() < deadline:
        time.sleep(0.05)
        left = {pid for pid in left if live(pid)}
    return left


# Keep each launch's RPC server alive until its clients have exited.
# Zombies have exited and cannot issue RPCs; their parent's reap latency is not shutdown work.
servers = {p for p, argv in found.items() if argv and os.path.basename(argv[0]) == 'darlingserver'}
left = signal_and_wait(set(found) - servers)
# lab 3 v53 L3-0299: a client started after the scan (DisplayHost relaunches a job it sees die, e.g. pkd, before its own signal
# lands) was not in `found`, and once its parent is gone it is no longer a descendant. Scan again, up to 5 rounds, and signal
# the new ones (exact PIDs) before the servers.
for _ in range(5):
    late = {p: a for p, a in scan().items() if p not in found and live(p)}
    if not late:
        break
    for p, argv in sorted(late.items()):
        print('%s %d %s (late)' % (args[0], p, ' '.join(argv)[:150]))
    found.update(late)
    servers |= {p for p, argv in late.items() if argv and os.path.basename(argv[0]) == 'darlingserver'}
    left |= signal_and_wait(set(late) - servers)
if not left:
    left = signal_and_wait(servers)
else:
    left |= servers
print('killrun survivors:', sorted(left) if left else 'none')
sys.exit(1 if left else 0)
