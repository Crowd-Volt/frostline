#!/usr/bin/env python3
"""killrun.py [--list] SIGNAL ROOT [ROOT..]: signal exactly one launch's processes (canon4.1 H03).

A process belongs to the launch when one of its whole argv tokens equals a ROOT or starts with ROOT + "/" (ROOTs are
the launch's private paths: the dn-XXXX prefix, its dn-XXXX directory, its arm-dnssd task7-dn-XXXX build), or when it
descends from such a process (the app and daemons that DisplayHost clones), or (lab 3 v53 L3-0299) when its environment holds
exactly __mldr_vchroot=ROOT: every Darwin process of a device carries its device prefix there, including a base-layer daemon
(argv .../RuntimeRoot/usr/libexec/pkd) that was orphaned. No name or pattern matching. Without
--list it signals clients before their RPC servers, waits up to 20 s per phase, and prints any live survivor (exit 1 if one is left).
lab 4 L4-0240 (review #3 R1, audit): the service user may run this as root with any arguments (sudoers). SIGNAL must be one of
a fixed set (no SIG_IGN/SIG_DFL lookups); a ROOT must be a plain path under the state root (no `.`/`..` components, no
empty ones); and under sudo only the caller's own processes (real uid = SUDO_UID) are listed or signalled, never root's or
another account's, whatever their argv, environment or parent says. lab 4 L4-0243 (review #4 F4): each process is pinned
with a pidfd when it is found (its uid checked again after the pidfd is open) and signalled through that pidfd, so a pid
that exits and is reused by another process (a root one) during the up-to-20 s waits is never signalled. lab 4 L4-0246 (review #5
N4): the real uid is read again right before each signal, and the pidfd is checked alive after that read (so the /proc entry
read was the pinned process's): a pinned process that has since exec-ed a setuid program and become root is not signalled.)"""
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
SIGNALS = ('TERM', 'KILL', 'INT', 'HUP', 'QUIT', 'CONT', 'STOP', 'USR1', 'USR2')   # L4-0240
if not args or (not LIST and args[0] not in SIGNALS):
    sys.exit('killrun: refused: SIGNAL must be one of ' + ' '.join(SIGNALS))
sig = getattr(signal, 'SIG' + args[0]) if not LIST else None
_SUDO_UID = os.environ.get('SUDO_UID', '')
OWNER = int(_SUDO_UID) if os.geteuid() == 0 and _SUDO_UID.isdigit() and int(_SUDO_UID) > 0 else None   # L4-0240
# canon4.10 H13: an installed box names its state root in /etc/frostline/state (install.sh; sudo drops the environment)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import frostline_config as FC   # noqa: E402  canon4.11 H13: one resolver
_STATE = (_STATE_ARG or str(FC.resolve(export=False).state)).rstrip('/')
roots = [r.rstrip('/') for r in args[1:] if r.startswith(_STATE + '/') and r.count('/') >= _STATE.count('/') + 1
         and not any(x in ('', '.', '..') for x in r.rstrip('/')[len(_STATE) + 1:].split('/'))]   # L4-0240: no ./.. or empty parts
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


def real_uid(p):
    try:
        with open('/proc/%s/status' % p) as fh:
            for line in fh:
                if line.startswith('Uid:'):
                    return int(line.split()[1])
    except (OSError, ValueError, IndexError):
        pass
    return None


PIDFD = {}   # L4-0243: pid -> pidfd taken at scan time (the process found, not whatever reuses its number later)


def pin(p):
    """a pidfd for p, kept only if p is still the caller's process once the pidfd is open (Python 3.9+, Linux 5.3+)"""
    try:
        fd = os.pidfd_open(p)
    except (OSError, AttributeError):
        return False
    if OWNER is not None and real_uid(p) != OWNER:   # the pidfd pins the process: this uid is that process's
        os.close(fd)
        return False
    PIDFD[p] = fd
    return True


