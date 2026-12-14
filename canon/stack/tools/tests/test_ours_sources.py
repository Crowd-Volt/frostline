"""ours_sources.py: a change that leaves a pinned dylib's sources alone (comments aside) keeps its digest, any other change
moves it, and this tree's digests are the ones recorded for the derive spec's pins.

Run: python3 -m unittest canon/stack/tools/tests/test_ours_sources.py
The record test needs upstream Indium at the pinned commit: pr_check gives it as FROSTLINE_TEST_INDIUM_GIT (canon/ci/
test_tools.py); without it that one test is skipped, saying so. The others build their own tiny Indium."""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[4]
KIT = REPO / "canon/stack/kit"

_spec = importlib.util.spec_from_file_location(
    "ours_sources_t", KIT / "ours_sources.py"
)
assert _spec is not None and _spec.loader is not None
IS = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(IS)


class StripComments(unittest.TestCase):
    def s(self, text: str) -> str:
        return IS.strip_comments(text.encode()).decode()

    def test_comments_go_lines_stay(self) -> None:
        self.assertEqual(
            self.s("int a; // one\nint b; /* two\nthree */ int c;\n"),
            "int a;\nint b;\n int c;\n",
        )
        self.assertEqual(self.s("a/**/b"), "a b")

    def test_comment_text_does_not_count(self) -> None:
        self.assertEqual(
            self.s("x(); // DemoApp's app\n"), self.s("x(); // an app's\n")
        )

    def test_code_and_literals_count(self) -> None:
        self.assertNotEqual(self.s('f("// a");'), self.s('f("// b");'))
        self.assertEqual(self.s('f("/* k */");'), 'f("/* k */");')
        self.assertEqual(self.s("c = '/'; // x"), "c = '/';")
        self.assertEqual(self.s("c = '\"'; // x"), "c = '\"';")
        self.assertEqual(self.s('s = "a\\"//b"; // c'), 's = "a\\"//b";')
        self.assertEqual(self.s('r = R"x(// /* )x"; // c'), 'r = R"x(// /* )x";')
        self.assertEqual(self.s('r = u8R"(// k)"; // c'), 'r = u8R"(// k)";')
        self.assertEqual(self.s("n = 1'000'000; // c"), "n = 1'000'000;")
        self.assertNotEqual(self.s("int a;"), self.s("int b;"))

    def test_moving_a_line_counts(self) -> None:
        """__LINE__ and assert() see line numbers: a comment that adds or removes a line changes the dylib"""
        self.assertNotEqual(
            self.s("// x\nassert(a);\n"), self.s("// x\n// y\nassert(a);\n")
        )
        self.assertNotEqual(
            self.s("/* x */\nassert(a);\n"), self.s("/* x\n */\nassert(a);\n")
        )

    def test_continued_line_comment(self) -> None:
        self.assertEqual(self.s("a; // b \\\nc\nd;\n"), "a;\n\nd;\n")

    def test_non_c_files_count_byte_for_byte(self) -> None:
        self.assertEqual(IS.normalized("build.sh", b"# x\n"), b"# x\n")
        self.assertEqual(IS.normalized("src/a.cpp", b"a; // x\n"), b"a;\n")


def git(repo: Path, *args: str, data: bytes | None = None) -> str:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(
        GIT_CONFIG_NOSYSTEM="1",
        GIT_CONFIG_GLOBAL=os.devnull,
        GIT_AUTHOR_NAME="t",
        GIT_AUTHOR_EMAIL="t@t",
        GIT_COMMITTER_NAME="t",
        GIT_COMMITTER_EMAIL="t@t",
    )
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        input=data,
        env=env,
        check=True,
        capture_output=True,
    ).stdout.decode()


PATCH = """\
diff --git a/src/a.cpp b/src/a.cpp
--- a/src/a.cpp
+++ b/src/a.cpp
@@ -1,2 +1,3 @@
 int a;
+int b; // {comment}
 int c;
"""


INDIUM, GUARD, STUB = "libI.dylib", "libG.dylib", "libS.dylib"


def spec_of(pins: dict[str, str]) -> dict:
    """a derive spec (format 2) pinning each dylib by sha256: {"ours/NAME": PIN} as spec.json's `ours` entries"""
    return {
        "ours": {
            f"resources/usr/lib/{k[5:]}": {"build": k[5:], "sha256": v}
            for k, v in pins.items()
        }
    }


