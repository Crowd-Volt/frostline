"""frostline_demand.py (active-density r7): render on demand, the host side.

DisplayHost draws no software frame while nothing consumes pixels. Two pages:

  FRAMES/display.demand   written here, read (pread, never mapped: the directory is guest-writable) by DisplayHost
                          (genuine_ca_output.m region fldemand-page):
                          u32 magic 'FLDM', u32 version 1, u64 want, u64 beat, u64 check. A pixel reader adds 1 to want
                          (one fresh frame); a lease holder adds 1 to beat at least every BEAT_S (frames while it lives).
  FRAMES/display.present  + 192, written by DisplayHost: the activity record. u32 magic 'FLAC', u32 version 1, u64 seq
                          (odd while written), u64 count, u64 ns, i32 box[4], u64 served, u32 rasterized, u32 flags (bit 0: DisplayHost
                          runs demand mode; informational, no reader acts on it: the file is guest-writable).
                          count/ns/box: the last prepared CA update whose damage was not empty, drawn or not (the
                          "screen changed" signal). served: the last want answered with the current tree in display.rgba.
  FRAMES/display.present  + 256, written by DisplayHost: how requests were answered. u32 magic 'FLDS', u32 version 1, u64 seq,
                          u64 rendered (answered by a raster), u64 unchanged (answered without one: the tree was the one already
                          in display.rgba and DisplayHost knew nothing had changed), u64 requests.

Signal-only waits (settle, tap-ready, expect, wait-stable, tree waits) read activity() and never pixels. Pixel readers call
fresh_frame() (one render of the current tree, then read) or hold a Lease (record, frame-step, UI tests).
Nothing in FRAMES is trusted to switch a request off (it is guest-writable): a pixel reader always asks and believes only an
answer to its own request number; a reader whose request is not answered (page not writable, record missing or corrupt,
DisplayHost gone) gets served=False, never stale pixels reported as fresh. DisplayHost answers whether it runs demand mode or
draws every tick.
"""

import contextlib
import errno
import fcntl
import os
import stat
import struct
import threading
import time
from collections.abc import Callable, Generator
from pathlib import Path
from typing import Any

import frostline_openat as OA

type PathLike = str | os.PathLike[str]
type Box = tuple[int, int, int, int]
type Activity = dict[str, Any]

PAGE = "display.demand"
PRESENT = "display.present"
MAGIC = 0x4D444C46  # 'FLDM'
ACT_MAGIC = 0x43414C46  # 'FLAC'
ACT_OFFSET = 192
HEAD = struct.Struct("<QQQQ")  # w0 (magic | version << 32), want, beat, check
ACT = struct.Struct(
    "<IIQQQiiiiQII"
)  # magic, version, seq, count, ns, x, y, w, h, served, rasterized, reserved
STATS_OFFSET = 256
STATS_MAGIC = 0x53444C46  # 'FLDS'
STATS = struct.Struct("<IIQQQQ")  # magic, version, seq, rendered, unchanged, requests
BEAT_S = 0.5
POKE_S = 0.2
FRESH_TIMEOUT_S = 3.0
_M64 = (1 << 64) - 1


def check(w0: int, want: int, beat: int) -> int:
    """the page's check word; the same mix as genuine_ca_output.m fldemand_check and run.py demand_check"""
    h = 0xCBF29CE484222325
    for w in (w0, want, beat):
        h ^= w
        h = (h * 0x9E3779B97F4A7C15) & _M64
        h ^= h >> 29
    return h


def page_bytes(want: int = 0, beat: int = 0) -> bytes:
    w0 = MAGIC | 1 << 32
    return HEAD.pack(w0, want & _M64, beat & _M64, check(w0, want & _M64, beat & _M64))


