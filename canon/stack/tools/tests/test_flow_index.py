"""Which element an `index` means, and which names a text and an id match: Maestro's rules (Filters.kt at a5f62a7a06)."""

import unittest
from pathlib import Path
from typing import Any

from _scratch import scratch_dir
from test_flow_maestro import F


def node(
    i: int, label: str, x: float, y: float, parent: int = -1, **more: object
) -> dict[str, Any]:
    return {
        "i": i,
        "p": parent,
        "label": label,
        "f": [x, y, 50, 20],
        "c": [x + 25, y + 10],
        "vis": True,
        **more,
    }


class Index(unittest.TestCase):
    def picked(self, nodes: list[dict[str, Any]], index: object) -> int | None:
        sel = {"text": "Choose", "index": index}
        hit = F.flow_at(F.flow_matches(nodes, sel), sel)
        return None if hit is None else hit["i"]

    def test_it_counts_from_the_top_of_the_screen_then_from_the_left(self) -> None:
        """the tree had the lower button first, and index 0 tapped that one"""
        nodes = [
            node(1, "Choose", 0, 50),
            node(2, "Choose", 200, 0.9),
            node(3, "Choose", 100, 0.2),
        ]
        for index, i in (
            (0, 3),
            (1, 2),
            (2, 1),
            ("1", 2),
            (1.0, 2),
            ("1.0", 2),
            (-1, 1),
            (-3, 3),
            (3, None),
            (-4, None),
        ):
            with self.subTest(index=index):
                self.assertEqual(self.picked(nodes, index), i)

    def test_a_button_and_the_text_in_it_count_once(self) -> None:
        nodes = [
            node(1, "Choose", 0, 50, button=True),
            node(2, "Choose", 5, 55, 1),
            node(3, "Choose", 0, 0, button=True),
            node(4, "Choose", 5, 5, 3),
        ]
        self.assertEqual(
            [self.picked(nodes, k) for k in (0, 1, 2, -1)], [3, 1, None, 1]
        )

    def test_of_two_of_one_name_inside_each_other_the_inner_one_counts(self) -> None:
        nodes = [
            node(1, "Choose", 0, 0),
            node(2, "other", 0, 0, 1),
            node(3, "Choose", 5, 5, 2),
            node(4, "Choose", 0, 50),
        ]
        self.assertEqual([self.picked(nodes, k) for k in (0, 1, 2)], [3, 4, None])

    def test_without_an_index_nothing_changes(self) -> None:
        nodes = [node(1, "Choose", 0, 50, button=True), node(2, "Choose", 5, 55, 1)]
        self.assertEqual(
            [h["i"] for h in F.flow_matches(nodes, {"text": "Choose"})], [1, 2]
        )

    def test_a_wrong_index_is_refused_before_the_run(self) -> None:
        flow = Path(scratch_dir(self.addCleanup)) / "flow.yaml"
        for index in ("first", "0.5", "true"):
            flow.write_text(f"appId: a.b\n---\n- tapOn: {{text: A, index: {index}}}\n")
            with (
                self.subTest(index=index),
                self.assertRaisesRegex(F.FlowSpecError, "whole number"),
            ):
                F.flow_load(flow)


class Names(unittest.TestCase):
    def test_a_line_break_in_a_label_is_a_space_too(self) -> None:
        nodes = [node(1, "two\nlines", 0, 0)]
        for text in ("two lines", "two\nlines", "two.lines", "two .*"):
            with self.subTest(text=text):
                self.assertEqual(len(F.flow_matches(nodes, {"text": text})), 1)
        self.assertEqual(F.flow_matches(nodes, {"text": "twolines"}), [])

    def test_an_id_matches_behind_its_last_slash(self) -> None:
        nodes = [node(1, "", 0, 0, id="dev.test:id/save")]
        for ident, hits in (
            ("save", 1),
            ("dev.test:id/save", 1),
            (".*save", 1),
            ("id", 0),
            ("test:id/save", 0),
        ):
            with self.subTest(ident=ident):
                self.assertEqual(len(F.flow_matches(nodes, {"id": ident})), hits)


if __name__ == "__main__":
    unittest.main()
