#!/usr/bin/env python3
"""Keep the device's service logs in the run record.

The device prefix's frames/*.stderr (notifyd, pkd, tccd, kbd, the app's hosted helpers) and frames/*-status.txt live on
the prefix's tmpfs and are gone at teardown. Twice on 2026-11-17 a conclusion was drawn from run records that could not
contain the line: notifyd's "knote_copyout failed filter=-8" (the cause of the first-screen stalls, D228) is written only
to frames/notifyd.stderr, so "0 such lines in every run record" proved nothing, and the 4.37.2 seal stopped for 5 hours.

FrameLogs follows those files from a thread of the session's supervisor, from the moment the prefix is known (so the
boot wait, where the stalls happen, is covered), and makes a last copy before the supervisor stops the run. The copy
survives every way a session ends: `down`, the app bound, a failed launch, a killed supervisor (it is then at most
PERIOD_S old). It reads with the supervisor's own rights, opens nothing through a
link, and never fails the session.

RUN/frames-logs/
  <name>            the first HEAD bytes of frames/<name> (HEAD = half the per-file cap)
  <name>.tail       the last HEAD bytes, only when the file outgrew the head
  index.json        per file: bytes seen, kept, truncated, restarts (a relaunch starts frames/ again); the caps; errors

Caps: 4 MiB per file, 32 MiB for the record. FROSTLINE_FRAMELOGS=off to disable.

  python3 frostline_framelogs.py FRAMES OUT      one copy now (for scripts and for a look at a live device)
"""
import json, os, re, sys, threading, time
from collections.abc import Callable
from itertools import islice
from pathlib import Path

PERIOD_S = 2.0
IDLE_PERIOD_S = 10.0
TAIL_PERIOD_S = 10.0
NAME = re.compile(r'[A-Za-z0-9_.+-]{1,120}(\.stderr|-status\.txt)')
WR = os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC
CHUNK = 1 << 20
RESTART = b'\n--- frostline: the source file started again (relaunch or a new frames/) ---\n'


def _level_zero_context(layers: object, key: str, *, snapshot: bool = False) -> int | None:
    if not isinstance(layers, list):
        return None
    for layer in layers:
        if not isinstance(layer, dict) or (snapshot and not layer.get('is_ca_context')):
            continue
        try:
            level = int(layer.get('level', 0))
            context = int(layer.get(key) or 0)
        except (TypeError, ValueError, OverflowError):
            continue
        if level == 0 and context:
            return context
    return None


def _guest_receipt(path: Path) -> dict:
    """a frames/ receipt through the guest-file helper: no link, no FIFO, bounded"""
    import frostline_runs as FRU
    value = FRU.read_guest_json(path)
    if value is None:
        raise ValueError('receipt missing, refused or not a JSON object')
    return value


def context_id(
    frames: Path, *, read_receipt: Callable[[Path, int], dict] | None = None
) -> int | None:
    """Find the app context, preferring snapshots over scene-layer-set receipts."""
    rows = []
    for path in islice(frames.glob('uis-initialization-*.json'), 512):   # the app can make any number of names
        try:
            mtime = path.lstat().st_mtime
        except OSError:
            continue
        rows.append((mtime, path))
    rows.sort(key=lambda row: row[0], reverse=True)

    fallback = None
    for _, path in rows[:200]:
        try:
            value = read_receipt(path, 256 * 1024) if read_receipt is not None else _guest_receipt(path)
        except (OSError, ValueError):
            continue
        if not isinstance(value, dict):
            continue
        for holder in (value.get('frame'), value):
            if not isinstance(holder, dict):
                continue
            snap = holder.get('snapshot')
            layers = holder.get('scene_layers') or (snap.get('layers') if isinstance(snap, dict) else None)
            context = _level_zero_context(layers, 'context_id', snapshot=True)
            if context is not None:
                return context
        # A refused first frame may leave no snapshot even after the scene starts drawing.
        if fallback is None and value.get('event') == 'scene-layer-set':
            fallback = _level_zero_context(value.get('layers'), 'context')
    return fallback


