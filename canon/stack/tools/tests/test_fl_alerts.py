"""fl's alert reading on the tree a real UIKit alert gives: each button holds a label view with the same text and center."""

import json
import unittest
from typing import Any

import codemode_bridge as bridge


def node(i: int, label: str, **kwargs: object) -> dict[str, Any]:
    return (
        dict(i=i, p=-1, cls="UILabel", label=label, vis=True, c=[100, i * 15 + 25])
        | kwargs
    )


# measured on lab 9 (4.38.31): a UIAlertController lists "Allow" and "Don't Allow" twice each, same text and center
UIKIT_ALERT = dict(
    ok=True,
    truncated=False,
    nodes=[
        node(1, "Allow access?", cls="UIAlertController"),
        node(2, "Allow", p=1, button=True, c=[275, 497]),
        node(3, "Allow", p=2, button=True, c=[275, 497]),
        node(4, "Don't Allow", p=1, button=True, c=[127, 497]),
        node(5, "Don't Allow", p=4, button=True, c=[127, 497]),
    ],
)
ROWS = [
    {"ref": "e2~s9", "label": "Allow", "c": [275, 497]},
    {"ref": "e4~s9", "label": "Don't Allow", "c": [127, 497]},
]


class Device:
    def __init__(self, trees: list[dict[str, Any]]) -> None:
        self.trees = list(trees)
        self.argv: list[list[str]] = []

    def __call__(self, argv: list[str], *_: object, **__: object) -> dict[str, Any]:
        argv = argv[3:]
        self.argv.append(argv)
        if argv[:2] == ["look", "--raw"]:
            return (
                self.trees.pop(0)
                if self.trees
                else dict(ok=True, truncated=False, nodes=[node(1, "Home")])
            )
        if argv[0] == "look":
            return {"ok": True, "rows": ROWS}
        return {"ok": True}


@unittest.skipUnless(bridge.NODE, "node is needed to run the guest prelude")
class UIKitAlert(unittest.TestCase):
    def test_each_button_is_one_action(self) -> None:
        code, out, _ = bridge.run_guest(
            "const a = fl.snapshot().alerts()[0]; return [a.actions.map(x => x.label), a.action('Allow').label]",
            Device([UIKIT_ALERT]),
        )
        self.assertEqual(
            (code, json.loads(out.strip().splitlines()[-1])),
            (0, [["Allow", "Don't Allow"], "Allow"]),
            out,
        )

    def test_dismiss_alerts_taps_the_button(self) -> None:
        device = Device([UIKIT_ALERT])
        code, out, _ = bridge.run_guest("return fl.dismiss_alerts(['Allow'])", device)
        self.assertEqual(
            (code, json.loads(out.strip().splitlines()[-1])), (0, ["Allow"]), out
        )
        self.assertIn(["tap", "@e2~s9"], [argv[:1] + argv[-1:] for argv in device.argv])


if __name__ == "__main__":
    unittest.main()
