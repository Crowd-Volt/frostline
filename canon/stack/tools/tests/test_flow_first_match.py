"""Of several elements that a selector means, a flow takes the one that Maestro takes: the first of the tree that can be tapped, in the
highest window. Trees as `look --raw` gives them."""

import unittest

from test_flow_maestro import F


def node(
    i: int, label: str, frame: list[float], parent: int = 0, **more: object
) -> dict:
    x, y, w, h = frame
    return {
        "i": i,
        "p": parent,
        "label": label,
        "f": frame,
        "c": [x + w / 2, y + h / 2],
        "vis": True,
        **more,
    }


def window(i: int) -> dict:
    return node(i, "", [0, 0, 402, 874], -1)


def rows(count: int = 5) -> list[dict]:
    """a list, each row with its name and a button "Delete" """
    out = [window(0)]
    for k in range(count):
        y = 100 + 60 * k
        out.append(node(2 * k + 1, f"Item {k + 1}", [16, y, 90, 20]))
        out.append(node(2 * k + 2, "Delete", [300, y + 20, 60, 20], button=True))
    return out


def taken(nodes: list[dict], selector: dict) -> int:
    return F.flow_matches(nodes, selector)[0]["i"]


class FirstMatch(unittest.TestCase):
    def test_of_five_rows_the_first(self) -> None:
        self.assertEqual(taken(rows(), {"text": "Delete"}), 2)

    def test_the_button_of_the_row_that_is_named(self) -> None:
        for k in range(1, 6):
            with self.subTest(row=k):
                beside = {"text": "Delete", "below": {"text": f"Item {k}"}}
                self.assertEqual(taken(rows(), beside), 2 * k)

    def test_an_alert_and_a_sheet_are_before_the_page(self) -> None:
        nodes = [
            *rows(),
            window(20),
            node(21, "Delete", [150, 400, 60, 30], 20, button=True),
            node(22, "Delete", [150, 440, 60, 30], 20, button=True),
        ]
        self.assertEqual(taken(nodes, {"text": "Delete"}), 21)

    def test_what_is_covered_comes_last(self) -> None:
        nodes = rows(2)
        nodes[2]["hit"] = False
        self.assertEqual(taken(nodes, {"text": "Delete"}), 4)

    def test_a_button_is_before_a_text_and_an_element_before_the_one_it_is_in(
        self,
    ) -> None:
        nodes = [
            window(0),
            node(1, "Pay", [0, 0, 400, 400]),
            node(2, "Pay", [20, 20, 60, 20], 1),
            node(3, "Pay", [20, 500, 60, 20]),
        ]
        self.assertEqual(taken(nodes, {"text": "Pay"}), 2)
        nodes[3]["button"] = True
        self.assertEqual(taken(nodes, {"text": "Pay"}), 3)


if __name__ == "__main__":
    unittest.main()
