"""lab 2 C109: the device's audio capture (DisplayHost's audiohald writes /frames/audio/device.wav + device.json).

device.wav is 16-bit stereo PCM on the device clock: file frame n = device time n / rate after the epoch, which device.json
gives on the device's mach_absolute_time, CLOCK_MONOTONIC and CLOCK_REALTIME. Nothing here resamples or retimes the audio.

- stats(): per-second RMS and peak (dBFS and linear), non-silent seconds, the sidecar's underrun counters.
- copy(): a standalone WAV with a correct header (a session that was killed may leave the header up to 1 s short).
- mux(): a frame capture (frames.raw + frames.json: every distinct frame with its CLOCK_MONOTONIC time, the build stream's
  fcap.py format) + the audio -> an MP4 (H.264 + AAC) whose audio sits at its device time against the frames' times.
Standard library only, ffmpeg for mux (FROSTLINE_FFMPEG, else PATH)."""
import json
import math
import os
import shutil
import struct
import subprocess
from pathlib import Path

HEADER = 44


def find(frames_dir, run_dir=None):
    """the capture directory of a session: the live device's /frames/audio, else the copy `down` left in RUN/audio"""
    for d in ([Path(frames_dir) / 'audio'] if frames_dir else []) + ([Path(run_dir) / 'audio'] if run_dir else []):
        if (d / 'device.wav').is_file():
            return d
    return None


def meta(d):
    try:
        return json.loads((Path(d) / 'device.json').read_text())
    except (OSError, ValueError):
        return {}


