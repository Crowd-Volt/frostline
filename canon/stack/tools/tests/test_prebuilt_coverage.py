import ast
import unittest
from pathlib import Path
from typing import Any

STACK = Path(__file__).resolve().parents[2]


def load_function(path: Path, name: str) -> Any:  # noqa: ANN401 - a function extracted from source
    tree = ast.parse(path.read_text())
    node = next(
        n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == name
    )
    namespace: dict[str, Any] = {}
    exec(
        compile(ast.Module(body=[node], type_ignores=[]), str(path), "exec"), namespace
    )
    return namespace[name]


class UICoverageTests(unittest.TestCase):
    def test_ui_is_distinct_from_hosted(self) -> None:
        label = load_function(STACK / "runner/launch.py", "xct_label")
        self.assertEqual(label({"mode": "logic"}, "default"), "xct.logic")
        self.assertEqual(label({"mode": "hosted"}, "default"), "xct.hosted")
        self.assertEqual(
            label({"mode": "hosted", "ui_target": {"path": "synthetic"}}, "default"),
            "xct.ui",
        )

    def test_ui_links_without_ax_entries_cannot_ship(self) -> None:
        check = load_function(STACK / "kit/make_kit412.py", "prebuilt_coverage_missing")
        links = {"display-link", "observer-link"}
        labels = {"default": links, "xct.ui": links}
        self.assertEqual(
            check(labels, ["default", "xct.ui"]),
            {"xct.ui": ["ax-systemwide-compile", "ax-systemwide-link"]},
        )
        labels["xct.ui"] = links | {"ax-systemwide-compile", "ax-systemwide-link"}
        self.assertEqual(check(labels, ["default", "xct.ui"]), {})

    def test_location_variant_needs_the_helper_entries(self) -> None:
        # installed kits once refused every --location launch (no location-sim-compile entry)
        check = load_function(STACK / "kit/make_kit412.py", "prebuilt_coverage_missing")
        links = {"display-link", "observer-link"}
        loc = "location.37.334922_-122.009033"
        labels = {"default": links, loc: links}
        self.assertEqual(
            check(labels, ["default", loc]),
            {loc: ["location-sim-compile", "location-sim-link"]},
        )
        labels[loc] = links | {"location-sim-compile", "location-sim-link"}
        self.assertEqual(check(labels, ["default", loc]), {})

    def test_kit_records_a_location_variant(self) -> None:
        variants = [
            line.split("#")[0].strip()
            for line in (STACK / "kit/variants.txt").read_text().splitlines()
        ]
        self.assertTrue(any(v.startswith("location.") for v in variants))


if __name__ == "__main__":
    unittest.main()
