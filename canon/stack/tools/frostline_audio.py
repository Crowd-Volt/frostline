"""lab 2 C109: the device's audio capture (DisplayHost's audiohald writes /frames/audio/device.wav + device.json).

device.wav is 16-bit stereo PCM on the device clock: file frame n = device time n / rate after the epoch, which device.json
gives on the device's mach_absolute_time, CLOCK_MONOTONIC and CLOCK_REALTIME. Nothing here resamples or retimes the audio.

- copy(): a standalone WAV with a correct header (a session that was killed may leave the header up to 1 s short).
`frostline audio` (levels, the copy, the mux with a take's frames) is served by the Go core (service/verbs/observe/media_audio.go);
what is left here is what `record` still reads: the capture's place, its sidecar and the copy. Standard library only."""
import os
import struct
from pathlib import Path

import frostline_runs as FRU  # the device writes /frames/audio: read as guest files (no link, a FIFO never blocks, bounded)

HEADER = 44
MAX_FRAMES = 3600 * 48000   # audiohald stops at LINUX_DISPLAY_AUDIO_CAPTURE_MAX_S, 3600 s by default, of 48 kHz (audio_server.c)


def find(frames_dir, run_dir=None):
    """the capture directory of a session: the live device's /frames/audio, else the copy `down` left in RUN/audio"""
    for d in ([Path(frames_dir) / 'audio'] if frames_dir else []) + ([Path(run_dir) / 'audio'] if run_dir else []):
        if (d / 'device.wav').is_file():
            return d
    return None


def meta(d):
    return FRU.read_guest_json(Path(d) / 'device.json', 64 << 10) or {}


def copy(d, out, first: int = 0, count: int = MAX_FRAMES):
    """device.wav, or COUNT of its frames from FIRST on -> OUT with its header rewritten for the bytes on disk: at most MAX_FRAMES of the
    size it had when opened.
    OSError when it is missing or refused (a link, a FIFO, a hard link): the caller's take then has no audio track"""
    d = Path(d)
    rate = meta(d).get('rate')
    rate = rate if isinstance(rate, int) and 0 < rate < 1 << 30 else 48000
    src = FRU.open_guest_file(d / 'device.wav')
    if src is None:
        raise OSError('device.wav is missing or refused')
    try:
        n = min(MAX_FRAMES, count, max(0, (os.fstat(src).st_size - HEADER) // 4 - first))
        with open(out, 'wb') as dst:
            dst.write(b'RIFF' + struct.pack('<I', 36 + n * 4) + b'WAVEfmt ' + struct.pack('<IHHIIHH', 16, 1, 2, rate, rate * 4, 4, 16)
                      + b'data' + struct.pack('<I', n * 4))
            at, end = HEADER + first * 4, HEADER + (first + n) * 4
            while at < end:
                b = os.pread(src, min(end - at, 1 << 20), at)
                if not b:
                    break
                dst.write(b)
                at += len(b)
    finally:
        os.close(src)
    return {'path': str(out), 'frames': n, 'seconds': round(n / rate, 3)}