def _frames(path, m):
    size = os.path.getsize(path)
    return max(0, (size - HEADER) // 4), m.get('rate', 48000)


def stats(d, window=1.0, silence_dbfs=-60.0):
    """per-window RMS/peak of the mix (both channels); silence = RMS below silence_dbfs"""
    d = Path(d)
    m = meta(d)
    path = d / 'device.wav'
    n, rate = _frames(path, m)
    per = max(1, int(rate * window))
    rows = []
    with open(path, 'rb') as f:
        f.seek(HEADER)
        t = 0
        while True:
            buf = f.read(per * 4)
            if len(buf) < 4:
                break
            k = len(buf) // 2
            v = struct.unpack('<%dh' % k, buf[:k * 2])
            ss = sum(x * x for x in v)
            pk = max(abs(x) for x in v)
            rms = math.sqrt(ss / k) / 32768.0
            peak = pk / 32768.0
            rows.append({'t': round(t, 3), 'rms': round(rms, 5), 'peak': round(peak, 5),
                         'rms_dbfs': round(20 * math.log10(rms), 1) if rms > 0 else None})
            t += window
    loud = [r for r in rows if r['rms_dbfs'] is not None and r['rms_dbfs'] > silence_dbfs]
    return {'path': str(path), 'seconds': round(n / rate, 3), 'rate': rate, 'frames': n,
            'non_silent_windows': len(loud), 'windows': len(rows), 'window_s': window,
            'rms_max': max((r['rms'] for r in rows), default=0), 'peak_max': max((r['peak'] for r in rows), default=0),
            'underruns': m.get('underruns'), 'underrun_frames': m.get('underrun_frames'),
            'dropped_late_frames': m.get('dropped_late_frames'), 'clipped_samples': m.get('clipped_samples'),
            'io_sessions': m.get('io_sessions'), 'epoch': m.get('epoch'), 'per_window': rows}


def copy(d, out):
    """device.wav -> OUT with its header rewritten for the bytes on disk"""
    d = Path(d)
    n, rate = _frames(d / 'device.wav', meta(d))
    with open(d / 'device.wav', 'rb') as src, open(out, 'wb') as dst:
        src.seek(HEADER)
        dst.write(b'RIFF' + struct.pack('<I', 36 + n * 4) + b'WAVEfmt ' + struct.pack('<IHHIIHH', 16, 1, 2, rate, rate * 4, 4, 16)
                  + b'data' + struct.pack('<I', n * 4))
        left = n * 4
        while left > 0:
            b = src.read(min(left, 1 << 20))
            if not b:
                break
            dst.write(b)
            left -= len(b)
    return {'path': str(out), 'frames': n, 'seconds': round(n / rate, 3)}


def ffmpeg():
    p = os.environ.get('FROSTLINE_FFMPEG') or shutil.which('ffmpeg')
    if not p or not os.access(p, os.X_OK):
        raise LookupError('ffmpeg not found (set FROSTLINE_FFMPEG)')
    return p


def mux(d, frames_dir, out, fps=60, w=402, h=874, clock='monotonic_ns', crf=20):
    """frames.raw/frames.json (fcap: 'mono' = CLOCK_MONOTONIC s per distinct frame, 't0_mono') + device.wav -> OUT (MP4).
    The video is sampled onto an fps grid (each slot shows the newest frame at that time); the audio is placed by its epoch on
    the same clock (device CLOCK_MONOTONIC = the host's on the default route), trimmed or delayed, never resampled."""
    d, fd = Path(d), Path(frames_dir)
    m = meta(d)
    fj = json.loads((fd / 'frames.json').read_text())
    rows = fj.get('frames') if isinstance(fj.get('frames'), list) else None
    if rows and 'present_ns' in rows[0]:
        # lab 4 L4-0155: `frostline record` (L4-0152): every kept frame with DisplayHost's present time (device CLOCK_MONOTONIC,
        # app time under --time-scale, the clock device.json's epoch is on); frames.raw, or frames/NNNNNN.png by row 'i'
        times = [r['present_ns'] / 1e9 for r in rows]
        w, h = fj.get('width', w), fj.get('height', h)
        t0 = times[0]
        if not (fd / 'frames.raw').is_file():
            return _mux_pngs(d, fd, rows, times, out, fps, w, h, m, clock, crf)
    else:
        times = fj['mono']
        w, h = fj.get('w', w), fj.get('h', h)
        t0 = fj.get('t0_mono', times[0]) if times else None
    if not times:
        raise ValueError('no frames')
    end = times[-1] + 1.0 / fps
    epoch = m['epoch'][clock] / 1e9
    a_off = epoch - t0          # audio frame 0 at video time a_off
    tmp = d / 'mux.wav'
    copy(d, tmp)
    ff = ffmpeg()
    nslots = int(math.ceil((end - t0) * fps))
    af = ('adelay=%d:all=1' % round(a_off * 1000)) if a_off >= 0 else ('atrim=start=%.6f,asetpts=PTS-STARTPTS' % -a_off)
    cmd = [ff, '-hide_banner', '-loglevel', 'error', '-y', '-f', 'rawvideo', '-pix_fmt', 'rgba', '-s', '%dx%d' % (w, h), '-r', str(fps),
           '-i', '-', '-i', str(tmp), '-filter_complex', '[1:a]%s[a]' % af, '-map', '0:v', '-map', '[a]', '-c:v', 'libx264',
           '-pix_fmt', 'yuv420p', '-crf', str(crf), '-c:a', 'aac', '-b:a', '160k', '-t', '%.3f' % (nslots / fps), str(out)]
    p = subprocess.Popen(cmd, stdin=subprocess.PIPE)
    fb = w * h * 4
    with open(fd / 'frames.raw', 'rb') as raw:
        idx, cur = -1, None
        for slot in range(nslots):
            t = t0 + slot / fps
            while idx + 1 < len(times) and times[idx + 1] <= t:
                idx += 1
                raw.seek(idx * fb)
                cur = raw.read(fb)
            p.stdin.write(cur if cur else bytes(fb))
    p.stdin.close()
    rc = p.wait()
    tmp.unlink()
    return {'ok': rc == 0, 'path': str(out), 'video_s': round(nslots / fps, 3), 'frames': len(times), 'fps_grid': fps,
            'audio_offset_s': round(a_off, 6), 'clock': clock}


def _mux_pngs(d, fd, rows, times, out, fps, w, h, m, clock, crf):
    """lab 4 L4-0155: mux() for a `frostline record` take kept as PNGs: the same fps grid and audio placement as frames.raw,
    each slot decoded from the newest kept frame (PIL)."""
    from PIL import Image
    t0, end = times[0], times[-1] + 1.0 / fps
    epoch = m['epoch'][clock] / 1e9
    a_off = epoch - t0
    tmp = d / 'mux.wav'
    copy(d, tmp)
    nslots = int(math.ceil((end - t0) * fps))
    af = ('adelay=%d:all=1' % round(a_off * 1000)) if a_off >= 0 else ('atrim=start=%.6f,asetpts=PTS-STARTPTS' % -a_off)
    cmd = [ffmpeg(), '-hide_banner', '-loglevel', 'error', '-y', '-f', 'rawvideo', '-pix_fmt', 'rgba', '-s', '%dx%d' % (w, h), '-r', str(fps),
           '-i', '-', '-i', str(tmp), '-filter_complex', '[1:a]%s[a]' % af, '-map', '0:v', '-map', '[a]', '-c:v', 'libx264',
           '-pix_fmt', 'yuv420p', '-crf', str(crf), '-c:a', 'aac', '-b:a', '160k', '-t', '%.3f' % (nslots / fps), str(out)]
    p = subprocess.Popen(cmd, stdin=subprocess.PIPE)
    idx, cur = -1, None
    for slot in range(nslots):
        t = t0 + slot / fps
        j = idx
        while j + 1 < len(times) and times[j + 1] <= t:
            j += 1
        if j != idx:
            idx = j
            cur = Image.open(fd / 'frames' / ('%06d.png' % rows[idx]['i'])).convert('RGBA').tobytes()
        p.stdin.write(cur if cur else bytes(w * h * 4))
    p.stdin.close()
    rc = p.wait()
    tmp.unlink()
    return {'ok': rc == 0, 'path': str(out), 'video_s': round(nslots / fps, 3), 'frames': len(times), 'fps_grid': fps,
            'audio_offset_s': round(a_off, 6), 'clock': clock, 'source': 'frostline record (present record, PNG frames)'}
