#!/usr/bin/env python3
"""Shared Linux poll() / inotify / pidfd wait helpers for Frostline's Python daemons and runners.

Used by supervise_tail (frostline.py), monitor.py, demoapp-launch/run.py, and flmslc.py serve so idle processes
block in the kernel without short sleep loops, work for fds >= 1024 (select.poll, no FD_SETSIZE limit), reopen watches
on IN_Q_OVERFLOW / IN_IGNORED / IN_MOVE_SELF / IN_DELETE_SELF / inode replacement, and fall back to a short poll
cadence whenever a watch is unarmed.
"""
import ctypes
import math
import os
import select
import struct
import subprocess
import time

IN_MODIFY = 0x00000002
IN_MOVED_TO = 0x00000080
IN_CREATE = 0x00000100
IN_DELETE_SELF = 0x00000400
IN_MOVE_SELF = 0x00000800
IN_UNMOUNT = 0x00002000
IN_Q_OVERFLOW = 0x00004000
IN_IGNORED = 0x00008000
IN_NONBLOCK_CLOEXEC = 0x00080800

REOPEN_MASK = IN_Q_OVERFLOW | IN_IGNORED | IN_MOVE_SELF | IN_DELETE_SELF | IN_UNMOUNT
_EV_HDR = struct.Struct('iIII')


def _libc():
    try:
        return ctypes.CDLL('libc.so.6', use_errno=True)
    except OSError:
        return None


def poll_fds(fds, timeout_s):
    """Block on fds using select.poll() (supports fds >= 1024). Returns list of ready fds."""
    fds = [fd for fd in fds if fd is not None and fd >= 0]
    if not fds:
        if timeout_s is not None and timeout_s > 0:
            time.sleep(timeout_s)
        return []
    poller = select.poll()
    for fd in fds:
        poller.register(fd, select.POLLIN | select.POLLHUP | select.POLLERR)
    ms = None if timeout_s is None else max(0, int(math.ceil(float(timeout_s) * 1000.0)))
    try:
        return [fd for fd, _ in poller.poll(ms)]
    except InterruptedError:
        return []


def wait_child(child, timeout):
    """Block in the kernel (pidfd + poll) instead of CPython Popen.wait(timeout)'s 50 ms poll loop."""
    if child.poll() is not None:
        return child.returncode
    if hasattr(os, 'pidfd_open'):
        try:
            pfd = os.pidfd_open(child.pid)
        except OSError:
            pfd = None
        if pfd is not None:
            try:
                end = time.monotonic() + max(0.0, float(timeout))
                while True:
                    rem = end - time.monotonic()
                    if rem <= 0:
                        break
                    if poll_fds([pfd], rem):
                        return child.wait()
            finally:
                os.close(pfd)
            if child.poll() is not None:
                return child.returncode
            raise subprocess.TimeoutExpired(child.args, timeout)
    return child.wait(timeout=timeout)


def _dev_ino(path):
    try:
        st = os.stat(path)
        return (st.st_dev, st.st_ino)
    except OSError:
        return None


