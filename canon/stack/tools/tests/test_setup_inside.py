"""A name that came out of an archive stays below its folder: inside() takes plain names only, and the links 7-Zip refused
are made only for plain names."""

import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import frostline_setup as S  # noqa: E402

PREFIX = "RuntimeRoot"
PLIST = "System/Library/CoreServices/SystemVersion.plist"
MSG = "ERROR: Dangerous symbolic link path was ignored : "


class InsideTest(unittest.TestCase):
    def test_refuses_names_that_are_not_plain(self) -> None:
        with tempfile.TemporaryDirectory() as name:
            for rel in ("a/../../x", "../x", "/abs", "a/./b", "a//b", "a/..", "a/"):
                with self.subTest(rel=rel), self.assertRaises(S.SetupError):
                    S.inside(name, rel)

    def test_accepts_plain_names_and_the_folder_itself(self) -> None:
        with tempfile.TemporaryDirectory() as name:
            self.assertEqual(S.inside(name, "a/b"), Path(name) / "a/b")
            self.assertEqual(S.inside(name, ""), Path(name))


class RefusedLinksTest(unittest.TestCase):
    def extract(self, top: Path, lines: list[str]) -> tuple[Path, dict[str, object]]:
        def seven_zip(sevenz, dmg, out, patterns, logpath, apart=None, limit=None):  # noqa: ANN001, ANN202
            plist = Path(out) / PREFIX / PLIST
            plist.parent.mkdir(parents=True)
            plist.write_text("<plist/>")
            Path(logpath).write_text("\n".join(lines) + "\n")
            return 2, {}

        with mock.patch.object(S, "seven_zip", seven_zip):
            return S.extract_root("7zz", "x.dmg", top / "volume", PREFIX, top / "log")

    def test_a_forged_name_makes_nothing_outside_the_volume(self) -> None:
        with tempfile.TemporaryDirectory() as name:
            top = Path(name).resolve()
            (top / "escaped").mkdir()
            root, meta = self.extract(
                top,
                [
                    MSG + f"{PREFIX}/../../escaped/x : /etc/shadow",
                    MSG + f"{PREFIX}/ok : System",
                ],
            )
            self.assertEqual(list((top / "escaped").iterdir()), [])
            self.assertEqual(
                sorted(p.name for p in top.iterdir()), ["escaped", "log", "volume"]
            )
            self.assertEqual(meta["refused_symlinks_made"], 1)
            self.assertTrue((root / "ok").is_symlink())

    def test_a_line_break_inside_a_target_forges_no_second_line(self) -> None:
        for brk in ("\u2028", "\x85", "\r"):
            with self.subTest(brk=brk), tempfile.TemporaryDirectory() as name:
                line = MSG + f"{PREFIX}/ok : System{brk}" + MSG + f"{PREFIX}/evil : x"
                root, meta = self.extract(Path(name).resolve(), [line])
                self.assertFalse((root / "evil").is_symlink())
                self.assertEqual(meta["refused_symlinks_made"], 1)


class DmgSizeTest(unittest.TestCase):
    def test_a_wrong_size_is_refused_and_a_missing_pin_is_not(self) -> None:
        with tempfile.TemporaryDirectory() as name:
            dmg = Path(name) / "runtime.dmg"
            dmg.write_bytes(b"12345")
            S.check_dmg_size(dmg, {"dmg_bytes": 5})
            S.check_dmg_size(dmg, {})
            with self.assertRaisesRegex(
                S.SetupError, "DMG size 5 differs from pinned 6"
            ):
                S.check_dmg_size(dmg, {"dmg_bytes": 6})

    def test_the_import_checks_the_size_before_7zip_is_found_or_run(self) -> None:
        source = Path(S.__file__).read_text()
        start = source.index("if src.suffix == '.dmg':")
        branch = source[start : start + 400]
        self.assertLess(
            branch.index("check_dmg_size(src, row)"), branch.index("pinned_tool(")
        )
        self.assertLess(
            branch.index("check_dmg_size(src, row)"), branch.index("extract_root(")
        )


if __name__ == "__main__":
    unittest.main()
