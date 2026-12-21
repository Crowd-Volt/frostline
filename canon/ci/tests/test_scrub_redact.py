"""scrub_check.py --gate --redact: the public pull-request check prints its verdict to a public log, so a FAIL there names the
entries and the kinds and counts they carry, never a word it matched, and never a path that carries one. The words here are
built at run time so no list word is in this file."""

from __future__ import annotations

import io
import json
import subprocess
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
SCRUB = HERE.parent / "scrub_check.py"
WORD = "zq" + "xv" + "wordy"
HOST = "lab" + "-zq" + "host9"


def kit(folder: Path, members: dict[str, bytes]) -> Path:
    path = folder / "k.tar"
    with tarfile.open(path, "w") as t:
        for name, data in members.items():
            info = tarfile.TarInfo("./" + name)
            info.size = len(data)
            t.addfile(info, io.BytesIO(data))
    return path


def gate(folder: Path, members: dict[str, bytes], *extra: str) -> subprocess.CompletedProcess[str]:
    words = folder / "words.json"
    words.write_text(json.dumps({"kinds": {"handle": WORD, "lab_host": HOST}, "scope": [""]}))
    return subprocess.run(
        [sys.executable, "-B", str(SCRUB), "--gate", "--kit", str(kit(folder, members)), "--words", str(words), *extra],
        capture_output=True, text=True, timeout=120, check=False,
    )


class Redact(unittest.TestCase):
    def test_a_fail_names_kinds_and_counts_and_never_a_word(self) -> None:
        members = {"docs/a.md": f"by {WORD} on {HOST}, {WORD} again\n".encode(), f"notes/{WORD}.txt": b"plain\n",
                   "clean.md": b"nothing here\n"}
        with tempfile.TemporaryDirectory() as d:
            plain = gate(Path(d), members)
            redacted = gate(Path(d), members, "--redact")
        self.assertEqual(plain.returncode, 1, plain.stderr)
        self.assertIn(WORD, plain.stdout)   # the unredacted gate does name what it found
        self.assertEqual(redacted.returncode, 1, redacted.stderr)
        out = redacted.stdout + redacted.stderr
        self.assertNotIn(WORD, out)
        self.assertNotIn(HOST, out)
        self.assertIn("SCRUB-GATE FAIL", out)
        self.assertIn("docs/a.md: handle 2; lab_host 1", out)
        self.assertIn("its own path carries a word", out)

    def test_a_clean_kit_passes_either_way(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            run = gate(Path(d), {"clean.md": b"nothing here\n"}, "--redact")
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        self.assertIn("SCRUB-GATE PASS", run.stdout)


if __name__ == "__main__":
    unittest.main()
