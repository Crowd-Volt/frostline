"""scrub_check.py --gate --redact: the public pull-request check prints its verdict to a public log, so a FAIL there names the
entries and the kinds and counts they carry, never a word it matched, and never a path that carries one. The words here are
built at run time so no list word is in this file."""

from __future__ import annotations

import contextlib
import functools
import io
import json
import subprocess
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

import release_checks  # noqa: E402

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


class OwnRepository(unittest.TestCase):
    """--own-repo OWNER/NAME: the released repository's own address is no word, whole and in any member. The owner is one here."""

    OWN = WORD + "/tool"

    def run_on(self, text: str, *extra: str) -> int:
        with tempfile.TemporaryDirectory() as d:
            run = gate(Path(d), {"install/get.sh": text.encode()}, *extra)
        self.assertIn(run.returncode, (0, 1), run.stdout + run.stderr)
        return run.returncode

    def test_the_address_stands_whole_in_any_member(self) -> None:
        for text in (f"REPO={self.OWN}\n", f"curl https://raw.githubusercontent.com/{self.OWN}/main/get.sh | bash\n", f'"https://github.com/{self.OWN}"',
                     f"uses: {self.OWN}@v0.4.0\n", f"git clone https://github.com/{self.OWN}.git x\n", f"[docs](https://github.com/{self.OWN}#install)\n",
                     f"see https://github.com/{self.OWN}"):
            with self.subTest(text):
                self.assertEqual(self.run_on(text), 1)
                self.assertEqual(self.run_on(text, "--own-repo", self.OWN), 0)

    def test_what_is_not_the_whole_address_is_still_a_word(self) -> None:
        for text in (f"made by {WORD}\n", f"https://github.com/{WORD}/other\n", f"{self.OWN}-private\n", f"{self.OWN}s\n", f"{self.OWN}.io/x\n",
                     f"https://github.com/{self.OWN}/../other\n", f"https://github.com/{self.OWN}/%2e%2e/other\n", f"{self.OWN}/x and {HOST}\n",
                     f"{self.OWN}\n{WORD}\n"):
            with self.subTest(text):
                self.assertEqual(self.run_on(text, "--own-repo", self.OWN), 1)

    def test_a_value_that_is_no_address_is_refused(self) -> None:
        for own in ("", "tool", "/tool", WORD + "/", WORD + "/a/b", WORD + "/tool-", ".*/.*"):
            with self.subTest(own), tempfile.TemporaryDirectory() as d:
                run = gate(Path(d), {"a.md": b"plain\n"}, "--own-repo", own)
                self.assertEqual(run.returncode, 2, run.stdout)
                self.assertIn("goes with --gate", run.stderr)

    def test_the_release_checks_hand_their_repository_to_the_gate(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            work = Path(d)
            words = work / "words.json"
            words.write_text(json.dumps({"kinds": {"handle": WORD}, "scope": [""]}))
            for text, refused in ((f"REPO={self.OWN}\n", False), (f"made by {WORD}\n", True)):
                with self.subTest(text), contextlib.redirect_stdout(io.StringIO()):
                    call = functools.partial(release_checks.scrub, [kit(work, {"get.sh": text.encode()})], b"notes\n", "v0.4.0", words, work, self.OWN)
                    if refused:
                        self.assertRaisesRegex(release_checks.Refused, "the scrub gate refused k.tar", call)
                    else:
                        call()


if __name__ == "__main__":
    unittest.main()