class Digest(unittest.TestCase):
    def setUp(self) -> None:
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.tmp = Path(t.name)
        self.indium = self.tmp / "indium"
        (self.indium / "src").mkdir(parents=True)
        (self.indium / "src/a.cpp").write_text("int a;\nint c;\n")
        (self.indium / "test").mkdir()
        (self.indium / "test/t.ll").write_text("; x\n")
        git(self.indium, "init", "-q")
        git(self.indium, "add", "-A")
        git(self.indium, "commit", "-qm", "base")
        self.commit = git(self.indium, "rev-parse", "HEAD").strip()
        self.tree = self.tmp / "tree"
        kit, layer = self.tree / "canon/stack/kit", self.tree / "runtime/indium-metal"
        (layer / "indium-patches").mkdir(parents=True)
        kit.mkdir(parents=True)
        (kit / "ours.lock.json").write_text(
            json.dumps(
                {
                    "indium": {
                        "commit": self.commit,
                        "patches": "runtime/indium-metal/indium-patches",
                    },
                    "dylibs": {
                        INDIUM: {"kind": "indium"},
                        GUARD: {"kind": "guard", "source": "g.m"},
                        STUB: {"kind": "reexport"},
                    },
                }
            )
        )
        guards = self.tree / "runtime/ui-runtime-inputs/guards"
        guards.mkdir(parents=True)
        (guards / "g.m").write_text("int g; // guard\n")
        (guards / "g.S").write_text("// asm\n")
        (layer / "FLIndiumMetal.mm").write_text("void f(void) {} // layer\n")
        (layer / "fl_elfcalls.c").write_text("int e;\n")
        (layer / "build.sh").write_text("#!/bin/sh\n")
        self.patch("the first app")

    def patch(self, comment: str, text: str = PATCH) -> None:
        (self.tree / "runtime/indium-metal/indium-patches/0001-a.patch").write_text(
            text.format(comment=comment)
        )

    def digest(self, name: str = INDIUM) -> str:
        return IS.digests(self.indium, self.tree)[name]

    def test_patch_comment_edit_keeps_the_digest(self) -> None:
        before = self.digest()
        self.patch("an app")
        self.assertEqual(self.digest(), before)

    def test_patch_code_edit_moves_the_digest(self) -> None:
        before = self.digest()
        self.patch("x", PATCH.replace("int b;", "int bb;"))
        self.assertNotEqual(self.digest(), before)

    def test_layer_source_edit_moves_the_digest(self) -> None:
        """#2895: FLIndiumMetal.mm changed and the pin stayed"""
        before = self.digest()
        mm = self.tree / "runtime/indium-metal/FLIndiumMetal.mm"
        mm.write_text("void f(void) {} // another word\n")
        self.assertEqual(self.digest(), before)
        mm.write_text("void f(void) { g(); }\n")
        self.assertNotEqual(self.digest(), before)
        mm.write_text("void f(void) {} // layer\n")
        (self.tree / "runtime/indium-metal/fl_new.h").write_text("int h;\n")
        self.assertNotEqual(self.digest(), before)

    def test_lock_and_build_script_count(self) -> None:
        before = self.digest()
        (self.tree / "runtime/indium-metal/build.sh").write_text(
            "#!/bin/sh\n# a comment, but a shell one\n"
        )
        self.assertNotEqual(self.digest(), before)

    def test_indium_test_folder_does_not_count(self) -> None:
        """build.sh compiles src/ and includes include/ and private-include/; test/ is not in the dylib"""
        before = self.digest()
        self.patch(
            "x",
            PATCH
            + "diff --git a/test/t.ll b/test/t.ll\n--- a/test/t.ll\n+++ b/test/t.ll\n@@ -1 +1 @@\n-; x\n+; y\n",
        )
        self.assertEqual(self.digest(), before)

    def test_a_patch_that_does_not_apply_is_refused(self) -> None:
        self.patch("x", PATCH.replace(" int c;", " int z;"))
        with self.assertRaisesRegex(IS.BO.Refused, "0001-a.patch does not apply"):
            self.digest()

    def test_check_names_a_stale_record(self) -> None:
        spec = self.tree / "canon/stack/derive-spec"
        spec.mkdir(parents=True)
        pins = {
            f"ours/{n}": c * 32
            for n, c in ((INDIUM, "ab"), (GUARD, "cd"), (STUB, "ef"))
        }
        (spec / "spec.json").write_text(json.dumps(spec_of(pins)))
        record = self.tree / "canon/stack/kit/ours-sources.json"
        record.write_text(
            json.dumps(
                {
                    n: {"pin": pins[f"ours/{n}"], "sources": d}
                    for n, d in IS.digests(self.indium, self.tree).items()
                }
            )
        )
        self.assertEqual(IS.check(self.indium, self.tree), [])
        self.patch(
            "x", PATCH.replace("int b;", "int bb;")
        )  # a source change with the pin left as it was (#2895)
        problems = IS.check(self.indium, self.tree)
        self.assertEqual(len(problems), 1)
        self.assertRegex(
            problems[0], f"^{INDIUM}'s sources .* train will stop at the re-pin hook"
        )
        pins[f"ours/{INDIUM}"] = (
            "12" * 32
        )  # a re-pin with no record of what it was built from
        (spec / "spec.json").write_text(json.dumps(spec_of(pins)))
        self.assertRegex(
            " ".join(IS.check(self.indium, self.tree)),
            "after a lab re-pin, run .*ours_sources.py record",
        )

    def test_a_pin_proved_on_an_older_tree_fails_once_its_sources_move(self) -> None:
        """#2900: proved at 247e23ed0, then #2895 changed the layer before the merge; the record keeps the proof's sources"""
        spec = self.tree / "canon/stack/derive-spec"
        spec.mkdir(parents=True)
        pins = {
            f"ours/{n}": c * 32
            for n, c in ((INDIUM, "ab"), (GUARD, "cd"), (STUB, "ef"))
        }
        (spec / "spec.json").write_text(json.dumps(spec_of(pins)))
        (self.tree / "canon/stack/kit/ours-sources.json").write_text(
            json.dumps(
                {
                    n: {"pin": pins[f"ours/{n}"], "sources": d}
                    for n, d in IS.digests(self.indium, self.tree).items()
                }
            )
        )
        (self.tree / "runtime/indium-metal/fl_qc_scope.h").write_text(
            "int q;\n"
        )  # main moves on; nothing conflicts
        self.assertRegex(
            " ".join(IS.check(self.indium, self.tree)),
            f"{INDIUM}'s sources .* was built from",
        )

    def test_guard_sources_count_for_the_guards_only(self) -> None:
        before = {n: self.digest(n) for n in (INDIUM, GUARD, STUB)}
        guards = self.tree / "runtime/ui-runtime-inputs/guards"
        (guards / "g.m").write_text("int g; // reworded\n")
        self.assertEqual({n: self.digest(n) for n in before}, before)
        (guards / "g.S").write_text(
            "// asm, reworded\n"
        )  # assembly counts byte for byte
        self.assertNotEqual(self.digest(GUARD), before[GUARD])
        self.assertEqual(self.digest(INDIUM), before[INDIUM])
        self.assertEqual(self.digest(STUB), before[STUB])

    def test_the_lock_counts_for_every_dylib(self) -> None:
        before = {n: self.digest(n) for n in (INDIUM, GUARD, STUB)}
        lock = self.tree / "canon/stack/kit/ours.lock.json"
        data = json.loads(lock.read_text())
        data["toolchain"] = {"clang": "another"}
        lock.write_text(json.dumps(data))
        for n, d in before.items():
            self.assertNotEqual(self.digest(n), d, n)

    def test_an_unknown_kind_is_refused(self) -> None:
        lock = self.tree / "canon/stack/kit/ours.lock.json"
        data = json.loads(lock.read_text())
        data["dylibs"]["libX.dylib"] = {"kind": "swift"}
        lock.write_text(json.dumps(data))
        with self.assertRaisesRegex(IS.BO.Refused, "libX.dylib is of kind 'swift'"):
            IS.digests(self.indium, self.tree)


class ThisTree(unittest.TestCase):
    def test_the_pin_was_built_from_these_sources(self) -> None:
        indium = os.environ.get("FROSTLINE_TEST_INDIUM_GIT")
        if not indium:
            self.skipTest(
                "needs upstream Indium: FROSTLINE_TEST_INDIUM_GIT (pr_check provides it, canon/ci/test_tools.py)"
            )
        self.assertEqual(IS.check(Path(indium)), [])


if __name__ == "__main__":
    unittest.main()