def _open_regular(path: PathLike, flags: int) -> int:
    """open a regular file without blocking or following a link: the frames directory is guest-writable, so a FIFO, a device
    node, a directory or a link put in a page's place is refused (OSError), never waited on"""
    fd = os.open(
        str(path),
        flags
        | os.O_NOFOLLOW
        | os.O_CLOEXEC
        | os.O_NONBLOCK
        | getattr(os, "O_NOCTTY", 0),
    )
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise OSError(errno.EINVAL, "not a regular file", str(path))
    except BaseException:
        os.close(fd)
        raise
    return fd


def _frames_dir(frames: PathLike) -> int:
    """FRAMES (<root>/p/frames) opened by descriptor from the guest root; OSError when there is no such folder or a link is
    on the way."""
    if len(Path(frames).parents) < 2:  # no session frames folder: nothing to open
        raise OSError(errno.ENOENT, "no frames folder", str(frames))
    return OA.dir_beneath(Path(frames).parents[1], frames)


def _open_in_frames(frames: PathLike, name: str, flags: int) -> int:
    """_open_regular of NAME in FRAMES, the folder opened by descriptor from the guest root (<root>/p/frames): a guest that renames
    frames/ or p/ and puts a link in its place is refused (OSError), never written or read through. SEC-2525 follow-up."""
    d = _frames_dir(frames)
    try:
        fd = os.open(
            name,
            flags
            | os.O_NOFOLLOW
            | os.O_CLOEXEC
            | os.O_NONBLOCK
            | getattr(os, "O_NOCTTY", 0),
            dir_fd=d,
        )
    finally:
        os.close(d)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise OSError(
                errno.EINVAL, "not a regular file", os.path.join(frames, name)
            )
        if (
            flags & os.O_ACCMODE != os.O_RDONLY
            and (st.st_nlink != 1 or st.st_uid != os.getuid())
        ):  # SEC-2525-delta L1: a hard link to another file of the account is not the page
            raise OSError(errno.EPERM, "not the page", os.path.join(frames, name))
    except BaseException:
        os.close(fd)
        raise
    return fd


def _open_page(frames: PathLike) -> int:
    return _open_in_frames(frames, PAGE, os.O_RDWR)


PAGE_SIZE = 4096
# the page lock's wait for a beat and a wake-up: one that misses it is tried again BEAT_S / POKE_S later
BEAT_LOCK_WAIT_S, POKE_LOCK_WAIT_S = 0.25, 0.05


def _lock(fd: int, wait_s: float) -> bool:
    """flock(LOCK_EX) without ever blocking: tries again every few ms for wait_s, then gives up (False). Any process that can
    open the page can take its lock and keep it, so a blocking flock would hang every pixel reader, lease and monitor."""
    deadline = time.monotonic() + wait_s
    while True:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except BlockingIOError:
            if time.monotonic() >= deadline:
                return False
            time.sleep(0.005)
        except OSError:
            return False


def _ahead(a: int, b: int) -> bool:
    """a is at or after b on the 64-bit request ring"""
    return ((a - b) & _M64) < (1 << 63)


def _create_page(frames: PathLike, want: int) -> int | None:
    """the page is gone (unlinked or replaced by a guest) while DisplayHost runs demand mode: recreate it, so the request is
    heard once DisplayHost looks again (it re-checks the path about once a second). None: this process cannot write there."""
    try:  # SEC-H2: by the folder's descriptor from the guest root (<root>/p/frames), never into a folder swapped in
        d = _frames_dir(frames)
        try:
            fd = os.open(
                PAGE,
                os.O_RDWR
                | os.O_CREAT
                | os.O_EXCL
                | os.O_NOFOLLOW
                | os.O_CLOEXEC
                | os.O_NONBLOCK,
                0o664,
                dir_fd=d,
            )
        finally:
            os.close(d)
    except OSError:
        return None
    try:
        os.pwrite(fd, page_bytes(want, 0).ljust(PAGE_SIZE, b"\0"), 0)
    except OSError:
        os.close(fd)
        return None
    return fd


