"""Replay the three reducer fixtures from PR #1109 through the warm worker."""

from typing import Any
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

import frostline_run as run


def node(i, label, **kwargs):
    return (
        dict(i=i, p=-1, cls="UILabel", label=label, vis=True, c=[100, i * 15 + 25])
        | kwargs
    )


def tree(*nodes, **kwargs):
    return dict(ok=True, nodes=list(nodes), truncated=False) | kwargs


class DiagnosticBroker(unittest.TestCase):
    def broker(self, cli):
        return run.Broker(cli, run_id="test", device="phone-a", journal=False)

    def test_delegates_to_fixed_commands_and_keeps_urls_out_of_traces(self):
        cli = Mock(
            side_effect=[
                {"ok": True, "delivered": True},
                {"ok": True, "http_status": 204},
                {
                    "ok": True,
                    "redacted": True,
                    "truncated": False,
                    "verdict": {"kind": "crash"},
                },
            ]
        )
        broker = self.broker(cli)
        for op, args, path, timeout in (
            (
                "device_open_url",
                {"url": "demo:/account?token=fixture", "wait": 2},
                ["device", "open-url", "--wait", "2", "demo:/account?token=fixture"],
                None,
            ),  # wait is the verb's frame wait, not a kill limit
            (
                "net_probe",
                {"url": "https://example.test/health", "timeout": 3},
                ["net", "probe", "https://example.test/health"],
                3,
            ),
            ("autopsy", {}, ["autopsy"], None),
        ):
            with self.subTest(op=op):
                self.assertTrue(broker.handle({"op": op, "args": args})["ok"])
                opts = {"max_seconds": timeout} if timeout is not None else {}
                cli.assert_called_with(
                    ["--json", "--device", "phone-a", *path], "test", **opts
                )
                self.assertEqual(broker.trace[-1]["target"], "")

    def test_rejects_invalid_bridge_frames_before_any_cli_call(self):
        for op, args in (
            ("open_url", {}),
            ("open_url", {"url": "--flag:abc"}),
            ("open_url", {"url": "demo:"}),
            ("open_url", {"url": "demo:" + "é" * 2050}),
            ("open_url", {"url": "demo:x\ny"}),
            ("open_url", {"url": "demo:x", "wait": False}),
            ("open_url", {"url": "demo:x", "wait": 21}),
            ("net_probe", {"url": "https:" + "x" * 301}),
            ("net_probe", {"url": "https://example.test", "allow_private": True}),
            ("net_probe", {"url": "https://example.test", "timeout": float("nan")}),
            ("net_probe", {"url": "https://example.test", "timeout": None}),
            ("autopsy", {"run": "../other"}),
            ("autopsy", None),
            ("logs", {"source": "service"}),
            ("logs", {"tail": 101}),
            ("logs", {"tail": True}),
            ("logs", {"since_last": 1}),
            ("logs", {"grep": "x" * 257}),
            ("logs", {"cursor": 1}),
        ):
            with self.subTest(op=op, args=args):
                cli = Mock()
                broker = self.broker(cli)
                self.assertEqual(
                    broker.handle({"op": op, "args": args})["error"], "usage"
                )
                self.assertEqual(
                    broker.handle({"op": "autopsy"})["error"], "run-stopped"
                )
                cli.assert_not_called()

    def test_logs_reply_caps_whole_rows_and_cursors_stay_per_source(self):
        cli = Mock(
            side_effect=[
                {
                    "ok": True,
                    "cursor": "1:2:3",
                    "truncated": False,
                    "lines": ["old"] * 101 + ["latest"],
                },
                {
                    "ok": True,
                    "cursor": "4:5:6",
                    "truncated": False,
                    "lines": [
                        {
                            "message": "å" * 1000,
                            "level": "fatal",
                            "private_field": "ignored",
                        }
                    ]
                    * 100,
                },
                {"ok": True, "cursor": "1:2:8", "truncated": False, "lines": ["new"]},
            ]
        )
        broker = self.broker(cli)
        native = broker.handle({"op": "logs", "args": {"source": "native"}})
        self.assertEqual(
            (len(native["lines"]), native["lines"][-1], native["truncated"]),
            (100, "latest", True),
        )
        js = broker.handle({"op": "logs", "args": {"since_last": True}})
        self.assertLessEqual(run.result_size(js), 16 * 1024)
        self.assertTrue(js["truncated"])
        self.assertEqual(js["lines"][0], {"message": "å" * 1000, "level": "fatal"})
        self.assertEqual(cli.call_args.args[0][-1], "--broker-window=")
        native = broker.handle(
            {
                "op": "logs",
                "args": {"source": "native", "since_last": True, "grep": "(a+)+$"},
            }
        )
        self.assertEqual(native["lines"], ["new"])
        self.assertEqual(
            cli.call_args.args[0][-2:], ["--grep=(a+)+$", "--broker-window=1:2:3"]
        )

    def test_autopsy_refuses_unredacted_or_oversized_replies(self):
        for reply, error in (
            ({"ok": True, "redacted": False}, "protocol-error"),
            (
                {"ok": True, "redacted": True, "verdict": "x" * run.AUTOPSY_BYTES},
                "budget",
            ),
        ):
            with self.subTest(error=error):
                cli = Mock(return_value=reply)
                result = self.broker(cli).handle({"op": "autopsy"})
                self.assertEqual(result["error"], error)
                self.assertNotIn("verdict", result)
                cli.assert_called_once()


