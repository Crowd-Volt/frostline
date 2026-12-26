"""The pictures of each movement, taken out of the recordings that Frostline kept, so that a page can play it step by step.

A tap that was played frame by frame has one picture for each frame of the app's own clock (`present_ns`). The answer says which recording a
movement was read from and when it starts and ends there; this copies the pictures in between beside the other pictures. A recording must
have the sum that the answer has for it. Stdlib only.
"""
from __future__ import annotations

import io
import json
import re
import tarfile
from pathlib import Path

import answer
import png

MOST = 120             # pictures of one movement, each side; a longer one is thinned out evenly
BEFORE_MS, AFTER_MS = 17, 34   # the picture it starts from, and that it stands still at the end


def opened(folder: Path, kept: dict) -> dict[str, bytes] | None:
    """the pictures and the times of one recording that lies beside the answer, by name, or None when it is not there or not the one of the answer's sum"""
    name = kept.get('file')
    if not isinstance(name, str) or not answer.RECORDING.fullmatch(name):
        return None
    path = folder / name
    if path.is_symlink() or not path.is_file() or path.stat().st_size > answer.RECORDING_MAX:
        return None
    data = path.read_bytes()
    if answer.sum_of(data) != str(kept.get('sha256')).removeprefix('sha256:'):
        return None
    out = {}
    try:
        with tarfile.open(fileobj=io.BytesIO(data), mode='r:') as tar:
            for m in tar:
                if m.isreg() and (m.name == 'frames.json' or re.fullmatch(r'frames/\d{6}\.png', m.name)):
                    f = tar.extractfile(m)
                    out[m.name] = f.read() if f else b''
    except tarfile.TarError:
        return None
    return out


def between(files: dict[str, bytes], start: float, end: float) -> list[tuple[float, bytes]]:
    """(ms since the movement's start, picture) for each new picture from just before it starts until it stands still"""
    try:
        rows = json.loads(files['frames.json'])['frames']
        shown = sorted((r['present_ns'] / 1e6, 'frames/%06d.png' % r['i']) for r in rows)
    except (KeyError, TypeError, ValueError):
        return []
    was = [x for x in shown if x[0] < start - BEFORE_MS / 2][-1:]
    now = [x for x in shown if start - BEFORE_MS / 2 <= x[0] <= end + AFTER_MS]
    out: list[tuple[float, bytes]] = []
    for ms, name in was + now:
        data = files.get(name)
        if data and not (out and out[-1][1] == data):
            out.append((0.0 if (ms, name) in was else round(ms - start + BEFORE_MS, 1), data))
    if len(out) > MOST:
        out = [out[round(i * (len(out) - 1) / (MOST - 1))] for i in range(MOST)]
    return out


def add(folder: Path) -> int:
    """fills the empty `frames` of an answer; gives how many pictures it put there"""
    path = folder / 'review.json'
    said = answer.read_json(path)
    count, takes, names = 0, {}, {}
    for m in said.get('motions') or []:
        for side in ('before', 'after'):
            v = m.get(side) if isinstance(m, dict) else None
            if not isinstance(v, dict) or v.get('frames') or not isinstance(v.get('recording'), str):
                continue
            start, end = v.get('starts_ms'), v.get('ends_ms')
            if not isinstance(start, (int, float)) or not isinstance(end, (int, float)) or end <= start:
                continue
            ident = v['recording']
            if ident not in takes:
                kept = next((k for k in (said.get(side) or {}).get('kept') or [] if isinstance(k, dict) and k.get('id') == ident), None)
                takes[ident] = opened(folder, kept) if kept else None
            frames = []
            for ms, data in between(takes[ident] or {}, start, end):
                try:
                    png.size(data)
                except png.Unreadable:
                    continue
                name = names.setdefault(answer.sum_of(data), 'pictures/%s.png' % answer.sum_of(data)[:24])
                if not (folder / name).exists():
                    (folder / 'pictures').mkdir(exist_ok=True)
                    (folder / name).write_bytes(data)
                    count += 1
                frames.append([ms, name])
            v['frames'] = frames
    path.write_text(json.dumps(said, indent=1, ensure_ascii=False) + '\n')
    return count
