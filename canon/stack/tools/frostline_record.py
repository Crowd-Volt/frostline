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
  frames.ffconcat        each frame with its own duration (ffmpeg -f concat -safe 0 -i frames.ffconcat -fps_mode passthrough x.mkv)
  summary.json           composed.frames/fps (all successful renders), capture_fps (kept, whole window), fps (legacy kept span)
                         presented, missed, content stats
                         composed is null on older kits; display.present byte 64 holds its independently sequenced counter
  video.mkv              with --video when ffmpeg is on PATH or FROSTLINE_FFMPEG: VFR H.264, every frame at its own millisecond

Time scale (lab 4 L4-0155): under `frostline up --time-scale N` the times are app time (the device clock DisplayHost stamps),
labelled "time_base": "app"; each frame also has wall_ms = t_ms * N, and summary.time_scale gives fps_wall, span_wall_s and the
epoch. --seconds is app seconds (at most 600 s of wall time). The video plays at app speed (the speed the app meant).

Scale: the device's native pixel scale is the framebuffer's (display.present "scale"; 1 on every kit so far, screen_geometry.h
phase 1). --scale 2|3 on a 1x device upscales (nearest neighbour) the video only, and says so ("upscaled": true); the frames stay
native. Native 2x/3x needs DisplayHost phase 2 (lab 3)."""
import hashlib
import json
import mmap
import os
import queue
import shutil
import signal
import struct
import subprocess
import threading
import time
import zlib
from pathlib import Path

MAGIC = 0x52504c46   # 'FLPR'
HDR = struct.Struct('<IIQQQddIIII')   # magic, version, seq, count, present_ns, render_media, present_media, w, h, scale, reserved
MAX_SECONDS = 600
MAX_FRAMES = 36000
RECENT = 4   # content_new: a frame equal to none of the last RECENT kept frames
QUEUE_FRAMES = 240   # ~340 MB of 402x874 frames waiting for the PNG writers


def png(raw, w, h, level=1):
    row = w * 4
    rows = b''.join(b'\x00' + raw[y * row:(y + 1) * row] for y in range(h))

    def chunk(tag, data):
        return struct.pack('>I', len(data)) + tag + data + struct.pack('>I', zlib.crc32(tag + data) & 0xffffffff)
    return (b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', w, h, 8, 6, 0, 0, 0)) +
            chunk(b'IDAT', zlib.compress(rows, level)) + chunk(b'IEND', b''))


def read_header(path):
    try:
        with open(path, 'rb') as f:
            b = f.read(HDR.size)
        if len(b) < HDR.size:
            return None
        h = dict(zip(('magic', 'version', 'seq', 'count', 'present_ns', 'render_media', 'present_media', 'width', 'height',
                      'scale', 'reserved'), HDR.unpack(b)))
        return h if h['magic'] == MAGIC and h['version'] == 1 else None
    except OSError:
        return None


def orientation_at(frames_dir):
    if os.environ.get('FROSTLINE_INTERFACE_COORDS', '1') == '0':
        return 1
    try:
        value = int((Path(frames_dir) / 'scene-orientation').read_text().split()[0])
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
    try:
        with open(path, 'rb', buffering=0) as f:
            f.seek(64)
            a = f.read(32)
            f.seek(64)
            b = f.read(32)
        if len(a) != 32 or a != b:
            return None
        magic, version, seq, count, ns = struct.unpack('<IIQQQ', a)
        if magic == 0x4f434c46 and version == 1 and not seq & 1:
            return {'count': count, 'ns': ns}
    except OSError:
        pass
    return None


def _stats(xs):
    if not xs:
        return None
    s = sorted(xs)
    q = lambda p: round(s[min(len(s) - 1, int(len(s) * p))], 3)
    m = sum(s) / len(s)
    return {'n': len(s), 'mean': round(m, 3), 'p10': q(.10), 'p50': q(.50), 'p90': q(.90), 'p99': q(.99), 'max': round(s[-1], 3),
            'std': round((sum((x - m) ** 2 for x in s) / len(s)) ** 0.5, 3)}


class Recorder:
    def __init__(self, frames_dir, out, seconds, region=None, raw=False, writers=3, max_frames=MAX_FRAMES, max_mb=4096,
                 log=lambda m: None, size=(402, 874), time_scale=None, redact=lambda value: value):
        self.fr, self.out, self.seconds = Path(frames_dir), Path(out), min(float(seconds), MAX_SECONDS)
        self.region, self.raw, self.writers, self.max_frames, self.max_mb, self.log = region, raw, writers, max_frames, max_mb, log
        self.stop = False
        self.redact = redact
        self.orientation = 1
        self.display_w, self.display_h = size
        self.size = size   # the framebuffer when there is no present record (it names its own)
        self.rows, self.q, self.err = [], queue.Queue(QUEUE_FRAMES), None
        self.written_bytes = 0
        self.region_hashes = []
        # lab 4 L4-0155: under `frostline up --time-scale N` every Darwin process, DisplayHost included, reads device time
        # = E + (host - E) / N, so present_ns is app time and this host process's CLOCK_MONOTONIC is not. Host readings are
        # mapped onto the device clock before they are compared with present times (before_start, lag_ms) or stand in for
        # them (the observed clock). t_ms is app time; wall_ms = t_ms * N.
        self.ts_n, self.ts_epoch = (int(time_scale[0]), time_scale[1]) if time_scale else (1, None)

    def dev_ns(self, host_ns):
        """a host CLOCK_MONOTONIC reading on the device clock (identity without a time scale)"""
        if self.ts_n <= 1:
            return host_ns
        if self.ts_epoch is None:
            return host_ns   # not known yet (estimated from the first present, run())
        return self.ts_epoch + (host_ns - self.ts_epoch) // self.ts_n

    # ---------------------------------------------------------------- writers (zlib releases the GIL: they run beside the poller)
    def _writer(self):
        while True:
            item = self.q.get()
            if item is None:
                return
            i, data = item
            try:
                if self.raw:
                    with self._raw_lock:
                        self._raw.seek(i * len(data))
                        self._raw.write(data)
                    self.written_bytes += len(data)
                else:
                    b = png(data, self.w, self.h)
                    (self.out / 'frames' / ('%06d.png' % i)).write_bytes(b)
                    self.written_bytes += len(b)
            except OSError as e:
                # Redact before repr escapes values or truncation destroys a known secret.
                self.err = self.err or ('%s(%r)' % (type(e).__name__, self.redact(str(e))))[:200]
                self.stop = True

    def _region_hash(self, data):
        x, y, w, h = self.region or (0, 0, self.w, self.h)
        row = self.w * 4
        if x == 0 and w == self.w:
            data = data[y * row:(y + h) * row]
        else:
            data = b''.join(data[yy * row + x * 4:yy * row + (x + w) * 4] for yy in range(y, y + h))
        return hashlib.blake2b(data, digest_size=8).digest()


    def run(self):
        hdr_path, fb_path = self.fr / 'display.present', self.fr / 'display.rgba'
        first = read_header(hdr_path)
        self.clock = 'present' if first else 'observed'
        if first:
            self.w, self.h, self.scale = first['width'], first['height'], first['scale'] or 1
        else:
            (self.w, self.h), self.scale = self.size, 1
        self.display_w, self.display_h = self.w, self.h
        self.orientation = orientation_at(self.fr)
        n = self.w * self.h * 4
        if self.orientation in (3, 4):
            self.w, self.h = self.h, self.w
        if self.region:
            x, y, w, h = self.region
            if x < 0 or y < 0 or w <= 0 or h <= 0 or x + w > self.w or y + h > self.h:
                raise ValueError('region %r outside %dx%d' % (self.region, self.w, self.h))
        self.out.mkdir(parents=True, exist_ok=True)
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
        def mapped():
            # lab 4 t86: a native relaunch keeps the old generation as frames.g<N> and starts DisplayHost on a fresh frames/;
            # the take follows the path, so it maps the new files whenever the path names other files than the maps
            f = open(fb_path, 'rb')
            if os.fstat(f.fileno()).st_size < n:
                f.close()
                raise OSError('display.rgba smaller than %dx%d' % (self.display_w, self.display_h))
            m = mmap.mmap(f.fileno(), n, prot=mmap.PROT_READ)
            g = gm = None
            if first:
                g = open(hdr_path, 'rb')
                gm = mmap.mmap(g.fileno(), HDR.size, prot=mmap.PROT_READ)
            ids = [(st.st_dev, st.st_ino) for st in (os.fstat(f.fileno()),) + ((os.fstat(g.fileno()),) if g else ())]
            return f, m, g, gm, ids

        def replaced(ids):
            try:
                now = [(st.st_dev, st.st_ino) for st in (os.stat(fb_path),) + ((os.stat(hdr_path),) if first else ())]
            except OSError:
                return False   # the new generation is not there yet: keep the old maps until it is
            return now != ids

        fb_f, fb, hf, hm, map_ids = mapped()
        switches = []
        t0 = time.monotonic()
        if self.ts_n > 1 and self.ts_epoch is None and hm is not None:
            # no epoch on record: P = E + (H - E) / N  =>  E = (N P - H) / (N - 1), from the newest present (its copy lag, a few
            # ms of host time, shifts E by lag * N / (N - 1): inside one frame)
            p_ns = struct.unpack_from('<QQQ', hm, 8)[2]
            h_ns = time.clock_gettime_ns(time.CLOCK_MONOTONIC)
            if p_ns:
                self.ts_epoch = (self.ts_n * p_ns - h_ns) // (self.ts_n - 1)
                self.ts_epoch_estimated = True
        self.started_ns = self.dev_ns(time.clock_gettime_ns(time.CLOCK_MONOTONIC))
        self.compose_start = read_composed(hdr_path)
        last_count, last_raw, base_count = None, None, None
        missed = torn = restarts = polls = 0
        seen_counts = 0
        tcheck = 0.0
        stop_file = self.out / 'stop'
        try:
            while not self.stop:
                now = time.monotonic()
                if now - t0 >= min(self.seconds * self.ts_n, MAX_SECONDS) or len(self.rows) >= self.max_frames:   # --seconds: app time
                    break
                if now - tcheck > 0.1:
                    tcheck = now
                    if stop_file.exists():
                        break
                    if self.written_bytes > self.max_mb * 1e6:
                        self.err = 'stopped at --max-mb %d' % self.max_mb
                        break
                    if replaced(map_ids):
                        hdr_new = read_header(hdr_path) if first else None
                        if first and (not hdr_new or (hdr_new['width'], hdr_new['height']) != (self.display_w, self.display_h)):
                            continue   # not written yet (or another size: keep polling the old one until it is valid)
                        try:
                            nf, nm, ng, ngm, nids = mapped()
                        except (OSError, ValueError):
                            continue
                        for x in (fb, fb_f) + ((hm, hf) if hm is not None else ()):
                            x.close()
                        fb_f, fb, hf, hm, map_ids = nf, nm, ng, ngm, nids
                        restarts += 1
                        last_count = None   # the new DisplayHost counts from 1 again
                        switches.append({'at_frame': len(self.rows), 'host_s': round(now - t0, 3)})
                polls += 1
                if hm is not None:
                    s1, c = struct.unpack_from('<QQ', hm, 8)
                    if s1 & 1 or c == last_count:
                        time.sleep(0.0004)
                        continue
                    data = fb[:n]
                    h = HDR.unpack(hm[:HDR.size])
                    if h[2] != s1:   # a present landed during the copy: torn; take the next stable one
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
                    data = fb[:n]
                    if data == last_raw:
                        time.sleep(0.0008)
                        continue
                    last_raw = data
                    row = {'present_ns': self.dev_ns(time.clock_gettime_ns(time.CLOCK_MONOTONIC))}
                # One take has fixed dimensions. Refuse a runtime rotation rather than writing malformed frames or silently
                # changing the meaning of a region. The next take reads the new scene orientation.
                if orientation_at(self.fr) != self.orientation:
                    self.err = 'interface orientation changed; start a new recording'
                    break
                data = upright(data, self.display_w, self.display_h, self.orientation)
                i = len(self.rows)
                row['i'] = i
                rh = self._region_hash(data)   # the region, or the whole frame
                recent = self.region_hashes[-RECENT:]
                row['content_new'] = rh not in recent   # not one of the last RECENT frames: real new content
                row['flicker'] = len(recent) >= 2 and rh == recent[-2] and rh != recent[-1]   # A B A: two buffers alternating
                self.region_hashes.append(rh)
                self.rows.append(row)
                self.q.put((i, data))
        finally:
            self.compose_end = read_composed(hdr_path)
            self.ended_ns = self.dev_ns(time.clock_gettime_ns(time.CLOCK_MONOTONIC))
            for _ in threads:
                self.q.put(None)
            for t in threads:
                t.join()
            if self.raw:
                self._raw.close()
            fb.close()
            fb_f.close()
            if hm is not None:
                hm.close()
                hf.close()
        end = read_header(hdr_path) if first else None
        self.counts = {'missed': missed, 'torn_retries': torn, 'restarts': restarts, 'polls': polls, 'generation_switches': switches,
                       'first_count': base_count, 'last_count': last_count, 'end_count': end and end['count']}
        return self.finish()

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
        # L3-0357: a live run's compiler counters are independent of FPS or frame content.
        try:
            counter = self.fr / 'shader-counters.json'
            if not counter.is_symlink() and counter.stat().st_size <= 4096:
                observed = json.loads(counter.read_text())
                if isinstance(observed, dict):
                    summary.update({k: observed.get(k) for k in ('gl_shader_build_failed', 'gl_shader_counter_active',
                                                                'gl_interpreter_forced', 'metal_pipeline_failed', 'metal_shader_build_failed', 'gl_shader_build_count',
                                                                'gl_shader_content_count', 'gl_shader_content_failed',
                                                                'gl_shader_function_count', 'gl_shader_function_failed')})
        except (OSError, ValueError):
            pass
        summary['pre_roll_ms'] = pre_roll_ms
        summary['window_ms'] = window_ms   # t_ms 0 = the recording's start; the take (and the video) last window_ms
        rows = all_rows
        iv = [b['t_ms'] - a['t_ms'] for a, b in zip(rows, rows[1:])]
        # This initial publication must be safe even if subsequent encoding raises.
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


def encode(out, scale_to, native, audio_dir=None, redact=lambda value: value):
    """VFR H.264 from frames.ffconcat: one video frame per kept frame at its own time (no grid). Returns a dict for the summary.
    lab 4 L4-0155: with audio_dir (the session's device audio capture, lab 2 C109) the device's mixed output is muxed in as
    a second track, placed by the capture's epoch against the first kept frame's present time: both are the device's
    CLOCK_MONOTONIC (under --time-scale both are app time), so nothing is resampled or retimed."""
    ff = ffmpeg()
    if not ff:
        return {'video': None, 'encode_status': 'unavailable', 'why': 'no ffmpeg on PATH (or FROSTLINE_FFMPEG); frames.ffconcat is ready to encode'}
    k = max(1, int(scale_to or native) // max(1, native))
    vf = ['-vf', 'scale=iw*%d:ih*%d:flags=neighbor' % (k, k)] if k > 1 else []
    audio, ain, amap = None, [], []
    if audio_dir:
        try:
            import frostline_audio as FA
            m = FA.meta(audio_dir)
            fj = json.loads((Path(out) / 'frames.json').read_text())
            rows = fj['frames']
            epoch = int(m['epoch']['monotonic_ns'])
            t0 = int(fj.get('origin_ns') or rows[0]['present_ns'])   # L4-0231: the video's t=0 is the recording's start
            ts = [float(r['t_ms']) for r in rows]
            dur = (fj['window_ms'] if fj.get('window_ms') else ts[-1] + ((ts[-1] - ts[-2]) if len(ts) > 1 else 16.667)) / 1000.0
            off = (epoch - t0) / 1e9   # audio frame 0 at this video time
            cp = FA.copy(audio_dir, Path(out) / 'audio.wav')
            af = ('adelay=%d:all=1,' % round(off * 1000)) if off >= 0 else ('atrim=start=%.6f,asetpts=PTS-STARTPTS,' % -off)
            af += 'atrim=end=%.6f' % dur
            ain = ['-i', 'audio.wav']
            amap = ['-filter_complex', '[1:a]%s[a]' % af, '-map', '0:v', '-map', '[a]', '-c:a', 'flac']
            audio = {'track': 'flac', 'offset_s': round(off, 6), 'wav_s': cp.get('seconds'), 'clock': 'device CLOCK_MONOTONIC'}
        except (LookupError, KeyError, IndexError, ValueError, TypeError, OSError) as e:
            audio = {'track': None, 'why': 'audio not muxed: %s' % e}
            ain, amap = [], []
    # Matroska keeps every frame at its millisecond (MEASURED t53: 441/441, 0 ms error); MP4 from the same input lost frames
    argv = [ff, '-v', 'error', '-y', '-f', 'concat', '-safe', '0', '-i', 'frames.ffconcat'] + ain + vf + amap + [
        '-fps_mode', 'passthrough', '-c:v', 'libx264', '-crf', '12', '-preset', 'medium', '-pix_fmt', 'yuv420p', 'video.mkv']
    p = subprocess.run(argv, cwd=str(out), capture_output=True, text=True, timeout=1800)
    try:
        (Path(out) / 'audio.wav').unlink()
    except OSError:
        pass
    res = {'video': str(Path(out) / 'video.mkv') if p.returncode == 0 else None, 'upscaled': k > 1, 'video_scale': native * k,
           'encode_status': 'complete' if p.returncode == 0 else 'failed',
           'why': None if p.returncode == 0 else str(redact(p.stderr))[-300:]}
    if audio_dir:
        res['audio'] = redact(audio)
    return res


class OwnershipError(RuntimeError):
    """No signal or publication is authorized; retain all recovery evidence."""


def process_identity(pid):
    base = Path('/proc') / str(pid)
    # comm may contain spaces and closing parentheses; field 22 follows the last ).
    ticks = (base / 'stat').read_text().rsplit(')', 1)[1].split()[19]
    uids = next(line.split()[1:] for line in (base / 'status').read_text().splitlines()
                if line.startswith('Uid:'))
    return {'pid': pid, 'start_ticks': ticks, 'uids': [int(x) for x in uids],
            'boot_id': Path('/proc/sys/kernel/random/boot_id').read_text().strip()}


def publish_identity(out, session):
    """Only the actual recording worker publishes its process and original take binding."""
    import tempfile
    out = Path(out).resolve()
    st = out.stat()
    receipt = dict(process_identity(os.getpid()), version=1, session=session,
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


def _completed(out):
    # Legacy completed summaries remain readable. New takes need the final
    # commit marker: Recorder.finish's pre-encode summary is only partial.
    if not (out / 'recorder-identity.json').exists():
        return True
    try:
        value = json.loads((out / 'recording-complete.json').read_text())
        return all(value[name] == hashlib.sha256((out / name).read_bytes()).hexdigest()
                   for name in ('summary.json', 'recorder-identity.json'))
    except (OSError, ValueError, KeyError, TypeError):
        return False


def _receipt(out):
    import stat
    fd = os.open(out / 'recorder-identity.json', os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd) as f:
        st = os.fstat(f.fileno())
        if not stat.S_ISREG(st.st_mode) or st.st_uid != os.geteuid() or st.st_mode & 0o022:
            raise OwnershipError('untrusted recording receipt')
        r = json.load(f)
    st = out.stat()
    if not isinstance(r, dict) or not isinstance(r.get('session'), dict):
        raise OwnershipError('invalid recording receipt schema')
    if (r['version'] != 1 or r['output'] != str(out.resolve()) or
            r['directory'] != [st.st_dev, st.st_ino] or r['owner'] != os.geteuid() or
            r['session'] != json.loads((out / 'session.json').read_text()) or
            not r['session'].get('run') or not r['session'].get('session') or
            type(r['pid']) is not int or r['pid'] <= 0):
        raise OwnershipError('recording receipt binding mismatch or incomplete session identity')
    return r


def _owned_pidfd(r):
    """Pin before inspecting proc. Never fall back to numeric kill.

    If the pinned process exits during proc reads, readiness rejects it, even
    if proc has already been reused. Once validated, pidfd_send_signal cannot
    target a later occupant of the numeric PID.
    """
    import select
    fd = os.pidfd_open(r['pid'])
    try:
        actual = process_identity(r['pid'])
        if any(actual[k] != r[k] for k in actual) or any(u != r['owner'] for u in actual['uids']):
            raise OwnershipError('recorder process identity changed')
        if select.select([fd], [], [], 0)[0]:
            raise ProcessLookupError('recorder exited')
        return fd
    except BaseException:
        os.close(fd)
        raise


def stop(out, wait=30.0):
    """Marker completion remains supported for legacy takes; uncertain ownership never signals."""
    out = Path(out).resolve()
    (out / 'stop').write_text('')
    end = time.monotonic() + wait
    while True:
        try:
            r = _receipt(out)
        except (OSError, ValueError, KeyError, TypeError, OwnershipError):
            r = None
        try:
            pid = int((out / 'recorder.pid').read_text())
            alive = Path('/proc/%d' % pid).exists()
        except (OSError, ValueError):
            alive = False
        if r:
            try:
                actual = process_identity(r['pid'])
                alive = all(actual[k] == r[k] for k in actual)
                # A zombie has finished all writes, though its parent has not reaped it.
                alive = alive and (Path('/proc') / str(r['pid']) / 'stat').read_text().rsplit(')', 1)[1].split()[0] != 'Z'
            except (OSError, KeyError):
                alive = False
        if (out / 'summary.json').exists() and not alive and _completed(out):
            return json.loads((out / 'summary.json').read_text())
        if time.monotonic() >= end:
            break
        time.sleep(0.1)
    try:
        r = _receipt(out)
        fd = _owned_pidfd(r)
        try:
            signal.pidfd_send_signal(fd, signal.SIGTERM)
        finally:
            os.close(fd)
    except (OSError, ValueError, KeyError, TypeError, AttributeError, OwnershipError) as e:
        raise OwnershipError('stop timed out; signal refused; retain recording at %s (%s)' % (out, e)) from e
    raise OwnershipError('stop timed out; SIGTERM sent through verified pidfd; retain recording at %s and retry after exit' % out)
