#!/usr/bin/env python3
"""What each of our dylibs (canon/stack/kit/ours.lock.json's "dylibs") is compiled from, as one digest per dylib with the
comments taken out: proof without a lab (and without the SDK, which only a lab has) that a change does or does not change a
dylib the derive spec pins.

  ours_sources.py digest --indium-git REPO   print each dylib's digest for this tree
  ours_sources.py check  --indium-git REPO   each pin and digest match ours-sources.json, or exit 1 saying which and why
  ours_sources.py record --indium-git REPO   write ours-sources.json: the spec's pins were built from these sources

REPO is a git repository holding upstream Indium at the commit ours.lock.json pins (a bare fetch is enough; pr_check's test
tools keep one and give it to canon/stack/tools as FROSTLINE_TEST_INDIUM_GIT).

What counts, as canon/stack/kit/build_ours.py builds each kind: always ours.lock.json (every pinned input: Indium's commit,
the headers, the toolchain); for "indium", runtime/indium-metal's build.sh, FLIndiumMetal.mm, fl_elfcalls.c, its headers and
third_party/, and Indium's src/, include/ and private-include/ with indium-patches/ applied in name order; for "guard",
every file of runtime/ui-runtime-inputs/guards; for "reexport" (a stub ld links from the lock's entry) the lock alone. C, C++
and Objective-C files count with their comments removed and each line's trailing blanks cut, every line kept where it is: a
comment edit gives the same digest; an edit that moves a line does not (__LINE__, assert), nor does any other change. Other
files (shell, assembly) count byte for byte.

So a pull request that changes a pinned dylib's sources fails until it also re-pins that dylib (a lab build), and a re-pin
proved on an older tree fails once the sources it was built from have moved on: the record holds the digest of the sources
the pin was built from, not of whatever the branch has now.

Why (12-13): #2895 edited FLIndiumMetal.mm after #2900's lab proof pinned the Indium dylib, both merged with no conflict,
and main's pin went stale; it took a lab 3 build-stage run (and a .38 red) to learn it. After a lab re-pin (derive_inputs.py
repin), run `record` from the tree that built the pin.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import os
import re
import sys
import tempfile
from pathlib import Path
from types import ModuleType

HERE = Path(__file__).resolve().parent
REPO = HERE.parent.parent.parent
RECORD = "canon/stack/kit/ours-sources.json"
LOCK = "canon/stack/kit/ours.lock.json"
SPEC = "canon/stack/derive-spec/spec.json"
GUARDS = "runtime/ui-runtime-inputs/guards"
LAYER_FILES = ("FLIndiumMetal.mm", "fl_elfcalls.c", "build.sh")
INDIUM_DIRS = (
    "src",
    "include",
    "private-include",
)  # what build.sh compiles and includes from Indium
C_FAMILY = re.compile(r"\.(c|cc|cpp|cxx|h|hh|hpp|hxx|inc|inl|def|m|mm)$")


def _build_ours() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "frostline_build_ours_for_sources", HERE / "build_ours.py"
    )
    assert spec is not None and spec.loader is not None
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


BO = _build_ours()


def strip_comments(data: bytes) -> bytes:
    """DATA (C, C++ or Objective-C) with every comment gone and each line's trailing blanks cut; the newlines stay, so every
    line keeps its number. String and character literals (raw strings too) are kept as they are."""
    s = data.decode("utf-8", "surrogateescape")
    out: list[str] = []
    i, n = 0, len(s)
    while i < n:
        c = s[i]
        if c == "/" and s.startswith("//", i):
            i += 2
            while (
                i < n and s[i] != "\n"
            ):  # a backslash-newline continues the comment; its newline stays
                if s[i] == "\\" and s.startswith("\\\n", i):
                    out.append("\n")
                    i += 2
                    continue
                i += 1
            out.append(" ")
        elif c == "/" and s.startswith("/*", i):
            end = s.find("*/", i + 2)
            end = n if end < 0 else end + 2
            out.append("\n" * s.count("\n", i, end) or " ")
            i = end
        elif c == '"' and i and s[i - 1] == "R" and _raw_prefix(s, i - 1):
            m = re.compile(r'"([^()\\\s]{0,16})\(').match(s, i)
            if not m:
                out.append(c)
                i += 1
                continue
            close = ")" + m.group(1) + '"'
            end = s.find(close, m.end())
            end = n if end < 0 else end + len(close)
            out.append(s[i:end])
            i = end
        elif c == '"' or (c == "'" and not _digit_separator(s, i)):
            j = i + 1
            while j < n and s[j] != c and s[j] != "\n":
                j += 2 if s[j] == "\\" else 1
            end = min(j + 1, n)
            out.append(s[i:end])
            i = end
        else:
            out.append(c)
            i += 1
    text = "".join(out)
    return "\n".join(line.rstrip(" \t\r\f\v") for line in text.split("\n")).encode(
        "utf-8", "surrogateescape"
    )


def _raw_prefix(s: str, r: int) -> bool:
    """S[R] is the R of a raw string prefix (R, LR, uR, UR, u8R), not the end of an identifier"""
    j = r
    while j > 0 and (s[j - 1].isalnum() or s[j - 1] == "_"):
        j -= 1
    return s[j:r] in ("", "L", "u", "U", "u8")


def _digit_separator(s: str, i: int) -> bool:
    """S[I] is a ' inside a number (C++14 1'000), not a character literal"""
    j = i
    while j > 0 and (s[j - 1].isalnum() or s[j - 1] in "_.'"):
        j -= 1
    return j < i and s[j].isdigit()


def normalized(path: str, data: bytes) -> bytes:
    return strip_comments(data) if C_FAMILY.search(path) else data


def layer_files(layer: Path) -> dict[str, bytes]:
    files = {n: BO.read_regular(layer / n) for n in LAYER_FILES}
    files.update(
        {
            n: BO.read_regular(layer / n)
            for n in sorted(os.listdir(layer))
            if n.endswith(".h")
        }
    )
    third = layer / "third_party"
    for root, dirs, names in os.walk(third):
        dirs.sort()
        for name in sorted(names):
            if name.endswith(".md"):
                continue
            p = Path(root) / name
            files[str(p.relative_to(layer))] = BO.read_regular(p)
    return files


def patched_indium(
    indium_git: Path, commit: str, patches: list[tuple[str, bytes]]
) -> dict[str, bytes]:
    """Indium's INDIUM_DIRS at COMMIT with PATCHES applied in order, in an index of our own; path -> bytes"""
    env = BO.git_env()
    with tempfile.TemporaryDirectory(prefix="ours-sources-") as t:
        env["GIT_INDEX_FILE"] = str(Path(t) / "index")
        BO.git(indium_git, "read-tree", commit, env=env)
        for name, data in patches:
            try:
                BO.git(indium_git, "apply", "--cached", "-", data=data, env=env)
            except BO.Refused as e:
                raise BO.Refused(
                    f"indium-patches/{name} does not apply to {commit[:12]} plus the patches before it: {e}"
                ) from None
        rows = BO.git(
            indium_git, "ls-files", "-s", "-z", "--", *INDIUM_DIRS, env=env
        ).split(b"\0")
    files = {}
    for row in filter(None, rows):
        meta, path = row.split(b"\t", 1)
        oid = meta.split()[1].decode()
        files[path.decode()] = BO.git(indium_git, "cat-file", "blob", oid)
    return files


