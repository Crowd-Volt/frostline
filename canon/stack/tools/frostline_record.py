"""frostline_record.py (lab 4 L4-0152): `frostline record`. Every frame the display presents, kept once with its own time.

Source of truth: DisplayHost's present record, FRAMES/display.present (genuine_ca_output.m, L4-0152). The compositor brackets each
copy into FRAMES/display.rgba with a sequence lock and stamps the frame's count, its present time (the device's CLOCK_MONOTONIC)
and the QuartzCore media time it was rendered for. The recorder copies the framebuffer between two equal, even seq reads, so a
kept frame is never torn, and a jump in count is a presented frame it missed: counted in the summary, never hidden. Nothing is
resampled onto a grid: frame i is shown from its present time until frame i+1's.

A kit without the present record (canon4.27 and older): the framebuffer is polled every ~1 ms and each distinct frame is kept with
the time it was first seen ("clock": "observed"). Presented frames cannot be counted then ("presented": null).

Output directory:
  frames/NNNNNN.png      one PNG per kept frame (or frames.raw with --raw: width*height*4 RGBA per frame, back to back)
  frames.json            per frame: index, count (the compositor's present count), t_ms (from the first kept frame), present_ns,
                         render_media, present_media, lag_ms (present -> copied); plus width, height, scale and the summary
  timestamps.txt         "# timestamp format v2": one t_ms per frame (mkvmerge --timestamps 0:timestamps.txt)
  frames.ffconcat        each frame with its own duration (ffmpeg -f concat -safe 0 -i frames.ffconcat -fps_mode passthrough x.mp4)
  summary.json           composed.frames/fps (all successful renders), capture_fps (kept, whole window), fps (legacy kept span)
                         presented, missed, content stats
                         composed is null on older kits; display.present byte 64 holds its independently sequenced counter
  video.mp4              with --video (ffmpeg on PATH or FROSTLINE_FFMPEG): VFR H.264 and AAC, every frame at its own millisecond

Time scale (lab 4 L4-0155): under `frostline up --time-scale N` the times are app time (the device clock DisplayHost stamps),
labelled "time_base": "app"; each frame also has wall_ms = t_ms * N, and summary.time_scale gives fps_wall, span_wall_s and the
epoch. --seconds is app seconds (at most 1,200 s of wall time). The video plays at app speed (the speed the app meant).

Scale: the device's native pixel scale is the framebuffer's (display.present "scale"; 1 on every kit so far, screen_geometry.h
phase 1). --scale 2|3 on a 1x device upscales (nearest neighbour) the video only, and says so ("upscaled": true); the frames stay
native. Native 2x/3x needs DisplayHost phase 2 (lab 3)."""
import argparse
import bisect
import contextlib
import errno
import fcntl
import hashlib
import json
import math
import os
import queue
import shutil
import stat
import struct
import subprocess
import sys
import threading
import time
import zlib
from collections.abc import Callable, Collection, Generator
from pathlib import Path
from typing import IO, Any

import frostline_audio as FA
import frostline_openat as OA  # SEC-H2: frames/ is below a guest write root: written and removed by descriptor
import frostline_runs as FRU  # and read as guest files: no link (nor a swapped frames/), a FIFO never blocks, bounded

MAGIC = 0x52504c46   # 'FLPR'
HDR = struct.Struct('<IIQQQddIIII')   # magic, version, seq, count, present_ns, render_media, present_media, w, h, scale, reserved
MAX_SECONDS = 1200
MAX_FRAMES = MAX_SECONDS * 60
RECENT = 4   # content_new: a frame equal to none of the last RECENT kept frames
QUEUE_FRAMES = 240   # ~340 MB of 402x874 frames waiting for the PNG writers
# the device names the frame size in its present record: one frame at most a 4096x4096 display, and the frames waiting for the
# writers at most QUEUE_BYTES (all QUEUE_FRAMES of the default display)
FRAME_MAX, QUEUE_BYTES = 64 << 20, 512 << 20
# p-video-colour 12-08 (MEASURED, FROM-p-video-colour.md): frames are sRGB, like the Mac simulator's screenshots, so every PNG gets an sRGB chunk;
# video is BT.709 limited range converted here and tagged so (untagged, ffmpeg used BT.601 and QuickTime/Chrome read BT.709: dull greens, orange reds)
SRGB_CHUNK, PNG_SRGB_VF = b'\x00\x00\x00\x01sRGB\x00\xae\xce\x1c\xe9', 'setparams=color_primaries=bt709:color_trc=iec61966-2-1'
VIDEO_TRC, VIDEO_COLOUR_VF = 'iec61966-2-1', 'scale=out_color_matrix=bt709:out_range=tv:flags=accurate_rnd,format=yuv420p'   # sRGB curve: bt709's shifts greys in QuickTime
VIDEO_COLOUR_TAGS = ['-color_range', 'tv', '-colorspace', 'bt709', '-color_primaries', 'bt709', '-color_trc', VIDEO_TRC]
# A take's video is MP4 (QuickTime, browsers, Slack). A --native take is encoded while it runs into VIDEO_UNFINISHED, fragmented and
# flushed every second so a killed encoder leaves a video that plays, and ends by remuxing that into VIDEO without re-encoding.
VIDEO, VIDEO_UNFINISHED = 'video.mp4', 'video.unfinished.mp4'
TAKE_WAV = 'audio.wav'   # the take's own seconds of sound, until they are in the video
MP4_FINAL = ['-video_track_timescale', '1000', '-movflags', '+faststart+write_colr']
MP4_LIVE = MP4_FINAL[:3] + ['+frag_keyframe+empty_moov+default_base_moof+write_colr', '-frag_duration', '1000000', '-flush_packets', '1']


def png(raw, w, h, level=1, *, alpha: bool = False):
    """Encode a captured RGBA frame, optionally retaining the alpha channel."""
    rgba = raw[:w * h * 4]
    if alpha:
        pixels, channels, color_type = rgba, 4, 6
    else:
        rgb = bytearray(w * h * 3)
        rgb[0::3], rgb[1::3], rgb[2::3] = rgba[0::4], rgba[1::4], rgba[2::4]
        pixels, channels, color_type = rgb, 3, 2
    row = w * channels
    rows = b''.join(b'\x00' + pixels[y * row:(y + 1) * row] for y in range(h))

    def chunk(tag, data):
        return struct.pack('>I', len(data)) + tag + data + struct.pack('>I', zlib.crc32(tag + data) & 0xffffffff)
    return (b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', w, h, 8, color_type, 0, 0, 0)) + SRGB_CHUNK +
            chunk(b'IDAT', zlib.compress(rows, level)) + chunk(b'IEND', b''))


FOLDED = 'the phone was folded, and one recording has one size; start a new recording'   # --native and --region: a plain take goes on
CUT_SHORT = 'the phone stopped writing this recording before its end; record again'
TURN_S = 1.0   # how long a take waits for the next picture to know whether the phone was folded or turned


def on_canvas(data: bytes, w: int, h: int, canvas: tuple[int, int], channels: int = 4) -> bytes:
    """a picture of w x h, black around it, in the middle of CANVAS"""
    cw, ch = canvas
    x, y, row = (cw - w) // 2, (ch - h) // 2, w * channels
    dark = b'\0\0\0\xff'[:channels] if channels == 4 else b'\0\0\0'
    left, right, line = dark * x, dark * (cw - w - x), dark * cw
    return line * y + b''.join(left + data[i * row:(i + 1) * row] + right for i in range(h)) + line * (ch - h - y)


def png_rgb(data: bytes) -> tuple[bytes, int, int]:
    """the pixels (3 bytes each), width and height of a PNG that png() wrote: one IDAT, no filter"""
    w, h = struct.unpack_from('>II', data, 16)
    at, body, row = 8, b'', w * 3 + 1
    while at < len(data):
        size, kind = struct.unpack_from('>I4s', data, at)
        if kind == b'IDAT':
            body += data[at + 8:at + 8 + size]
        at += size + 12
    rows = zlib.decompress(body)
    if len(rows) != row * h or any(rows[::row]):
        raise ValueError('not a frame of this recorder')
    return b''.join(rows[i * row + 1:(i + 1) * row] for i in range(h)), w, h


def png_of_rgb(rgb: bytes, w: int, h: int) -> bytes:
    """png() of pixels that have no fourth byte"""
    data = bytearray(w * h * 4)
    data[0::4], data[1::4], data[2::4] = rgb[0::3], rgb[1::3], rgb[2::3]
    return png(data, w, h)


def read_header(path):
    b = FRU.read_guest_file(path, HDR.size)
    if len(b) < HDR.size:
        return None
    h = dict(zip(('magic', 'version', 'seq', 'count', 'present_ns', 'render_media', 'present_media', 'width', 'height',
                  'scale', 'reserved'), HDR.unpack(b)))
    return h if h['magic'] == MAGIC and h['version'] == 1 else None


def _header(fd: int) -> tuple | None:
    """the present record's header fields from the open display.present; None when it is cut short"""
    b = os.pread(fd, HDR.size, 0)
    return HDR.unpack(b) if len(b) == HDR.size else None


def orientation_at(frames_dir):
    if os.environ.get('FROSTLINE_INTERFACE_COORDS', '1') == '0':
        return 1
    try:
        value = int(FRU.read_guest_file(Path(frames_dir) / 'scene-orientation', 64).split()[0])
        return value if value in (1, 2, 3, 4) else 1
    except (OSError, ValueError, IndexError):
        return 1


def upright(data, w, h, orientation):
    if orientation == 1:
        return data
    pixels = memoryview(data).cast('I')
    if orientation == 3:
        return b''.join(pixels[w - 1 - y::w].tobytes() for y in range(w))
    if orientation == 4:
        return b''.join(pixels[y::w][::-1].tobytes() for y in range(w))
    return pixels[::-1].tobytes()


def read_composed(path):
    """L4-0164: counter of successful renders, even when pixels did not change. Old kits: None."""
    a, b = (FRU.read_guest_file(path, 96)[64:] for _ in range(2))
    if len(a) != 32 or a != b:
        return None
    magic, version, seq, count, ns = struct.unpack('<IIQQQ', a)
    if magic == 0x4f434c46 and version == 1 and not seq & 1:
        return {'count': count, 'ns': ns}
    return None


def _stats(xs):
    if not xs:
        return None
    s = sorted(xs)
    q = lambda p: round(s[min(len(s) - 1, int(len(s) * p))], 3)
    m = sum(s) / len(s)
    return {'n': len(s), 'mean': round(m, 3), 'p10': q(.10), 'p50': q(.50), 'p90': q(.90), 'p99': q(.99), 'max': round(s[-1], 3),
            'std': round((sum((x - m) ** 2 for x in s) / len(s)) ** 0.5, 3)}


PERIOD_NS = 1000000000 // 60   # one display period: how long the still first frame is shown before a --start-on-motion take moves
MOTION_TIMEOUT = 30.0   # --start-on-motion: app seconds to wait for the first new frame
EVENTS_MAX = 8 << 20   # the newest of frame-budget.events: a 42-byte line per 0.1 s throttled (host_scene.m), ~5 h of one scene


def dev_clock_ns(host_ns, n, epoch, app: int | None = None):
    """a host CLOCK_MONOTONIC reading on the device clock of a --time-scale N session (identity without one, or without
    its epoch). Live frame step: APP = the device time at host time EPOCH when they differ (a live segment, frostline_frame
    device_segment), so after a freeze an n = 1 device maps with its offset"""
    if epoch is None or (n <= 1 and app is None):
        return host_ns
    return (epoch if app is None else app) + (host_ns - epoch) // max(1, n)


def host_clock_ns(dev_ns: int, n: int, epoch: int | None, app: int | None = None) -> int | None:
    """the inverse of dev_clock_ns: the host CLOCK_MONOTONIC reading of a device time; None when the epoch is not known"""
    if n <= 1 and app is None:
        return dev_ns
    if epoch is None:
        return None
    return epoch + (dev_ns - (epoch if app is None else app)) * max(1, n)


def frame_budget(frames_dir, start_ns, end_ns, time_scale=1, running=True, present_ns=None):
    """Provider sampling throttle over a device-clock interval, in wall milliseconds."""
    frames_dir = Path(frames_dir)
    generations = [p for p in frames_dir.parent.glob(frames_dir.name + '.g*') if p.suffix[2:].isdigit()]
    intervals = []
    supported = active = False
    samples = used = 0
    # read as guest files (a linked generation folder is refused), newest first, EVENTS_MAX in all
    for directory in [frames_dir] + sorted(generations, key=lambda p: int(p.suffix[2:]), reverse=True):
        open_intervals = {}
        raw = FRU.read_guest_file(directory / 'frame-budget.events', EVENTS_MAX - used, tail=True) if used < EVENTS_MAX else b''
        used += len(raw)
        for line in raw.decode('ascii', 'replace').splitlines()[used >= EVENTS_MAX:]:   # a cut first line is no event
            try:
                identity, at_ns, action = line.split()
                at_ns = int(at_ns)
            except ValueError:
                continue
            if action not in ('S', 'B', 'P', 'E'):
                continue
            supported = True
            if action == 'B':
                open_intervals[identity] = (at_ns, at_ns)
            elif action == 'P' and identity in open_intervals:
                samples += int(start_ns <= at_ns < end_ns)
                open_intervals[identity] = (open_intervals[identity][0], at_ns)
            elif action == 'E' and identity in open_intervals:
                began, _ = open_intervals.pop(identity)
                intervals.append((began, at_ns))
                active |= began <= end_ns < at_ns
        for began, last in open_intervals.values():
            still_running = directory == frames_dir and running
            active |= still_running and began <= end_ns
            intervals.append((began, end_ns if still_running else last))
    if not supported:
        return None

    # Several hosted scenes can be paced at once. Count the samples from all
    # scenes but count elapsed throttled time only once.
    duration_ns, previous_end, recorded = 0, start_ns, 0
    for began, ended in sorted(intervals):
        left, right = max(previous_end, began), min(end_ns, ended)
        if right > left:
            duration_ns += right - left
            previous_end = right
            if present_ns is not None:
                recorded += bisect.bisect_left(present_ns, right) - bisect.bisect_left(present_ns, left)
    wall_ns = duration_ns * time_scale
    result = {'throttled_samples': samples, 'throttled_ms': round(wall_ns / 1e6, 3), 'active': active}
    if present_ns is not None and wall_ns > 0:
        result.update(recorded_frames=recorded, recorded_fps_wall=round(recorded * 1e9 / wall_ns, 2))
    return result


def frame_delivery(present_ns, start_ns, end_ns, time_scale):
    """Gaps in saved frames, including a quiet or stalled end of the take."""
    points = [start_ns, *(t for t in present_ns if start_ns <= t < end_ns), max(start_ns, end_ns)]
    gap, at = max((right - left, left) for left, right in zip(points, points[1:]))
    return {'longest_gap_ms': round(gap / 1e6, 3), 'longest_gap_at_ms': round((at - start_ns) / 1e6, 3),
            'tail_gap_ms': round((points[-1] - points[-2]) / 1e6, 3),
            'time_base': 'app' if time_scale > 1 else 'wall'}


def ends_its_progress(run):
    """a take that raised left Live's thread rewriting DIR/live.json, in a folder its caller was already removing"""
    def take(self):
        try:
            return run(self)
        finally:
            if getattr(self, 'live', None):
                self.live.closed = True   # close() has done this on success; what was written last stands
                self.live.wake.set()
                self.live.thread.join(5)
    return take


