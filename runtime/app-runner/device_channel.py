"""lab 3 v160: the persistent DeviceHost's private generation channel, runner side.

The device can write every file under its prefix, so a generation's request, its identity and its exit status travel on an
AF_UNIX SOCK_SEQPACKET pair the runner made before it started the device host (launcher.c device_host_loop is the other end).
The runner holds a pidfd for each generation only after the kernel confirms the reported PID: its start ticks and its
two-hop parent chain back to the device host process the runner itself started."""
import os
import re
import select
import signal
import stat
import subprocess
import time


HOST_HINT = 'lab 3 v160: generations go over the runner\'s private channel\n'


def write_host_hint(prefix):
    """#1042 review fix 2: the CLI's hint PREFIX/device/host.present, written without following any link the device left.
    P/device is device-writable and persists across sessions, so it may be a symlink to a host folder: the entry itself is
    replaced, never its target; nothing else in the folder is read or removed (no host code reads P/device any more), and
    the hint is created relative to a descriptor opened with O_NOFOLLOW, with O_EXCL|O_NOFOLLOW. Returns 'written' or why
    not (a hint only: the runner decides from its own state, so a refused hint fails nothing)."""
    ddir = os.path.join(prefix, 'device')
    try:
        try:
            if not stat.S_ISDIR(os.lstat(ddir).st_mode):   # a symlink (to anything) or a file: remove the entry, not its target
                os.unlink(ddir)
                os.mkdir(ddir, 0o755)
        except FileNotFoundError:
            os.mkdir(ddir, 0o755)
        dfd = os.open(ddir, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    except OSError as e:
        return 'refused: device folder (%s)' % e.__class__.__name__
    try:
        try:
            os.unlink('host.present', dir_fd=dfd)
        except FileNotFoundError:
            pass
        fd = os.open('host.present', os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o644, dir_fd=dfd)
        with os.fdopen(fd, 'w') as f:
            f.write(HOST_HINT)
        return 'written'
    except OSError as e:
        return 'refused: hint file (%s)' % e.__class__.__name__
    finally:
        os.close(dfd)


def stage_reap_fields(fields):
    """SEC-2571 N2: the generation's stage-image reap, as its stage one wrote it to the pipe only it held and the device host
    forwarded it on this channel ("reap <pid> <waited> <status hex> <killed>" after an E), or None. The app shares the stderr
    with the `bootstrap-stage image` line and can write that line itself; this record it cannot write."""
    if len(fields) != 5 or fields[0] != 'reap':
        return None
    pid, waited, status, killed = fields[1:]
    if not (re.fullmatch(r'[1-9][0-9]{0,9}', pid) and re.fullmatch(r'0|-?[1-9][0-9]{0,9}', waited)   # canonical (SEC-2595 F3)
            and re.fullmatch(r'[0-9a-f]{1,8}', status) and killed in ('0', '1')):
        return None
    return {'pid': int(pid), 'waited': int(waited), 'status': status, 'killed': int(killed)}


def _ppid_map():
    out = {}
    for p in os.listdir('/proc'):
        if p.isdigit():
            try:
                with open('/proc/%s/stat' % p) as f:
                    out[int(p)] = int(f.read().rsplit(')', 1)[1].split()[1])
            except (OSError, ValueError, IndexError):
                pass
    return out


def descendants(root):
    """root and every process below it (Linux parent links)"""
    pp, out, todo = _ppid_map(), [], [root]
    while todo:
        cur = todo.pop()
        out.append(cur)
        todo.extend(c for c, par in pp.items() if par == cur and c not in out)
    return out


def _stat_fields(pid):
    """/proc/<pid>/stat after the command name: [state, ppid, ...], or None"""
    try:
        with open('/proc/%d/stat' % pid) as f:
            return f.read().rsplit(')', 1)[1].split()
    except (OSError, IndexError, ValueError):
        return None


def start_ticks(pid):
    """field 22 of /proc/<pid>/stat: when the process started, in boot-relative clock ticks (a PID is reused, this is not)"""
    f = _stat_fields(pid)
    try:
        return int(f[19]) if f else None
    except (IndexError, ValueError):
        return None


def parent_of(pid):
    f = _stat_fields(pid)
    try:
        return int(f[1]) if f else None
    except (IndexError, ValueError):
        return None


class DeviceGeneration:
    """lab 3 v160: one generation of the persistent DeviceHost, known only from the runner's private channel and the kernel.
    The request goes over the channel (the device can write every file under its prefix); the reply names the generation's
    PID and start ticks, which the runner checks against /proc and the device host's own two-hop parent chain before it
    holds a pidfd. Signals go through that pidfd or to processes that started after it, never to a PID read from a file."""

    def __init__(self, channel, device_pid, gen, lines, timeout=30.0):
        self.channel, self.device_pid, self.gen = channel, device_pid, gen
        self.pid, self.pidfd, self.ticks, self.returncode, self.stage_reap = None, None, None, None, None
        body = ('gen %d\n' % gen + ''.join(line + '\n' for line in lines)).encode()
        if len(body) >= 65536:
            raise RuntimeError('generation %d request is %d bytes (limit 65535)' % (gen, len(body)))
        channel.settimeout(timeout)
        channel.send(body)
        kind, fields = self._message()
        if kind == 'E':
            self._exited(fields)
            return
        if kind != 'S' or len(fields) != 3 or fields[0] != str(gen):
            raise RuntimeError('device host answered generation %d with %r' % (gen, (kind, fields)))
        pid, ticks = int(fields[1]), int(fields[2])
        if pid <= 0:
            return   # the clone failed; its E follows
        try:
            fd = os.pidfd_open(pid)
        except OSError:
            return   # already reaped; its E follows
        if ticks and start_ticks(pid) == ticks and parent_of(parent_of(pid) or 0) == device_pid:
            self.pid, self.pidfd, self.ticks = pid, fd, ticks
        else:
            os.close(fd)
            if start_ticks(pid) is not None:   # a live process that is not this device's generation: refuse it
                raise RuntimeError('generation %d: PID %d is not the device host\'s child' % (gen, pid))

    @classmethod
    def adopt(cls, channel, device_pid, gen, pid, ticks):
        """go-device-worker r2: the generation a parked runner left (same PID, the channel kept across the exec). The PID is
        trusted only as in __init__: a pidfd is held only when its start ticks and two-hop parent chain still match; an
        exited generation's E message is still on the channel."""
        self = cls.__new__(cls)
        self.channel, self.device_pid, self.gen = channel, device_pid, gen
        self.pid, self.pidfd, self.ticks, self.returncode, self.stage_reap = None, None, None, None, None
        if pid:
            try:
                fd = os.pidfd_open(pid)
            except OSError:
                # #1212 review 4: the DeviceHost reaped it while the runner was parked. The PID was verified when the runner
                # parked; keep it as the generation's identity (record, kill_session) with no pidfd: no signal goes by it
                self.pid, self.ticks = pid, ticks
                return self
            if ticks and start_ticks(pid) == ticks and parent_of(parent_of(pid) or 0) == device_pid:
                self.pid, self.pidfd, self.ticks = pid, fd, ticks
            else:   # as __init__: an unverified PID is not kept; the exit still comes on the channel
                os.close(fd)
        return self

    def _message(self):
        try:
            data = self.channel.recv(256)
        except (BlockingIOError, InterruptedError):
            return None, None
        except TimeoutError:
            raise RuntimeError('device host did not answer generation %d' % self.gen) from None
        if not data:
            return 'eof', []
        parts = data.decode('ascii', 'replace').split()
        return (parts[0], parts[1:]) if parts else ('?', [])

    def _exited(self, fields):
        try:
            status = int(fields[1]) if fields and fields[0] == str(self.gen) else 98
        except (IndexError, ValueError):
            status = 98
        self.returncode = status & 255
        self.stage_reap = stage_reap_fields(fields[3:]) if fields[:1] == [str(self.gen)] and fields[2:3] == ['0'] else None
        if self.pidfd is not None:
            os.close(self.pidfd)
            self.pidfd = None

    def poll(self):
        if self.returncode is None:
            self.channel.setblocking(False)
            kind, fields = self._message()
            if kind == 'E':
                self._exited(fields)
            elif kind == 'eof':
                self.returncode = 99   # the device host is gone
                if self.pidfd is not None:
                    os.close(self.pidfd)
                    self.pidfd = None
        return self.returncode

    def wait(self, timeout=None):
        end = None if timeout is None else time.monotonic() + timeout
        poller = select.poll()
        poller.register(self.channel.fileno(), select.POLLIN | select.POLLHUP | select.POLLERR)
        while self.poll() is None:
            rem = None if end is None else end - time.monotonic()
            if rem is not None and rem <= 0:
                raise subprocess.TimeoutExpired('device generation %d' % self.gen, timeout)
            poller.poll(None if rem is None else max(1, int(rem * 1000.0)))
        return self.returncode

    def tree(self):
        """the generation's leader and every process below it that started after it (a reused PID is never included)"""
        if self.pidfd is None or start_ticks(self.pid) != self.ticks:
            return []
        out = []
        for p in descendants(self.pid):
            t = start_ticks(p)
            if t is not None and t >= self.ticks:
                out.append(p)
        return out

    def kill_tree(self, sig=signal.SIGKILL):
        tree = self.tree()
        if self.pidfd is not None:
            try:
                signal.pidfd_send_signal(self.pidfd, sig)
            except OSError:
                pass
        for p in tree:
            if p != self.pid:
                try:
                    os.kill(p, sig)
                except OSError:
                    pass
        return tree