@unittest.skipUnless(
    os.getenv("FROSTLINE_TEST_GORU"), "requires a built frostline-goru worker"
)
class JavaScriptReducers(unittest.TestCase):
    def test_three_replays_match_python_calls_and_observations(self):
        examples = Path(run.__file__).parent / "examples" / "run"
        delivery = [
            node(1, "Delivery today", cls="UIButton", button=True),
            node(2, "Delivery tomorrow", cls="UIButton", button=True),
        ]
        labels = [node(i, "Visible label %02d" % i) for i in range(36)]
        title = "Allow Notifications?"
        body = "This app would like to send you notifications. Notifications can include alerts, sounds, and icon badges."
        buttons = ["Don't Allow", "Allow"]
        alert = {"title": title, "message": body, "buttons": buttons, "serial": 42}
        prompt = [
            node(
                i,
                label,
                cls="FrostlineSystemAlert",
                synthetic="system-alert",
                button=i >= 2,
            )
            for i, label in enumerate([title, body, *buttons])
        ]
        startup = run.scope_argv
        workers = []

        def track_worker(run_id):
            if run_id.startswith("r-"):
                workers.append(run_id)
            return startup(run_id)

        with (
            tempfile.TemporaryDirectory(prefix="fl-js-") as state,
            patch.dict(os.environ, {"XDG_STATE_HOME": state}),
            patch.object(run, "scope_argv", side_effect=track_worker),
        ):
            try:
                for fixture, commands in (
                    ("find", ["ui-tree"]),
                    ("save", ["ui-tree", "tap-label", "ui-tree"]),
                    ("notifications", ["ui-tree", "wait-stable", "ui-tree"]),
                ):
                    for repeat in (1, 2):
                        observed = []

                        def cli(argv, _rid):
                            self.assertEqual(
                                argv[:3], ["--json", "--device", "phone-a"]
                            )
                            verb = argv[3]
                            observed.append(verb)
                            if fixture == "notifications":
                                if verb == "wait-stable":
                                    return {"ok": True}
                                return (
                                    tree(*prompt, system_alert=alert)
                                    if observed.count("ui-tree") == 2
                                    else tree()
                                )
                            if fixture == "find":
                                return tree(*delivery)
                            if verb == "tap-label":
                                return {"ok": True}
                            data = (
                                labels
                                if len(observed) == 1
                                else [*labels[:-1], labels[-1] | {"label": "Saved"}]
                            )
                            return tree(*data)

                        script = (examples / (fixture + "-after.js")).read_text()
                        result = run.run_script(
                            script,
                            cli,
                            device="phone-a",
                            journal=False,
                            policy_file=Path(state) / "policy",
                            goru_bin=os.environ["FROSTLINE_TEST_GORU"],
                        )
                        self.assertTrue(result["ok"], result)
                        self.assertFalse(result["truncated"], result)
                        self.assertEqual(result["calls"], len(commands))
                        self.assertEqual(observed, commands)
                        if fixture == "save":
                            delta = json.loads(result["stdout"])
                            self.assertEqual(
                                delta["added"], [{"role": "text", "label": "Saved"}]
                            )
                            self.assertEqual(
                                delta["removed"],
                                [{"role": "text", "label": "Visible label 35"}],
                            )
                        else:
                            self.assertEqual(
                                result["stdout"],
                                "Delivery today\n"
                                if fixture == "find"
                                else "Don't Allow\n",
                            )
                        size = run.result_size(result)
                        self.assertLessEqual(size, run.DEFAULT_OUT_TOKENS)
                        print(
                            f"measured {fixture} repeat {repeat}: {result['calls']} calls {size} bytes"
                        )
                self.assertEqual(len(set(workers)), 6)
            finally:
                for worker in workers:
                    run.kill_scope(worker)