def scan():
    procs = {}
    for p in os.listdir('/proc'):
        if not p.isdigit():
            continue
        if OWNER is not None and real_uid(p) != OWNER:   # L4-0240: only the caller's own processes
            continue
        try:
            argv = open('/proc/%s/cmdline' % p, 'rb').read().split(b'\0')[:-1]
            ppid = int(open('/proc/%s/stat' % p).read().rsplit(')', 1)[1].split()[1])
        except (OSError, IndexError, ValueError):
            continue
        procs[int(p)] = ([a.decode(errors='replace') for a in argv], ppid)
    # Another killrun (the launch's own cleanup, or a second `down`) names the same roots in its argv, and so does the launcher's
    # stand-in that runs it for an account in its own namespace (`frostline_launch.py enter -- ... killrun.py ... ROOT`). Under sudo
    # those belong to root, which a killrun for the service user never signals; as the account's own processes they matched and one
    # cleanup killed the other (a LIST answered -9: "launch cleanup could not be verified", `down` of an orphaned device failed).
    # They are the helper, not the launch: never listed, never signalled, never a parent whose children count as the launch's.
    helpers = {p for p, (argv, _) in procs.items() if any(os.path.basename(a) == 'killrun.py' for a in argv)}
    own = {p for p, (argv, _) in procs.items() if p not in helpers
           and (any(t == r or t.startswith(r + '/') for t in argv for r in roots) or device_env(p))}
    grew = True
    while grew:
        grew = False
        for p, (_, ppid) in procs.items():
            if ppid in own and p not in own and p not in helpers:
                own.add(p); grew = True
    return {p: procs[p][0] for p in own if p not in me and (p in PIDFD or pin(p))}


found = scan()
for p, argv in sorted(found.items()):
    print('%s %d %s' % ('owned' if LIST else args[0], p, ' '.join(argv)[:160]))
if LIST:
    sys.exit(0)
def live(pid):
    fd = PIDFD.get(pid)
    if fd is not None:   # the pinned process itself: a zombie or gone process has exited
        try:
            signal.pidfd_send_signal(fd, 0)
        except ProcessLookupError:
            return False
        except OSError:
            pass
    try:
        state = open('/proc/%d/stat' % pid).read().rsplit(')', 1)[1].split()[0]
        return state not in ('Z', 'X')
    except (OSError, IndexError):
        return False


def still_owned(pid, fd):
    """L4-0246 (review #5 N4): the pinned process is still the caller's (real uid) just before a signal. The uid is read from
    /proc/<pid> first and the pidfd is checked alive after that read: while the pinned process is alive (not reaped) its pid
    cannot be reused, so the uid read was its own. A zombie or gone process is refused too (nothing to signal)."""
    if OWNER is None:
        return True
    if real_uid(pid) != OWNER:
        return False
    try:
        signal.pidfd_send_signal(fd, 0)
    except OSError:
        return False
    return True


def send_as_owner(fd, sig):
    """The kernel authorizes the actual signal as the service user, on the pinned task."""
    if OWNER is None:
        signal.pidfd_send_signal(fd, sig)
        return True
    child = os.fork()
    if child == 0:
        try:
            if os.geteuid() == 0:
                os.setgroups([])
                gid = int(os.environ['SUDO_GID'])
                os.setresgid(gid, gid, gid)
                # No keepcaps: dropping all root uids clears permitted/effective CAP_KILL.
                os.setresuid(OWNER, OWNER, OWNER)
            if os.getresuid() != (OWNER,) * 3:
                raise PermissionError('signal uid mismatch')
            with open('/proc/self/status') as status:
                caps = {k: int(v.strip(), 16) for line in status
                        for k, _, v in [line.partition(':')] if k in ('CapPrm', 'CapEff', 'CapInh', 'CapAmb')}
            if len(caps) != 4 or any(caps.values()):
                raise PermissionError('signal capabilities remain')
            signal.pidfd_send_signal(fd, sig)
        except ProcessLookupError:
            os._exit(2)  # already gone, not a permission refusal
        except BaseException:
            os._exit(1)
        os._exit(0)
    _, status = os.waitpid(child, 0)
    return os.waitstatus_to_exitcode(status) in (0, 2)


REFUSED = set()   # pinned processes no longer the caller's at signal time (reported, not waited for)


def signal_and_wait(pids):
    for pid in pids:
        fd = PIDFD.get(pid)
        if fd is None:   # never by bare pid (L4-0243)
            continue
        if not still_owned(pid, fd):
            if live(pid):
                REFUSED.add(pid)
                print('killrun: not signalling %d: it is no longer a process of uid %d' % (pid, OWNER))
            continue
        try:
            if not send_as_owner(fd, sig):
                REFUSED.add(pid)
        except ProcessLookupError:
            pass
    deadline = time.monotonic() + 20
    left = {pid for pid in pids if pid not in REFUSED and live(pid)}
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
if REFUSED:   # L4-0246: still running, but no longer the caller's to signal
    print('killrun not signalled (no longer uid %d):' % OWNER, sorted(REFUSED))
print('killrun survivors:', sorted(left) if left else 'none')
sys.exit(1 if left or REFUSED else 0)
