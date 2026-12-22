"""p-flow-tap-2: a failed visible / notVisible wait says what the selector named and why each node counted or not.

A CI flow, step 15.1: `extendedWaitUntil notVisible id visual-image-pending` failed after 20 s in 2 of 25 runs, while the
failure screenshot showed a sheet with its image drawn. The report said only "still visible", so whether the marker was on the page
under the sheet, hidden, or really pending could not be told after the fact."""

import collections
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from test_flow_maestro import APP, F, M

MARKER = "visual-image-pending"
Node = dict[str, Any]


def node(i: int, p: int, cls: str, **kw: object) -> Node:
    return dict({"i": i, "p": p, "cls": cls, "vis": True}, **kw)


def page_under_sheet(*, dimmed: bool) -> list[Node]:
    """a window with the page (first layer) and a sheet over it (second layer); the page's marker gets no touch (the sheet's view
    receives it). With dimmed=True the sheet is a UIKit presentation with a UIDimmingView, which hides the page from flows."""
    sheet_kids = (
        [node(5, 4, "UIDimmingView", f=[0, 0, 402, 874], c=[201, 437])]
        if dimmed
        else []
    )
    return [
        node(0, -1, "UIWindow", f=[0, 0, 402, 874], c=[201, 437]),
        node(1, 0, "UITransitionView", f=[0, 0, 402, 874], c=[201, 437]),
        node(
            2,
            1,
            "RCTViewComponentView",
            label="visual-route:/event/e1",
            f=[0, 72, 1, 1],
            c=[0.5, 72.5],
        ),
        node(
            3,
            2,
            "RCTViewComponentView",
            id=MARKER,
            f=[16, 190, 60, 60],
            c=[46, 220],
            hit=False,
            hit_by=7,
        ),
        node(
            4,
            0,
            "UITransitionView" if dimmed else "RCTModalHostView",
            f=[0, 0, 402, 874],
            c=[201, 437],
        ),
        *sheet_kids,
        node(
            6,
            4,
            "RCTViewComponentView",
            id="listing-sheet",
            f=[0, 72, 402, 802],
            c=[201, 473],
        ),
        node(
            7,
            6,
            "RCTParagraphComponentView",
            label="Make a listing",
            f=[16, 137, 128, 24],
            c=[80, 149],
            hit=True,
        ),
        node(8, 6, "RCTViewComponentView", id=MARKER, vis=False, f=[16, 900, 60, 60]),
    ]


