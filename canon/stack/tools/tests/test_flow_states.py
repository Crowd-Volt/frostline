"""selected, checked, focused, a size, containsChild and containsDescendants in a flow's selectors, as Maestro has them"""

import unittest
from unittest import mock

from test_flow_maestro import F


def node(
    i: int, p: int, x: float, y: float, w: float, h: float, **more: object
) -> dict:
    return {
        "i": i,
        "p": p,
        "f": [x, y, w, h],
        "c": [x + w / 2, y + h / 2],
        "vis": True,
        **more,
    }


# a page as the phone lists it: two tabs, each with its text and a hidden copy, two switches, two fields, and two cards in a list
PAGE = [
    node(0, -1, 0, 0, 400, 800, cls="UIWindow"),
    node(1, 0, 0, 700, 100, 50, label="Home", button=True, selected=True),
    node(2, 1, 20, 720, 40, 12, label="Home"),
    node(3, 0, 100, 700, 100, 50, label="More", button=True),
    node(4, 3, 120, 720, 40, 12, label="More"),
    node(
        5, 0, 100, 700, 100, 50, label="More", button=True, selected=True, axhidden=True
    ),
    node(6, 0, 0, 100, 400, 28, label="Sound", button=True, toggle=True, value="1"),
    node(7, 0, 0, 140, 400, 28, label="Light", button=True, toggle=True, value="0"),
    node(8, 0, 0, 180, 400, 28, label="Count", button=True, cls="UIStepper", value="1"),
    node(9, 0, 0, 220, 300, 30.3, label="Name", field=True, focus=True),
    node(10, 0, 0, 260, 300, 44, label="Town", field=True),
    node(11, 0, 0, 300, 400, 400, id="list"),
    node(12, 11, 0, 300, 400, 100, id="card"),
    node(13, 12, 0, 300, 400, 100),
    node(14, 13, 10, 310, 50, 20, label="Ada"),
    node(15, 13, 10, 340, 50, 20, label="Paid"),
    node(16, 11, 0, 400, 400, 100, id="card"),
    node(17, 16, 10, 410, 50, 20, label="Ben"),
    node(18, 16, 10, 440, 50, 20, label="Paid", disabled=True),
]


def found(**selector: object) -> list[int]:
    return [
        n["i"]
        for n in F.flow_matches(PAGE, F._selector("assertVisible", selector, "step 1"))
    ]


class State(unittest.TestCase):
    def test_the_chosen_tab_is_selected_and_its_text_with_it(self) -> None:
        self.assertEqual(found(text="Home", selected=True), [1, 2])
        self.assertEqual(found(text="Home", selected=False), [])
        self.assertEqual(found(text="More", selected=False), [3, 4])

    def test_a_copy_hidden_from_accessibility_has_no_state(self) -> None:
        self.assertEqual(found(text="More", selected=True), [])

    def test_only_a_switch_that_is_on_is_checked(self) -> None:
        self.assertEqual(found(checked=True), [6])
        self.assertEqual(found(text="Light", checked=False), [7])
        self.assertEqual(found(text="Count", checked=True), [])

    def test_a_switch_of_an_older_runtime_is_known_by_its_class(self) -> None:
        page = [node(0, -1, 0, 0, 60, 30, cls="UISwitch", button=True, value="1")]
        self.assertEqual(len(F.flow_matches(page, {"checked": True})), 1)

    def test_the_field_that_has_the_keyboard_is_focused(self) -> None:
        self.assertEqual(found(focused=True), [9])
        self.assertEqual(found(text="Town", focused=False), [10])


class Size(unittest.TestCase):
    def test_whole_points_and_what_may_be_missing(self) -> None:
        self.assertEqual(found(width=300, height=30), [9])
        self.assertEqual(found(width=300, height=40), [])
        self.assertEqual(found(width=300, height=40, tolerance=4), [10])


class Contains(unittest.TestCase):
    def test_the_card_that_holds_both(self) -> None:
        self.assertEqual(
            found(id="card", containsDescendants=[{"text": "Ada"}, {"text": "Paid"}]),
            [12],
        )
        self.assertEqual(
            found(id="card", containsDescendants=[{"text": "Paid", "enabled": True}]),
            [12],
        )
        self.assertEqual(
            found(id="card", containsDescendants=[{"text": "Ada"}, {"text": "Ben"}]), []
        )

    def test_a_child_is_the_next_one_with_a_name(self) -> None:
        self.assertEqual(found(id="card", containsChild={"text": "Ada"}), [12])
        self.assertEqual(found(id="list", containsChild={"text": "Ada"}), [])
        self.assertEqual(
            found(id="list", containsChild={"id": "card", "containsChild": "Ben"}), [11]
        )

    def test_alone_the_innermost_holder_comes_first(self) -> None:
        self.assertEqual(found(containsDescendants=["Ada", "Paid"])[0], 13)


class Refused(unittest.TestCase):
    def test_before_the_flow_runs(self) -> None:
        for selector, words in (
            ({"text": "a", "checked": "maybe"}, "checked is true or false"),
            ({"width": "wide"}, "width is a whole number of points"),
            (
                {"id": "a", "containsDescendants": {"text": "b"}},
                "containsDescendants is a list",
            ),
            ({"id": "a", "containsChild": {"colour": "red"}}, "colour"),
            ({"tolerance": 3}, "needs text, id, point, a state, a size"),
        ):
            with self.subTest(selector), self.assertRaisesRegex(F.FlowSpecError, words):
                F._selector("assertVisible", selector, "step 1")


class TheWholeTree(unittest.TestCase):
    """The short tree leaves out views without a name: there a card's texts have no common view"""

    def looked_up(self, **selector: object) -> tuple[list[bool], object]:
        asked: list[bool] = []

        def read(
            _s: object, all_nodes: bool = False, *_a: object, **_k: object
        ) -> dict:
            asked.append(all_nodes)
            listed = {
                n["i"] for n in PAGE if all_nodes or n.get("label") or n.get("id")
            }
            return {
                "nodes": [
                    dict(n, p=n["p"] if n["p"] in listed else -1)
                    for n in PAGE
                    if n["i"] in listed
                ]
            }

        with (
            mock.patch.object(F, "get_tree", read),
            mock.patch.object(F, "present_count", return_value=None),
            mock.patch.object(F, "hit_annotate"),
            mock.patch.object(F, "session_time_scale", return_value=1),
        ):
            hit, _ = F.flow_find({}, F._selector("tapOn", selector, "step 1"), 0)
        return asked, hit and hit["i"]

    def test_it_is_read_for_what_a_view_holds(self) -> None:
        asked, hit = self.looked_up(
            containsDescendants=[{"text": "Ada"}, {"text": "Paid"}]
        )
        self.assertEqual((set(asked), hit), ({True}, 13))
        asked, hit = self.looked_up(
            text="Ada", below={"containsChild": {"text": "Sound"}}
        )
        self.assertEqual((set(asked), hit), ({True}, 14))

    def test_every_other_selector_reads_the_short_one(self) -> None:
        asked, hit = self.looked_up(text="Ada", childOf={"id": "card"})
        self.assertEqual((set(asked), hit), ({False}, 14))


if __name__ == "__main__":
    unittest.main()
