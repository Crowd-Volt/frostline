"""Park a per-device resident Python process into the kit's Go worker (frostline-resident), in place.

The Python process does its work up to the point where it would only wait, then execs the verified Go binary in the same
PID with a sealed handoff record (a memfd that only this PID holds). The PID, its parent and children, its fds (the device's
LAUNCH.lock), cgroup, affinity and namespace are kernel state the exec keeps, so every reader of the PID (session.json,
`ps`, `down`, systemd) sees no change. The Go worker execs back into the same Python entry point with a resume
record for the end of life.

Design: a private note (go-device-worker lane, 2026-11-21).
"""
import contextlib
import hashlib
import json
import os
import signal
import stat
import sys
from collections.abc import Sequence
from pathlib import Path

NAME = 'frostline-resident'
MEMFD_NAME = 'frostline-handoff'
SEALS = 0x1 | 0x2 | 0x4 | 0x8   # F_SEAL_SEAL | F_SEAL_SHRINK | F_SEAL_GROW | F_SEAL_WRITE
MAX_RECORD = 1 << 20
F_ADD_SEALS, F_GET_SEALS = 1033, 1034
PARK_SETTING = '/etc/frostline/park'   # the box's setting: on | off (absent = on), copied into the namespace at the core's start


def protect_dumpability() -> None:
    """Disable same-UID proc-root access after the kernel resets it on exec."""
    import ctypes

    pr_set_dumpable = 4
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.prctl(pr_set_dumpable, 0, 0, 0, 0) != 0:
        raise SystemExit('frostline: could not disable helper dumpability')

def park_box_off(path: str = PARK_SETTING) -> str | None:
    """None when this box lets idle devices park (no PARK_SETTING, or it says on), else why not: a file that says off, or one
    that cannot be read or trusted or says anything else (parking off, and the reason names it)"""
    fd = None
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise OSError(f'{path} is not a regular file')
        _root_file(fd, path)
        word = os.read(fd, 64).strip().decode('ascii', 'replace')
    except FileNotFoundError:
        return None
    except OSError as e:
        return f'parking off (admin: {f"{path}: {e.strerror}" if e.strerror else e})'
    finally:
        fd is None or os.close(fd)
    return None if word == 'on' else 'parking off (admin)' if word == 'off' else f'parking off (admin: {path} says {word!r}, not on or off)'


def binary(tools_dir=None):
    return Path(tools_dir) / NAME if tools_dir else Path(__file__).resolve().with_name(NAME)


def pin(path):
    try:   # #1184 review 2: a non-ASCII pin is no pin (UnicodeDecodeError is a ValueError)
        return Path(str(path) + '.sha256').read_bytes().decode('ascii').split()[0].strip()
    except (OSError, IndexError, ValueError):
        return None


def _root_owned(st: os.stat_result, path: str | os.PathLike[str]) -> bool:
    if st.st_uid == 0:
        return True
    import frostline_config
    return frostline_config.store_trust().root_owned(st, path)


def _root_file(fd, path):
    """go-device-worker r4: a file root execs (or trusts) must be root's and writable by no one else (checked on the fd)"""
    st = os.fstat(fd)
    if not _root_owned(st, path) or st.st_mode & 0o022:
        raise OSError('%s is not root-owned and closed to group/other writes' % path)


