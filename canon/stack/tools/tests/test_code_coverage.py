"""Code coverage: the counts that the programs of a run leave in its folder, and what is said when there are none."""

import json
import os
import plistlib
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from _scratch import run_folder_tmp, scratch_dir

os.environ.setdefault("FROSTLINE_HOME", str(Path(__file__).resolve().parents[2]))
os.environ.setdefault("FROSTLINE_STATE", scratch_dir(prefix="code-coverage-"))

import frostline_scrub  # noqa: E402
import frostline_test as ft  # noqa: E402

run_folder_tmp()  # a run's guest files are opened beneath its folder

MACHO = b"\xcf\xfa\xed\xfe"


class Coverage(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.out = self.root / "out"
        self.out.mkdir()

    def start(self, name: str, **files: bytes) -> dict[str, str]:
        folder = self.root / name / ft.PROFILES
        folder.mkdir(parents=True)
        for file, data in files.items():
            (folder / f"{file}.profraw").write_bytes(data)
        return {"name": name, "app_run": str(self.root / name)}

    def kept(self) -> dict[str, bytes]:
        return {p.name: p.read_bytes() for p in self.out.iterdir()}

    def test_every_start_has_its_counts_and_none_overwrites_another(self) -> None:
        # the same program writes a file of the same name in each start
        starts = [
            self.start("one", **{"12_0": b"a", "7_0": b"b"}),
            self.start("two", **{"12_0": b"c"}),
            {"name": "never", "app_run": ""},
        ]
        summary: dict = {"note": "one thing"}
        ft.keep_profiles(summary, starts, self.out)
        self.assertEqual(
            self.kept(),
            {
                "coverage-1.profraw": b"a",
                "coverage-2.profraw": b"b",
                "coverage-3.profraw": b"c",
            },
        )
        self.assertEqual(summary, {"note": "one thing", "profiles": 3})

    def test_no_counts_are_not_silent(self) -> None:
        summary: dict = {}
        ft.keep_profiles(
            summary, [{"name": "it", "app_run": str(self.root / "none")}], self.out
        )
        self.assertEqual(summary["profiles"], 0)
        self.assertIn("there is no code coverage", summary["note"])

    def test_what_is_left_out_is_said(self) -> None:
        summary: dict = {}
        with mock.patch.object(ft, "PROFILES_MAX", 5):
            ft.keep_profiles(
                summary,
                [self.start("it", **{"1_0": b"123", "2_0": b"456", "3_0": b"78"})],
                self.out,
            )
        self.assertEqual(
            self.kept(), {"coverage-1.profraw": b"123", "coverage-2.profraw": b"78"}
        )
        self.assertIn("not whole: 1 files", summary["note"])

    def test_what_the_app_put_there_is_not_followed(self) -> None:
        secret = self.root / "secret"
        secret.write_bytes(b"secret")
        it = self.start("it", **{"1_0": b"good", "notes": b"own"})
        (self.root / "it" / ft.PROFILES / "2_0.profraw").symlink_to(secret)
        other = {"name": "other", "app_run": str(self.root / "other")}
        (self.root / "other").mkdir()
        (self.root / "other" / ft.PROFILES).symlink_to(self.root / "it" / ft.PROFILES)
        summary: dict = {}
        ft.keep_profiles(summary, [it, other], self.out)
        self.assertEqual(self.kept(), {"coverage-1.profraw": b"good"})
        self.assertIn("1 files", summary["note"])

    def test_the_counts_go_back_as_they_are(self) -> None:
        raw, dest = (
            b"\x81profraw 10.1.2.3 someone@example.com\x00\xff",
            self.root / "dest",
        )
        dest.mkdir()
        (self.out / "coverage-1.profraw").write_bytes(raw)
        (self.out / "coverage-x.profraw").write_bytes(raw)
        with mock.patch.object(frostline_scrub, "gather_secrets", return_value=[]):
            ft.publish_test_evidence(mock.Mock(), self.out, dest)
        self.assertEqual(
            {p.name: p.read_bytes() for p in dest.iterdir()},
            {"coverage-1.profraw": raw},
        )

    def test_products_that_count_are_told_from_those_that_do_not(self) -> None:
        app = self.root / "Shop.app"
        app.mkdir()
        (app / "Info.plist").write_bytes(plistlib.dumps({"why": "__llvm_covmap"}))
        (app / "Empty").write_bytes(b"")
        (app / "Shop").write_bytes(MACHO + b"__text")
        self.assertFalse(ft.counts_lines(self.root))
        (app / "List.dylib").write_bytes(MACHO + b"__text\0__llvm_covmap\0")
        self.assertTrue(ft.counts_lines(self.root))

    def test_only_a_run_that_asks_is_told_where_to_count(self) -> None:
        pin = SimpleNamespace(
            read_text=lambda: json.dumps({"dylib": "x", "sha256": "pin"})
        )
        for name, value in (("sha", lambda _: "pin"), ("HELPER_JSON", pin)):
            patch = mock.patch.object(ft, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        for asked in (True, False):
            for mode, where in (("hosted", "child_env"), ("logic", "env")):
                cfg = {"mode": mode, "env": {}, "child_env": {}, "profiles": asked}
                env = ft.configure(cfg, self.root / "skip.txt")[where]
                with self.subTest(asked=asked, mode=mode):
                    self.assertEqual(
                        [
                            env.get(k)
                            for k in ("LLVM_PROFILE_FILE", "__XPC_LLVM_PROFILE_FILE")
                        ],
                        ["@RUN@/profiles/%m%c.profraw" if asked else None] * 2,
                    )


if __name__ == "__main__":
    unittest.main()