@unittest.skipUnless(
    os.getenv("FROSTLINE_TEST_GORU"), "requires a built frostline-goru worker"
)
class JavaScriptHelpers(unittest.TestCase):
    def setUp(self):
        self.state = Path(
            self.enterContext(tempfile.TemporaryDirectory(prefix="fl-jh-"))
        )
        self.enterContext(patch.dict(os.environ, {"XDG_STATE_HOME": str(self.state)}))
        startup = run.scope_argv

        def track_worker(run_id):
            if run_id.startswith("r-"):
                self.addCleanup(run.kill_scope, run_id)
            return startup(run_id)

        self.enterContext(patch.object(run, "scope_argv", side_effect=track_worker))

    def execute(self, script, *frames, buttons=(), logs=None, check=True, lang="js"):
        events = []
        snapshots = iter(frames)
        button_rows = iter(buttons)

        def cli(argv, _rid):
            events.append(argv[3:])
            if argv[3] == "ui-tree":
                return next(snapshots, tree())
            if argv[3] == "look":
                return {"ok": True, "rows": next(button_rows, [])}
            if argv[3] == "logs":
                source = argv[4][2:]
                lines, truncated = (logs or {}).get(source, ([], False))
                return {
                    "ok": True,
                    "cursor": "1:2:3",
                    "lines": lines,
                    "truncated": truncated,
                }
            if argv[3] == "open-url":
                return {"ok": True, "delivered": True}
            if argv[3] == "net":
                return {"ok": True, "http_status": 204}
            if argv[3] == "autopsy":
                return {
                    "ok": True,
                    "redacted": True,
                    "truncated": False,
                    "verdict": {"kind": "crash"},
                }
            return {"ok": True}

        result = run.run_script(
            script,
            cli,
            lang=lang,
            device="phone-a",
            journal=False,
            policy_file=self.state / "policy",
            goru_bin=os.environ["FROSTLINE_TEST_GORU"],
        )
        self.assertEqual(result["calls"], len(events), result)
        if check:
            self.assertTrue(result["ok"], result)
            self.assertFalse(result["truncated"], result)
            return json.loads(result["stdout"]), events
        return result, events

    def assert_verbs(self, events: list[tuple[str, dict[str, Any]]], *verbs):
        self.assertEqual([event[0] for event in events], list(verbs))

    def test_all_is_bounded_read_only_and_safe_for_array_reducers(self):
        raw = [
            node(
                1,
                "fixture password",
                cls="UISecureTextField",
                id="password",
                value="fixture value",
                placeholder="fixture placeholder",
            ),
            node(2, "", cls="UIKeyboard"),
            node(
                3, "Done", p=2, button=True, selected=True, checked=False, header=True
            ),
            node(4, "Hidden", vis=False),
            node(5, "Disabled", disabled=True),
        ]
        raw.extend(node(i, "Label %d" % i) for i in range(6, 209))
        result, events = self.execute(
            """
const snap = fl.snapshot();
const all = snap.all();
const first = all[0];
const keys = all.filter(row => row.keyboard).sort((a, b) => a.c[1] - b.c[1]);
console.log(JSON.stringify({
    first, frozen: [all, first, first.c].every(Object.isFrozen), n: all.length, cap: snap.all(999).length,
    firstTwo: snap.all(2).map(row => row.label), hasHidden: all.some(row => row.label === "Hidden"),
    selectedKeys: keys.reduce((count, row) => count + Number(row.selected && row.heading && row.checked === false), 0)
}));
""",
            tree(*raw),
        )
        self.assert_verbs(events, "ui-tree")
        self.assertEqual(
            result,
            {
                "first": {
                    "role": "field",
                    "label": "<secure field>",
                    "id": "password",
                    "c": [100, 40],
                    "disabled": False,
                    "selected": False,
                    "checked": None,
                    "heading": False,
                    "keyboard": False,
                    "value": None,
                    "placeholder": None,
                },
                "frozen": True,
                "n": 200,
                "cap": 200,
                "firstTwo": ["<secure field>", "Done"],
                "hasHidden": False,
                "selectedKeys": 1,
            },
        )

    def test_find_combines_exact_id_folded_text_regex_and_all_boolean_traits(self):
        label = "Let’s Straße"
        traits = dict(cls="UISwitch", id="target", selected=True, checked=False, p=1)
        frame = tree(
            node(1, "", cls="UIKeyboard"),
            node(2, label, **traits),
            node(3, label, **(traits | {"id": "TARGET"})),
            node(4, label, **(traits | {"selected": False})),
            node(5, label, **(traits | {"checked": True})),
            node(6, label, **(traits | {"p": -1})),
            node(7, label, **(traits | {"disabled": True})),
            node(8, label, **(traits | {"checked": None})),
            node(9, label.upper(), **traits),
            node(10, "Other", text=label, **traits),
        )
        result, events = self.execute(
            """
const snap = fl.snapshot();
const opts = {role: "switch", id: "target", text: "let's strasse", contains: "T'S STRAẞ",
              text_re: "Straße$", selected: true, checked: false, disabled: false, keyboard: true};
console.log(JSON.stringify({
    hits: snap.find(opts).map(row => row.label),
    unselected: snap.find({selected: false, disabled: true}).length,
    disabled: snap.find({disabled: true, selected: true}).length,
    checked: snap.find({checked: true, keyboard: true}).length,
    offKeyboard: snap.find({keyboard: false, checked: false}).length,
    noMixedNames: snap.find({text: "Other", contains: "strasse"}).length
}));
""",
            frame,
        )
        self.assert_verbs(events, "ui-tree")
        self.assertEqual(
            result,
            {
                "hits": [label, "Other"],
                "unselected": 0,
                "disabled": 1,
                "checked": 1,
                "offKeyboard": 1,
                "noMixedNames": 0,
            },
        )

    def test_scroll_checks_initial_frame_then_stops_on_match(self):
        initial = tree(node(1, "Top"), screen=[402, 874])
        middle = tree(node(1, "Top", c=[100, 47]), screen=[402, 874])
        end = tree(node(1, "Target"), screen=[402, 874])
        script = 'console.log(JSON.stringify(fl.scroll_until(s => fl.first(s.find({text: "Target"})))?.label));'
        result, events = self.execute(script, initial, middle, end)
        self.assertEqual(result, "Target")
        self.assert_verbs(
            events,
            "ui-tree",
            "swipe",
            "wait-stable",
            "ui-tree",
            "swipe",
            "wait-stable",
            "ui-tree",
        )
        self.assertEqual(
            events[1], ["swipe", "201.0", "655.5", "201.0", "218.5", "300"]
        )
        self.assertEqual(
            events[2],
            ["wait-stable", "app:250ms", "--or-after", "app:0.250s"],
        )
        result, events = self.execute(script, end)
        self.assertEqual(result, "Target")
        self.assert_verbs(events, "ui-tree")

    def test_scroll_stops_on_same_observation_or_cap_without_retrying(self):
        script = """
let visits = 0;
const match = fl.scroll_until(() => { visits++; return false; }, {dir: "right", max_swipes: 2, settle_ms: 0});
console.log(JSON.stringify([match, visits]));
"""
        frame = tree(node(1, "Same"), screen=[874, 402])
        for second, expected in (
            (frame | {"visited": 99}, 2),
            (tree(node(1, "Changed"), screen=[874, 402]), 3),
        ):
            with self.subTest(expected=expected):
                result, events = self.execute(script, frame, second, frame)
                self.assertEqual(result, [None, expected])
                self.assert_verbs(
                    events, "ui-tree", *("swipe", "ui-tree") * (expected - 1)
                )
                self.assertEqual(
                    events[1], ["swipe", "655.5", "201.0", "218.5", "201.0", "300"]
                )
        zero = "console.log(JSON.stringify(fl.scroll_until(() => false, {max_swipes: 0})));"
        self.assertEqual(self.execute(zero, tree()), (None, [["ui-tree"]]))

    def test_tap_and_diff_returns_one_tap_bounded_changes_and_after_alerts(self):
        before = tree(
            node(1, "Initial", id="one"),
            node(2, "Initial", id="two"),
            node(3, "Before"),
        )
        after = tree(
            node(1, "Changed", id="one"),
            node(2, "Changed", id="two"),
            node(3, "Done"),
            system_alert={"title": "Saved", "buttons": ["OK"]},
        )
        script = (
            'console.log(JSON.stringify(fl.tap_and_diff({label: "Save"}, {max: 1})));'
        )
        result, events = self.execute(script, before, after)
        self.assert_verbs(
            events, "ui-tree", "tap-label", "wait-stable", "ui-tree"
        )  # the sheet settles before the diff
        self.assertEqual(events[1], ["tap-label", "--", "Save"])
        self.assertTrue(result["changed"])
        self.assertTrue(result["settled"])
        self.assertEqual(result["diff"]["changed"][0]["after"]["label"], "Changed")
        self.assertEqual(
            result["diff"]["omitted"], {"changed": 1, "added": 1, "removed": 1}
        )
        self.assertEqual(result["alerts"]["items"][0]["title"], "Saved")
        result, events = self.execute(script, before, before)
        self.assert_verbs(events, "ui-tree", "tap-label", "wait-stable", "ui-tree")
        self.assertFalse(result["changed"])
        result, events = self.execute(
            'console.log(JSON.stringify(fl.tap_and_diff({label: "Save"}, {settle_ms: 0})));',
            before,
            before,
        )
        self.assert_verbs(events, "ui-tree", "tap-label", "ui-tree")

    def alert(
        self, title: str = "Permission", action: str = "Allow", **kwargs
    ) -> dict[str, Any]:
        return tree(
            node(1, title, cls="UIAlertController"),
            node(2, action, p=1, button=True),
            **kwargs,
        )

    def test_dismiss_alerts_uses_one_fresh_button_ref_per_distinct_prompt(self) -> None:
        frames = [
            self.alert(),
            self.alert("Next", "OK"),
            self.alert("Third", "Not Now"),
        ]
        buttons = [
            [dict(ref=ref, label=label, c=[100, 55])]
            for ref, label in [
                ("e2~s9", "Allow"),
                ("e2~g10", "OK"),
                ("e2~s11", "Not Now"),
            ]
        ]
        script = "console.log(JSON.stringify(fl.dismiss_alerts(undefined, 2)));"
        result, events = self.execute(script, *frames, buttons=buttons)
        self.assertEqual(result, ["Allow", "OK"])
        self.assert_verbs(events, "ui-tree", "look", "tap", "ui-tree", "look", "tap")
        self.assertEqual(events[1], ["look", "--only", "buttons", "--broker-frame"])
        self.assertEqual([events[i][-1] for i in (2, 5)], ["@e2~s9", "@e2~s10"])
        script = 'console.log(JSON.stringify(fl.dismiss_alerts(["Allow"])));'
        result, events = self.execute(script, frames[0], frames[0], buttons=buttons)
        self.assertEqual(result, ["Allow"])
        self.assert_verbs(events, "ui-tree", "look", "tap", "ui-tree")

    def test_dismiss_alerts_refuses_unapproved_incomplete_and_unverified_actions(
        self,
    ) -> None:
        script = "console.log(JSON.stringify(fl.dismiss_alerts()));"
        for frame in (
            self.alert(action="Don't Allow"),
            self.alert(truncated=True),
            tree(system_alert={"title": "Permission", "buttons": ["Allow"]}),
        ):
            with self.subTest(frame=frame):
                self.assertEqual(self.execute(script, frame), ([], [["ui-tree"]]))
        good = dict(ref="e2~s9", label="Allow", c=[100, 55])
        for rows in (
            [good, good | {"ref": "e3~s9"}],
            [good | {"ref": "e2"}],
            [good | {"c": [100, 56]}],
        ):
            with self.subTest(rows=rows):
                result, events = self.execute(
                    script, self.alert(), buttons=[rows], check=False
                )
                self.assertFalse(result["ok"])
                self.assertIn("expected one fresh button row", json.dumps(result))
                self.assert_verbs(events, "ui-tree", "look")

    def test_assert_clean_looks_for_visible_content_and_error_dialogs(self) -> None:
        script = "console.log(JSON.stringify(fl.assert_clean()));"
        for frame, expected in (
            (self.alert(), []),
            (
                tree(node(1, "Account", vis=False), node(2, "   ")),
                ["No visible content"],
            ),
            (
                tree(
                    node(1, "", cls="RCTRedBox"),
                    node(2, "Opaque developer overlay", p=1),
                ),
                ["Opaque developer overlay"],
            ),
            (tree(node(1, "Feed"), node(2, "", cls="LogBoxView")), ["Error dialog"]),
            (self.alert("Something went wrong", "OK"), ["Something went wrong"]),
            (
                tree(node(1, "Feed"), ax_budget_hit=True),
                ["Observation incomplete: the accessibility read hit its time budget"],
            ),
        ):
            with self.subTest(expected=expected):
                result, events = self.execute(script, frame)
                result.pop("elapsed_ms")
                self.assertEqual(
                    result,
                    {
                        "ok": not expected,
                        "issues": expected,
                        "incomplete": [expected[0].split(": ", 1)[1]]
                        if "incomplete" in str(expected)
                        else [],
                    },
                )
                self.assert_verbs(events, "ui-tree")

    def test_four_calls_run_in_one_typescript_script(self) -> None:
        result, events = self.execute(
            """
const url: string = "demo:/detail";
console.log(JSON.stringify([
    d.device.openUrl({url}).delivered,
    d.net.probe({url: "https://example.test/health"}).http_status,
    d.logs().lines.length,
    d.autopsy().verdict.kind,
]));
""",
            lang="ts",
        )
        self.assertEqual(result, [True, 204, 0, "crash"])
        self.assert_verbs(events, "open-url", "net", "logs", "autopsy")

    def test_assert_clean_checks_fatal_logs_and_planted_regressions(self) -> None:
        script = "console.log(JSON.stringify(fl.assert_clean({check_logs: true})));"
        frame = tree(node(1, "Feed"))
        logs = {
            "js": ([{"message": "crash", "level": "fatal"}], False),
            "native": (["Terminated by SIGABRT"], True),
        }
        result, calls = self.execute(script, frame, logs=logs)
        result.pop("elapsed_ms")
        incomplete = "the logs were truncated, so older entries were not inspected"
        self.assertEqual(
            result,
            {
                "ok": False,
                "incomplete": [incomplete],
                "issues": [
                    "JS errors in device logs",
                    "Fatal errors in native logs",
                    "Observation incomplete: " + incomplete,
                ],
            },
        )
        self.assert_verbs(calls, "ui-tree", "logs", "logs")
        good = {
            "js": ([{"message": "slow request", "level": "warn"}], False),
            "native": (["Recovered after timeout"], False),
        }
        clean = self.execute(script, frame, logs=good)[0]
        self.assertEqual(
            (clean["ok"], clean["issues"], clean["incomplete"]), (True, [], [])
        )
        prelude = run.goru_prelude()
        for old, new, missed in (
            ("if (check_logs)", "if (false)", "JS errors in device logs"),
            (
                "SIG(?:SEGV|ABRT|BUS|ILL|TRAP)",
                "SIG(?:SEGV|BUS|ILL|TRAP)",
                "Fatal errors in native logs",
            ),
            (
                "js?.truncated || native?.truncated",
                "js?.truncated",
                "Observation incomplete: the logs were truncated, so older entries were not inspected",
            ),
        ):
            self.assertEqual(prelude.count(old), 1)
            with (
                self.subTest(mutation=old),
                patch.object(
                    run, "goru_prelude", return_value=prelude.replace(old, new)
                ),
            ):
                mutated, _ = self.execute(script, frame, logs=logs)
                self.assertNotIn(missed, mutated["issues"])

    def test_checks_detect_planted_regressions(self) -> None:
        prelude = run.goru_prelude()
        normal = tree(node(1, "Normal"), screen=[402, 874])
        secure = tree(node(1, "Hidden password", secure=True))
        rows = [[dict(ref="e2", label="Allow", c=[100, 55])]]
        cases = (
            (
                "const visibleNames = names(raw);",
                "const visibleNames = [raw.label];",
                "console.log(JSON.stringify(fl.snapshot().all()[0].label));",
                (secure,),
                (),
                "<secure field>",
                ["ui-tree"],
            ),
            (
                "if (Snapshot.fingerprint(snap) === before)",
                "if (false)",
                "console.log(JSON.stringify(fl.scroll_until(() => false, {settle_ms: 0, max_swipes: 2})));",
                (normal, normal, normal),
                (),
                None,
                ["ui-tree", "swipe", "ui-tree"],
            ),
            (
                " || !freshRef.test(hits[0].ref?.trim())",
                "",
                'try { fl.dismiss_alerts(); } catch { console.log(JSON.stringify("refused")); }',
                (self.alert(),),
                rows,
                "refused",
                ["ui-tree", "look"],
            ),
        )
        for old, new, script, frames, buttons, value, verbs in cases:
            with self.subTest(mutation=old):
                result, events = self.execute(script, *frames, buttons=buttons)
                self.assertEqual(
                    (result, [event[0] for event in events]), (value, verbs)
                )
                escaped = lambda text: json.dumps(text)[1:-1]
                self.assertEqual(prelude.count(escaped(old)), 1)
                mutant = prelude.replace(escaped(old), escaped(new))
                with patch.object(run, "goru_prelude", return_value=mutant):
                    result, events = self.execute(
                        script, *frames, buttons=buttons, check=False
                    )
                self.assertTrue(result["ok"], result)
                observed = (result["stdout"], [event[0] for event in events])
                self.assertNotEqual(observed, (json.dumps(value) + "\n", verbs))