def guard_files(guards: Path) -> dict[str, bytes]:
    files = {}
    for root, dirs, names in os.walk(guards):
        dirs.sort()
        for name in sorted(names):
            p = Path(root) / name
            files[str(p.relative_to(guards))] = BO.read_regular(p)
    return files


_QUOTED_INCLUDE = re.compile(
    rb'^[ \t]*#[ \t]*(?:include|import)[ \t]*"([^"\n]+)"', re.M
)


def repo_inputs(repo: Path = REPO) -> list[str]:
    """-> every file of REPO that `digests` and `check` read, and each file of REPO a C-family one of them includes or imports
    by a quoted name (followed on), as repository paths, sorted: what an export must carry for anyone to build and check our
    dylibs. No Indium checkout is needed: Indium's own files come from upstream, not from this repository.

    Why (12-14): #2895 added runtime/indium-metal/fl_qc_scope.h, FLIndiumMetal.mm includes it, and the export's WHITELIST
    names that folder's files one by one; the export left it out, so the public tree could not build the Indium dylib, and
    no gate noticed until an export ran this module's check."""
    lock = json.loads(BO.read_regular(repo / LOCK))
    paths = {LOCK, RECORD, SPEC}
    for kind in sorted({d["kind"] for d in lock["dylibs"].values()}):
        if kind == "indium":
            layer = "runtime/indium-metal"
            paths.update(f"{layer}/{n}" for n in layer_files(repo / layer))
            folder = lock["indium"]["patches"]
            paths.update(f"{folder}/{n}" for n, _ in BO.series_patches(repo / folder))
        elif kind == "guard":
            paths.update(f"{GUARDS}/{n}" for n in guard_files(repo / GUARDS))
    todo = sorted(paths)
    while todo:
        path = todo.pop()
        if not C_FAMILY.search(path):
            continue
        for m in _QUOTED_INCLUDE.finditer(strip_comments(BO.read_regular(repo / path))):
            name = os.path.normpath(
                os.path.join(os.path.dirname(path), m.group(1).decode())
            )
            if name.startswith("../") or name in paths or not (repo / name).is_file():
                continue  # outside the repository, already seen, or a system or Indium header
            paths.add(name)
            todo.append(name)
    return sorted(paths)


