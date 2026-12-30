"""one part of a test bundle (`_test-step`'s --part): what it runs, what it leaves to the others, and what makes it refuse"""

import sys
import tempfile
import types
import unittest
from pathlib import Path
from typing import Any

config = types.ModuleType("frostline_config")
config.__dict__["resolve"] = lambda **_: types.SimpleNamespace(
    apps=Path(tempfile.gettempdir())
)
sys.modules.setdefault("frostline_config", config)
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import frostline_test as ft  # noqa: E402

LISTED: dict[str, Any] = {
    "selected": ["A/test1", "A/test2", "B/test1", "C/test1", "D/test1", "D/test2"],
    "selected_count": 6,
}
KEY = ft.classes_digest(LISTED)


def take(part: str, **given: list[str]) -> tuple[list[str], dict[str, list[str]]]:
    cfg = {"only_identifiers": [], "skip_identifiers": [], **given}
    return ft.take_part(cfg, LISTED, part), cfg


class Part(unittest.TestCase):
    def test_only_names_the_classes_and_no_swift_testing(self) -> None:
        tests, cfg = take(KEY + ":only:0,3")
        self.assertEqual(tests, ["A/test1", "A/test2", "D/test1", "D/test2"])
        self.assertEqual(cfg["only_identifiers"], ["A", "D", ft.NO_SWIFT_TESTING])
        self.assertEqual(cfg["skip_identifiers"], [])

    def test_not_leaves_the_classes_out_and_names_nothing(self) -> None:
        """what the list cannot name (Swift Testing, a class whose parent is in another library) runs here"""
        tests, cfg = take(KEY + ":not:1-3", skip_identifiers=["Z/slow"])
        self.assertEqual(tests, ["A/test1", "A/test2"])
        self.assertEqual(
            (cfg["only_identifiers"], cfg["skip_identifiers"]),
            ([], ["Z/slow", "B", "C", "D"]),
        )

    def test_the_two_kinds_together_are_the_bundle(self) -> None:
        one, _ = take(KEY + ":not:2-3")
        other, _ = take(KEY + ":only:2-3")
        self.assertEqual(sorted(one + other), LISTED["selected"])

    def test_a_choice_of_the_xctestrun_is_kept(self) -> None:
        """D is chosen by one method: a part must not widen that to the class"""
        only = ["A", "D/test1", "Gone/test9"]
        self.assertEqual(
            take(KEY + ":only:0,3", only_identifiers=only)[1]["only_identifiers"][:3],
            ["A", "D/test1", "D/test2"],
        )
        self.assertEqual(
            take(KEY + ":not:0", only_identifiers=only)[1]["only_identifiers"],
            ["D/test1", "Gone/test9"],
        )

    def test_a_name_with_its_module_is_the_same_class(self) -> None:
        self.assertEqual(
            take(KEY + ":not:0", only_identifiers=["M.A", "M.D/test1"])[1][
                "only_identifiers"
            ],
            ["M.D/test1"],
        )

    def test_other_products_and_bad_words_are_refused(self) -> None:
        for part in (
            "0" * 16 + ":only:0",
            KEY + ":only:4",
            KEY + ":only:",
            KEY + ":only:2-1",
            KEY + ":only:x",
            KEY + ":some:0",
            KEY,
            "",
        ):
            with self.subTest(part=part), self.assertRaises(ft.TestProductError):
                take(part)


if __name__ == "__main__":
    unittest.main()