def _bump(
    frames: PathLike,
    field: int,
    served: int | None = None,
    recreate: bool = False,
    wait_s: float = BEAT_LOCK_WAIT_S,
) -> int | None:
    """add 1 to want (field 1) or beat (field 2) under the page's lock; the close is DisplayHost's wake (CLOSE_WRITE).
    Returns the new value, or None without a usable page (an older kit: every frame is drawn; or the page is gone).

    The page is guest-writable, so nothing in it is believed: a short, torn or foreign page is rewritten from `served` (the
    activity record's last answered request), and a new want is always strictly after `served`, so DisplayHost (which serves
    exactly the want it read) can never find the new request already answered. recreate: make the page when it is gone.
    wait_s: the lock wait. A pixel reader waits its own time left: another writer's hold (a pread and a pwrite) can outlast any
    fixed bound on a starved host, and a guest that holds the lock gains nothing (it can stall the reader by never answering)."""
    try:
        fd = _open_page(frames)
    except OSError:  # no page (an older kit) or something else in its place: no request
        fd = None
        if recreate and field == 1:
            fd = _create_page(frames, (served or 0) + 1)
            return None if fd is None else _close_with((served or 0) + 1, fd)
        return None
    try:
        if not _lock(fd, wait_s):  # held past the wait: no request, so none is served
            return None
        raw = os.pread(fd, HEAD.size, 0)
        w = list(HEAD.unpack(raw)) if len(raw) == HEAD.size else None
        if w is None or w[0] != MAGIC | 1 << 32 or w[3] != check(w[0], w[1], w[2]):
            w = [MAGIC | 1 << 32, 0, 0, 0]
        if field == 1 and served is not None and not _ahead(w[1], served):
            w[1] = served
        w[field] = (w[field] + 1) & _M64
        os.pwrite(fd, page_bytes(w[1], w[2]), 0)
        return w[field]
    finally:
        os.close(fd)


def _close_with(value: int, fd: int) -> int:
    os.close(fd)
    return value


def _release_beat(frames: PathLike) -> None:
    """beat = 0: the last lease holder is gone, so DisplayHost stops drawing now, not two seconds after the last beat"""
    try:
        fd = _open_page(frames)
    except OSError:
        return
    try:
        if not _lock(fd, BEAT_LOCK_WAIT_S):
            return
        raw = os.pread(fd, HEAD.size, 0)
        if len(raw) == HEAD.size:
            w = list(HEAD.unpack(raw))
            if w[0] == MAGIC | 1 << 32 and w[3] == check(w[0], w[1], w[2]) and w[2]:
                os.pwrite(fd, page_bytes(w[1], 0), 0)
    except OSError:
        pass
    finally:
        os.close(fd)


def _poke(frames: PathLike) -> None:
    """rewrite the page unchanged: one more CLOSE_WRITE wake (a torn read on the DisplayHost side is ignored there)"""
    try:
        fd = _open_page(frames)
    except OSError:
        return
    try:
        if not _lock(fd, POKE_LOCK_WAIT_S):
            return
        head = os.pread(fd, HEAD.size, 0)
        if len(head) == HEAD.size:
            os.pwrite(fd, head, 0)
    except OSError:
        pass
    finally:
        os.close(fd)


def _activity(frames: PathLike) -> tuple[Activity | None, bool]:
    """(record, torn): the record, or None with torn=True when a writer was mid-update on every try (it is there; ask again)
    and torn=False when there is none (an older kit, not written yet, foreign)"""
    try:
        fd = _open_in_frames(frames, PRESENT, os.O_RDONLY)
    except OSError:
        return None, False
    try:
        for _ in range(4):
            raw = os.pread(fd, ACT.size, ACT_OFFSET)
            if len(raw) != ACT.size:
                return None, False
            a = ACT.unpack(raw)
            if a[2] & 1:
                continue
            again = os.pread(fd, 16, ACT_OFFSET)
            if len(again) != 16 or struct.unpack("<IIQ", again)[2] != a[2]:
                continue
            if a[0] != ACT_MAGIC or a[1] != 1:
                return None, False
            return {
                "count": a[3],
                "ns": a[4],
                "box": (a[5], a[6], a[7], a[8]),
                "served": a[9],
                "rasterized": a[10],
                "demand": bool(a[11] & 1),
            }, False
        return None, True
    except OSError:
        return None, False
    finally:
        os.close(fd)