class FrameLogs:
    def __init__(self, frames, out, file_cap=None, total_cap=None, period=PERIOD_S, clock=time.time):
        self.frames, self.out = Path(frames) if frames else None, Path(out)
        self.file_cap = 4 << 20 if file_cap is None else file_cap
        self.total_cap = 32 << 20 if total_cap is None else total_cap
        self.head = self.file_cap // 2
        self.period, self.clock = period, clock
        self.on = bool(self.frames) and os.environ.get('FROSTLINE_FRAMELOGS', 'on') != 'off' and self.file_cap > 0
        self.files = {}      # name -> state
        self.kept = 0
        self.errors = []
        self.next = 0.0
        self.dirty = False
        self.lock = threading.Lock()
        self.stop = threading.Event()
        self.thread = None

    # ---- public (none of these raises)
    def start(self):
        """follow from a daemon thread of the caller (the supervisor): the boot wait, the ready loop and every exit path
        are covered without a call in each of them"""
        if self.on and self.thread is None:
            self.thread = threading.Thread(target=self._loop, name='frostline-framelogs', daemon=True)
            self.thread.start()
        return self

    def _loop(self):
        quiet = 0
        idle_period = max(self.period, min(IDLE_PERIOD_S, self.period * 5.0))
        wait_s = self.period
        while not self.stop.wait(wait_s):
            before = self.kept
            self.tick(force=True)
            if self.kept != before:
                quiet = 0
                wait_s = self.period
            else:
                quiet += 1
                if quiet >= 3:
                    wait_s = idle_period

    def tick(self, force=False):
        """cheap; copies at most every `period` seconds"""
        if not self.on or (not force and self.clock() < self.next):
            return
        self.next = self.clock() + self.period
        self._guarded(False)

    def finish(self):
        """the last copy (call before the teardown removes the prefix, and again when the session has ended); writes
        every pending tail and the index. Safe to call more than once."""
        if self.on:
            self._guarded(True)
        return self.summary()

    def _guarded(self, final):
        try:
            with self.lock:
                self.sync(final=final)
        except Exception as error:   # noqa: BLE001 - advisory: the session never fails over its log copy
            self.errors.append(repr(error)[:200])

    def summary(self):
        return {'dir': str(self.out), 'files': len(self.files), 'bytes': self.kept,
                'truncated': sorted(n for n, f in self.files.items() if f['truncated']), 'errors': self.errors[-3:]}

    # ---- internals
    def _error(self, text):
        if text not in self.errors:
            self.errors.append(text[:200])
            del self.errors[:-20]
            self.dirty = True

    def sync(self, final=False):
        import frostline_runs as FRU  # frames/ is the guest's: listed and opened through one folder fd, never a link
        dfd = FRU.open_guest_dir(self.frames)
        try:
            names = sorted(n for n in os.listdir(dfd) if NAME.fullmatch(n)) if dfd is not None else []
        except OSError:
            names = []   # no frames/ yet, or already gone: keep what we have
        try:
            for name in names:
                try:
                    self._follow(name, dfd)
                except OSError as error:
                    self._error('%s: %s' % (name, error.strerror or error))
        finally:
            if dfd is not None:
                os.close(dfd)
        now = self.clock()
        for name, f in self.files.items():
            if f['tail_dirty'] and (final or now >= f['tail_next']):
                try:
                    self._write(name + '.tail', bytes(f['tail']), truncate=True)
                    f['tail_dirty'], f['tail_next'] = False, now + TAIL_PERIOD_S
                except OSError as error:
                    self._error('%s.tail: %s' % (name, error.strerror or error))
        if self.dirty or final:
            self._index()

    def _follow(self, name, dfd):
        import frostline_runs as FRU
        fd, why = FRU.open_guest_at(dfd, name, label=str(self.frames / name))   # regular, one link, the folder's owner
        if fd is None:
            if why:
                self._error(f'{name}: not copied, it is {why}')
            return
        try:
            st = os.fstat(fd)
            f = self.files.get(name)
            if f is None:
                f = self.files[name] = {'ino': st.st_ino, 'pos': 0, 'seen': 0, 'kept': 0, 'head_used': 0, 'truncated': False,
                                        'restarts': 0, 'tail': bytearray(), 'tail_dirty': False, 'tail_next': 0.0}
                self.dirty = True
            if st.st_ino != f['ino'] or st.st_size < f['pos']:   # a relaunch: the file starts again; keep both parts
                f['ino'], f['pos'] = st.st_ino, 0
                f['restarts'] += 1
                self._take(name, f, RESTART)
            if st.st_size == f['pos']:
                return
            # As resident-worker/framelogs.go follow: only to the size the file had when opened (a file the app keeps growing
            # is followed on the next pass), and once the head is used only the last bytes the tail can keep are read, so a
            # far larger (or sparse) file is not read through.
            pos, seen = int(f['pos']), int(f['seen'])
            while pos < st.st_size:
                if int(f['head_used']) >= self.head or self.kept >= self.total_cap:
                    budget = max(0, min(self.head, self.total_cap - (self.kept - len(f['tail']))))
                    if (skip := st.st_size - budget - pos) > 0:
                        pos, seen = pos + skip, seen + skip
                        f['pos'], f['seen'], f['truncated'] = pos, seen, True
                        self.dirty = True
                data = os.pread(fd, min(CHUNK, st.st_size - pos), pos)
                if not data:
                    break
                pos, seen = pos + len(data), seen + len(data)
                f['pos'], f['seen'] = pos, seen
                self._take(name, f, data)
        finally:
            os.close(fd)

    def _take(self, name, f, data):
        self.dirty = True
        room = min(self.head - f['head_used'], self.total_cap - self.kept)
        if room > 0:
            part = data[:room]
            self._write(name, part)
            f['head_used'] += len(part)
            f['kept'] += len(part)
            self.kept += len(part)
            data = data[len(part):]
        if not data:
            return
        f['truncated'] = True
        budget = min(self.head, self.total_cap - (self.kept - len(f['tail'])))   # what this file's tail may hold
        if budget <= 0:
            return   # the record's total cap is used up: the bytes are counted (seen), nothing more is kept
        before = len(f['tail'])
        f['tail'] += data
        del f['tail'][:-budget]
        self.kept += len(f['tail']) - before
        f['kept'] = f['head_used'] + len(f['tail'])
        f['tail_dirty'] = True

    def _write(self, name, data, truncate=False):
        self.out.mkdir(parents=True, exist_ok=True)
        fd = os.open(self.out / name, WR | (os.O_TRUNC if truncate else os.O_APPEND), 0o640)
        try:
            os.write(fd, data)
        finally:
            os.close(fd)

    def _index(self):
        rec = {'source': str(self.frames), 'updated': round(self.clock(), 1), 'file_cap': self.file_cap, 'total_cap': self.total_cap,
               'kept': self.kept, 'errors': self.errors,
               'files': {n: {k: f[k] for k in ('seen', 'kept', 'truncated', 'restarts')} for n, f in sorted(self.files.items())}}
        try:
            self.out.mkdir(parents=True, exist_ok=True)
            tmp = self.out / '.index.json.tmp'
            fd = os.open(tmp, WR | os.O_TRUNC, 0o640)
            try:
                os.write(fd, (json.dumps(rec, indent=1) + '\n').encode())
            finally:
                os.close(fd)
            os.replace(tmp, self.out / 'index.json')
            self.dirty = False
        except OSError as error:
            self.errors.append('index: %s' % (error.strerror or error))


def keep(frames, out):
    """one copy now; never raises"""
    try:
        return FrameLogs(frames, out).finish()
    except Exception as error:   # noqa: BLE001 - advisory
        return {'error': repr(error)[:200]}


if __name__ == '__main__':
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    print(json.dumps(keep(sys.argv[1], sys.argv[2])))