class WaitDetail(unittest.TestCase):
    def run_wait(
        self, arg: dict, snapshot: list[Node], reads: list | None = None
    ) -> tuple[str, Any]:
        now = 0.0
        script = iter(reads or [])
        current: list[Node] | None = None

        def read() -> dict:
            nonlocal current
            current = next(script, current if current is not None else snapshot)
            # a wait read has no hit pass: hit_annotate (the fixture's) adds it
            return {
                "nodes": [
                    {k: v for k, v in n.items() if k not in ("hit", "hit_by")}
                    for n in current
                ]
            }

        def pause() -> None:
            nonlocal now
            now += 0.5

        def annotate(
            _s: dict, _nodes: list, cands: list[Node]
        ) -> None:  # the observer's hitnodes, from the fixture
            by_i = {n["i"]: n for n in snapshot}
            for c in cands:
                c.update(
                    {
                        k: by_i[c["i"]][k]
                        for k in ("hit", "hit_by")
                        if k in by_i.get(c["i"], {})
                    }
                )

        tree_wait = mock.Mock(read=read, last=read, pause=pause)
        parsed = F.flow_parse(
            [{"extendedWaitUntil": arg}],
            Path("flow.yaml"),
            [Path("flow.yaml")],
            {},
            {"commands": collections.Counter()},
            {"appId": APP},
        )[0]
        with (
            mock.patch.object(F, "TreeWait", return_value=tree_wait),
            mock.patch.object(F.time, "time", side_effect=lambda: now),
            mock.patch.object(F, "session_time_scale", return_value=1),
            mock.patch.dict(F.DUR_ECHO),
            mock.patch.object(F, "hit_annotate", side_effect=annotate),
            mock.patch.object(F, "get_tree", return_value={"nodes": snapshot}),
            mock.patch.object(F, "flow_ax_tree_on", return_value=True),
        ):
            with self.assertRaises(F.StepFailed) as e:
                F._flow_step({}, parsed, None, {"session": {"id": "fixture"}})
        return str(e.exception), e.exception.detail

    def test_a_marker_on_the_page_under_an_undimmed_sheet_says_why_it_counted(
        self,
    ) -> None:
        msg, d = self.run_wait(
            {"notVisible": {"id": MARKER}, "timeout": 2000},
            page_under_sheet(dimmed=False),
        )
        self.assertIn("still visible after 2.0 s", msg)
        self.assertEqual((d["named"], d["counted"]), (2, 1))
        first, second = d["nodes"]
        self.assertEqual(first["i"], 3)
        self.assertEqual(first["why"], "counted")
        self.assertIs(
            first["hit"], False
        )  # a touch there goes to the sheet, yet no dimmed presentation hides the page
        self.assertEqual(
            (first["hit_by"]["label"], first["hit_by"]["cls"]),
            ("Make a listing", "RCTParagraphComponentView"),
        )
        self.assertEqual(first["layer"], ["UITransitionView", 1, 2])
        self.assertEqual(first["inside"][0]["label"], "visual-route:/event/e1")
        self.assertIn("vis false", second["why"])
        self.assertEqual(d["timeline"][0]["n"], 1)
        self.assertEqual(d["timeline"][0]["id"], MARKER)
        self.assertGreater(d["reads"], 1)

    def test_a_label_is_not_gone_while_a_part_of_the_app_was_not_read(self) -> None:
        """a flow that is not sure must not pass: it says what was not read, and allowUnread: true accepts it"""
        now = [0.0]
        tree: dict[str, Any] = {
            "nodes": [node(0, -1, "UIWindow", f=[0, 0, 402, 874], c=[201, 437])],
            "ax_skipped": 1,
            "ax_slow": ["Shop.List"],
        }
        wait = mock.Mock(
            read=lambda *a: tree,
            last=lambda: tree,
            pause=lambda: now.__setitem__(0, now[0] + 0.5),
        )

        def run(step: dict[str, Any]) -> dict[str, Any]:
            parsed = F.flow_parse(
                [step],
                Path("flow.yaml"),
                [Path("flow.yaml")],
                {},
                {"commands": collections.Counter()},
                {"appId": APP},
            )[0]
            with (
                mock.patch.object(F, "TreeWait", return_value=wait),
                mock.patch.object(F.time, "time", side_effect=lambda: now[0]),
                mock.patch.object(F, "session_time_scale", return_value=1),
                mock.patch.dict(F.DUR_ECHO),
            ):
                return F._flow_step({}, parsed, None, {"session": {"id": "fixture"}})

        steps: list[dict[str, Any]] = [
            {"assertNotVisible": {"text": "Loading"}},
            {"extendedWaitUntil": {"notVisible": "Loading", "timeout": 2000}},
        ]
        for step in steps:
            with self.assertRaises(F.StepFailed) as e:
                run(step)
            self.assertIn("cannot say that", str(e.exception))
            self.assertIn("Shop.List answered too slowly", str(e.exception))
            self.assertIn("allowUnread: true", str(e.exception))
            ((command, arg),) = step.items()
            self.assertEqual(
                run({command: {**arg, "allowUnread": True}}), {"absent": True}
            )
        tree.pop("ax_skipped")
        for step in steps:
            self.assertEqual(run(step), {"absent": True})
        with self.assertRaises(
            F.FlowSpecError
        ):  # a check that a label is there has no such key
            run({"assertVisible": {"text": "Loading", "allowUnread": True}})

    def test_a_visible_wait_on_a_covered_node_names_the_cover(self) -> None:
        msg, d = self.run_wait(
            {"visible": {"id": MARKER}, "timeout": 2000}, page_under_sheet(dimmed=True)
        )
        self.assertIn("still not visible", msg)
        rows = {r["i"]: r for r in d["nodes"]}
        self.assertEqual(d["counted"], 0)
        self.assertIn("covered", rows[3]["why"])
        self.assertIn("vis false", rows[8]["why"])

    def test_a_grouped_label_counts_when_every_match_gets_a_touch(self) -> None:
        """review r1: the wait drops covered and grouped nodes only when a match gets no touch; the detail must agree"""
        snap = page_under_sheet(dimmed=True)
        snap += [
            node(
                9,
                6,
                "RCTViewComponentView",
                label="Delete item",
                button=True,
                f=[16, 400, 200, 44],
                c=[116, 422],
                hit=True,
            ),
            node(
                10,
                9,
                "RCTParagraphComponentView",
                label="Delete",
                f=[20, 410, 60, 20],
                c=[50, 420],
                hit=True,
            ),
        ]
        msg, d = self.run_wait(
            {"notVisible": {"text": "Delete"}, "timeout": 2000}, snap
        )
        self.assertIn("still visible", msg)
        self.assertEqual(d["counted"], 1)
        self.assertEqual(d["nodes"][0]["why"], "counted")

    def test_the_timeline_records_when_the_matches_changed(self) -> None:
        snap = page_under_sheet(dimmed=False)
        two = [
            *snap,
            node(
                9,
                6,
                "RCTViewComponentView",
                id=MARKER,
                f=[16, 300, 60, 60],
                c=[46, 330],
                hit=True,
            ),
        ]
        msg, d = self.run_wait(
            {"notVisible": {"id": MARKER}, "timeout": 2000},
            snap,
            reads=[two, two, snap],
        )
        self.assertEqual([c["n"] for c in d["timeline"]], [2, 1])
        self.assertEqual([c["t"] for c in d["timeline"]], [0, 1.0])

    def test_an_optional_wait_takes_no_extra_read(self) -> None:
        msg, d = self.run_wait(
            {"notVisible": {"id": MARKER}, "timeout": 2000, "optional": True},
            page_under_sheet(dimmed=False),
        )
        self.assertIsNone(d)

    def test_a_failed_full_read_keeps_the_timeline(self) -> None:
        trace = {"reads": 3, "changes": [{"t": 0, "n": 1}], "last": None}
        with mock.patch.object(
            F, "get_tree", side_effect=F.Fail("timeout", "no observer result")
        ):
            d = F.flow_wait_detail({}, {"id": MARKER}, trace)
        self.assertEqual(
            d,
            {"error": "no observer result", "reads": 3, "timeline": [{"t": 0, "n": 1}]},
        )


class FailedRowDetail(unittest.TestCase):
    def test_the_failed_row_carries_the_wait_detail_redacted(self) -> None:
        secret = "S3CRET-label"
        runner = F._FlowRun(lambda _cmd: None, M.Env({"S": secret}))
        err = F.StepFailed(
            "extendedWaitUntil still visible",
            detail={"nodes": [{"label": secret, "why": "counted"}]},
        )
        with (
            mock.patch.object(F, "flow_step", side_effect=err),
            mock.patch.object(F, "read_session", return_value={}),
        ):
            with self.assertRaises(F._FlowStop):
                step = {
                    "n": 1,
                    "cmd": "extendedWaitUntil",
                    "arg": {"notVisible": {"id": MARKER}},
                }
                runner.step(step, M.Env({"S": secret}), "")
        row = runner.rows[0]
        self.assertEqual(row["status"], "failed")
        self.assertEqual(row["detail"]["nodes"][0]["why"], "counted")
        self.assertNotIn(secret, str(row["detail"]))


if __name__ == "__main__":
    unittest.main()