def stats(frames: PathLike) -> dict[str, int] | None:
    """{rendered, unchanged, requests}: how DisplayHost has answered this device's frame requests so far, or None (an older
    DisplayHost, not written yet, torn)"""
    try:
        fd = _open_in_frames(frames, PRESENT, os.O_RDONLY)
    except OSError:
        return None
    try:
        for _ in range(4):
            raw = os.pread(fd, STATS.size, STATS_OFFSET)
            if len(raw) != STATS.size:
                return None
            a = STATS.unpack(raw)
            if a[2] & 1:
                continue
            again = os.pread(fd, 16, STATS_OFFSET)
            if len(again) != 16 or struct.unpack("<IIQ", again)[2] != a[2]:
                continue
            if a[0] != STATS_MAGIC or a[1] != 1:
                return None
            return {"rendered": a[3], "unchanged": a[4], "requests": a[5]}
        return None
    except OSError:
        return None
    finally:
        os.close(fd)


def activity(frames: PathLike) -> Activity | None:
    """the activity record {count, ns, box, served, rasterized, demand}, or None (no record: an older kit, or not written yet)"""
    return _activity(frames)[0]


def has_page(frames: PathLike) -> bool:
    try:
        return (Path(frames) / PAGE).is_file()
    except OSError:
        return False


_LEASES: dict[str, int] = {}
_LEASES_LOCK = threading.Lock()


def leased(frames: PathLike) -> bool:
    """True while this process holds a Lease on these frames (every frame is drawn: no per-read request needed)"""
    with _LEASES_LOCK:
        return _LEASES.get(str(frames), 0) > 0


class FreshFrameError(OSError):
    """a pixel reader's request was not answered: what is in display.rgba is not known to be the current tree"""


NO_RECORD_S = 0.25  # no activity record this long after a request: DisplayHost has drawn nothing yet, or the record is gone


def fresh_frame(
    frames: PathLike,
    timeout: float | None = None,
    sleep: Callable[[float], object] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
    ignore_lease: bool = False,
) -> dict[str, Any]:
    """ask DisplayHost to draw the current tree once and wait until display.rgba holds it.
    Returns {'requested': bool, 'render_ms': float, 'served': bool}. served False (with 'error' when there is one) means the
    pixels are NOT known to be current: callers read none (frame_bytes, flow_frame) or say so.

    Everything under FRAMES is guest-writable, so nothing in it can switch a request off: the host always asks (the page is
    made again when it is gone) and believes only an answer to its own request number (the activity record's served, which
    must reach the number this call wrote). A missing, torn or corrupt record is "not served", never "served". The one
    host-owned switch is FROSTLINE_DEMAND=0 in the caller's environment (a runtime without the page: nothing is asked).
    DisplayHost answers in demand mode and when it draws every tick, so a fallback launch costs one tick, not a timeout.
    No request is made while this process holds a Lease (unless ignore_lease: the lease's own first frame)."""
    if os.environ.get("FROSTLINE_DEMAND") == "0":
        return {"requested": False, "render_ms": 0.0, "served": True}
    if not ignore_lease and leased(frames):
        return {"requested": False, "render_ms": 0.0, "served": True, "lease": True}
    t0 = clock()
    seen, torn = _activity(frames)
    for _ in range(25):  # a writer caught mid-update: the record is there, read again
        if not torn:
            break
        sleep(0.002)
        seen, torn = _activity(frames)
    deadline = t0 + (FRESH_TIMEOUT_S if timeout is None else timeout)
    mine = _bump(frames, 1, seen["served"] if seen else None, True, deadline - clock())
    if mine is None:  # the page cannot be written: never serve what may be stale
        return {
            "requested": False,
            "render_ms": round((clock() - t0) * 1000, 1),
            "served": False,
            "error": "demand-page-unwritable",
        }
    poke = t0 + POKE_S
    recorded = seen is not None or torn  # torn: there, mid-update (a starved writer)
    while True:
        a, torn = _activity(frames)
        recorded = recorded or a is not None or torn
        if a is not None and _ahead(a["served"], mine):
            return {
                "requested": True,
                "render_ms": round((clock() - t0) * 1000, 1),
                "served": True,
            }
        now = clock()
        if (
            not recorded and now - t0 >= NO_RECORD_S
        ):  # nothing drawn yet, or the record was taken away
            return {
                "requested": True,
                "render_ms": round((now - t0) * 1000, 1),
                "served": False,
                "error": "no-activity-record",
            }
        if now >= deadline:
            return {
                "requested": True,
                "render_ms": round((now - t0) * 1000, 1),
                "served": False,
                "error": "timeout",
            }
        if now >= poke:
            if not has_page(
                frames
            ):  # replaced or unlinked under the request: write it again
                mine = (
                    _bump(frames, 1, a["served"] if a else None, True, POKE_LOCK_WAIT_S)
                    or mine
                )
            else:
                _poke(frames)
            poke = now + POKE_S
        sleep(0.004)


