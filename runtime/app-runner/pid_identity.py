"""lab 3 v163: which process a PID receipt from the device may name, decided by the kernel.

frames/client-pid.txt and frames/provider-stage-pid.txt are written by DisplayHost inside the device, so the device can write
any number there. The runner signals or reads a process named by such a receipt only when the kernel places it inside a tree
the runner itself holds: ROOT is a process the runner started (the launch's session leader, or the device host), and the named
process and its Linux parent must both be ROOT or below it, each started no earlier than ROOT (a reused PID is never
included). The runner opens a pidfd first, checks the tree and the start ticks with the pidfd held, and signals through the
pidfd, so a PID that exits and is reused between the check and the act is never reached. provider-stage-pid.txt is no
longer read for any decision.
"""
import os
import select
import signal
import stat


def stat_fields(pid):
    """/proc/<pid>/stat after the command name: [state, ppid, ...], or None"""
    try:
        with open('/proc/%d/stat' % pid) as f:
            return f.read().rsplit(')', 1)[1].split()
    except (OSError, IndexError, ValueError):
        return None


def ppid(pid):
    f = stat_fields(pid)
    try:
        return int(f[1])
    except (TypeError, IndexError, ValueError):
        return None


def start_ticks(pid):
    """field 22 of /proc/<pid>/stat: boot-relative start time in clock ticks"""
    f = stat_fields(pid)
    try:
        return int(f[19])
    except (TypeError, IndexError, ValueError):
        return None


def _children(pid):
    out = []
    try:
        tids = os.listdir('/proc/%d/task' % pid)
    except OSError:
        return out
    for tid in tids:
        try:
            with open('/proc/%d/task/%s/children' % (pid, tid)) as f:
                out += [int(c) for c in f.read().split()]
        except (OSError, ValueError):
            pass
    return out


def tree(root):
    """ROOT and every live process below it that started no earlier than ROOT; [] when ROOT is gone"""
    base = start_ticks(root)
    if base is None:
        return []
    out, todo = [], [root]
    while todo:
        cur = todo.pop()
        if cur in out:
            continue
        t = start_ticks(cur)
        if t is None or t < base:
            continue
        out.append(cur)
        todo.extend(_children(cur))
    return out


def read_receipt(path):
    """the PID a device-written receipt names, or None (it is a claim, never an identity). SEC-2595 R1: the guest can put a FIFO
    or a link at frames/client-pid.txt, and the runner's watch loop reads it every pass: no link is followed, a FIFO never blocks
    and anything but a regular file is no receipt (the SEC-H1 reader)."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW | os.O_CLOEXEC)
    except OSError:
        return None
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return None
        pid = int(os.read(fd, 32).strip())
    except (OSError, ValueError):
        return None
    finally:
        os.close(fd)
    return pid if pid > 1 else None


def why_refused(pid, root):
    """None when PID and its parent are both in ROOT's kernel tree and PID is not ROOT itself, else the reason"""
    if pid is None:
        return 'no PID in the receipt'
    if pid == root:
        return 'the receipt names the launch root'
    members = set(tree(root))
    if pid not in members:
        return 'PID %d is not below this launch (kernel parent links)' % pid
    if ppid(pid) not in members:
        return 'the parent of PID %d is not below this launch' % pid
    return None


class Verified:
    """a pidfd on PID, opened before the check, held while the caller acts; use as a context manager"""

    def __init__(self, pid, root):
        self.pid, self.pidfd, self.ticks, self.why = pid, None, None, None
        if pid is None:
            self.why = 'no PID in the receipt'
            return
        try:
            self.pidfd = os.pidfd_open(pid)
        except OSError as e:
            self.why = 'PID %d: %s' % (pid, e.__class__.__name__)
            return
        self.ticks = start_ticks(pid)
        self.why = why_refused(pid, root)
        if self.why is None and (self.ticks is None or not self.alive()):
            self.why = 'PID %d ended during the check' % pid

    def alive(self):
        """the pidfd's process has not exited (a pidfd polls readable once it has), and /proc/<pid> is still that process"""
        if self.pidfd is None:
            return False
        r, _, _ = select.select([self.pidfd], [], [], 0)
        return not r and start_ticks(self.pid) == self.ticks

    def signal(self, sig=signal.SIGKILL):
        if self.why is not None:
            return False
        try:
            signal.pidfd_send_signal(self.pidfd, sig)
        except OSError:
            return False
        return True

    def close(self):
        if self.pidfd is not None:
            os.close(self.pidfd)
            self.pidfd = None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


def kill_receipt(path, root, sig=signal.SIGKILL):
    """(pid, None) after SIG reached the process the receipt names, or (None, why) when the kernel refused it"""
    pid = read_receipt(path)
    with Verified(pid, root) as v:
        if v.signal(sig):
            return pid, None
        return None, v.why or 'PID %d: the signal failed' % pid


def read_proc_file(path, root, name):
    """(pid, text of /proc/<pid>/<name>) for the process the receipt names, or (None, why). The text counts only when the
    same process is still alive after the read (a PID reused during the read is discarded)."""
    pid = read_receipt(path)
    with Verified(pid, root) as v:
        if v.why is not None:
            return None, v.why
        try:
            with open('/proc/%d/%s' % (pid, name)) as f:
                text = f.read()
        except OSError as e:
            return None, 'PID %d: %s' % (pid, e.__class__.__name__)
        if not v.alive():
            return None, 'PID %d ended during the read' % pid
        return pid, text