def digests(indium_git: Path, repo: Path = REPO) -> dict[str, str]:
    """-> dylib name -> the digest of what it is built from"""
    lock_bytes = BO.read_regular(repo / LOCK)
    lock = json.loads(lock_bytes)
    shared = {"ours.lock.json": lock_bytes}
    by_kind: dict[str, dict[str, bytes]] = {}
    out = {}
    for name, d in sorted(lock["dylibs"].items()):
        kind = d["kind"]
        if kind not in by_kind:
            parts = dict(shared)
            if kind == "indium":
                parts.update(
                    {
                        f"indium-metal/{n}": b
                        for n, b in layer_files(repo / "runtime/indium-metal").items()
                    }
                )
                patches = BO.series_patches(repo / lock["indium"]["patches"])
                parts.update(
                    {
                        f"indium/{n}": b
                        for n, b in patched_indium(
                            indium_git, lock["indium"]["commit"], patches
                        ).items()
                    }
                )
            elif kind == "guard":
                parts.update(
                    {f"guards/{n}": b for n, b in guard_files(repo / GUARDS).items()}
                )
            elif kind != "reexport":
                raise BO.Refused(
                    f"{LOCK}: {name} is of kind {kind!r}, which ours_sources.py does not know how to read"
                )
            by_kind[kind] = parts
        h = hashlib.sha256(f"{name}\0{json.dumps(d, sort_keys=True)}\n".encode())
        for path in sorted(by_kind[kind]):
            h.update(
                path.encode()
                + b"\0"
                + hashlib.sha256(normalized(path, by_kind[kind][path]))
                .hexdigest()
                .encode()
                + b"\n"
            )
        out[name] = h.hexdigest()
    return out


def pins(repo: Path = REPO) -> dict[str, str]:
    """each dylib's pin: spec.json's `ours` entry that names it ({"build": NAME, "sha256": PIN})"""
    ours = json.loads(BO.read_regular(repo / SPEC))["ours"]
    by_name = {src["build"]: src["sha256"] for src in ours.values() if "build" in src}
    lock = json.loads(BO.read_regular(repo / LOCK))
    return {name: by_name.get(name, "") for name in lock["dylibs"]}


def check(indium_git: Path, repo: Path = REPO) -> list[str]:
    """-> what is wrong, one line per dylib (nothing when the record holds)"""
    rec = json.loads(BO.read_regular(repo / RECORD))
    got, pinned = digests(indium_git, repo), pins(repo)
    problems = []
    for name in sorted(set(got) | set(rec)):
        r = rec.get(name, {})
        if name not in got:
            problems.append(
                f"{RECORD} records {name}, which {LOCK} does not build: drop it (ours_sources.py record)"
            )
        elif r.get("pin") != pinned[name]:
            problems.append(
                f"the derive spec pins {name} {pinned[name][:12]}, {RECORD} records {str(r.get('pin'))[:12]}: after a lab "
                "re-pin, run canon/stack/kit/ours_sources.py record from the tree that built it"
            )
        elif r.get("sources") != got[name]:
            problems.append(
                f"{name}'s sources (comments aside) are {got[name][:12]}, but its pin {pinned[name][:12]} was built from "
                f"{str(r.get('sources'))[:12]}: this change changes the dylib, so the train will stop at the re-pin hook. "
                "Re-pin it on a lab (derive_inputs.py repin --ours-build), then run ours_sources.py record"
            )
    return problems


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("command", choices=("digest", "check", "record"))
    ap.add_argument("--indium-git", type=Path, required=True)
    a = ap.parse_args(argv)
    try:
        if a.command == "digest":
            for name, d in digests(a.indium_git).items():
                print(f"{d}  {name}")
        elif a.command == "check":
            problems = check(a.indium_git)
            for p in problems:
                print("ours_sources: " + p, file=sys.stderr)
            if problems:
                return 1
            print("ours_sources: every pin matches the sources it was built from")
        else:
            pinned = pins()
            rec = {
                n: {"pin": pinned[n], "sources": d}
                for n, d in digests(a.indium_git).items()
            }
            (REPO / RECORD).write_text(json.dumps(rec, indent=1, sort_keys=True) + "\n")
            print(f"ours_sources: recorded {RECORD}")
    except BO.Refused as e:
        print(f"ours_sources: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
