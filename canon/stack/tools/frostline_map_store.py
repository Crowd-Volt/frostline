"""The maps that every phone of this machine starts with: one read-only copy per iOS runtime, `frostline setup --maps`.

Before geod draws the first tile it needs about 46 MB from Apple: the styles, the icons and the list of what is where (its tile group).
On a Mac one simulator keeps them for all its apps. Here every app has a store of its own and takes nothing from another app's, so every
app's first map waited for its own copy (MEASURED: first tiles 8 to 12 s after the start, 1 s with these files there; the tiles kept
before, geod's settings and trustd's list change nothing).

A copy is made on a phone on which no app runs (run.py map_fill), and only files named here are taken: the same for every machine, nothing
that depends on a place somebody looked at (RegionalResources, the tiles), on an account or on this machine. STATE/protected is shown to
every phone and none can write there. A phone gets a link per file, not a copy (run.py map_store_seed), and what Apple changes later goes
into the app's own store as before."""

from __future__ import annotations

import contextlib
import json
import os
import re
import shutil
import stat
import time
from pathlib import Path

FOLDER = "map-store"  # below STATE/protected
LISTS = (
    "ActiveTileGroup.pbd",
    "ResourceManifest.pbd",
    "SearchAttribution.pbd",
)  # small, geod writes them anew: copied
NEEDED = LISTS[:2]
RESOURCES = "Resources"  # what the lists name, never changed in place: linked
NAME = re.compile(r"[A-Za-z0-9_][A-Za-z0-9._@+-]{0,200}")
MOST_FILES, MOST_BYTES = 2000, 256 << 20
DONE = "complete.json"
DAYS = 14  # setup, which every update runs, fetches a copy older than this anew
KEEP = 2  # the copy in use and the one before it: phones that run have links into it


class NotWhole(Exception):
    """what the phone fetched is not a set that a phone can start with"""


def home(protected: str | os.PathLike, runtime: str) -> Path:
    """the folder of the copies for the runtime whose receipt has the sha256 RUNTIME"""
    return Path(protected) / FOLDER / runtime[:16]


def copies(protected: str | os.PathLike, runtime: str) -> list[Path]:
    """the whole copies, the newest first"""
    try:
        names = sorted(os.listdir(home(protected, runtime)), reverse=True)
    except OSError:
        return []
    return [
        home(protected, runtime) / n
        for n in names
        if n.isdigit() and (home(protected, runtime) / n / DONE).is_file()
    ]


def fresh(protected: str | os.PathLike, runtime: str) -> bool:
    """whether the copy for RUNTIME is there and young enough: Apple changes its maps every few weeks, and then an app fetches them itself"""
    kept = current(protected, runtime)
    return kept is not None and time.time() - came(kept) < DAYS * 86400


def current(protected: str | os.PathLike, runtime: str) -> Path | None:
    """the GeoServices folder that phones of RUNTIME start with, or None"""
    found = copies(protected, runtime)
    return found[0] / "GeoServices" if found else None


def drawn_at(kept: Path, scale: str | None) -> bool:
    """whether the copy KEPT has the styles and icons of a screen of SCALE, which their names end in (default-42763@3x.styl). MEASURED: an
    iPad (2x) that started with those of 3x drew its map, went back to the empty grid and fetched its own: it starts without the copy"""
    try:
        return any(f"@{scale}x." in name for name in os.listdir(kept / RESOURCES))
    except OSError:
        return False


def came(kept: Path) -> float:
    """when the copy KEPT (of `current`) came from Apple, by its own text and not by the times of its files, which a backup or a move
    changes"""
    try:
        return float(json.loads((kept.parent / DONE).read_text())["fetched"])
    except (OSError, ValueError, KeyError, TypeError):
        return 0.0


def _take(source: int, name: str, to: Path) -> int:
    """the plain file NAME of the open folder SOURCE as TO, read only"""
    if not NAME.fullmatch(name):
        raise NotWhole(f"a file with a name that Apple does not use: {name[:80]!r}")
    fd = os.open(
        name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, dir_fd=source
    )
    with os.fdopen(fd, "rb") as file:
        st = os.fstat(file.fileno())
        if not stat.S_ISREG(st.st_mode) or not 0 < st.st_size <= MOST_BYTES:
            raise NotWhole(f"{name} is empty or no plain file")
        with open(to, "xb") as out:
            shutil.copyfileobj(file, out)
            os.fchmod(out.fileno(), 0o400)
        os.utime(to, (st.st_mtime, st.st_mtime))
    return st.st_size


def _remove(copy: Path) -> None:
    """a folder that lost its write bit, as after a restore, would keep its 48 MB for good"""
    for folder in (copy, copy / "GeoServices", copy / "GeoServices" / RESOURCES):
        with contextlib.suppress(OSError):
            folder.chmod(0o700)
    shutil.rmtree(copy, ignore_errors=True)


def publish(
    fetched: int, protected: str | os.PathLike, runtime: str
) -> dict[str, object]:
    """FETCHED, the open GeoServices folder that a phone without an app filled, becomes the copy phones of RUNTIME start with. The caller
    is the only one that does (frostline_core's LS_LOCK). -> what it holds"""
    top = home(protected, runtime)
    top.mkdir(mode=0o700, parents=True, exist_ok=True)
    stamp = str(time.time_ns())
    new = top / f".new-{stamp}"
    files = size = 0
    try:
        (new / "GeoServices" / RESOURCES).mkdir(mode=0o700, parents=True)
        for folder, names in (("", LISTS), (RESOURCES, None)):
            source = os.open(
                folder or ".",
                os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW,
                dir_fd=fetched,
            )
            try:
                have = sorted(os.listdir(source))
                for name in names or [n for n in have if not n.startswith(".")]:
                    if name not in have:
                        if name in NEEDED:
                            raise NotWhole(f"{name} did not come")
                        continue
                    size += _take(source, name, new / "GeoServices" / folder / name)
                    files += 1
                    if files > MOST_FILES or size > MOST_BYTES:
                        raise NotWhole("it holds more than Apple's maps ever did")
            finally:
                os.close(source)
        if files <= len(LISTS):
            raise NotWhole("no style and no icon came")
        what: dict[str, object] = {
            "files": files,
            "bytes": size,
            "fetched": round(time.time()),
        }
        (new / DONE).write_text(json.dumps(what) + "\n")
        new.rename(top / stamp)
    except FileNotFoundError as error:
        raise NotWhole(f"nothing came: {error.filename}") from None
    finally:
        shutil.rmtree(new, ignore_errors=True)  # renamed: nothing is there
    kept = {copy.name for copy in copies(protected, runtime)[:KEEP]}
    for name in set(os.listdir(top)) - kept:  # and what a killed setup left
        _remove(top / name)
    return what