def require_fresh(frames: PathLike, timeout: float | None = None) -> dict[str, Any]:
    """fresh_frame, or FreshFrameError (an OSError: the pixel readers' existing handlers treat it as "no frame")"""
    got = fresh_frame(frames, timeout)
    if not got["served"]:
        raise FreshFrameError(
            errno.ETIMEDOUT,
            "DisplayHost did not draw the requested frame (%s)"
            % (got.get("error") or "timeout"),
            str(frames),
        )
    return got


class Lease:
    """with Lease(frames): every frame is drawn while the block runs (record, frame-step takes, UI tests, pixel polls).
    A beat thread adds 1 to the page's beat every BEAT_S; DisplayHost stops drawing ~2 s after the last beat, so a holder
    that dies never leaves a device drawing. The beat thread starts whether or not the page exists yet (a launch creates it
    after the lease is taken). fresh=False: do not wait for the first frame (a lease taken at launch). Entering that raises
    leaves nothing behind, and leaving twice is harmless."""

    def __init__(
        self,
        frames: PathLike,
        beat_s: float = BEAT_S,
        fresh: bool = True,
        fresh_timeout: float | None = None,
    ) -> None:
        self.frames, self.beat_s, self.want_fresh = str(frames), beat_s, fresh
        self.fresh_timeout = fresh_timeout
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._held = False
        self.fresh: dict[str, Any] | None = None

    def _run(self) -> None:
        while not self._stop.wait(self.beat_s):
            with contextlib.suppress(OSError):
                _bump(self.frames, 2)

    def __enter__(self) -> "Lease":
        try:
            _bump(self.frames, 2)
            self._stop.clear()
            self._thread = threading.Thread(
                target=self._run, name="frostline-demand-lease", daemon=True
            )
            self._thread.start()
            with _LEASES_LOCK:
                _LEASES[self.frames] = _LEASES.get(self.frames, 0) + 1
                self._held = True
            if self.want_fresh:  # the first frame under the lease is the current tree, not one drawn before it
                self.fresh = fresh_frame(
                    self.frames, self.fresh_timeout, ignore_lease=True
                )
        except BaseException:
            self._release()
            raise
        return self

    def _release(self) -> None:
        self._stop.set()
        thread, self._thread = self._thread, None
        if thread is not None:
            thread.join(timeout=2.0)
        last = False
        with _LEASES_LOCK:
            if self._held:
                self._held = False
                left = _LEASES.get(self.frames, 0) - 1
                if left > 0:
                    _LEASES[self.frames] = left
                else:
                    _LEASES.pop(self.frames, None)
                    last = True
        if last:
            _release_beat(self.frames)

    def __exit__(self, *_exc: object) -> bool:
        self._release()
        return False


