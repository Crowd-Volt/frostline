"""scrub_check.py --gate --redact: the public pull-request check prints its verdict to a public log, so a FAIL there names the
entries and the kinds and counts they carry, never a word it matched, and never a path that carries one. The words here are
built at run time so no list word is in this file."""

from __future__ import annotations

import contextlib
import functools
import importlib.util
import io
import json
import marshal
import subprocess
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path
from types import ModuleType

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

import release_checks  # noqa: E402
import scrub_check  # noqa: E402

SCRUB = HERE.parent / "scrub_check.py"
WORD = "zq" + "xv" + "wordy"
HOST = "lab" + "-zq" + "host9"


def load_kit_pyc() -> ModuleType:
    spec = importlib.util.spec_from_file_location("kit_pyc_scrub", HERE.parents[1] / "stack/kit/kit_pyc.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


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


class CompiledPython(unittest.TestCase):
    """A string of a compiled Python file is followed by the next object's mark, a letter: the gate reads each string by itself."""

    KP = load_kit_pyc()
    NAME = f"/etc/{WORD}/team.json"
    SOURCE = f"A, B = {NAME!r}, 'after'\ndef {WORD}(x, *y):\n    return (1, -2.5, 3j, None, True, ..., b'raw', 10**30, x in {{1, 2}}, lambda: y)\n"

    def compiled(self, text: str) -> bytes:
        with tempfile.TemporaryDirectory() as d:
            source = Path(d) / "m.py"
            source.write_text(text)
            return bytes(self.KP.made(source, "stack/tools/m.py"))

    def run_on(self, data: bytes, config: dict[str, object], name: str = "stack/tools/__pycache__/m.cpython-312.pyc") -> int:
        with tempfile.TemporaryDirectory() as d:
            words = Path(d) / "words.json"
            words.write_text(json.dumps({"scope": [""], **config}))
            run = subprocess.run([sys.executable, "-B", str(SCRUB), "--gate", "--kit", str(kit(Path(d), {name: data})), "--words", str(words)],
                                 capture_output=True, text=True, timeout=120, check=False)
        self.assertIn(run.returncode, (0, 1), run.stdout + run.stderr)
        return run.returncode

    def test_only_the_marks_change(self) -> None:
        data = self.compiled(self.SOURCE)
        read = scrub_check.spelled_apart(data)
        self.assertNotEqual(read, data)
        self.assertEqual(len(read), len(data))
        changed = {data[n:n + 1] for n in range(len(data)) if data[n] != read[n]}
        self.assertLessEqual(changed, {*scrub_check.PYC_PLAIN, *scrub_check.PYC_TEXT, *scrub_check.PYC_GROUP, b"c", b"l"})
        self.assertIn(b"'" + len(self.NAME).to_bytes(4, "little") + self.NAME.encode() + b"'", read)

    def test_an_allowed_name_is_known_and_what_is_longer_is_still_a_word(self) -> None:
        config: dict[str, object] = {"kinds": {"handle": WORD}, "allow": [{"literal": self.NAME}]}
        for text, code in ((f"A, B = {self.NAME!r}, 'after'\n", 0), (f"A, B = {self.NAME + 's'!r}, 'after'\n", 1),
                           (f"A, B = {self.NAME!r}, {WORD!r}\n", 1), (f"A, B = b{self.NAME!r}, b'x{WORD}'\n", 1)):
            with self.subTest(text):
                self.assertEqual(self.run_on(self.compiled(text), config), code)

    def test_a_string_ends_with_the_quote_that_an_allowance_asks_for(self) -> None:
        config: dict[str, object] = {"kinds": {"handle": WORD}, "allow": [{"literal": WORD, "edge": "-'"}]}
        for text, code in ((f"A, B = '{WORD}-', 'after'\n", 0), (f"A, B = '{WORD}-x', 'after'\n", 1)):
            with self.subTest(text):
                self.assertEqual(self.run_on(self.compiled(text), config), code)

    def test_a_word_at_the_end_of_a_string_is_found(self) -> None:
        config: dict[str, object] = {"kinds": {"handle": WORD + r"\b"}}
        self.assertEqual(self.run_on(self.compiled(f"A, B = 'by {WORD}', 'after'\n"), config), 1)

    def test_a_file_that_is_not_read_to_its_last_byte_is_searched_as_it_is(self) -> None:
        data = self.compiled(f"A, B = {self.NAME!r}, 'after'\n")
        later = data[:16] + marshal.dumps(compile("a = 'x'", "m.py", "exec"), 4)   # another format marks shared objects
        long = data[:16] + b"s" + (1 << 30).to_bytes(4, "little") + b"x"
        many = data[:16] + b"(" + (1 << 30).to_bytes(4, "little") + b"N"
        for bad in (data + b"N", data[:-1], data[:16], data[:3], b"", later, long, many, b"\0" * 4 + data[4:], data[:16] + b"l\1"):
            with self.subTest(bad[:40]):
                self.assertEqual(scrub_check.spelled_apart(bad), bad)
        config: dict[str, object] = {"kinds": {"handle": WORD}, "allow": [{"literal": self.NAME}]}
        self.assertEqual(self.run_on(data + b"N", config), 1)
        self.assertEqual(self.run_on(data, config, "stack/tools/m.bin"), 1)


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
