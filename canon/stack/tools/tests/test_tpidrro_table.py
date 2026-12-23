"""The TPIDRRO table the core compiles is what tpidrro_pins.py writes from canon/darling/tpidrro-pins/*.json.

The table lives in the patch series (D227 made it, later patches add a build), so nothing else ties the two together. Here the
series' patches of that file's GENERATED block are applied in order and the result is compared with emit-c's text. A build that
is added must leave the rows of the builds before it as they were: a phone of those builds binds the same places as before."""

import json
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[4]
SERIES = REPO / "canon/darling/series"
PINS = REPO / "canon/darling/tpidrro-pins"
TOOL = REPO / "canon/stack/tools/tpidrro_pins.py"
TABLE = "tpidrro_emulation.c"
BEGIN, END = "// BEGIN GENERATED", "// END GENERATED"


def file_diff(patch: Path) -> str:
    """the part of PATCH that changes the table's file, or ''"""
    parts = re.split(r"(?m)^(?=diff --git )", patch.read_text())
    return next((p for p in parts[1:] if p.splitlines()[0].endswith(TABLE)), "")


def post_image(diff: str) -> list[tuple[int, str]]:
    """(line number, text) of every line the hunks of DIFF leave in the file"""
    out: list[tuple[int, str]] = []
    at = 0
    for line in diff.splitlines():
        hunk = re.match(r"@@ -\d+(?:,\d+)? \+(\d+)", line)
        if hunk:
            at = int(hunk[1])
        elif at and line[:1] in (" ", "+"):
            out.append((at, line[1:]))
            at += 1
    return out


def generated(lines: list[str]) -> list[str]:
    first = next(i for i, t in enumerate(lines) if t.startswith(BEGIN))
    last = next(i for i, t in enumerate(lines) if t.startswith(END))
    return [t for t in lines[first + 1 : last] if t]


def emitted(builds: list[str]) -> list[str]:
    argv = [sys.executable, "-I", str(TOOL), "emit-c"]
    argv += [str(PINS / f"{b}.json") for b in builds]
    r = subprocess.run(argv, capture_output=True, text=True, check=True)
    return [t for t in r.stdout.splitlines() if t]


def steps() -> list[list[str]]:
    """the GENERATED block after each patch of the series that changes it"""
    changes = [d for d in map(file_diff, sorted(SERIES.glob("*.patch"))) if d]
    first = next(
        i
        for i, d in enumerate(changes)
        if any(t.startswith("+" + BEGIN) for t in d.splitlines())
    )
    made = dict(post_image(changes[first]))
    out = []
    with tempfile.TemporaryDirectory(prefix="tpidrro-") as d:
        table = Path(d) / TABLE
        table.write_text(
            "".join(made.get(n, "") + "\n" for n in range(1, max(made) + 1))
        )
        out.append(generated(table.read_text().splitlines()))
        for diff in changes[first + 1 :]:
            if "TPIDRRO_GEN" not in diff:
                continue
            body = re.sub(r"(?m)^(--- a|\+\+\+ b)/.*$", rf"\1/{TABLE}", diff)
            body = body[body.index("--- a/") :]
            subprocess.run(
                ["git", "apply", "-p1", "-"],
                input=body,
                text=True,
                cwd=d,
                check=True,
                capture_output=True,
            )
            out.append(generated(table.read_text().splitlines()))
    return out


class TpidrroTable(unittest.TestCase):
    def setUp(self) -> None:
        if not SERIES.is_dir():
            self.skipTest("canon/darling is not in this copy of the tree")

    def test_the_series_holds_what_the_tool_writes(self) -> None:
        """in the table's own order: a new build goes to the end of it, wherever its name sorts"""
        table = steps()[-1]
        name = '#define TPIDRRO_GEN_BUILDS "'
        builds = next(t for t in table if t.startswith(name))[len(name) : -1].split()
        self.assertEqual(sorted(builds), sorted(p.stem for p in PINS.glob("*.json")))
        self.assertEqual(table, emitted(builds))

    def test_a_new_build_leaves_the_older_rows_alone(self) -> None:
        def tables(block: list[str]) -> tuple[list[str], list[str]]:
            cut = block.index("#define TPIDRRO_GEN_SITES \\")
            return [t for t in block[:cut] if t.startswith("\t")], [
                t for t in block[cut:] if t.startswith("\t")
            ]

        blocks = steps()
        for old, new in zip(blocks, blocks[1:], strict=False):
            for before, after in zip(tables(old), tables(new), strict=True):
                self.assertTrue(before)
                self.assertEqual(after[: len(before)], before)

    def test_the_loader_has_room_for_every_build(self) -> None:
        """mldr refuses the whole table when it is longer than its own arrays: no phone would start"""
        limits: dict[str, int] = {}
        for patch in sorted(SERIES.glob("*.patch")):
            for name, n in re.findall(
                r"(?m)^\+#define (MAX_IMAGES|MAX_SITES) (\d+)", patch.read_text()
            ):
                limits[name] = int(n)
        rows = [json.loads(p.read_text()) for p in PINS.glob("*.json")]
        # one more of each: our own libpthread and its stack probe, pinned by hand
        self.assertLessEqual(
            1 + sum(len(r["images"]) for r in rows), limits["MAX_IMAGES"]
        )
        self.assertLessEqual(
            1 + sum(len(r["sites"]) for r in rows), limits["MAX_SITES"]
        )


if __name__ == "__main__":
    unittest.main()
