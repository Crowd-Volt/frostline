"""The browser app's files (review/canvas: `npm run build` writes dist/), served the same way by live.py and by a review server.

The build's base is /canvas/: its files are /canvas/<name> and /canvas/assets/<hashed name> (immutable). The page itself is
dist/index.html, which each server answers at its own page paths (live.py at /, a review server at /r/<run>/).
"""
from __future__ import annotations

import base64
import functools
import gzip
import hashlib
import mimetypes
import re
from pathlib import Path

PREFIX = '/canvas/'
NOT_BUILT = (b'<!doctype html><meta charset=utf-8><title>Frostline</title><p style="font:15px system-ui;padding:40px">'
             b'The Frostline app is not built here: run <code>npm ci && npm run build</code> in review/canvas.</p>')
_NAME = re.compile(r'(?:assets/)?[A-Za-z0-9][A-Za-z0-9._-]{0,127}')
mimetypes.add_type('font/woff2', '.woff2')
mimetypes.add_type('text/javascript', '.js')


def find(dist: Path, path: str) -> tuple[Path, str, bool] | None:
    """the file a /canvas/ path names, its type, and whether it is immutable (a hashed asset); None for any other path"""
    if not path.startswith(PREFIX):
        return None
    rel = path[len(PREFIX):]
    if not _NAME.fullmatch(rel) or rel == 'index.html':
        return None
    f = dist / rel
    if not f.is_file():
        return None
    return f, mimetypes.guess_type(f.name)[0] or 'application/octet-stream', rel.startswith('assets/')


def body(f: Path, accepts: str | None) -> tuple[bytes, dict[str, str]]:
    """the file as this browser takes it, and the headers that say so: text goes gzipped (the script is a third of its size)"""
    if f.suffix not in ('.js', '.css', '.svg', '.txt') or not re.search(r'(?:^|[\s,])gzip(?:$|[\s,])', accepts or ''):
        return f.read_bytes(), {'Vary': 'Accept-Encoding'}
    return _packed(f, f.stat().st_mtime_ns), {'Content-Encoding': 'gzip', 'Vary': 'Accept-Encoding'}


@functools.lru_cache(maxsize=32)
def _packed(f: Path, _mtime_ns: int) -> bytes:
    return gzip.compress(f.read_bytes(), 9, mtime=0)


_INLINE = re.compile(rb'<script>(.*?)</script>', re.S)


def inline(html: bytes) -> str:
    """the sources a policy's script-src needs for the scripts inside the page itself (review/canvas/src/boot.ts, the opening):
    each by its hash, so nothing else inside a page ever runs. '' for a page with none"""
    return ''.join(" 'sha256-%s'" % base64.b64encode(hashlib.sha256(s).digest()).decode() for s in _INLINE.findall(html))


def page(dist: Path) -> tuple[bytes, bool]:
    """the app's page, and whether it is built"""
    f = dist / 'index.html'
    return (f.read_bytes(), True) if f.is_file() else (NOT_BUILT, False)