class Live:
    """lab 5 r6 (plan part C): what a running take is doing, for a caller who cannot see it. DIR/live.json is replaced
    atomically and one line goes to `progress` (the CLI: stderr) every EVERY seconds of host time and at each state
    change. Lab 3's 11-17 takes ran for minutes on a still screen and said nothing until the end. The capture loop only
    hands over numbers (update); a thread of its own does the writing, so a slow disk never costs a frame."""
    EVERY = 2.0
    NO_PRESENT_APP_S = 1.0

    def __init__(self, out, seconds, ts_n=1, progress=None, tree_changed=None):
        self.path, self.seconds, self.ts_n, self.progress = Path(out) / 'live.json', seconds, max(1, int(ts_n)), progress
        self.tree_changed, self.frame_gap = tree_changed, None
        self.t0, self.latest, self.state, self.wake, self.closed = time.monotonic(), None, None, threading.Event(), False
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def update(self, state, frames, presented=None, missed=None, age_ns=None, elapsed_s=None, **more):
        """frames: written so far; age_ns: device time since the display last presented; elapsed_s: app s of the take"""
        age = None if age_ns is None else round(max(0, age_ns) / 1e9, 3)
        d = {'state': state, 'frames_written': frames, 'presented': presented, 'missed': missed,
             'last_present_age_app_s': age, 'last_present_age_wall_s': None if age is None else round(age * self.ts_n, 3),
             'elapsed_app_s': None if elapsed_s is None else round(elapsed_s, 3), 'seconds': self.seconds,
             'time_scale': self.ts_n, 'host_s': round(time.monotonic() - self.t0, 3), 'pid': os.getpid(),
             'updated_unix': round(time.time(), 3)}
        d.update(more)
        self.latest = d
        if state != self.state:
            self.state = state
            self.wake.set()

    def close(self, state, frames, **kw):
        """the final status, written before this returns"""
        self.update(state, frames, **kw)
        self.closed = True
        self.wake.set()
        self.thread.join(5)

    def _run(self):
        while True:
            self.wake.wait(self.EVERY)
            self.wake.clear()
            closed, d = self.closed, self.latest
            if d is not None:
                self._publish(d)
            if closed:
                return

    def _publish(self, d):
        age = d['last_present_age_app_s']
        elapsed = d['elapsed_app_s']
        if self.tree_changed and d['state'] == 'recording' and age is not None and elapsed is not None:
            gap = min(age, elapsed)
            wall = round(gap * self.ts_n, 3)
            if gap >= self.NO_PRESENT_APP_S and self.tree_changed(d['updated_unix'] - wall, d['updated_unix']):
                observed = {'state': 'tree-changed-without-frames', 'app_s': gap, 'wall_s': wall}
                d = dict(d, frame_progress=observed)
                if self.frame_gap is None or gap > self.frame_gap['app_s']:
                    self.frame_gap = observed
        try:
            tmp = self.path.with_name('.live.json.%d' % os.getpid())
            tmp.write_text(json.dumps(d))
            os.replace(tmp, self.path)
        except OSError:
            pass   # the status is a courtesy: never fail a take over it
        if self.progress:
            line = 'frostline record: %s  frames %d' % (d['state'], d['frames_written'])
            if d['missed'] is not None:
                line += '  missed %d' % d['missed']
            age = d['last_present_age_app_s']
            if age is not None:
                line += '  last present %.1f app s ago' % age + ('' if self.ts_n == 1 else ' (%.0f s wall)' % (age * self.ts_n))
            if d['elapsed_app_s'] is not None and d['state'] == 'recording':
                line += '  %.1f / %.1f app s' % (d['elapsed_app_s'], self.seconds)
            if d.get('frame_progress'):
                line += '  no new frame for %.1f app s while the tree changed' % d['frame_progress']['app_s']
            try:
                self.progress(line)
            except (OSError, ValueError):
                self.progress = None


def still_message(seconds, ts_n, frames, waited_for_motion=False):
    """the one sentence a take that shows nothing moving ends with (CLI error `still`, summary.failure)"""
    wall = '' if ts_n <= 1 else ' (%.0f s wall at time scale %d)' % (seconds * ts_n, ts_n)
    kept = '%d frame%s kept: the still screen at the start' % (frames, '' if frames == 1 else 's') if frames else 'no frame kept'
    if waited_for_motion:
        return 'no new frame was presented in %.1f app s%s of waiting for motion; %s' % (seconds, wall, kept)
    return 'the screen never changed in %.1f app s%s; %s' % (seconds, wall, kept)


class SessionEndedEmpty(Exception):
    """the session ended before one frame was kept: there is nothing to return"""
    def __init__(self, info):
        super().__init__('the device session ended before any frame was captured')
        self.info = info


def session_ended_note(summ: dict) -> dict:
    """the note of a take cut short by its session's end, or by its app's death (dj-field B14: our render watchdog names itself)"""
    ended = summ.get('session_ended') or {}
    what = 'app stopped' if ended.get('state') == 'app-exited' else 'device session ended'
    note = (f"the {what} after {summ.get('seconds') or 0.0:.1f} app s ({ended.get('reason')}): the take stopped and holds the "
            f"{summ.get('frames', 0)} frames captured until then")
    return {'note': note, **({'killed_by': ended['killed_by']} if ended.get('killed_by') else {})}

DEFAULT_MAX_MB = 4096
CORE_MAX_MB = 3840  # leave space beneath the 4 GiB tar cap for metadata and framing
DISK_RESERVE_MB = 2048   # free space kept on each filesystem used by the take


def _existing_parent(path: Path) -> Path:
    p = path.resolve()
    while not p.exists() and p != p.parent:
        p = p.parent
    return p


def take_disk_use(output: Path, scratch: Path | None = None) -> dict[Path, int]:
    """Peak copies of the take, by filesystem, across capture and publication."""
    use = {output: 1}
    if scratch is not None:
        if _existing_parent(output).stat().st_dev == _existing_parent(scratch).stat().st_dev:
            use[output] = 2
        else:
            use[scratch] = 1
    return use