def verified_fd(path, root_owned=False):
    """An O_RDONLY descriptor of PATH whose bytes match PATH.sha256 (the kit pin), or raise OSError. The exec goes through
    /proc/self/fd/N of this descriptor, so a file swapped after the check is never run. ROOT_OWNED (a root caller): the
    binary and its pin file must be root's and not group/other-writable."""
    if root_owned:
        try:
            pfd = os.open(str(path) + '.sha256', os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW | os.O_NONBLOCK)
        except OSError as error:
            raise OSError('no pin for %s: %s' % (path, error.strerror))
        try:
            _root_file(pfd, str(path) + '.sha256')
            if not stat.S_ISREG(os.fstat(pfd).st_mode):
                raise OSError('pin of %s is not a file' % path)
            want = os.read(pfd, 4096).decode('ascii', 'replace').split()
            want = want[0].strip() if want else None
        finally:
            os.close(pfd)
    else:
        want = pin(path)
    if not want:
        raise OSError('no pin for %s' % path)
    fd = os.open(str(path), os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or not st.st_mode & 0o111:
            raise OSError('%s is not an executable file' % path)
        if root_owned:
            _root_file(fd, path)
        h, off = hashlib.sha256(), 0
        while True:
            chunk = os.pread(fd, 1 << 20, off)
            if not chunk:
                break
            h.update(chunk)
            off += len(chunk)
        if h.hexdigest() != want:
            raise OSError('%s digest does not match its pin' % path)
        return fd
    except BaseException:
        os.close(fd)
        raise



def rest_text(signals: Sequence[int], *items: tuple[str, int]) -> str:
    """The argument with which the helper first waits at rest, without its runtime, until one of SIGNALS or of ITEMS comes: a
    descriptor to read ("f"), a process that ends ("p"), a descriptor to lock ("l"). resident-worker/rest.go says how it is read."""
    return f'@r00{sum(1 << (int(s) - 1) for s in signals):016x}' + ''.join(f'{kind}{number:08x}' for kind, number in items)


def become(args: list[str], fds: Sequence[int], rest: str = '') -> None:
    """This process, which only waits from here on, goes on as the kit's Go helper ARGS with the descriptors FDS and its own
    0, 1 and 2: same PID, same children. It returns when that cannot be: no helper in this kit, or not one this box runs.
    REST (rest_text): what it waits for before it is awake at all."""
    helper = None
    try:
        helper = verified_fd(binary())
        for fd in fds:
            os.set_inheritable(fd, True)
        sys.stdout.flush()
        sys.stderr.flush()
        os.execv(f'/proc/self/fd/{helper}', [str(binary()), *([rest] if rest else []), *args])
    except OSError:
        for fd in fds:
            os.set_inheritable(fd, False)
        if helper is not None:
            os.close(helper)


def seal(record):
    """(fd, sha256) of a sealed, inheritable memfd holding RECORD as JSON."""
    data = json.dumps(record, separators=(',', ':')).encode()
    if len(data) > MAX_RECORD:
        raise OSError('handoff record too large (%d bytes)' % len(data))
    fd = os.memfd_create(MEMFD_NAME, os.MFD_ALLOW_SEALING)
    try:
        off = 0
        while off < len(data):
            off += os.write(fd, data[off:])
        import fcntl
        fcntl.fcntl(fd, F_ADD_SEALS, SEALS)
        os.set_inheritable(fd, True)
        return fd, hashlib.sha256(data).hexdigest()
    except BaseException:
        os.close(fd)
        raise


def read_sealed(fd, want_sha, kind):
    """The record behind a resume fd (closed after reading). Refuses anything that is not our sealed memfd."""
    import fcntl
    try:
        link = os.readlink('/proc/self/fd/%d' % fd)
        if not link.startswith('/memfd:' + MEMFD_NAME):
            raise OSError('resume fd is not a handoff memfd: %s' % link)
        if fcntl.fcntl(fd, F_GET_SEALS) & SEALS != SEALS:
            raise OSError('resume record is not sealed')
        size = os.fstat(fd).st_size
        if not 0 < size <= MAX_RECORD:
            raise OSError('resume record size %d' % size)
        data = os.pread(fd, size, 0)
        if hashlib.sha256(data).hexdigest() != want_sha:
            raise OSError('resume record digest does not match')
        rec = json.loads(data)
        if rec.get('kind') != kind or rec.get('v') != 1:
            raise OSError('resume record kind %r' % rec.get('kind'))
        return rec
    finally:
        try:
            os.close(fd)
        except OSError:
            pass


def inherited_fds(skip=()):
    """The fds this process would pass through an exec (inheritable, above stdio): the ones its parent handed it."""
    out = []
    for name in os.listdir('/proc/self/fd'):
        fd = int(name)
        if fd <= 2 or fd in skip:
            continue
        try:
            if os.get_inheritable(fd):
                out.append(fd)
        except OSError:
            pass
    return sorted(out)


def park(personality, record, resume_argv, extra_argv=(), tools_dir=None, log=None, root_owned=False, hold=()):
    """Exec the Go worker in place. Returns only when parking was not possible (the reason), so the caller carries on in
    Python exactly as before. HOLD: signals blocked across the Python->Go execve itself; note signal handling across exec
    switches is best-effort because the Go runtime unblocks SIGINT/SIGTERM before init() signal.Notify runs (so a signal
    pending at exec or arriving in early Go startup can still kill the worker without cleanup, and a signal arriving on
    another Go thread during a Go->Python switch can be dropped). `frostline down` is the guaranteed cleanup path. The
    Python side unblocks signals held by the worker on resume with unhold()."""
    path = binary(tools_dir)
    try:
        exe = verified_fd(path, root_owned=root_owned)
    except OSError as error:
        return str(error)
    try:
        mfd, digest = seal(dict(record, kind=personality, v=1))
    except OSError as error:
        os.close(exe)
        return str(error)
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.flush()
        except (OSError, ValueError):
            pass
    argv = [str(path), personality, *extra_argv, '--handoff-fd', str(mfd), '--handoff-sha256', digest, '--', *resume_argv]
    if hold:
        signal.pthread_sigmask(signal.SIG_BLOCK, hold)
    try:
        os.execv('/proc/self/fd/%d' % exe, argv)
    except OSError as error:
        if hold:
            signal.pthread_sigmask(signal.SIG_UNBLOCK, hold)
        os.close(mfd)
        os.close(exe)
        return 'exec: %s' % error


def unhold(*signals):
    """After a resume, with this process's handlers installed again: unblock signals held across the Go->Python exec."""
    signal.pthread_sigmask(signal.SIG_UNBLOCK, signals)


class AdoptedChild:
    """A child this PID started before an exec (Popen is gone): poll/wait/send_signal/terminate/kill/returncode with Popen's
    conventions, so code that held the Popen before a park runs the same after the resume. pidfd: one the park opened while
    the child was still unreaped and carried over the exec; it pins that process, so the child is reaped through it and
    signalled only through it, never by the PID number (another process's once this one has been reaped). Without one the
    child is adopted to poll and wait, and a signal is refused: nothing verifies who holds the number now."""
    def __init__(self, pid, pidfd: int | None = None, returncode: int | None = None):
        self.pid, self.returncode, self.args, self._pidfd, self._refused = pid, returncode, ['pid', str(pid)], pidfd, False
        if pidfd is not None:
            os.set_inheritable(pidfd, False)
            if returncode is not None:
                self._ended(returncode)

    def send_signal(self, sig: int) -> None:   # as Popen: nothing once it has ended
        if self.poll() is not None:
            return
        if self._pidfd is None:
            if not self._refused:   # once per child: bounded
                self._refused = True
                print(f'{NAME}: signal {int(sig)} to pid {self.pid} refused: no pidfd from the park pins it', file=sys.stderr)
            return
        with contextlib.suppress(ProcessLookupError):
            signal.pidfd_send_signal(self._pidfd, sig)

    def terminate(self) -> None:
        self.send_signal(signal.SIGTERM)

    def kill(self) -> None:
        self.send_signal(signal.SIGKILL)

    def _ended(self, code: int) -> int:
        self.returncode = code
        if self._pidfd is not None:
            os.close(self._pidfd)
            self._pidfd = None
        return code

    def poll(self, block: bool = False):
        if self.returncode is not None:
            return self.returncode
        flags = os.WEXITED | (0 if block else os.WNOHANG)
        try:
            if self._pidfd is not None:
                info = os.waitid(os.P_PIDFD, self._pidfd, flags)
            else:
                info = os.waitid(os.P_PID, self.pid, flags)
        except ChildProcessError:   # reaped elsewhere, or not this process's child
            return self._ended(0)
        if info is None or info.si_pid == 0:
            return None
        return self._ended(info.si_status if info.si_code == os.CLD_EXITED else -info.si_status)

    def wait(self, timeout=None):
        import select
        import subprocess
        import time
        if timeout is None:
            return self.poll(block=True)
        end = time.monotonic() + max(0.0, float(timeout))
        while self.poll() is None:
            rem = end - time.monotonic()
            if rem <= 0:
                raise subprocess.TimeoutExpired(['pid', str(self.pid)], timeout)
            if self._pidfd is not None:
                p = select.poll()
                p.register(self._pidfd, select.POLLIN)
                p.poll(max(1, int(min(rem, 1.0) * 1000)))
            else:
                time.sleep(min(rem, 0.05))
        return self.returncode
        if timeout is None:
            try:
                _, status = os.waitpid(self.pid, 0)
                return self._status(status)
            except ChildProcessError:
                return self.poll()
        end = time.monotonic() + max(0.0, float(timeout))
        while self.poll() is None:
            rem = end - time.monotonic()
            if rem <= 0:
                raise subprocess.TimeoutExpired(['pid', str(self.pid)], timeout)
            if self._pidfd is not None:
                p = select.poll()
                p.register(self._pidfd, select.POLLIN)
                p.poll(max(1, int(min(rem, 1.0) * 1000)))
            else:
                time.sleep(min(rem, 0.05))
        return self.returncode