class PathWatch:
    """Inotify watch set over one or more paths with automatic reopen on overflow, delete/move, or inode replacement."""

    def __init__(self, targets=()):
        self._libc = _libc()
        self.fd = None
        self._targets = []   # list of {'path': str, 'mask': int, 'wd': int|None, 'dev_ino': tuple|None}
        self._open_fd()
        for path, mask in targets:
            self.add(path, mask)

    def _open_fd(self):
        if self.fd is not None or self._libc is None:
            return
        try:
            fd = self._libc.inotify_init1(IN_NONBLOCK_CLOEXEC)
        except (OSError, AttributeError):
            fd = -1
        self.fd = fd if fd >= 0 else None

    def _rm_wd(self, wd):
        if self.fd is not None and wd is not None and self._libc is not None:
            try:
                self._libc.inotify_rm_watch(self.fd, wd)
            except (OSError, AttributeError):
                pass

    def _arm_entry(self, entry):
        if self.fd is None:
            self._open_fd()
        if self.fd is None:
            entry['wd'] = None
            entry['dev_ino'] = None
            return False
        cur = _dev_ino(entry['path'])
        if cur is None:
            if entry['wd'] is not None:
                self._rm_wd(entry['wd'])
                entry['wd'] = None
                entry['dev_ino'] = None
            return False
        if entry['wd'] is not None and entry['dev_ino'] == cur:
            return True
        if entry['wd'] is not None:
            self._rm_wd(entry['wd'])
            entry['wd'] = None
            entry['dev_ino'] = None
        mask = entry['mask'] | IN_DELETE_SELF | IN_MOVE_SELF
        try:
            wd = self._libc.inotify_add_watch(self.fd, os.fsencode(entry['path']), mask)
        except (OSError, AttributeError):
            wd = -1
        if wd < 0:
            return False
        entry['wd'] = wd
        entry['dev_ino'] = cur
        return True

    def add(self, path, mask, optional=False):
        entry = {'path': str(path), 'mask': int(mask), 'wd': None, 'dev_ino': None, 'optional': bool(optional)}
        self._targets.append(entry)
        self._arm_entry(entry)
        return entry

    def set_path(self, key_index, new_path, mask, optional=False):
        """Update or append a target slot (used when stderr.log is opened or switched)."""
        while len(self._targets) <= key_index:
            self._targets.append({'path': '', 'mask': 0, 'wd': None, 'dev_ino': None, 'optional': True})
        old = self._targets[key_index]
        if old['wd'] is not None:
            self._rm_wd(old['wd'])
        self._targets[key_index] = {'path': str(new_path), 'mask': int(mask), 'wd': None, 'dev_ino': None, 'optional': bool(optional)}
        return self._arm_entry(self._targets[key_index])

    def arm(self):
        """Ensure every target is attached to its current inode; returns True if all required targets are armed."""
        ok = self.fd is not None and bool(self._targets)
        for entry in self._targets:
            if not entry['path']:
                continue
            if not self._arm_entry(entry) and not entry.get('optional'):
                ok = False
        return ok

    @property
    def armed(self):
        if self.fd is None or not self._targets:
            return False
        req = [e for e in self._targets if e['path'] and not e.get('optional')]
        return bool(req) and all(e['wd'] is not None and _dev_ino(e['path']) == e['dev_ino'] for e in req)

    def drain(self):
        """Drain queued inotify events; reopen watches on overflow, delete/move, or ignore. Returns (had_events, reopened)."""
        if self.fd is None:
            return False, False
        had = False
        overflow = False
        lost_wds = set()
        while True:
            try:
                buf = os.read(self.fd, 65536)
            except BlockingIOError:
                break
            except OSError:
                self.close()
                self._open_fd()
                self.arm()
                return True, True
            if not buf:
                break
            had = True
            off = 0
            n = len(buf)
            while off + _EV_HDR.size <= n:
                wd, mask, _cookie, name_len = _EV_HDR.unpack_from(buf, off)
                off += _EV_HDR.size + name_len
                if mask & IN_Q_OVERFLOW:
                    overflow = True
                if mask & (IN_IGNORED | IN_MOVE_SELF | IN_DELETE_SELF | IN_UNMOUNT):
                    lost_wds.add(wd)
        reopened = False
        if overflow:
            for entry in self._targets:
                if entry['wd'] is not None:
                    self._rm_wd(entry['wd'])
                entry['wd'] = None
                entry['dev_ino'] = None
            self.arm()
            reopened = True
        elif lost_wds:
            for entry in self._targets:
                if entry['wd'] in lost_wds:
                    self._rm_wd(entry['wd'])
                    entry['wd'] = None
                    entry['dev_ino'] = None
                    self._arm_entry(entry)
                    reopened = True
        return had, reopened

    def wait(self, extra_fds=(), armed_timeout=5.0, unarmed_timeout=0.5):
        """Block with poll() until an inotify event, an extra fd, or timeout; keeps unarmed_timeout while unarmed.
        If any target just transitioned from unarmed -> armed (or attached to a new inode), return immediately so the
        caller rescans for requests that arrived between the previous scan and arming the new watch."""
        prev = [(e['wd'], e['dev_ino']) for e in self._targets]
        is_armed = self.arm()
        curr = [(e['wd'], e['dev_ino']) for e in self._targets]
        if any(c[0] is not None and c != p for p, c in zip(prev, curr)):
            return []
        timeout = armed_timeout if is_armed else min(armed_timeout, unarmed_timeout)
        fds = list(extra_fds)
        if self.fd is not None:
            fds.append(self.fd)
        ready = poll_fds(fds, timeout)
        if self.fd is not None and self.fd in ready:
            self.drain()
        return [fd for fd in ready if fd != self.fd]

    def close(self):
        if self.fd is not None:
            try:
                os.close(self.fd)
            except OSError:
                pass
            self.fd = None
        for entry in self._targets:
            entry['wd'] = None
            entry['dev_ino'] = None