@contextlib.contextmanager
def lease(frames: PathLike) -> Generator["Lease"]:
    with Lease(frames) as held:
        yield held


STATUS_ROWS = 100  # frostline_core.STATUS_ROWS: the status bar (clock) is never "the screen changed"
# the outer screen of a phone that folds: its clock stands in a column at the side, beside the app's first rows
CLOCK_BESIDE = (466, 678)
LOOP_AREA = 0.02  # a box this share of the screen or smaller that keeps coming back is a loop (spinner)
LOOP_SLACK = 4
LOOP_PROOF = 3  # a loop: the same exact damage box in at least this many updates ...
LOOP_SPAN_S = 1.0  # ... spread over at least this long (a short one-shot in a small layer, a checkmark, is not one)
BLINK_THIN, BLINK_LONG, BLINK_SLACK = (
    4,
    64,
    2,
)  # frostline_core's caret rule: a thin box is a blink from its first change


def status_rows_of(size: tuple[int, int]) -> int:
    """how many rows at the top of a screen of SIZE are the clock's and no content (Go: observe.StatusRowsOf)"""
    return 0 if tuple(size) == CLOCK_BESIDE else STATUS_ROWS


def _inside(box: Box, outer: Box, slack: int) -> bool:
    x, y, w, h = box
    lx, ly, lw, lh = outer
    return (
        x >= lx - slack
        and y >= ly - slack
        and x + w <= lx + lw + slack
        and y + h <= ly + lh + slack
    )


