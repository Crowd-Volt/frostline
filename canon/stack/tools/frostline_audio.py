"""lab 2 C109: the device's audio capture (DisplayHost's audiohald writes /frames/audio/device.wav + device.json).

device.wav is 16-bit stereo PCM on the device clock: file frame n = device time n / rate after the epoch, which device.json
gives on the device's mach_absolute_time, CLOCK_MONOTONIC and CLOCK_REALTIME. Nothing here resamples or retimes the audio.

- copy(): a standalone WAV with a correct header (a session that was killed may leave the header up to 1 s short).
`frostline audio` (levels, the copy, the mux with a take's frames) is served by the Go core (service/verbs/observe/media_audio.go);
what is left here is what `record` still reads: the capture's place, its sidecar and the copy. Standard library only."""
import json
import os
import struct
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