def size_take(a: argparse.Namespace, interval_ms: float | None, frame_mb: Callable[[], float], *,
              native_rate: int | None = None, disk_use: dict[Path, int] | None = None, cap_mb: int | None = None) -> float | None:
    """Supply a budget for an implicit --max-mb, leaving the capture interval unchanged."""
    if getattr(a, 'max_mb', None) is not None:
        return interval_ms
    rate = native_rate or (1000.0 / interval_ms if interval_ms else 60.0)
    reserved = 0 if native_rate is None else 1 + (native_rate // 10 if getattr(a, 'start_on_motion', False) else 0)
    try:
        need = math.ceil((math.ceil(float(a.seconds) * rate) + reserved) * frame_mb() * 1.05) + 64
    except (TypeError, ValueError, OverflowError, OSError):
        need = DEFAULT_MAX_MB
    use = disk_use or take_disk_use(Path(getattr(a, 'out', None) or '.'))
    free = min(max(0, _free_mb(path) - DISK_RESERVE_MB) // copies for path, copies in use.items())
    if cap_mb is not None:
        need = min(need, cap_mb)
    a.max_mb = max(64, min(need, free))
    a.max_mb_auto = {'need_mb': need, 'free_mb_for_takes': free, 'rate': rate}
    return interval_ms


HELD_BESIDE_FRAMES = 64   # the entries of a take's hold that are not frames (canon/go/domain/room frameEntriesSlop)


def held_frames(work: str | None) -> int:
    """the frames the core holds room for in a take's private folder WORK (its `sizing` note, "MB ENTRIES BESIDE"), at most MAX_FRAMES.
    A take that is not the core's, or has no note that reads, has the recorder's own bound."""
    try:
        with open(Path(work or '') / 'sizing', encoding='ascii') as note:
            entries = int(note.read(64).split()[1])
    except (OSError, ValueError, IndexError):
        return MAX_FRAMES
    return max(1, min(MAX_FRAMES, entries - HELD_BESIDE_FRAMES))


def _free_mb(path: Path, *, strict: bool = False) -> int:
    try:
        st = os.statvfs(str(_existing_parent(path)))
    except OSError:
        if strict:
            raise
        return DEFAULT_MAX_MB + DISK_RESERVE_MB
    return int(st.f_bavail * st.f_frsize // 1_000_000)


def check_session_end(rec, now, every=1.0):
    """once a second: has the session this take records ended (the --minutes limit, down, a crash, another up)? Sets
    rec.session_ended to the callback's answer and returns True. The take then ends with what it has: a recorder that keeps
    saying "recording" over a dead display was the whole of a lost 95 s take (founder's agent, 11-19)."""
    if now - rec._end_checked < every:
        return False
    rec._end_checked = now
    try:
        info = rec.session_end()
    except Exception:   # a check that cannot run never ends a take
        return False
    if info:
        rec.session_ended = info
        return True
    return False


@contextlib.contextmanager
def core_worker_lease(work: str, instance: str, session: str) -> Generator[None]:
    """Hold the private take against removal until this worker stops."""
    path = Path(work) / 'worker.lock'
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    try:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_uid != os.getuid()
                or stat.S_IMODE(info.st_mode) != 0o600):
            raise ValueError('invalid deferred recording worker lock')
        fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
        if not os.path.samestat(info, path.lstat()) or (path.parent / 'cancelled').exists():
            raise ValueError('deferred recording was cancelled')
        identity_flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC
        with os.fdopen(os.open(path.parent / 'identity.json', identity_flags), 'rb') as handle:
            identity_stat = os.fstat(handle.fileno())
            if (not stat.S_ISREG(identity_stat.st_mode) or identity_stat.st_uid != os.getuid()
                    or identity_stat.st_nlink != 1 or stat.S_IMODE(identity_stat.st_mode) != 0o600):
                raise ValueError('invalid deferred recording identity')
            body = handle.read(4097)
        identity = json.loads(body)
        if (len(body) > 4096 or not isinstance(identity, dict)
                or identity.get('instance') != instance or identity.get('session_id') != session):
            raise ValueError('deferred recording instance changed')
        yield
    finally:
        os.close(fd)


CLOCK_REREAD_S = 0.5   # a freeze, take or time-scale switch during a recording moves the device clock


class _LiveClock:
    """the device clock of a recording, re-read while it runs. CLOCK_SOURCE() -> ("map", time_scale), ("held", device ns) or
    ("unknown", None); unknown keeps the last mapping"""
    clock_source: "Callable[[], tuple[str, Any]] | None" = None
    ts_held = None
    _clock_read = 0.0
    ts_n: int
    ts_epoch: int | None
    ts_app: int | None
    # `device conditions` (a slower network or CPU): what the device ran under during the take, one entry per change, None for as normal
    conditions: "Callable[[], dict[str, Any] | None] | None" = None
    conditions_seen: "list[dict[str, Any] | None] | None" = None

    def see_conditions(self) -> None:
        now = self.conditions() if self.conditions else None
        if self.conditions_seen is None:
            self.conditions_seen = []
        if not self.conditions_seen or self.conditions_seen[-1] != now:
            self.conditions_seen.append(now)

    def refresh_clock(self, force: bool = False) -> None:
        if self.clock_source is None:
            return
        now = time.monotonic()
        if not force and now - self._clock_read < CLOCK_REREAD_S:
            return
        self._clock_read = now
        self.see_conditions()
        try:
            kind, value = self.clock_source()
        except Exception:   # noqa: BLE001 - the recording goes on with the last mapping
            return
        if kind == 'held':
            self.ts_held = int(value)
        elif kind == 'map':
            self.ts_held = None
            if value and len(value) > 2:
                self.ts_n, self.ts_epoch, self.ts_app = int(value[0]), value[1], value[2]
            elif value and value[1] is not None:
                self.ts_n, self.ts_epoch, self.ts_app = int(value[0]), value[1], None


class Recorder(_LiveClock):
    def __init__(self, frames_dir, out, seconds, region=None, raw=False, writers=3, max_frames=MAX_FRAMES, max_mb=4096,
                 log=lambda m: None, size=(402, 874), time_scale=None, redact=lambda value: value, start_on_motion=False,
                 motion_timeout=MOTION_TIMEOUT, progress=None, ended=lambda: None, interval_ms=None, authorize=lambda: None,
                 control_out=None, byte_limit: int | None = None, clock: "Callable[[], tuple[str, Any]] | None" = None,
                 conditions: "Callable[[], dict[str, Any] | None] | None" = None, two: Collection[tuple[int, int]] = ()):
        self.conditions = conditions
        self.two = frozenset(two)   # the sizes of a phone with two screens (frostline_devices.device_screens); none: no picture has another size, whatever the record says
        self.interval_ns = int(interval_ms * 1e6) if interval_ms else None   # --fps / --every: at most one kept frame per interval (app time)
        self.capped, self.last_kept_ns = 0, None
        self.session_end, self.session_ended, self._end_checked = ended, None, 0.0
        self.authorize = authorize
        self.start_on_motion, self.motion_timeout, self.progress = bool(start_on_motion), float(motion_timeout), progress
        self.motion_wait_ms, self.motion_seen = None, not start_on_motion
        self.fr, self.out, self.seconds = Path(frames_dir), Path(out), min(float(seconds), MAX_SECONDS)
        self.control_out = Path(control_out) if control_out else self.out
        self.region, self.raw, self.writers, self.max_frames, self.max_mb, self.log = region, raw, writers, max_frames, max_mb, log
        self.stop = False
        self.redact = redact
        self.orientation = 1
        self.display_w, self.display_h = size
        self.size = size   # the framebuffer when there is no present record (it names its own)
        # Core staging bounds queued memory as well as encoded output size.
        queue_frames = 4 if byte_limit is not None else QUEUE_FRAMES
        self.rows, self.q, self.err = [], queue.Queue(queue_frames), None
        self.written_bytes = 0
        self.byte_limit = byte_limit
        self._queued_bytes = 0
        self._byte_lock = threading.Lock()
        self.region_hashes = []
        # a phone with two screens that was folded during the take: every frame is CANVAS then, the lit screen in its middle.
        # screens: what was lit from which frame on, and where it lies in the picture
        self.canvas: tuple[int, int] | None = None
        self.widen = 0   # the frames from before the first fold
        self.screens: list[dict[str, Any]] = []
        # lab 4 L4-0155: under `frostline up --time-scale N` every Darwin process, DisplayHost included, reads device time
        # = E + (host - E) / N, so present_ns is app time and this host process's CLOCK_MONOTONIC is not. Host readings are
        # mapped onto the device clock before they are compared with present times (before_start, lag_ms) or stand in for
        # them (the observed clock). t_ms is app time; wall_ms = t_ms * N.
        self.ts_n, self.ts_epoch = (int(time_scale[0]), time_scale[1]) if time_scale else (1, None)
        self.ts_app = time_scale[2] if time_scale and len(time_scale) > 2 else None   # live frame step: a segment's offset
        self.clock_source = clock
        self.refresh_clock(force=True)

    def dev_ns(self, host_ns):
        """a host CLOCK_MONOTONIC reading on the device clock (identity without a time scale)"""
        self.refresh_clock()
        if self.ts_held is not None:
            return self.ts_held   # a freeze: device time stands
        return dev_clock_ns(host_ns, self.ts_n, self.ts_epoch, self.ts_app)   # epoch None: not known yet (estimated from the first present, run())

    def _frame_bound(self, data: bytes) -> int:
        if self.byte_limit is None:
            return 0
        if self.raw:
            return len(data)
        # PNG builds h filter-prefixed RGB scanlines, one zlib stream,
        # and three chunks. Use zlib's compressBound for the stream.
        raw = (self.w * 3 + 1) * self.h
        return raw + (raw >> 12) + (raw >> 14) + (raw >> 25) + 13 + 57

    def _reserve_frame(self, data: bytes) -> int | None:
        if self.byte_limit is None:
            return 0
        maximum = self._frame_bound(data)
        with self._byte_lock:
            if self.written_bytes + self._queued_bytes + maximum > self.byte_limit:
                return None
            self._queued_bytes += maximum
        return maximum

    # ---------------------------------------------------------------- writers (zlib releases the GIL: they run beside the poller)
    def _writer(self):
        while True:
            item = self.q.get()
            if item is None:
                return
            i, data, w, h, reserved = item   # a fold changes self.w and self.h while frames of the old size still wait
            written = 0
            try:
                if self.raw:
                    with self._raw_lock:
                        self._raw.seek(i * len(data))
                        written = self._raw.write(data)
                else:
                    b = png(data, w, h)
                    if self.byte_limit is not None and len(b) > reserved:
                        raise OSError('encoded frame exceeds its reserved size')
                    written = (self.out / 'frames' / ('%06d.png' % i)).write_bytes(b)
            except OSError as e:
                # Redact before repr escapes values or truncation destroys a known secret.
                self.err = self.err or ('%s(%r)' % (type(e).__name__, self.redact(str(e))))[:200]
                self.stop = True
                written = reserved  # retain the charge for a possibly partial write
            finally:
                with self._byte_lock:
                    self.written_bytes += written
                    self._queued_bytes -= reserved

    def _shown(self) -> tuple[int, int]:
        """the lit screen's size as an app stands on it"""
        return (self.display_h, self.display_w) if self.orientation in (3, 4) else (self.display_w, self.display_h)

    def _see_screen(self, first: int) -> None:
        w, h = self._shown()
        self.screens.append({'from_frame': first, 'size': [w, h], 'orientation': self.orientation, 'at': [(self.w - w) // 2, (self.h - h) // 2]})

    def _fold_to(self, w: int, h: int) -> bool:
        """The other screen of a phone that was folded is lit now, w x h: from here on every frame has room for both screens. False: this
        take cannot go on (a rectangle of the screen that is dark now, raw frames of one size, a screen that does not fit)"""
        if self.region or self.raw or w <= 0 or h <= 0 or w * h * 4 > FRAME_MAX:
            return False
        was = self._shown()
        self.display_w, self.display_h, self.orientation = w, h, orientation_at(self.fr)
        now = self._shown()
        if self.canvas is None:
            self.canvas = (max(was[0], now[0]), max(was[1], now[1]))
            self.w, self.h = self.canvas
            for lit in self.screens:   # what is written already is laid on the same canvas when the take ends (_widen)
                lit['at'] = [(self.w - lit['size'][0]) // 2, (self.h - lit['size'][1]) // 2]
            self.widen = len(self.rows)
        if now[0] > self.w or now[1] > self.h:
            return False
        self.q.maxsize = min(self.q.maxsize, max(4, QUEUE_BYTES // (self.w * self.h * 4)))
        self._see_screen(len(self.rows))
        return True

    def _folds_next(self, hm: int, count: int) -> bool:
        """The app stands another way than in frame COUNT, the last one read. On a phone that is being folded DisplayHost says so just
        before the first picture of the other screen (genuine_ca_output.m): then the next picture has another size and COUNT is the last
        of the old screen. A phone that was turned goes on with pictures of the same size."""
        until = time.monotonic() + TURN_S
        while time.monotonic() < until and not self.stop:
            h = _header(hm)
            if h is not None and not h[2] & 1 and h[3] != count:
                return (h[7], h[8]) != (self.display_w, self.display_h)
            time.sleep(0.0004)
        return False

    def _widen(self) -> None:
        """the frames from before the first fold get the size of the rest"""
        def some(numbers: range) -> None:
            for i in numbers:
                name = self.out / 'frames' / f'{i:06d}.png'
                try:
                    old = name.read_bytes()
                    rgb, w, h = png_rgb(old)
                    new = png_of_rgb(on_canvas(rgb, w, h, (self.w, self.h), 3), self.w, self.h)
                    name.write_bytes(new)
                except (OSError, ValueError, struct.error, zlib.error) as e:
                    self.err = self.err or f'{type(e).__name__}({self.redact(str(e))!r})'[:200]
                    return
                with self._byte_lock:
                    self.written_bytes += len(new) - len(old)

        threads = [threading.Thread(target=some, args=(range(k, self.widen, self.writers),)) for k in range(self.writers)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

    def _region_hash(self, data):
        x, y, w, h = self.region or (0, 0, self.w, self.h)
        row = self.w * 4
        if x == 0 and w == self.w:
            data = data[y * row:(y + h) * row]
        else:
            data = b''.join(data[yy * row + x * 4:yy * row + (x + w) * 4] for yy in range(y, y + h))
        return hashlib.blake2b(data, digest_size=8).digest()


    @ends_its_progress
    def run(self):
        hdr_path, fb_path = self.fr / 'display.present', self.fr / 'display.rgba'
        if self.byte_limit is not None:
            self.authorize()
        first = read_header(hdr_path)
        self.clock = 'present' if first else 'observed'
        if first:
            self.w, self.h, self.scale = first['width'], first['height'], first['scale'] or 1
        else:
            (self.w, self.h), self.scale = self.size, 1
        self.display_w, self.display_h = self.w, self.h
        self.orientation = orientation_at(self.fr)
        n = self.w * self.h * 4
        if self.w <= 0 or self.h <= 0 or n > FRAME_MAX:
            raise ValueError('invalid recording frame dimensions')
        self.q.maxsize = min(self.q.maxsize, max(4, QUEUE_BYTES // n))
        if self.orientation in (3, 4):
            self.w, self.h = self.h, self.w
        self._see_screen(0)
        if self.region:
            x, y, w, h = self.region
            if x < 0 or y < 0 or w <= 0 or h <= 0 or x + w > self.w or y + h > self.h:
                raise ValueError('region %r outside %dx%d' % (self.region, self.w, self.h))
        self.out.mkdir(parents=True, exist_ok=True)

        def opened():
            self.authorize()
            # lab 4 t86: a native relaunch keeps the old generation as frames.g<N> and starts DisplayHost on a fresh frames/;
            # the take follows the path, so it opens the new files whenever the path names other files than the open ones.
            # Read by pread, never mapped: the app can cut a file it owns, and a mapped page past the new end is SIGBUS
            fds = []
            try:
                for path in (fb_path, hdr_path) if first else (fb_path,):
                    if (fd := FRU.open_guest_file(path)) is None:
                        raise FileNotFoundError(errno.ENOENT, 'missing or refused', str(path))
                    fds.append(fd)
                if os.fstat(fds[0]).st_size < n:
                    raise OSError('display.rgba smaller than %dx%d' % (self.display_w, self.display_h))
            except OSError:
                for fd in fds:
                    os.close(fd)
                raise
            return fds[0], fds[1] if first else None, [(st.st_dev, st.st_ino) for st in map(os.fstat, fds)]

        def replaced(ids):
            try:
                now = [(st.st_dev, st.st_ino) for st in (os.stat(fb_path),) + ((os.stat(hdr_path),) if first else ())]
            except OSError:
                return False   # the new generation is not there yet: keep the old maps until it is
            return now != ids

        try:
            fb, hm, map_ids = opened()
        except FileNotFoundError as error:
            missing = Path(error.filename).name if error.filename else fb_path.name
            raise NoFirstFrame(f'DisplayHost has not published the first frame ({missing} is missing)') from error
        with contextlib.ExitStack() as resources:
            for fd in (fb, hm) if hm is not None else (fb,):
                resources.callback(os.close, fd)
            # Stop can arrive after dispatch but before capture starts. A take owns
            # its output directory; never discard its already-requested cancellation.
            if self.raw:
                self._raw = open(self.out / 'frames.raw', 'wb')
                self._raw_lock = threading.Lock()
            else:
                (self.out / 'frames').mkdir(exist_ok=True)
            threads = [threading.Thread(target=self._writer, daemon=True) for _ in range(self.writers)]
            for t in threads:
                t.start()
            resources.pop_all()
        switches = []
        t0 = time.monotonic()
        if self.ts_n > 1 and self.ts_epoch is None and hm is not None:
            # no epoch on record: P = E + (H - E) / N  =>  E = (N P - H) / (N - 1), from the newest present (its copy lag, a few
            # ms of host time, shifts E by lag * N / (N - 1): inside one frame)
            p_ns = (_header(hm) or [0] * 5)[4]
            h_ns = time.clock_gettime_ns(time.CLOCK_MONOTONIC)
            if p_ns:
                self.ts_epoch = (self.ts_n * p_ns - h_ns) // (self.ts_n - 1)
                self.ts_epoch_estimated = True
        self.started_ns = self.dev_ns(time.clock_gettime_ns(time.CLOCK_MONOTONIC))
        self.compose_start = read_composed(hdr_path)
        live = self.live = Live(self.control_out, self.seconds, self.ts_n, self.progress)
        waiting_since = self.started_ns
        last_count, last_raw, base_count = None, None, None
        missed = torn = restarts = polls = 0
        seen_counts = 0
        tcheck = 0.0
        stop_file = self.control_out / 'stop'
        try:
            while not self.stop:
                now = time.monotonic()
                if not self.motion_seen:   # --start-on-motion: the clock has not started; give up after --motion-timeout (app time)
                    if now - t0 >= self.motion_timeout * self.ts_n:
                        self.motion_wait_ms = round(self.motion_timeout * 1000.0, 3)
                        break
                elif now - t0 >= min(self.seconds * self.ts_n, MAX_SECONDS):   # --seconds: app time
                    break
                if len(self.rows) >= self.max_frames:   # the files the take was given room for
                    self.err = f'stopped at {self.max_frames:d} frames, the most this take has room for'
                    break
                if now - tcheck > 0.1:
                    self.authorize()
                    tcheck = now
                    dev_now = self.dev_ns(time.clock_gettime_ns(time.CLOCK_MONOTONIC))
                    live.update('recording' if self.motion_seen else 'waiting-for-motion', len(self.rows),
                                presented=None if last_count is None or base_count is None else last_count - base_count + 1,
                                missed=missed if hm is not None else None,
                                age_ns=(dev_now - self.rows[-1]['present_ns']) if self.rows else None,
                                elapsed_s=(dev_now - self.started_ns) / 1e9 if self.motion_seen else 0.0)
                    if stop_file.exists():
                        break
                    if check_session_end(self, now):
                        break
                    if self.written_bytes > self.max_mb * 1e6:
                        self.err = f'stopped at --max-mb {self.max_mb:d}'
                        break
                    if replaced(map_ids):
                        hdr_new = read_header(hdr_path) if first else None
                        if first and (not hdr_new or (hdr_new['width'], hdr_new['height']) != (self.display_w, self.display_h)):
                            continue   # not written yet (or another size: keep polling the old one until it is valid)
                        try:
                            nfb, nhm, nids = opened()
                        except (OSError, ValueError):
                            continue
                        for fd in (fb, hm) if hm is not None else (fb,):
                            os.close(fd)
                        fb, hm, map_ids = nfb, nhm, nids
                        restarts += 1
                        last_count = None   # the new DisplayHost counts from 1 again
                        switches.append({'at_frame': len(self.rows), 'host_s': round(now - t0, 3)})
                polls += 1
                if hm is not None:
                    h = _header(hm)
                    if h is None or h[2] & 1 or h[3] == last_count:
                        time.sleep(0.0004)
                        continue
                    s1, c = h[2], h[3]
                    if (h[7], h[8]) != (self.display_w, self.display_h) and (h[7], h[8]) in self.two:   # the other screen of a phone that folds
                        if not self._fold_to(h[7], h[8]):
                            self.err = FOLDED
                            break
                        n = self.display_w * self.display_h * 4
                        continue
                    data = os.pread(fb, n, 0)
                    h = _header(hm)
                    if len(data) < n or h is None or h[2] != s1:   # torn (a present landed during the copy) or a file was cut
                        torn += 1
                        continue
                    seen_ns = self.dev_ns(time.clock_gettime_ns(time.CLOCK_MONOTONIC))
                    if last_count is not None:
                        if c < last_count:   # DisplayHost started again (relaunch): a new count sequence
                            restarts += 1
                        elif c - last_count > 1:
                            missed += c - last_count - 1
                    if base_count is None:
                        base_count = c
                    last_count = c
                    seen_counts += 1
                    row = {'count': c, 'present_ns': h[4], 'render_media': round(h[5], 6), 'present_media': round(h[6], 6),
                           'lag_ms': round((seen_ns - h[4]) / 1e6, 3)}
                else:
                    data = os.pread(fb, n, 0)
                    if data == last_raw or len(data) < n:
                        time.sleep(0.0008)
                        continue
                    last_raw = data
                    row = {'present_ns': self.dev_ns(time.clock_gettime_ns(time.CLOCK_MONOTONIC))}
                if self.interval_ns and self.last_kept_ns is not None and row['present_ns'] - self.last_kept_ns < self.interval_ns:
                    self.capped += 1   # --fps / --every: this present is inside the interval of the last kept frame (app time)
                    continue
                # One take has fixed dimensions. Refuse a runtime rotation rather than writing malformed frames or silently
                # changing the meaning of a region. The next take reads the new scene orientation.
                if orientation_at(self.fr) != self.orientation and not (self.two and hm is not None and self._folds_next(hm, c)):
                    self.err = 'interface orientation changed; start a new recording'
                    break
                self.last_kept_ns = row['present_ns']
                data = upright(data, self.display_w, self.display_h, self.orientation)
                if self.canvas:
                    data = on_canvas(data, *self._shown(), self.canvas)
                reserved = self._reserve_frame(data)
                if reserved is None:
                    self.err = f'stopped at --max-mb {self.max_mb:d}'
                    break
                i = len(self.rows)
                row['i'] = i
                rh = self._region_hash(data)   # the region, or the whole frame
                recent = self.region_hashes[-RECENT:]
                row['content_new'] = rh not in recent   # not one of the last RECENT frames: real new content
                row['flicker'] = len(recent) >= 2 and rh == recent[-2] and rh != recent[-1]   # A B A: two buffers alternating
                self.region_hashes.append(rh)
                self.rows.append(row)
                if self.control_out != self.out and len(self.rows) == 1:
                    (self.control_out / 'capture-ready').touch()
                while True:
                    try:
                        self.q.put((i, data, self.w, self.h, reserved), timeout=0.1)
                        break
                    except queue.Full:
                        self.authorize()
                if not self.motion_seen and i >= 1:
                    # --start-on-motion: frame 0 is the still screen, this is the first new present. The take's clock starts
                    # one display period before it, so the video opens on the still frame and moves at once.
                    self.motion_seen, t0 = True, time.monotonic()
                    self.started_ns = row['present_ns'] - PERIOD_NS
                    self.motion_wait_ms = round((self.started_ns - waiting_since) / 1e6, 3)
        finally:
            self.compose_end = read_composed(hdr_path)
            self.refresh_clock(force=True)
            self.ended_ns = self.dev_ns(time.clock_gettime_ns(time.CLOCK_MONOTONIC))
            for _ in threads:
                self.q.put(None)
            for t in threads:
                t.join()
            if self.canvas and self.widen:
                self._widen()
            if self.raw:
                self._raw.close()
            for fd in (fb, hm) if hm is not None else (fb,):
                os.close(fd)
        end = read_header(hdr_path) if first else None
        self.counts = {'missed': missed, 'torn_retries': torn, 'restarts': restarts, 'polls': polls, 'generation_switches': switches,
                       'first_count': base_count, 'last_count': last_count, 'end_count': end and end['count']}
        summ = self.finish()
        if self.control_out != self.out:
            summ['ended_by'] = ('session-ended' if self.session_ended else 'budget' if self.err else
                                'stop' if self.stop or stop_file.exists() else 'seconds')
        live.close('session-ended' if self.session_ended else 'done', summ['frames'], presented=summ['presented'],
                   missed=summ['missed'], elapsed_s=summ['seconds'], still=summ['still'],
                   **({'session_ended': self.session_ended} if self.session_ended else {}))
        return summ

    def finish(self):
        rows = self.rows
        # lab 4 L4-0231: the timeline starts when the recording starts. Frame 0 is the frame on the screen at that moment; it
        # was presented earlier (lab 3: 62 s earlier on a still screen) and used to be held for that whole real time, so an
        # 18 s take opened with a 62 s still. It now starts at t=0; how long it had been up is pre_roll_ms. Only the newest
        # frame from before the start is kept (it is the one on the screen).
        pre = [r for r in rows if r['present_ns'] < self.started_ns]
        if len(pre) > 1:
            drop = {id(r) for r in pre[:-1]}
            rows = self.rows = [r for r in rows if id(r) not in drop]
        origin = self.started_ns if rows else 0
        pre_roll_ms = round((origin - rows[0]['present_ns']) / 1e6, 3) if rows and rows[0]['present_ns'] < origin else 0.0
        for r in rows:
            r['t_ms'] = round((max(r['present_ns'], origin) - origin) / 1e6, 3)
            for lit in self.screens:
                if r['i'] >= lit['from_frame']:
                    lit.setdefault('t_ms', r['t_ms'])
            if self.ts_n > 1:
                r['wall_ms'] = round(r['t_ms'] * self.ts_n, 3)
            if r['present_ns'] < self.started_ns:
                r['before_start'] = True   # on the screen when the recording began (kept: it is frame 0, at t=0)
        window_ms = round(max(0, self.ended_ns - self.started_ns) / 1e6, 3)
        all_rows = rows
        rows = [r for r in rows if not r.get('before_start')] or rows   # the rates: frames presented while recording
        iv = [b['t_ms'] - a['t_ms'] for a, b in zip(rows, rows[1:])]
        dur_s = (rows[-1]['present_ns'] - rows[0]['present_ns']) / 1e9 if len(rows) > 1 else 0.0
        kept = len(rows)
        c = self.counts
        presented = None
        if self.clock == 'present' and rows and not c['restarts']:
            presented = c['last_count'] - rows[0]['count'] + 1
        # per-second distinct frames (the build stream's measure), by present time
        per_s = {}
        for r in rows:
            k = int((r['present_ns'] - rows[0]['present_ns']) // 1e9)
            per_s[k] = per_s.get(k, 0) + 1
        whole = [v for k, v in sorted(per_s.items()) if k < int(dur_s)]   # complete seconds only
        # jitter: each interval against the nearest whole multiple of the display period (60 Hz): 0 = on the vsync grid
        period = 1000.0 / 60
        jit = [abs(x - max(1, round(x / period)) * period) for x in iv]
        lag = [r['lag_ms'] for r in rows if 'lag_ms' in r and not r.get('before_start')]
        summary = {
            'clock': self.clock, 'width': self.w, 'height': self.h, 'scale': self.scale,
            'orientation': self.orientation, 'display_size': [self.display_w, self.display_h],
            **({'folds': len(self.screens) - 1, 'screens': self.screens} if self.canvas else {}),
            'frames': len(all_rows), 'kept': kept, 'presented': presented, 'missed': c['missed'] if self.clock == 'present' else None,
            'kept_pct': round(100.0 * kept / presented, 2) if presented else None,
            'torn_retries': c['torn_retries'], 'restarts': c['restarts'],
            'seconds': round((self.ended_ns - self.started_ns) / 1e9, 3), 'span_s': round(dur_s, 3),
            'fps': round((kept - 1) / dur_s, 2) if dur_s > 0 else None,
            'fps_per_second': {'min': min(whole) if whole else None, 'p50': sorted(whole)[len(whole) // 2] if whole else None,
                               'max': max(whole) if whole else None, 'seconds': len(whole)},
            'interval_ms': _stats(iv), 'grid_jitter_ms': _stats(jit), 'copy_lag_ms': _stats(lag),
            'error': self.err,
        }
        a, b = getattr(self, 'compose_start', None), getattr(self, 'compose_end', None)
        count = fps = None
        window_ns = self.ended_ns - self.started_ns
        if a and b and not c['restarts'] and b['count'] >= a['count'] and b['ns'] >= a['ns']:
            count = b['count'] - a['count']
            fps = round(count * 1e9 / window_ns, 2) if window_ns > 0 else None
        summary['composed'] = {'frames': count, 'fps': fps,
                               'fps_wall': round(fps / self.ts_n, 2) if fps is not None else None,
                               'start': a, 'end': b, 'window_start_ns': self.started_ns, 'window_end_ns': self.ended_ns,
                               'source': 'display.present+64' if a and b else None}
        kept_window = sum(self.started_ns < r['present_ns'] <= self.ended_ns for r in all_rows)
        summary['kept_in_window'] = kept_window
        summary['capture_fps'] = round(kept_window * 1e9 / window_ns, 2) if window_ns > 0 else None
        summary['capture_fps_wall'] = round(summary['capture_fps'] / self.ts_n, 2) if summary['capture_fps'] is not None else None
        summary['fps_basis'] = 'fps: kept-frame span (legacy); capture_fps and composed.fps: whole recording window'
        # lab 4 L4-0155 (lab 3 v61 ask): which clock the times are on. t_ms, fps, intervals, jitter and the video are app time
        # (the device clock DisplayHost stamps); "seconds" is the recording's length on that clock too. Wall = app x N.
        summary['time_base'] = 'app' if self.ts_n > 1 else 'device=wall'
        if self.ts_n > 1:
            summary['time_scale'] = {'n': self.ts_n, 'epoch_monotonic_ns': self.ts_epoch,
                                     'epoch_estimated': bool(getattr(self, 'ts_epoch_estimated', False)),
                                     'wall': 'wall = app x n (per frame: wall_ms)',
                                     'seconds_wall': round(summary['seconds'] * self.ts_n, 3),
                                     'span_wall_s': round(dur_s * self.ts_n, 3),
                                     'fps_wall': round(summary['fps'] / self.ts_n, 3) if summary['fps'] else None}
        # content: what the frames show, in the region (or the whole frame). A presented frame can repeat an earlier one: a
        # renderer that alternates a drawn and an undrawn buffer presents 60 changed frames a second with ~1 new picture
        # (MEASURED t53, ClassiCube). "new" = equal to none of the last RECENT kept frames; "flicker" = A B A.
        new_n = sum(1 for r in rows[1:] if r.get('content_new'))
        flick = sum(1 for r in rows if r.get('flicker'))
        summary['content'] = {'rect': list(self.region or (0, 0, self.w, self.h)), 'new_frames': new_n,
                              'new_per_s': round(new_n / dur_s, 2) if dur_s > 0 else None,
                              'new_frac': round(new_n / (kept - 1), 3) if kept > 1 else None,
                              'distinct': len(set(self.region_hashes)), 'flicker_frames': flick,
                              'flicker_frac': round(flick / kept, 3) if kept else None}
        summary['region'] = summary['content'] if self.region else None
        # lab 5 r6: did anything move? changed_frames = frames presented after the start; still = none of them, or every
        # frame kept shows the same picture. A still take is kept (still: true); --min-frames 2 or more turns it into the error `still`.
        shown = {self.region_hashes[r['i']] for r in all_rows if r['i'] < len(self.region_hashes)}
        moving = [r for r in all_rows if not r.get('before_start')]
        summary['changed_frames'] = len(moving)
        summary['still'] = not moving or len(shown) <= 1
        summary['first_frame'] = 'the frame on the screen at the start' if all_rows else None
        summary['start'] = {'on_motion': self.start_on_motion, 'motion_seen': self.motion_seen if self.start_on_motion else None,
                            'waited_ms': self.motion_wait_ms, 'motion_timeout_s': self.motion_timeout if self.start_on_motion else None}
        # L3-0357: a live run's compiler counters are independent of FPS or frame content.
        observed = FRU.read_guest_json(self.fr / 'shader-counters.json', 4096)
        if observed is not None:
            summary.update({k: observed.get(k) for k in ('gl_shader_build_failed', 'gl_shader_counter_active',
                                                        'gl_interpreter_forced', 'metal_pipeline_failed', 'metal_shader_build_failed', 'gl_shader_build_count',
                                                        'gl_shader_content_count', 'gl_shader_content_failed',
                                                        'gl_shader_function_count', 'gl_shader_function_failed')})
        summary['pre_roll_ms'] = pre_roll_ms
        # lab 5 r6 (dogfood 1 item 13: "a 10 s recording holds 6.3-7.6 s of footage"): how much of the take shows motion.
        # seconds = the whole take; footage_s = first to last presented frame; the rest is the still screen before and after
        # (--start-on-motion starts the clock at the first new frame instead).
        summary['footage_s'] = round(dur_s, 3)
        summary['still_lead_s'] = round(max(0, (moving[0]['present_ns'] - self.started_ns)) / 1e9, 3) if moving else None
        summary['window_ms'] = window_ms   # t_ms 0 = the recording's start; the take (and the video) last window_ms
        present_ns = sorted(r['present_ns'] for r in all_rows if not r.get('before_start'))
        summary['frame_delivery'] = frame_delivery(present_ns, self.started_ns, self.ended_ns, self.ts_n)
        budget = frame_budget(self.fr, self.started_ns, self.ended_ns, self.ts_n, present_ns=present_ns)
        if budget is not None:
            summary['frame_budget'] = budget
        rows = all_rows
        iv = [b['t_ms'] - a['t_ms'] for a, b in zip(rows, rows[1:])]
        # This initial publication must be safe even if subsequent encoding raises.
        if self.interval_ns:
            summary['fps_cap'] = {'every_ms': round(self.interval_ns / 1e6, 3), 'fps': round(1e9 / self.interval_ns, 3), 'dropped': self.capped}
        if self.session_ended:
            summary['ended_by'] = 'session-ended'
            summary['session_ended'] = self.session_ended
        self.see_conditions()
        summary['conditions'] = self.conditions_seen
        summary = self.redact(summary)
        meta = dict(summary, frames=rows, origin_ns=origin)
        (self.out / 'frames.json').write_text(json.dumps(meta))
        (self.out / 'timestamps.txt').write_text('# timestamp format v2\n' + ''.join('%.3f\n' % r['t_ms'] for r in rows))
        if not self.raw and rows:
            # L4-0231: the last frame stays up until the recording ends, so the video lasts the take (was a median interval)
            last = window_ms - rows[-1]['t_ms'] if window_ms > rows[-1]['t_ms'] else ((iv and sorted(iv)[len(iv) // 2]) or period)
            lines = ['ffconcat version 1.0']
            for r, d in zip(rows, iv + [last]):
                # option framerate 1000: the image demuxer's timebase (1/25 by default quantised and dropped frames, MEASURED)
                lines += ['file frames/%06d.png' % r['i'], 'option framerate 1000', 'duration %.6f' % (d / 1000.0)]
            # the concat demuxer drops the last duration otherwise. L4-0231: the repeat needs its own framerate option too, or
            # it is read at the image demuxer's 25 fps timebase and lands before the last frame's end (MEASURED lab 4: a 3 s
            # still encoded as 0.076 s; a 1 s + 2 s take as 1.0 s)
            lines += ['file frames/%06d.png' % rows[-1]['i'], 'option framerate 1000']
            (self.out / 'frames.ffconcat').write_text('\n'.join(lines) + '\n')
        (self.out / 'summary.json').write_text(json.dumps(summary, indent=1))
        return summary


def ffmpeg():
    p = os.environ.get('FROSTLINE_FFMPEG') or shutil.which('ffmpeg')
    return p if p and os.access(p, os.X_OK) else None


def write_video(argv, out, redact) -> str | None:
    """ffmpeg ARGV (all but its output) into OUT/video.mp4, whole or not at all: None, or why not"""
    part = Path(out) / 'video.writing.mp4'
    try:
        p = subprocess.run(argv + [part.name], cwd=str(out), capture_output=True, text=True, timeout=1800)
        return str(redact(p.stderr))[-300:] if p.returncode else os.replace(part, part.with_name(VIDEO))
    except (OSError, subprocess.TimeoutExpired) as e:
        return str(redact(str(e)))[-300:]
    finally:
        part.unlink(missing_ok=True)


def _sound(out: str | Path, audio_dir: str | Path, t0_ns: int, seconds: float) -> tuple[list[str], list[str], dict[str, Any]]:
    """ffmpeg's arguments for the app's sound beside a video whose t=0 is T0_NS of the device's clock and that lasts SECONDS: (the input,
    the map, what the summary says). The capture's epoch is on the same CLOCK_MONOTONIC (under --time-scale both are app time), so nothing
    is resampled or retimed; only the take's own seconds are copied out of a capture that can be an hour long."""
    try:
        m = FA.meta(audio_dir)
        rate = int(m.get('rate') or 48000)
        off = (int(m['epoch']['monotonic_ns']) - t0_ns) / 1e9   # audio frame 0 at this video time
        cp = FA.copy(audio_dir, Path(out) / TAKE_WAV, max(0, round(-off * rate)), max(0, math.ceil((seconds - max(0.0, off)) * rate)))
    except (LookupError, ValueError, TypeError, OSError) as e:
        return [], [], {'track': None, 'why': 'audio not muxed: %s' % e}
    if not cp['frames']:
        return [], [], {'track': None, 'why': 'the phone kept no sound of this take'}
    late = '[1:a]adelay=%d:all=1[a]' % max(0, round(off * 1000))
    return (['-i', TAKE_WAV], ['-filter_complex', late, '-map', '0:v', '-map', '[a]', '-c:a', 'aac'],
            {'track': 'aac', 'offset_s': round(off, 6), 'wav_s': cp['seconds'], 'clock': 'device CLOCK_MONOTONIC'})


def finish_video(out, redact=lambda value: value, sound: tuple[str | Path, int, float] | None = None):
    """remux VIDEO_UNFINISHED into video.mp4; if that fails it stays and is the take's video. SOUND (the capture's folder, the device time
    of the video's start, seconds) puts the app's sound in; a sound that does not go in never costs the video. Returns the summary's video
    fields."""
    def remux(ain: Collection[str] = (), amap: Collection[str] = ()) -> str | None:
        return write_video([ffmpeg() or 'ffmpeg', '-v', 'error', '-y', '-i', VIDEO_UNFINISHED, *ain, *amap, '-c:v', 'copy'] + MP4_FINAL, out, redact)
    said, why = {}, None
    if sound:
        ain, amap, audio = _sound(out, *sound)
        why = remux(ain, amap) if ain else None
        if why:
            audio = {'track': None, 'why': 'audio not muxed: %s' % why}
        said = {'audio': redact(audio)}
        (Path(out) / TAKE_WAV).unlink(missing_ok=True)
    if not said.get('audio', {}).get('track'):
        why = remux()
    if why is None:
        (Path(out) / VIDEO_UNFINISHED).unlink(missing_ok=True)
        return {'video': str(Path(out) / VIDEO), 'encode_status': 'ok', **said}
    why = 'the MP4 could not be finished; the recording is in %s (%s)' % (VIDEO_UNFINISHED, why)
    return {'video': str(Path(out) / VIDEO_UNFINISHED), 'encode_status': 'unfinished', 'why': why, **said}


def encode(out, scale_to, native, audio_dir=None, redact=lambda value: value):
    """VFR H.264 from frames.ffconcat: one video frame per kept frame at its own time (no grid). Returns a dict for the summary.
    lab 4 L4-0155: with audio_dir (the session's device audio capture, lab 2 C109) the device's mixed output is muxed in as
    a second track, placed by the capture's epoch against the first kept frame's present time: both are the device's
    CLOCK_MONOTONIC (under --time-scale both are app time), so nothing is resampled or retimed."""
    ff = ffmpeg()
    if not ff:
        return {'video': None, 'encode_status': 'unavailable', 'why': 'no ffmpeg on PATH (or FROSTLINE_FFMPEG); frames.ffconcat is ready to encode'}
    concat = 'frames.ffconcat'
    k = max(1, int(scale_to or native) // max(1, native))
    vf = ['-vf', ('scale=iw*%d:ih*%d:flags=neighbor,' % (k, k) if k > 1 else '') + 'pad=ceil(iw/2)*2:ceil(ih/2)*2,' + VIDEO_COLOUR_VF]   # even sides: yuv420p
    audio, ain, amap = None, [], []
    if audio_dir:
        try:
            fj = json.loads((Path(out) / 'frames.json').read_text())
            rows = fj['frames']
            ts = [float(r['t_ms']) for r in rows]
            dur = (fj['window_ms'] if fj.get('window_ms') else ts[-1] + ((ts[-1] - ts[-2]) if len(ts) > 1 else 16.667)) / 1000.0
            t0 = int(fj.get('origin_ns') or rows[0]['present_ns'])   # L4-0231: the video's t=0 is the recording's start
            ain, amap, audio = _sound(out, audio_dir, t0, dur)
        except (LookupError, ValueError, TypeError, OSError) as e:
            audio = {'track': None, 'why': 'audio not muxed: %s' % e}
    # -bf 0: B-frames cut a variable-rate MP4's last hold (3.0 s played as 2.5). -level: x264 reads framerate 1000 as fps, 6.x
    argv = [ff, '-v', 'error', '-y', '-f', 'concat', '-safe', '0', '-i', concat] + ain + vf + amap + [
        '-fps_mode', 'passthrough', '-c:v', 'libx264', '-crf', '12', '-preset', 'medium', '-bf', '0', '-level:v', '5.2', '-pix_fmt', 'yuv420p'] + VIDEO_COLOUR_TAGS + MP4_FINAL
    why = write_video(argv, out, redact)
    if audio_dir:
        (Path(out) / TAKE_WAV).unlink(missing_ok=True)
    res = {'video': str(Path(out) / VIDEO) if why is None else None, 'upscaled': k > 1, 'video_scale': native * k,
           'encode_status': 'complete' if why is None else 'failed', 'why': why}
    if audio_dir:
        res['audio'] = redact(audio)
    return res


def process_identity(pid):
    base = Path('/proc') / str(pid)
    # comm may contain spaces and closing parentheses; field 22 follows the last ).
    ticks = (base / 'stat').read_text().rsplit(')', 1)[1].split()[19]
    uids = next(line.split()[1:] for line in (base / 'status').read_text().splitlines()
                if line.startswith('Uid:'))
    return {'pid': pid, 'start_ticks': ticks, 'uids': [int(x) for x in uids],
            'boot_id': Path('/proc/sys/kernel/random/boot_id').read_text().strip()}


def owner_lease(spec):
    """goru re-review finding 5: `--owner PID:START_TICKS` ties a take to the process that started it (a code-mode run's broker).
    Returns a callable that answers None while that process lives, else a session-end-style reason, so the recorder ends with
    what it has when the run is gone by ANY path (SIGKILL, a crash, a lost reply). Raises ValueError for a malformed or
    already-dead owner. A check that cannot run never ends a take (check_session_end)."""
    try:
        pid_s, ticks = str(spec).split(':')
        pid = int(pid_s)
        assert pid > 1 and ticks.isdigit()
    except (ValueError, AssertionError):
        raise ValueError('--owner is PID:START_TICKS (field 22 of /proc/PID/stat)')

    def alive():
        try:
            return (Path('/proc') / str(pid) / 'stat').read_text().rsplit(')', 1)[1].split()[19] == ticks
        except (FileNotFoundError, ProcessLookupError):   # ESRCH: the process exited between the open and the read of its stat
            return False
        except IndexError:
            return False

    if not alive():
        raise ValueError('--owner %s is not a running process' % spec)

    def gone():
        if alive():
            return None
        return {'state': 'owner-gone', 'reason': 'the run that started this take (pid %d) has ended' % pid,
                'ended_unix': time.time()}
    return gone


def publish_identity(out, session):
    """Only the actual recording worker publishes its process and original take binding."""
    import tempfile
    out = Path(out).resolve()
    st = out.stat()
    import frostline_sessions as SS
    # ino: what a stop knows this process by where /proc hides it (hidepid, a team box: a recorder in its step's own process)
    receipt = dict(process_identity(os.getpid()), ino=SS.pidfs_inode(os.getpid()), version=1, session=session,
                   output=str(out), directory=[st.st_dev, st.st_ino], owner=os.geteuid())
    fd, name = tempfile.mkstemp(prefix='.recorder-identity-', dir=out)
    os.fchmod(fd, 0o640)   # lab 4 t89: readable by the caller that publishes the take (mkstemp makes it 0600); no group write (_receipt)
    try:
        with os.fdopen(fd, 'w') as f:
            json.dump(receipt, f)
            f.flush()
            os.fsync(f.fileno())
        os.link(name, out / 'recorder-identity.json')
        dfd = os.open(out, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(dfd)
        finally:
            os.close(dfd)
    finally:
        Path(name).unlink(missing_ok=True)


def complete_identity(out):
    out = Path(out)
    value = {name: hashlib.sha256((out / name).read_bytes()).hexdigest()
             for name in ('summary.json', 'recorder-identity.json')}
    (out / 'recording-complete.json').write_text(json.dumps(value))


# ------------------------------------------------------------------------------- native scale (lab 2 t130/t131, `--native`)
# DisplayHost (genuine_ca_output.m CV_NATIVE_REC, lab 2 t130) renders every presented frame a second time at the app's scale
# (the same render as `screenshot --native`) while FRAMES/frostline-native-record exists ("<scale> <dir>"), and appends it to
# DIR/native-rec.raw (BGRA, top-down) with one DIR/native-rec.idx line per frame: "<present count> <present_ns> <render_media>
# <render_ms> <write_ms> <ok>". Removing the switch ends the take ("end frames= failed=" + DIR/native-rec.done). DIR must be
# under the state tmp dir (DisplayHost's write boundary); the device's /frames is a ~3 GB tmpfs (240 frames at 3x).
# MEASURED lab 2 t130 (4.37.2 r3 + #678, lab route, ts16): 414 frames at 1206x2622, 0 missed, render p50 0.41 ms, write p50 0.26 ms.
NATIVE_SWITCH, NATIVE_RAW, NATIVE_IDX, NATIVE_DONE = 'frostline-native-record', 'native-rec.raw', 'native-rec.idx', 'native-rec.done'
NATIVE_IDX_MAX = 128 * 2 * MAX_FRAMES   # the index: a line of under 128 bytes for each frame a 120 Hz display presents in a take


class TakeDir:
    """SEC-2525 A1: the native take's folder is below the app's run folder, a guest write root (DisplayHost, which writes it, runs in the
    guest's Landlock domain): the guest can rename it and put a link or a FIFO at any name in it. Every file in it is reached through this
    folder's descriptor, opened below its parent one O_NOFOLLOW step at a time, O_NOFOLLOW|O_NONBLOCK, regular files only."""

    def __init__(self, path: "str | os.PathLike[str]", create: bool = False) -> None:
        self.path, self._fd = Path(path), -1
        if create:
            self._open(create=True)

    def _parent(self) -> int:
        # <write root>/native: the folder holding the take is reached below the write root, so a guest that swaps it is not followed
        return OA.dir_beneath(self.path.parents[1], self.path.parent)

    def _open(self, create: bool = False) -> None:
        parent = self._parent()
        try:
            if create:
                with contextlib.suppress(FileExistsError):
                    os.mkdir(self.path.name, 0o770, dir_fd=parent)
            self._fd = os.open(self.path.name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=parent)
            if create:
                os.fchmod(self._fd, 0o770)
        finally:
            os.close(parent)

    @property
    def fd(self) -> int:
        """the folder's descriptor, opened on first use (a stream can be set up before the take makes the folder)"""
        if self._fd < 0:
            self._open()
        return self._fd

    def osopen(self, name: str, flags: int) -> int:
        fd = os.open(name, flags | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, dir_fd=self.fd)
        if why := FRU._why_fd(fd, os.fstat(self.fd).st_uid):   # a regular file of the folder's owner with one link
            os.close(fd)
            raise OSError(errno.EINVAL, why, str(self.path / name))
        os.set_blocking(fd, True)
        return fd

    def open(self, name: str, mode: str = 'rb') -> "IO[Any]":
        flags = {'rb': os.O_RDONLY, 'r+b': os.O_RDWR}[mode]
        return open(self.path / name, mode, opener=lambda _p, _f: self.osopen(name, flags))

    def lstat(self, name: str) -> "os.stat_result | None":
        try:
            st = os.stat(name, dir_fd=self.fd, follow_symlinks=False)
        except OSError:
            return None
        return st if stat.S_ISREG(st.st_mode) else None

    def exists(self, name: str) -> bool:
        return self.lstat(name) is not None

    def size(self, name: str) -> int:
        st = self.lstat(name)
        if st is None:
            raise FileNotFoundError(errno.ENOENT, 'no regular file', str(self.path / name))
        return st.st_size

    def unlink(self, name: str) -> None:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(name, dir_fd=self.fd)

    def remove(self) -> None:
        """the take's files, then the folder itself (by its parent's descriptor)"""
        for f in (NATIVE_RAW, NATIVE_IDX, NATIVE_DONE):
            with contextlib.suppress(OSError):
                self.unlink(f)
        with contextlib.suppress(OSError):
            parent = self._parent()
            try:
                os.rmdir(self.path.name, dir_fd=parent)
            finally:
                os.close(parent)

    def close(self) -> None:
        if self._fd >= 0:
            os.close(self._fd)
            self._fd = -1


# ------------------------------------------------------------------------------------- a killed native recorder (inbox/tooling/FROM-root-killed-recorder-raw-leak.md)
# The switch above is a FILE; the device writes raw frames for as long as it exists. A recorder killed with kill -9 never removes it, so the
# device went on writing (MEASURED by canon: 3.4 GB in 14 s) until the session ended, in a folder no gc looked at. Tools-only half (the device
# side is unchanged: it stops within a present or two of the file going): (1) a watchdog process of its own session, started with the switch,
# removes the switch the moment the recorder's pid is gone; (2) any later frostline call that looks (record, gc, status) removes a switch whose
# recorder is dead and lists the folder it left; (3) gc removes those folders.
NATIVE_HOST_PREFIX = 'native-rec-'   # STATE/tmp/native-rec-<recorder pid>-<unix time>


def proc_start(pid):
    """the start time (clock ticks since boot) of PID from /proc, None when it is gone: with the pid it names one process, not a reused number"""
    try:
        stat = Path('/proc/%d/stat' % pid).read_text()
        return int(stat[stat.rindex(')') + 2:].split()[19]), stat[stat.rindex(')') + 2:].split()[0]
    except (OSError, ValueError, IndexError):
        return None


def _signals(pid: int) -> bool:
    """is there a process PID? By a signal that is not sent: a /proc that hides other processes (hidepid, as on a team box) hides a
    recorder from its own account too, since the core's steps let nobody read their memory"""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:   # another account's
        pass
    return True


def proc_alive(pid, started=None):
    got = proc_start(pid)
    if got is None:   # gone, or hidden: then nothing says when it started
        return _signals(pid)
    if got[1] in ('Z', 'X'):   # a zombie nobody has waited for
        return False
    return started is None or got[0] == started


def host_recorder_pid(name):
    """the recorder pid in a scratch folder's name (native-rec-PID-TS), or None"""
    parts = str(name).split('-')
    if len(parts) == 4 and parts[0] + '-' + parts[1] == NATIVE_HOST_PREFIX.rstrip('-') and parts[2].isdigit():
        return int(parts[2])
    return None


def switch_host(switch):
    """the scratch folder a switch file points at (as the host sees it), or None"""
    try:
        words = OA.read_beneath(Path(switch).parents[2], switch, 4096).decode(errors='replace').split(None, 1)
        path = words[1].strip()
    except (OSError, IndexError):
        return None
    root = '/Volumes/SystemRoot'
    return Path(path[len(root):] if path.startswith(root) else path)


def reap_switch(frames_dir, own_pid=None):
    """remove FRAMES/frostline-native-record when the recorder it belongs to is dead; return the scratch folder it pointed at, or None. The
    recorder of the switch is the pid in its folder's name: a switch whose folder names no live process is nobody's."""
    switch = Path(frames_dir) / NATIVE_SWITCH
    host = switch_host(switch)
    if host is None:
        return None
    pid = host_recorder_pid(host.name)
    if pid is not None and (pid == own_pid or proc_alive(pid)):
        return None
    try:
        OA.unlink_beneath(switch.parents[2], switch)
    except OSError:
        return None
    return host


def watch_switch(pid, started, frames_dir, host, poll=0.25, limit=None):
    """the watchdog loop: while the recorder PID lives do nothing; when it is gone remove the switch (only if it still points at HOST). Returns
    True when it removed one."""
    t_end = None if limit is None else time.monotonic() + limit
    while proc_alive(pid, started):
        if t_end is not None and time.monotonic() > t_end:
            return False
        time.sleep(poll)
    switch = Path(frames_dir) / NATIVE_SWITCH
    cur = switch_host(switch)
    if cur is not None and Path(cur).resolve() == Path(host).resolve():
        try:
            OA.unlink_beneath(switch.parents[2], switch)
            return True
        except OSError:
            return False
    return False


def spawn_watchdog(pid, frames_dir, host):
    """start the watchdog in a session of its own (it must survive the recorder's process group being killed)"""
    got = proc_start(pid)
    try:
        subprocess.Popen([sys.executable, '-B', os.path.abspath(__file__), '--watch-switch', str(pid), str(got[0] if got else 0),
                          str(frames_dir), str(host)], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         start_new_session=True, close_fds=True)
        return True
    except OSError:
        return False


def native_orphans(tmp_dir, remove=False):
    """the scratch folders of native takes whose recorder is gone: [{path, bytes, age_s}]; with remove, they are removed. TMP_DIR is one
    folder or several"""
    out = []
    for one in ([tmp_dir] if isinstance(tmp_dir, (str, os.PathLike)) else tmp_dir):
        out += _native_orphans_in(one, remove)
    return out


def _native_orphans_in(tmp_dir: "str | os.PathLike[str]", remove: bool) -> "list[dict[str, Any]]":
    """listed, sized and removed through the folder's descriptor, opened from its parent with no link followed: a take folder lives in a
    guest write root, where the guest can put a link at `native` or at any name inside it"""
    out, now = [], time.time()
    try:
        fd = OA.dir_beneath(Path(tmp_dir).parent, tmp_dir)
    except OSError:
        return out
    try:
        for name in sorted(os.listdir(fd)):
            pid = host_recorder_pid(name)
            try:
                st = os.stat(name, dir_fd=fd, follow_symlinks=False)
            except OSError:
                continue
            if pid is None or not stat.S_ISDIR(st.st_mode) or proc_alive(pid):
                continue
            size = 0
            with contextlib.suppress(OSError):
                for _root, _dirs, files, dfd in os.fwalk(name, dir_fd=fd):   # fwalk never follows a link
                    for f in files:
                        with contextlib.suppress(OSError):
                            size += os.stat(f, dir_fd=dfd, follow_symlinks=False).st_size   # apparent size: blocks show late
            rec = {'path': str(Path(tmp_dir) / name), 'bytes': size, 'age_s': round(now - st.st_mtime)}
            if remove:   # rmtree by descriptor removes a link it meets, never follows it
                with contextlib.suppress(OSError):
                    shutil.rmtree(name, dir_fd=fd)
                rec['removed'] = name not in os.listdir(fd)
            out.append(rec)
    finally:
        os.close(fd)
    return out


PACE_FPS = 60.0
PACE_FULL = 0.9   # this share of the frames a 60 fps motion would show counts as every frame
PACE_PAUSE_MS = 100.0   # as capture's pace: a longer gap between two presents is a pause in the motion


def motion_pace(t_ms, ts_n=1, fps=PACE_FPS):
    """lab 5 r9 (DOGFOOD-2 N5: a slow-motion take of a transition kept 4 frames and its summary could not say why): the
    frames a take holds against the frames a FPS motion of the same length would show, on the app clock. t_ms: the present
    times of the frames that changed. Returns presented, expected, the longest hold, and one line an agent can act on: a
    short count is either the app drawing that few frames or a device too slow for it at this time scale, and a take at
    twice the scale tells the two apart."""
    t = sorted(float(x) for x in t_ms)
    slot = 1000.0 / fps
    if len(t) < 2:
        return {'presented': len(t), 'expected': None, 'full': None,
                'line': 'nothing moved while recording' if not t else 'one changed frame: the screen changed once, there is no motion to pace'}
    # a gap longer than PACE_PAUSE_MS is a pause between two motions (a tap highlight, then the push), not a held frame
    gaps = [b - a for a, b in zip(t, t[1:])]
    moving = [g for g in gaps if g <= PACE_PAUSE_MS]
    pauses = [g for g in gaps if g > PACE_PAUSE_MS]
    if not moving:
        return {'presented': len(t), 'expected': None, 'full': None, 'pauses': len(pauses),
                'line': '%d changed frames, each more than %d ms after the last: separate changes, no continuous motion to pace' % (len(t), PACE_PAUSE_MS)}
    span = sum(moving)
    expected = int(round(span / slot)) + 1 + len(pauses)   # each motion starts with a frame of its own
    hold = max(moving)
    late = sum(1 for g in moving if g > 1.5 * slot)
    out = {'presented': len(t), 'expected': expected, 'span_ms': round(span, 1), 'fps': fps,
           'longest_hold_ms': round(hold, 1), 'longest_hold_frames': int(round(hold / slot)),
           'late': late, 'late_share': round(late / float(len(moving)), 3), 'pauses': len(pauses),
           'longest_pause_ms': round(max(pauses), 1) if pauses else None, 'full': len(t) >= PACE_FULL * expected}
    if out['full']:
        out['line'] = '%s: %d presented in %.0f ms of motion, app time (a %g fps motion shows about %d; longest hold %.0f ms%s)' % (
            'every frame' if len(t) >= expected else 'nearly every frame', len(t), span, fps, expected, hold,
            '; %d pause%s between motions, longest %.0f ms' % (len(pauses), '' if len(pauses) == 1 else 's', max(pauses)) if pauses else '')
        return out
    out['suggest_time_scale'] = nxt = max(2, int(ts_n) * 2)
    budget = ('at time scale %d the app has %d x %.1f = %.0f host ms to draw each frame' % (ts_n, ts_n, slot, ts_n * slot)
              if ts_n > 1 else 'this device runs at real time: the app has %.1f ms to draw each frame' % slot)
    # a phone at a time scale cannot be frozen, so its next try is a larger scale; any other phone is stepped
    again = (f'Take it again at time scale {nxt} (frostline up APP --time-scale {nxt}): more frames means the device was too slow at '
             'this scale, the same count means the app draws this few' if ts_n > 1 else
             f'To see every frame, step it: frostline frame freeze, the input, frostline frame step {min(600, max(60, expected))} '
             "--scale native --out DIR. Each frame waits until it is drawn, so one that stays the same is the app's own")
    out['line'] = ('%d frames presented in %.0f ms of motion (app time) where a %g fps motion would show about %d; longest hold %.0f ms '
                   '(%d frames). %s. %s' % (
                       len(t), span, fps, expected, hold, out['longest_hold_frames'], budget[0].upper() + budget[1:], again))
    return out


class NoFirstFrame(RuntimeError):
    """The display did not provide a frame the take could keep."""


class NativeUnsupported(RuntimeError):
    pass


# ----------------------------------------------------------------------------------------- encode as the frames arrive
# DisplayHost (runtime) appends every presented native frame, uncompressed BGRA (1206x2622x4 = 12.6 MB at 3x), to native-rec.raw and
# then one line to native-rec.idx. Nothing used to read that until the take ended: a 60 frames/s take wrote 760 MB/s to a disk folder
# and was converted and encoded afterwards, inside the 60 s `record --stop` wait. FrameStream is the consumer the tools were missing:
# a reader thread follows the idx, a feeder thread preads each frame, hands it to an encoder child (ffmpeg) and PUNCHES A HOLE over the
# bytes it has used (fallocate), so the raw file keeps its size but holds almost no disk and pages not yet written back are dropped:
# the raw file never grows beyond the frames that are waiting. The encoder is a child process (its own CPU, `nice`d), so the app's
# path and DisplayHost's render thread never wait for it. When it cannot keep up the backlog is counted, and past BEHIND_LIMIT frames
# the newest arrivals are skipped (counted, with their app-time range): the disk stays bounded and the result says so with numbers.
# RELEASE_NOTE (MEASURED on a clean lab, 4.37.8.2 + this consumer, Neoverse-N2, 3x Settings scroll): with the consumed bytes punched out of the raw file
# every take stalled: DisplayHost stopped presenting after 94 to 328 frames (5 of 5 takes) and the screen froze until the take ended; with the
# same consumer and no punching, or with --raw, it did not (419 and 373 frames, 0 stalls). fallocate itself took 0.13 s in 145 calls (max 3.8 ms),
# so the cause is on DisplayHost's side of the file. Releasing is therefore opt-in (--release-raw) until lab 3 has looked at it; by default the
# raw file keeps its size and the --max-mb safety stop counts it.
FALLOC_FL_KEEP_SIZE, FALLOC_FL_PUNCH_HOLE = 1, 2
PACE_DELAY_S = 0.12   # fast mode: how long after its present a frame is written to the encoder (keeps the spacing of a burst)
BEHIND_LIMIT = 96   # frames waiting for the encoder before new ones are skipped (96 x 12.6 MB = 1.2 GB of raw at 3x)
FAST_VIDEO = {'codec': 'libx264', 'preset': 'ultrafast', 'crf': 23, 'pix_fmt': 'yuv420p', 'threads': 2}


def punch_hole(fd, offset, length):
    """release the disk behind OFFSET..OFFSET+LENGTH of FD, keeping the file's size; False when the file system cannot"""
    try:
        import ctypes
        libc = ctypes.CDLL(None, use_errno=True)
        libc.fallocate.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_longlong, ctypes.c_longlong]
        return libc.fallocate(fd, FALLOC_FL_PUNCH_HOLE | FALLOC_FL_KEEP_SIZE, offset, length) == 0
    except (OSError, AttributeError, ValueError):
        return False


def encoder_command(mode, w, h, out, ts_n=1, start_number=1):
    """the ffmpeg command line that turns BGRA frames on stdin into VIDEO_UNFINISHED (fast: x264 ultrafast crf 23, one frame at the moment it
    arrives, in app time) or into lossless PNG files (full)"""
    ff = ffmpeg()
    if not ff:
        return None
    head = [ff, '-v', 'error', '-y', '-f', 'rawvideo', '-pix_fmt', 'bgra', '-s', '%dx%d' % (w, h)]
    if mode == 'full':
        return head + ['-i', '-', '-vf', PNG_SRGB_VF, '-fps_mode', 'passthrough', '-compression_level', '1', '-pix_fmt', 'rgb24', '-start_number', str(start_number),
                       str(Path(out) / 'frames' / '%06d.png')]
    v = FAST_VIDEO
    # -framerate 1000: wallclock pts are rounded to the input's time base (default 25 fps = 40 ms), which collapsed 758 frames to 192 packets
    return head + ['-framerate', '1000', '-use_wallclock_as_timestamps', '1', '-i', '-'] + ['-vf', ('setpts=PTS/%d,' % ts_n if ts_n > 1 else '') + 'pad=ceil(iw/2)*2:ceil(ih/2)*2,' + VIDEO_COLOUR_VF] + [
        '-fps_mode', 'vfr', '-c:v', v['codec'], '-preset', v['preset'], '-level:v', '5.2', '-crf', str(v['crf']), '-pix_fmt', v['pix_fmt']] + VIDEO_COLOUR_TAGS + [
        '-x264-params', 'threads=%d:keyint=60' % v['threads']] + MP4_LIVE + ['-f', 'mp4', str(Path(out) / VIDEO_UNFINISHED)]


class FrameStream:
    def __init__(self, host, out, mode, ts_n=1, interval_ns=None, cmd=None, behind_limit=BEHIND_LIMIT, nice=True, pace=None, release=False):
        self.release = release   # punch holes over consumed frames (off by default: see RELEASE_NOTE)
        self.raw_released = bool(release)
        self.pace = pace   # present_ns (device clock) -> host CLOCK_MONOTONIC ns, or None: write each frame when it is read
        self.td = host if isinstance(host, TakeDir) else TakeDir(host)   # SEC-2525 A1: the take folder by descriptor
        self.host, self.out, self.mode, self.ts_n, self.interval_ns = self.td.path, Path(out), mode, ts_n, interval_ns
        self.cmd, self.behind_limit, self.nice = cmd, behind_limit, nice
        self.w = self.h = self.scale = None
        self.all_rows, self.kept_rows, self.pending = [], [], []   # idx rows (tokens): every ok row, the encoded ones, the waiting ones
        self.dropped_fps = self.skipped_behind = self.failed = 0
        self.skipped_range = None   # app-time range [first_ns, last_ns] of the frames skipped because the encoder was behind
        self.behind_max = 0
        self.cv = threading.Condition()
        self.stop_reading = self.reader_done = False
        self.proc = None
        self.encode_cpu_s = 0.0
        self.encoder_rc = None
        self.error = None
        self._last_kept_ns = None
        self._ok_seen = 0
        self.t_first = self.t_last = None
        self._zero, self._lag = None, []   # host ns at which the first frame was with the encoder; per frame: from its present to there

    # ------------------------------------------------------------------ lifecycle
    def start(self, first_bgra=None):
        self.reader = threading.Thread(target=self._read, daemon=True)
        self.feeder = threading.Thread(target=self._feed, daemon=True)
        self._first_bgra = first_bgra
        self.reader.start()
        self.feeder.start()

    def finish(self, drain_s=120.0, tick=None):
        """the take is over: read what DisplayHost wrote, encode what waits (at most DRAIN_S; TICK(frames waiting) every half
        second), close the encoder; True when every frame that was kept is in the file"""
        self.stop_reading = True
        self.reader.join(10)
        deadline = time.monotonic() + drain_s
        with self.cv:
            self.reader_done = True
            self.cv.notify_all()
        while self.feeder.is_alive() and time.monotonic() < deadline:
            self.feeder.join(0.5)
            if tick:
                tick(self.behind_now)
        complete = not self.feeder.is_alive()
        if not complete:
            with self.cv:
                self.not_encoded = len(self.pending)
                self.pending.clear()   # whatever is still waiting is not encoded: said in the result, never silent
                self.cv.notify_all()
            self.feeder.join(30)
        self._close_encoder()
        return complete

    @property
    def behind_now(self):
        with self.cv:
            return len(self.pending)

    # ------------------------------------------------------------------ threads
    def _read(self):
        pos, buf = 0, b''
        while True:
            chunk = b''
            try:
                with self.td.open(NATIVE_IDX) as f:
                    f.seek(pos)
                    chunk = f.read(1 << 20)
            except OSError:
                pass
            pos += len(chunk)
            buf += chunk
            while b'\n' in buf:
                line, buf = buf.split(b'\n', 1)
                self._line(line.decode('ascii', 'replace').split())
            if not chunk:
                if self.stop_reading:
                    return
                time.sleep(0.01)

    def _line(self, t):
        if not t:
            return
        if t[0].startswith('native-rec'):
            hdr = dict(kv.split('=', 1) for kv in t[2:] if '=' in kv)
            try:
                self.w, self.h, self.scale = int(hdr['w']), int(hdr['h']), int(hdr['scale'])
            except (KeyError, ValueError):
                self.error = 'unreadable native-rec header'
            return
        if not t[0].isdigit() or len(t) < 6 or self.w is None:
            return
        if t[5] != '1':
            self.failed += 1
            return
        j, ns = self._ok_seen, int(t[1])
        self._ok_seen += 1
        self.all_rows.append(t)
        if self.interval_ns and self._last_kept_ns is not None and ns - self._last_kept_ns < self.interval_ns:
            self.dropped_fps += 1
            self._release(j)
            return
        with self.cv:
            if len(self.pending) >= self.behind_limit:
                self.skipped_behind += 1
                self.skipped_range = [self.skipped_range[0] if self.skipped_range else ns, ns]
                skip = True
            else:
                skip = False
                self._last_kept_ns = ns
                self.pending.append((j, t))
                self.behind_max = max(self.behind_max, len(self.pending))
                self.cv.notify_all()
        if skip:
            self._release(j)

    def _release(self, j):
        if not self.release:
            return
        fd = getattr(self, '_rawfd', None)
        if fd is None:
            try:
                self._rawfd = fd = self.td.osopen(NATIVE_RAW, os.O_RDWR)
            except OSError:
                self._rawfd = fd = -1
        if fd >= 0 and self.w:
            if not punch_hole(fd, j * self.w * self.h * 4, self.w * self.h * 4):
                self.raw_released = False

    def _spawn(self):
        cmd = self.cmd(self.w, self.h) if callable(self.cmd) else self.cmd
        if not cmd:
            raise OSError('no encoder (ffmpeg is not installed)')
        if self.mode == 'full':
            (self.out / 'frames').mkdir(parents=True, exist_ok=True)
        log = open(self.out / 'encoder.log', 'wb')
        self.proc = subprocess.Popen((['nice', '-n', '10'] if self.nice and shutil.which('nice') else []) + list(cmd), stdin=subprocess.PIPE,
                                     stdout=subprocess.DEVNULL, stderr=log, close_fds=True)
        log.close()

    def _feed(self):
        frame, started = None, False
        while True:
            with self.cv:
                while not self.pending and not self.reader_done:
                    self.cv.wait(0.05)
                if not self.pending:
                    return
                j, row = self.pending.pop(0)
            frame = self.w * self.h * 4
            try:
                if self.proc is None:
                    self._spawn()
                    if self._first_bgra:   # the screen as it was when the take began: video frame 0
                        self.proc.stdin.write(self._first_bgra)
                        self._first_bgra = None
                        self._zero = time.monotonic_ns()
                    self.t_first = time.monotonic()
                fd = getattr(self, '_rawfd', None)
                if fd is None or fd < 0:
                    self._rawfd = fd = self.td.osopen(NATIVE_RAW, os.O_RDWR if self.release else os.O_RDONLY)
                data = os.pread(fd, frame, j * frame)
                if len(data) != frame:
                    self.failed += 1
                    continue
                if self.pace and self.mode == 'fast':
                    # the video takes each frame's time from the moment it is written: write it a fixed delay after it was presented, so
                    # frames read in a burst (the idx is polled every 10 ms) keep their real spacing; a frame already later is written at once
                    due = self.pace(int(row[1]))
                    wait = None if due is None else (due + int(PACE_DELAY_S * 1e9) - time.clock_gettime_ns(time.CLOCK_MONOTONIC)) / 1e9
                    if wait and wait > 0:
                        time.sleep(min(wait, 1.0))
                self.proc.stdin.write(data)
                self.proc.stdin.flush()
                wrote = time.monotonic_ns()
                self._zero = self._zero or wrote
                self._lag.append(int(row[1]) - (wrote - self._zero) // self.ts_n)
                self.kept_rows.append(row)
                self.t_last = time.monotonic()
                if self.release and not punch_hole(fd, j * frame, frame):
                    self.raw_released = False
            except Exception as e:   # noqa: BLE001 - a failing consumer ends itself and says why; the take returns
                self.error = 'the encoder stopped: %s: %s' % (type(e).__name__, e)
                with self.cv:
                    self.pending.clear()
                return

    def video_zero_ns(self) -> int | None:
        """the device time of the live video's t=0. The video has each frame at the moment the encoder read it, so every frame says where
        that was; the middle one is right also when a few were late. None without a frame"""
        return sorted(self._lag)[len(self._lag) // 2] if self._lag else None

    def _close_encoder(self):
        if self.proc is None:
            return
        try:
            self.proc.stdin.close()
        except OSError:
            pass
        try:
            _, status, ru = os.wait4(self.proc.pid, 0)   # the encoder's own CPU: it is not mixed with anything else this process runs
            self.encoder_rc = os.waitstatus_to_exitcode(status)
            self.encode_cpu_s = ru.ru_utime + ru.ru_stime
            self.proc.returncode = self.encoder_rc   # reaped here: Popen must not warn about a child it never waited for
        except ChildProcessError:
            pass
        fd = getattr(self, '_rawfd', None)
        if fd is not None and fd >= 0:
            os.close(fd)
            self._rawfd = -1

    def bytes_out(self):
        """what the take has written so far: the --max-mb safety stop counts this. Raw frames that are not released stay on disk, so
        they are what counts; released, it is the video (or the PNGs at a measured average)"""
        if not self.release:
            try:
                return self.td.size(NATIVE_RAW)
            except OSError:
                return 0
        try:
            if self.mode == 'fast':
                return (self.out / VIDEO_UNFINISHED).stat().st_size
        except OSError:
            return 0
        return int(len(self.kept_rows) * 0.3e6)

    def report(self, raw_path=None):
        n = len(self.kept_rows)
        out = {'mode': self.mode, 'frames_encoded': n, 'frames_capped_by_fps': self.dropped_fps,
               'frames_skipped_encoder_behind': self.skipped_behind, 'frames_behind_at_end': getattr(self, 'not_encoded', 0),
               'behind_max': self.behind_max, 'behind_limit': self.behind_limit,
               'encode_cpu_ms_per_frame': round(self.encode_cpu_s * 1000.0 / n, 1) if n else None,
               'encoder_kept_up': not (self.skipped_behind or getattr(self, 'not_encoded', 0)),
               'raw_released': self.raw_released, 'frames_failed': self.failed}
        if self.skipped_range:
            out['skipped_app_ns'] = self.skipped_range
        if self.mode == 'fast':
            out.update(codec=FAST_VIDEO['codec'], preset=FAST_VIDEO['preset'], crf=FAST_VIDEO['crf'], pix_fmt=FAST_VIDEO['pix_fmt'],
                       video_timing='arrival (frames.json holds each frame\'s exact app time)')
        if self.encoder_rc not in (None, 0):
            out['encoder_exit'] = self.encoder_rc
        if self.error:
            out['error'] = self.error
        if raw_path:
            try:
                out['raw_disk_bytes_at_end'] = os.stat(os.path.basename(raw_path), dir_fd=self.td.fd, follow_symlinks=False).st_blocks * 512
            except OSError:
                pass
        return out


class NativeRecorder(_LiveClock):
    def __init__(self, frames_dir, host_dir, out, seconds, scale=0, raw=False, max_mb=4096, time_scale=None,
                 redact=lambda value: value, first_frame=None, start_on_motion=False, motion_timeout=MOTION_TIMEOUT,
                 progress=None, ended=lambda: None, interval_ms=None, stream=None, watchdog=True, tree_changed=None,
                 authorize=lambda: None, control_out=None, clock: "Callable[[], tuple[str, Any]] | None" = None,
                 conditions: "Callable[[], dict[str, Any] | None] | None" = None):
        self.watchdog, self.conditions = watchdog, conditions
        self.video_zero_ns: int | None = None   # the device time of the finished live video's t=0
        self.interval_ns = int(interval_ms * 1e6) if interval_ms else None
        self.stream_cfg, self.fs = (stream if not raw else None), None   # {'mode': 'fast'|'full', 'cmd': override, 'behind_limit': N}
        self.session_end, self.session_ended, self._end_checked = ended, None, 0.0
        self.fr, self.host, self.out = Path(frames_dir), Path(host_dir), Path(out)
        self._td = None   # SEC-2525 A1: the take folder by descriptor (TakeDir), made by run()
        self.control_out = Path(control_out) if control_out else self.out
        self.seconds, self.scale, self.raw, self.max_mb = min(float(seconds), MAX_SECONDS), int(scale), raw, max_mb
        self.ts_n, self.ts_epoch = (int(time_scale[0]), time_scale[1]) if time_scale else (1, None)
        self.ts_app = time_scale[2] if time_scale and len(time_scale) > 2 else None   # live frame step: a segment's offset
        self.clock_source = clock
        self.refresh_clock(force=True)
        self.redact, self.stop = redact, False
        # lab 5 r6 (plan part C). first_frame: () -> (rgba, w, h, scale), one native render of the screen as it is (the CLI
        # passes `screenshot --native`'s render). DisplayHost records presented frames only, so a take of a still screen
        # had no frame at all and a take that started still opened late; frame 0 is now always there.
        self.first_frame, self.start_on_motion, self.motion_timeout = first_frame, bool(start_on_motion), float(motion_timeout)
        self.progress, self.tree_changed = progress, tree_changed
        self.authorize = authorize
        self.clock_known = self.ts_n <= 1 or self.ts_epoch is not None

    def dev_ns(self):
        self.refresh_clock()
        if self.ts_held is not None:
            return self.ts_held
        return dev_clock_ns(time.clock_gettime_ns(time.CLOCK_MONOTONIC), self.ts_n, self.ts_epoch, self.ts_app)

    def _switch(self, on):
        sw = self.fr / NATIVE_SWITCH
        if not on:
            OA.unlink_beneath(sw.parents[2], sw)
            return
        text = '%d %s\n' % (self.scale, '/Volumes/SystemRoot' + str(self.host.resolve()))
        OA.write_beneath(sw.parents[2], sw, text.encode(), 0o644)

    def _present(self):
        h = read_header(self.fr / 'display.present')
        return (h['count'], h['present_ns']) if h else (None, None)

    def _lit(self) -> tuple[int, int] | None:
        """the size of the screen that is shown"""
        h = read_header(self.fr / 'display.present')
        return (h['width'], h['height']) if h else None

    def _other_screen(self, lit: tuple[int, int] | None) -> bool:
        """Is another screen lit than LIT? DisplayHost ends a take just before it shows the first picture of the other one."""
        until = time.monotonic() + TURN_S * min(self.ts_n, 30)
        while lit and not self.stop:
            if self._lit() not in (lit, None):
                return True
            if time.monotonic() >= until:
                break
            time.sleep(0.01)
        return False

    @property
    def td(self) -> TakeDir:
        if self._td is None:
            self._td = TakeDir(self.host)
        return self._td

    def _idx_frames(self):
        """frame lines DisplayHost has written so far (the header and the end line are not frames)"""
        try:
            with self.td.open(NATIVE_IDX) as f:
                return sum(1 for l in f if l[:1].isdigit())
        except OSError:
            return 0

    @ends_its_progress
    def run(self):
        self._td = TakeDir(self.host, create=True)
        for f in (NATIVE_RAW, NATIVE_IDX, NATIVE_DONE):
            self.td.unlink(f)
        self.out.mkdir(parents=True, exist_ok=True)
        # DisplayHost looks at the switch only when it presents a frame, at most every 100 ms of device time (x N wall under
        # --time-scale): a still screen opens nothing until something moves, and closes nothing until the next frame. The take
        # therefore never waits for DisplayHost to start; at the end it waits briefly for native-rec.done, then reads whatever
        # whole frames the index and the raw file agree on.
        poll = 0.1 * self.ts_n
        live = self.live = Live(self.control_out, self.seconds, self.ts_n, self.progress, self.tree_changed)
        c0, p0 = self._present()
        lit = self._lit()
        self.authorize()
        self._switch(True)   # before the first-frame render: a present that lands meanwhile is recorded
        if self.watchdog:   # the switch must not outlive this process
            spawn_watchdog(os.getpid(), self.fr, self.host)
        self.started_ns = self.dev_ns()
        t_start = time.monotonic()
        first, self.first_note = None, 'no first-frame render available'
        reason = 'seconds'
        wall_seconds = min(self.seconds * self.ts_n, MAX_SECONDS)
        end = None if self.start_on_motion else t_start + wall_seconds
        elapsed_s = 0.0
        self.motion_wait_ms = None
        seen_c, moved = c0, []   # host times at which the present count was seen to have moved
        try:
            if self.first_frame:
                try:
                    first = self.first_frame()
                    self.first_note = 'native render of the screen at the start'
                except Exception as e:   # the take goes on without frame 0; the reason is in the summary
                    self.first_note = 'first-frame render failed: %s' % self.redact(str(e))[:160]
                if first and c0 is not None and self._present()[0] != c0:
                    # the screen was already moving: DisplayHost has those frames, and a render made after them would
                    # show a later picture at t=0
                    first, self.first_note = None, 'not used: the screen was presenting while it was rendered'
            self.authorize()
            if first:
                self._keep_first(first)
            if self.stream_cfg:
                self._start_stream(first)
            if self.control_out != self.out:
                (self.control_out / 'capture-ready').touch()
            while True:
                self.authorize()
                now = time.monotonic()
                n = self._idx_frames()
                if end is None:   # --start-on-motion: the clock starts at the first recorded present
                    if n:
                        end = now + wall_seconds
                        self.motion_wait_ms = round((now - t_start) * 1000.0 / self.ts_n, 3)
                    elif now - t_start >= self.motion_timeout * self.ts_n:
                        reason = 'motion-timeout'
                        break
                if end is not None:
                    elapsed_s = (wall_seconds - max(0.0, end - now)) / self.ts_n
                    if now >= end:
                        break
                if self.stop or (self.control_out / 'stop').exists():
                    reason = 'stop'
                    break
                if check_session_end(self, now):
                    reason = 'session-ended'
                    break
                if self.td.exists(NATIVE_DONE):
                    # DisplayHost ended the take itself, before the first picture of another size (genuine_ca_output.m recordNative), or
                    # somebody took the switch away
                    reason = 'folded' if self._other_screen(lit) else 'cut-short'
                    break
                try:
                    written = self.fs.bytes_out() if self.fs else self.td.size(NATIVE_RAW)
                    if written > self.max_mb * 1e6:
                        reason = 'max_mb'
                        break
                except OSError:
                    pass
                c, p = self._present()
                if c != seen_c:
                    seen_c = c
                    moved.append(now)
                dev_now = self.dev_ns()
                live.update('recording' if end is not None else 'waiting-for-motion', (len(self.fs.kept_rows) if self.fs else n) + (1 if first else 0),
                            behind=self.fs.behind_now if self.fs else None,
                            presented=None if c is None or c0 is None else c - c0,
                            age_ns=(dev_now - p) if p and self.clock_known else None,
                            elapsed_s=elapsed_s)
                time.sleep(0.1)
        finally:
            self._switch(False)
            self.refresh_clock(force=True)
            self.ended_ns = self.dev_ns()
        t1 = time.monotonic() + 2 + 3 * poll
        while not self.td.exists(NATIVE_DONE) and time.monotonic() < t1:
            time.sleep(0.1)
        closed = self.td.exists(NATIVE_DONE)
        c1 = self._present()[0]
        if self.fs:   # the take is over: encode what waits (a backlog is drained, not dropped), then close the encoder
            drained = self.fs.finish(self.stream_cfg.get('drain_s', 120.0), tick=lambda behind: live.update(
                'encoding', len(self.fs.kept_rows) + (1 if first else 0), behind=behind, elapsed_s=elapsed_s))
            self.stream_drained = drained
        try:
            self.unrecorded = 0
            if not self._idx_frames():
                # DisplayHost looks for the switch at a present, at most every 100 ms of device time: a lone frame or two
                # right at the start can pass unrecorded. Presents seen over more than 0.3 device s with nothing recorded
                # mean the kit has no recorder (MEASURED lab 5 r6: a still Wikipedia screen presented 1 frame in a take).
                if self.session_ended and not first:
                    raise SessionEndedEmpty(self.session_ended)
                if c0 is not None and c1 is not None and c1 != c0:
                    if len(moved) > 1 and moved[-1] - moved[0] >= 0.3 * self.ts_n:
                        raise NativeUnsupported('%d frames were presented while recording and DisplayHost recorded none: '
                                                'this kit has no native recorder' % (c1 - c0))
                    self.unrecorded = c1 - c0
                if not first:
                    raise NoFirstFrame('no native frame: nothing was presented during the take and the first frame '
                                       'is missing (%s)' % self.first_note)
            summ = self.convert(first, (c0, p0), streamed=self.fs)
        finally:
            self._cleanup()
        summ['ended_by'] = reason
        if reason in ('folded', 'cut-short'):
            summ.setdefault('error', FOLDED if reason == 'folded' else CUT_SHORT)
        if self.session_ended:
            summ['session_ended'] = self.session_ended
        summ['displayhost_closed'] = closed   # False: the screen was still at the end; the take is cut at the last whole frame
        live.close('session-ended' if self.session_ended else 'done', summ['frames'], presented=summ['presented'],
                   missed=summ['missed'], elapsed_s=summ['seconds'], still=summ['still'],
                   **({'session_ended': self.session_ended} if self.session_ended else {}))
        if live.frame_gap is not None:
            summ['frame_gap'] = live.frame_gap
        (self.out / 'summary.json').write_text(json.dumps(self.redact(summ), indent=1))
        return summ

    def _keep_first(self, first):
        """frame 0 goes to its final place at once: a caller looking at DIR sees a frame from the first second"""
        rgba, w, h = first[0], first[1], first[2]
        if self.raw:
            px = bytearray(rgba)
            px[0::4], px[2::4] = rgba[2::4], rgba[0::4]   # the raw take is BGRA, as DisplayHost writes it
            (self.out / 'frame0.bgra').write_bytes(bytes(px))
        else:
            (self.out / 'frames').mkdir(exist_ok=True)
            (self.out / 'frames' / '000000.png').write_bytes(png(rgba, w, h))

    def _drop_first(self):
        for f in (self.out / 'frame0.bgra', self.out / 'frames' / '000000.png'):
            f.unlink(missing_ok=True)

    def _cleanup(self):
        try:
            self.td.remove()
        except OSError:
            pass

    def _host_ns_of_dev(self, dev_ns):
        """the host CLOCK_MONOTONIC reading of a device-clock time (the inverse of dev_clock_ns); None when the epoch is not known"""
        self.refresh_clock()
        return host_clock_ns(dev_ns, self.ts_n, self.ts_epoch, self.ts_app)

    def _start_stream(self, first):
        cfg = self.stream_cfg
        mode = cfg.get('mode', 'fast')
        k = 1 if first else 0
        cmd = cfg.get('cmd') or (lambda w, h: encoder_command(mode, w, h, self.out, self.ts_n, start_number=k))
        self.fs = FrameStream(self.td, self.out, mode, self.ts_n, self.interval_ns, cmd=cmd,
                              behind_limit=cfg.get('behind_limit', BEHIND_LIMIT), pace=self._host_ns_of_dev, release=bool(cfg.get('release')))
        first_bgra = None
        if first and mode == 'fast':   # the screen as the take began is video frame 0
            rgba = first[0]
            px = bytearray(rgba)
            px[0::4], px[2::4] = rgba[2::4], rgba[0::4]
            first_bgra = bytes(px)
        self.fs.start(first_bgra)

    def convert(self, first=None, present0: tuple[int | None, int | None]=(None, None), streamed: FrameStream | None=None):
        td = self.td
        lines = []
        if td.exists(NATIVE_IDX):
            with td.open(NATIVE_IDX) as f:
                lines = f.read(min(NATIVE_IDX_MAX, os.fstat(f.fileno()).st_size)).decode(errors='replace').splitlines()
        rows = good = []
        sel, n_good_all = [], 0
        raw = NATIVE_RAW   # a name in the take folder (td), never a path: SEC-2525 A1
        if streamed is not None and streamed.w:   # frames were encoded as they arrived: the rows come from the stream
            w, h, sc = streamed.w, streamed.h, streamed.scale
            rows = streamed.all_rows
            good = streamed.kept_rows
            n_good_all = len(streamed.all_rows)
            sel = list(range(len(good)))
            self.cap_dropped = streamed.dropped_fps
            if first and (first[1], first[2]) != (w, h):
                self._drop_first()
                first, self.first_note = None, 'not used: %dx%d, the take is %dx%d' % (first[1], first[2], w, h)
        elif lines and lines[0].startswith('native-rec'):
            hdr = dict(kv.split('=', 1) for kv in lines[0].split()[2:] if '=' in kv)
            w, h, sc = int(hdr['w']), int(hdr['h']), int(hdr['scale'])
            if w <= 0 or h <= 0 or w * h * 4 > FRAME_MAX:
                raise NativeUnsupported(f'the native take names a {w}x{h} frame')
            rows = [l.split() for l in lines[1:] if l and not l.startswith('end') and len(l.split()) >= 6]
            good = [r for r in rows if len(r) >= 6 and r[5] == '1']
            size = td.size(raw) if td.exists(raw) else 0
            if size != w * h * 4 * len(good):
                good = good[:size // (w * h * 4)]   # a take cut by a full disk: keep the whole frames
            self.cap_dropped = 0
            n_good_all = len(good)
            sel = list(range(len(good)))
            if self.interval_ns:   # --fps / --every: keep the first present, then at most one per interval of app time
                sel, last = [], None
                for j, r in enumerate(good):
                    ns = int(r[1])
                    if last is None or ns - last >= self.interval_ns:
                        sel.append(j)
                        last = ns
                self.cap_dropped = len(good) - len(sel)
            if first and (first[1], first[2]) != (w, h):
                self._drop_first()
                first, self.first_note = None, 'not used: %dx%d, the take is %dx%d' % (first[1], first[2], w, h)
        elif first:
            w, h, sc = first[1], first[2], int(first[3] or self.scale or 0)
        else:
            raise NativeUnsupported('no native frame was recorded: nothing was presented while recording (a still screen)')
        frame = w * h * 4
        out = self.out
        capped = bool(self.interval_ns) and len(sel) < len(good)
        if capped:
            good = [good[j] for j in sel]   # the frames kept; `sel` still says where each sits in the raw file
        k = 1 if first else 0
        # the timeline: t=0 is the take's start on the device clock (the still first frame is shown from there); with
        # --start-on-motion it is one display period before the first recorded present. Without a known device clock
        # (a time-scaled session with no epoch on record) it is the first recorded present, as before lab 5 r6.
        ns_first = int(good[0][1]) if good else None
        if self.start_on_motion and ns_first is not None:
            origin = ns_first - PERIOD_NS
        elif self.clock_known:
            origin = min(self.started_ns, ns_first) if ns_first is not None else self.started_ns
        else:
            origin = ns_first
        frames = []
        if first:
            frames.append({'i': 0, 'count': present0[0], 'present_ns': present0[1], 't_ms': 0.0, 'before_start': True,
                           'source': 'native render at the start'})
        for j, x in enumerate(good):
            frames.append({'i': k + j, 'count': int(x[0]), 'present_ns': int(x[1]),
                           't_ms': round(max(0, int(x[1]) - origin) / 1e6, 3),
                           'render_media': float(x[2]), 'render_ms': float(x[3]), 'write_ms': float(x[4])})
        if self.ts_n > 1:
            for r in frames:
                r['wall_ms'] = round(r['t_ms'] * self.ts_n, 3)
        if streamed is not None and streamed.w:
            pass   # the pixels were encoded as the frames arrived (VIDEO_UNFINISHED, or the PNGs)
        elif self.raw:
            f0 = out / 'frame0.bgra'
            if first:   # frame 0, then DisplayHost's frames, in one file
                with open(out / 'frames.raw', 'wb') as dst:
                    dst.write(f0.read_bytes())
                    if td.exists(raw) and good and capped:
                        with td.open(raw) as src:
                            for j in sel:
                                src.seek(j * frame)
                                dst.write(src.read(frame))
                    elif td.exists(raw) and good:
                        with td.open(raw) as src:
                            left = len(good) * frame
                            while left > 0:
                                b = src.read(min(left, 1 << 24))
                                if not b:
                                    break
                                dst.write(b)
                                left -= len(b)
                f0.unlink(missing_ok=True)
            elif td.exists(raw) and capped:
                with td.open(raw) as src, open(out / 'frames.raw', 'wb') as dst:
                    for j in sel:
                        src.seek(j * frame)
                        dst.write(src.read(frame))
            elif td.exists(raw):
                with td.open(raw, 'r+b') as f:
                    f.truncate(len(good) * frame)   # whole frames only (a take cut while DisplayHost was writing)
                    kept = os.fstat(f.fileno())
                    os.replace(raw, out / 'frames.raw', src_dir_fd=td.fd)
                    moved = os.lstat(out / 'frames.raw')
                    if (moved.st_dev, moved.st_ino) != (kept.st_dev, kept.st_ino):   # the guest swapped the name: copy what we opened
                        (out / 'frames.raw').unlink()
                        f.seek(0)
                        with open(out / 'frames.raw', 'xb') as dst:
                            shutil.copyfileobj(f, dst, 1 << 24)
        elif good:
            (out / 'frames').mkdir(exist_ok=True)
            ff = ffmpeg()
            if ff and capped:   # only the kept frames go to ffmpeg, on its stdin
                p = subprocess.Popen([ff, '-v', 'error', '-y', '-f', 'rawvideo', '-pix_fmt', 'bgra', '-s', '%dx%d' % (w, h), '-i', '-',
                                      '-frames:v', str(len(good)), '-start_number', str(k), '-vf', PNG_SRGB_VF, '-compression_level', '1',
                                      '-pix_fmt', 'rgb24', str(out / 'frames' / '%06d.png')], stdin=subprocess.PIPE)
                try:
                    with td.open(raw) as src:
                        for j in sel:
                            src.seek(j * frame)
                            p.stdin.write(src.read(frame))
                except BrokenPipeError:
                    pass
                finally:
                    try:
                        p.stdin.close()
                    except OSError:
                        pass
                if p.wait():
                    raise NativeUnsupported('ffmpeg could not convert the native frames (rc %d)' % p.returncode)
            elif ff:
                with td.open(raw) as src:   # ffmpeg reads the descriptor we opened, never the name
                    rc = subprocess.run([ff, '-v', 'error', '-y', '-f', 'rawvideo', '-pix_fmt', 'bgra', '-s', '%dx%d' % (w, h), '-i',
                                         '/dev/fd/%d' % src.fileno(), '-frames:v', str(len(good)), '-start_number', str(k), '-vf', PNG_SRGB_VF,
                                         '-compression_level', '1', '-pix_fmt', 'rgb24', str(out / 'frames' / '%06d.png')],
                                        stdin=subprocess.DEVNULL, pass_fds=(src.fileno(),)).returncode
                if rc:
                    raise NativeUnsupported('ffmpeg could not convert the native frames (rc %d)' % rc)
            else:
                with td.open(raw) as f:   # read, never mapped: the guest can cut the file meanwhile (a page past the end is SIGBUS)
                    for j in range(len(good)):
                        px = bytearray(os.pread(f.fileno(), frame, (sel[j] if capped else j) * frame))
                        if len(px) < frame:
                            break
                        px[0::4], px[2::4] = px[2::4], px[0::4]   # BGRA -> RGBA
                        (out / 'frames' / ('%06d.png' % (k + j))).write_bytes(png(bytes(px), w, h))
        counts = [int(x[0]) for x in good]
        iv = [b['t_ms'] - a['t_ms'] for a, b in zip(frames, frames[1:])]
        moving_iv = iv[k:]
        period = (sorted(moving_iv)[len(moving_iv) // 2] if moving_iv else 1000.0 / 60)
        last_t = frames[-1]['t_ms'] if frames else 0.0
        if self.clock_known and not (self.start_on_motion and not good):
            window_ms = round(max((self.ended_ns - origin) / 1e6, last_t + period), 3)   # the video lasts the take (L4-0231)
        elif not good:
            window_ms = round((self.motion_timeout if self.start_on_motion else self.seconds) * 1000.0, 3)
        else:
            window_ms = round(last_t + period, 3)
        presented = (counts[-1] - counts[0] + 1) if counts else 0
        rms = sorted(float(x[3]) for x in good) or [0.0]
        wms = sorted(float(x[4]) for x in good) or [0.0]
        span_ms = (frames[-1]['t_ms'] - frames[k]['t_ms']) if len(good) > 1 else 0.0
        summary = {'native': True, 'source': 'DisplayHost native render of every presented frame (CV_NATIVE_REC)',
                   'width': w, 'height': h, 'scale': sc, 'pixel_format': 'bgra' if self.raw else 'png rgb',
                   'frames': len(frames), 'kept': len(frames), 'changed_frames': len(good), 'still': not good,
                   'failed': len(rows) - (n_good_all or len(good)), 'presented': presented,
                   'missed': presented - len(set(counts)), 'clock': 'present',
                   'time_base': 'app' if self.ts_n > 1 else 'device=wall', 'seconds': round(window_ms / 1000.0, 3),
                   'window_ms': window_ms,
                   # fps: the frames presented while it moved (first to last recorded present); capture_fps: over the whole take
                   'fps': round((len(good) - 1) * 1000.0 / span_ms, 2) if span_ms > 0 else None,
                   'capture_fps': round(len(good) * 1000.0 / window_ms, 2) if window_ms else None,
                   'first_frame': self.first_note,
                   'footage_s': round(span_ms / 1000.0, 3),   # first to last recorded present (dogfood 1 item 13)
                   'still_lead_s': round(frames[k]['t_ms'] / 1000.0, 3) if good else None,
                   # frames presented in a burst shorter than DisplayHost's 100 ms look for the recorder (a still take only)
                   'unrecorded_presents': getattr(self, 'unrecorded', 0),
                   'start': {'on_motion': self.start_on_motion, 'motion_seen': bool(good) if self.start_on_motion else None,
                             'waited_ms': self.motion_wait_ms,
                             'motion_timeout_s': self.motion_timeout if self.start_on_motion else None},
                   'render_ms_p50_max': [rms[len(rms) // 2], rms[-1]], 'write_ms_p50_max': [wms[len(wms) // 2], wms[-1]]}
        if self.interval_ns:
            summary['fps_cap'] = {'every_ms': round(self.interval_ns / 1e6, 3), 'fps': round(1e9 / self.interval_ns, 3),
                                  'dropped': getattr(self, 'cap_dropped', 0),
                                  'note': 'DisplayHost still wrote every presented frame raw before this cap dropped the rest'}
        summary['pace'] = motion_pace([r['t_ms'] for r in frames[k:]] if good else [], self.ts_n)
        summary['pace_line'] = summary['pace']['line']   # one line for every route (CLI, background stop, MCP)
        if self.clock_known:
            present_ns = sorted(int(row[1]) for row in good)
            summary['frame_delivery'] = frame_delivery(present_ns, origin, self.ended_ns, self.ts_n)
            budget = frame_budget(self.fr, origin, self.ended_ns, self.ts_n, present_ns=present_ns)
            if budget is not None:
                summary['frame_budget'] = budget
        if self.ts_n > 1:
            summary['time_scale'] = {'n': self.ts_n, 'wall': 'wall = app x n (per frame: wall_ms)',
                                     'epoch_known': self.clock_known}
        self.see_conditions()
        summary['conditions'] = self.conditions_seen
        summary = self.redact(summary)
        (out / 'frames.json').write_text(json.dumps(dict(summary, frames=frames, origin_ns=origin)))
        (out / 'timestamps.txt').write_text('# timestamp format v2\n' + ''.join('%.3f\n' % r['t_ms'] for r in frames))
        if streamed is not None and streamed.w:
            summary['failed'] = streamed.failed
            summary['encode'] = streamed.report(raw)
            summary['pixel_format'] = ('x264 %s crf %d, %s' % (FAST_VIDEO['preset'], FAST_VIDEO['crf'], FAST_VIDEO['pix_fmt'])
                                       if streamed.mode == 'fast' else 'png rgb (lossless, one file per frame)')
            if streamed.mode == 'fast' and (out / VIDEO_UNFINISHED).exists():
                zero = self.video_zero_ns = streamed.video_zero_ns()
                heard = FA.find(self.fr) if zero and self.clock_known else None
                sound = (heard, zero, window_ms / 1e3 - (zero - origin) / 1e9) if heard and zero is not None and origin is not None else None
                summary.update(finish_video(out, self.redact, sound), video_live=True)
            (out / 'frames.json').write_text(json.dumps(dict(self.redact(summary), frames=frames, origin_ns=origin)))
        if frames and not self.raw and not (streamed is not None and streamed.w and streamed.mode == 'fast'):
            lines = ['ffconcat version 1.0']
            for r, d in zip(frames, iv + [max(period, window_ms - last_t)]):
                lines += ['file frames/%06d.png' % r['i'], 'option framerate 1000', 'duration %.6f' % (d / 1000.0)]
            lines += ['file frames/%06d.png' % frames[-1]['i'], 'option framerate 1000']
            (out / 'frames.ffconcat').write_text('\n'.join(lines) + '\n')
        return summary


if __name__ == '__main__' and len(sys.argv) == 6 and sys.argv[1] == '--watch-switch':   # the watchdog (spawn_watchdog)
    try:
        watch_switch(int(sys.argv[2]), int(sys.argv[3]) or None, sys.argv[4], sys.argv[5])
    except Exception:   # noqa: BLE001 - nothing to report to: a watchdog dies quietly
        pass