class ActivityWatch:
    """the screen-changed signal for waits: feed(now) after each check; .quiet_s, .changed, .changes, .loop.

    A change is an advance of the activity count whose damage reaches below the status rows and is neither a caret blink (a
    thin box, at most BLINK_THIN by BLINK_LONG, and later boxes inside it: masked from its first change, as the pixel watch's
    blink mask was) nor a proven loop (the same exact small box in LOOP_PROOF updates over LOOP_SPAN_S: a spinner, whose layer
    bounds stay put; a moving layer's box moves). The rounds before the proof count as changes while they happen (the window
    restarts) and are taken back from .changed once the loop is proven. The quiet window opens when the watch
    starts (an action's effect may not have drawn yet), or at `floor` (a monotonic instant) when the caller proved the screen
    was already quiet then.

    No record (None: missing, torn, foreign) never counts as quiet: the window closes and opens again at the next record, and
    the floor is dropped. A count that went back (DisplayHost restarted) restarts the window the same way.

    seed: the count the caller read before it acted. The first record is then compared with it (an update that landed between
    the seed and the watch start is a change, judged by the last update's box), not taken as the baseline."""

    def __init__(
        self,
        read: Callable[[], Activity | None],
        size: tuple[int, int] = (402, 874),
        status_rows: int | None = None,
        floor: float | None = None,
        seed: int | None = None,
    ) -> None:
        self.read, self.size = read, size
        self.status_rows = status_rows_of(size) if status_rows is None else status_rows
        self.seed = seed  # the activity count the caller saw before its action: an advance since then is a change
        self.base = self.last = None
        self.since, self.floor = None, floor
        self.changes, self.changed, self.loop, self.loops = 0, False, None, 0
        self.missing = self.restarts = 0
        self._seen = {}
        self._change_boxes = []  # the boxes counted as changes, so a loop proven later takes its earlier rounds back
        self.records = 0
        self.change_box = None  # the last box counted as a change
        self.ignore = (
            None  # optional box -> True: damage outside what the caller watches
        )
        self.loops_allowed = (
            True  # False: every damaged box is a change (wait-stable --no-loops)
        )
        self.spinners = True  # False: only a caret blink is masked, a repeating small box still holds the wait

    def loop_age_s(self, now: float) -> float:
        """how long the proven loop's box has kept coming back (0 without one; a caret blink is not timed)"""
        return (
            0.0
            if self.loop is None or self._blink or self._loop_first is None
            else max(0.0, now - self._loop_first)
        )

    _loop_first = None

    def _box_is_loop(self, box: Box, now: float = 0.0) -> bool:
        if not self.loops_allowed:
            return False
        x, y, w, h = box
        if self.loop is not None:
            lx, ly, lw, lh = self.loop
            slack = BLINK_SLACK if self._blink else LOOP_SLACK
            if (
                x >= lx - slack
                and y >= ly - slack
                and x + w <= lx + lw + slack
                and y + h <= ly + lh + slack
            ):
                if self._blink:  # the caret's mask grows to the union, as _blink_box does, while it stays thin
                    x0, y0 = min(lx, x), min(ly, y)
                    x1, y1 = max(lx + lw, x + w), max(ly + lh, y + h)
                    if (
                        min(x1 - x0, y1 - y0) > BLINK_THIN
                        or max(x1 - x0, y1 - y0) > BLINK_LONG
                    ):
                        return False
                    self.loop = (x0, y0, x1 - x0, y1 - y0)
                return True
            if self._blink:
                return False
        elif min(w, h) <= BLINK_THIN and max(w, h) <= BLINK_LONG:
            self.loop, self._blink = box, True
            return True
        if not self.spinners or w * h > LOOP_AREA * self.size[0] * self.size[1]:
            return False
        hits, first = self._seen.get(box, (0, now))
        self._seen[box] = (hits + 1, first)
        if len(self._seen) > 512:
            self._seen.clear()
        if hits + 1 >= LOOP_PROOF and now - first >= LOOP_SPAN_S and self.loop is None:
            self.loop, self._blink, self._loop_first = box, False, first
            # the rounds before the proof were the same loop: they are not "the screen changed" either
            kept = [b for b in self._change_boxes if not _inside(b, box, LOOP_SLACK)]
            self.loops += len(self._change_boxes) - len(kept)
            self._change_boxes, self.changes = kept, len(kept)
            self.changed = bool(kept)
            return True
        return False

    _blink = False

    def feed(self, now: float) -> "ActivityWatch":
        a = self.read()
        self.records += 1
        if not a:
            self.missing += 1
            self.base = self.last = self.since = self.floor = None
            return self
        count = a["count"]
        if self.base is None:
            self.base = self.last = count if self.seed is None else self.seed
            self.seed = None
            self.since = now if self.floor is None else min(now, self.floor)
            if count == self.last:
                return self
        if count != self.last:
            if ((count - self.last) & _M64) >= (
                1 << 63
            ):  # the count went back: a new DisplayHost
                self.restarts += 1
                self.base = self.last = count
                self.since, self.floor = now, None
                return self
            self.last = count
            x, y, w, h = a["box"]
            if (
                y + h <= self.status_rows
                or w <= 0
                or h <= 0
                or (self.ignore is not None and self.ignore((x, y, w, h)))
            ):
                pass
            elif self._box_is_loop((x, y, w, h), now):
                self.loops += 1
            else:
                self.changes += 1
                self.changed = True
                self.since = now
                self.change_box = (x, y, w, h)
                if len(self._change_boxes) < 256:
                    self._change_boxes.append((x, y, w, h))
        return self

    def quiet_s(self, now: float) -> float:
        return 0.0 if self.since is None else max(0.0, now - self.since)


def last_change_age_s(frames: PathLike, now_ns: int | None = None) -> float | None:
    """seconds since the screen last changed (activity ns, device CLOCK_MONOTONIC), or None (no record yet)"""
    a = activity(frames)
    if not a or not a["ns"]:
        return None
    now_ns = time.clock_gettime_ns(time.CLOCK_MONOTONIC) if now_ns is None else now_ns
    return max(0.0, (now_ns - a["ns"]) / 1e9)
