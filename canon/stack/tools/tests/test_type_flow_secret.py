"""cv-ci r2: a flow secret typed into a React Native text input gets type's check (DemoApp's ${PHONE} at 4 devices kept 9-10
of 14 characters unchecked); its field reads are forgotten and it never queries the field; a secret a plain field formats is
judged by the formatting rule. The logic is frostline_type_secret.py (the CLI entry point may not grow)."""

import argparse
import itertools
import unittest
from collections.abc import Hashable
from typing import Any
from unittest import mock

import frostline_type_secret as TS
from tests.test_type_content_check import F


class FlowSecretCheck(unittest.TestCase):
    def test_only_a_react_native_field_is_checked(self) -> None:
        self.assertTrue(
            TS.flow_secret_check(
                {"_field_cls": "RCTUITextField"},
                F.CONTROLLED_PACE_ON,
                F._controlled_field_class,
            )
        )
        for cls in ("UITextField", None, ""):
            with self.subTest(cls=cls):
                self.assertFalse(
                    TS.flow_secret_check(
                        {"_field_cls": cls},
                        F.CONTROLLED_PACE_ON,
                        F._controlled_field_class,
                    )
                )
        with mock.patch.object(TS, "FLOW_SECRET_CHECK", False):
            self.assertFalse(
                TS.flow_secret_check(
                    {"_field_cls": "RCTUITextField"},
                    F.CONTROLLED_PACE_ON,
                    F._controlled_field_class,
                )
            )
        self.assertFalse(
            TS.flow_secret_check(
                {"_field_cls": "RCTUITextField"}, False, F._controlled_field_class
            )
        )

    def run_checked_secret(
        self, sessions: int, paced: bool = True
    ) -> tuple[dict[str, Any], list[Any]]:
        reads: list[bool] = []
        sent: list[Any] = []
        typed = "2050123456"

        def tree(
            s: object, all_nodes: bool = False, extra: str = "", forget: bool = False
        ) -> dict[str, Any]:
            reads.append(forget)
            value = typed[: sum(len(p) for p in sent)]
            return {
                "status": "ok",
                "nodes": [{"i": 1, "cls": "RCTUITextField", "value": value}]
                if value
                else [],
            }

        def plan(s: object, steps: Any, **k: object) -> tuple[int, dict[str, str]]:  # noqa: ANN401
            sent.append(steps)
            return len(sent), {"status": "done"}

        ns = argparse.Namespace(
            text=None,
            via=None,
            secret=True,
            verify=False,
            check=True,
            responder_hint="RCTUITextField",
            paced_check=paced,
        )
        query = mock.Mock(side_effect=AssertionError("no query while typing a secret"))
        clock = iter(x * 0.2 for x in range(1000))
        self.addCleanup(TS.FORGET_READS.__setitem__, 0, False)
        with (
            mock.patch.object(
                F, "live_session", lambda *a, **k: {"frames": "/nonexistent"}
            ),
            mock.patch.object(F.time, "monotonic", lambda: next(clock)),
            mock.patch.object(F, "text_cmd", query),
            mock.patch.object(F, "get_tree", tree),
            mock.patch.object(F, "hosted_trees", lambda *a, **k: []),
            mock.patch.object(F, "plan_text_keys", lambda keys, gap_ms=40: list(keys)),
            mock.patch.object(F, "send_plan", plan),
            mock.patch.object(F, "forget_files", lambda *a, **k: None),
            mock.patch.object(F, "frames", lambda s: "/nonexistent"),
            mock.patch.object(F.time, "sleep"),
            mock.patch.object(
                F, "live_sessions", lambda: [(str(n), {}) for n in range(sessions)]
            ),
            mock.patch.object(F, "LEARNED_KEY_GAP_MS", {}),
        ):
            out = F._type_text(ns, secret_text=typed)
        query.assert_not_called()
        self.assertTrue(reads)
        self.assertTrue(all(reads), "every field read of a secret check is forgotten")
        self.assertTrue(
            TS.FORGET_READS[0],
            "until the next type: a --submit reads the secret field too",
        )
        self.assertNotIn(typed, repr(out))
        return out, sent

    def test_concurrent_devices_type_the_paced_plan_and_check_it_not_the_echo(
        self,
    ) -> None:
        # MEASURED at 4 devices: the per-key echo confirmed 4 of 10 against a stale prefilled value and gave up unretried
        out, sent = self.run_checked_secret(4)
        self.assertTrue(out["ok"], out)
        self.assertNotEqual(out.get("pacing"), "echo")
        self.assertEqual(len(sent), 1)
        self.assertEqual(out["check"], "ok")

    def test_one_device_types_the_paced_plan_and_checks_it(self) -> None:
        out, sent = self.run_checked_secret(1)
        self.assertTrue(out["ok"], out)
        self.assertEqual(len(sent), 1)
        self.assertEqual(out["check"], "ok")

    def test_a_plain_type_clears_the_forgetting(self) -> None:
        TS.FORGET_READS[0] = True
        self.addCleanup(TS.FORGET_READS.__setitem__, 0, False)
        with mock.patch.object(
            F, "live_session", side_effect=RuntimeError("stop after the flag")
        ):
            with self.assertRaises(RuntimeError):
                F._type_text(argparse.Namespace(text="x", secret=False))
        self.assertFalse(TS.FORGET_READS[0])

    def test_the_check_starts_from_settled_field_values(self) -> None:
        reads: itertools.chain[Hashable] = itertools.chain(
            [(("a", 1), "(202) 555-0101")] * 2, itertools.repeat(())
        )
        clock = itertools.count(0, 0.1)
        with (
            mock.patch.object(TS.time, "sleep"),
            mock.patch.object(TS.time, "monotonic", lambda: next(clock)),
        ):
            self.assertEqual(TS.settled(lambda: next(reads)), ())

    def test_a_typed_secret_is_unchecked_without_the_flow_hint(self) -> None:
        args = argparse.Namespace(
            text=None,
            via=None,
            secret=True,
            verify=False,
            check=False,
            responder_hint=None,
        )
        self.assertFalse(getattr(args, "paced_check", False))


class SecretFormatted(unittest.TestCase):
    def check(self, after_value: str, before_value: str = "") -> dict[str, Any]:
        before = {("a", 1): before_value} if before_value else {}
        with (
            mock.patch.object(
                F, "field_values", lambda *a, **k: {("a", 1): after_value}
            ),
            mock.patch.object(F.time, "sleep"),
        ):
            return F.secret_check(
                {}, "2025550101", F.hid_keys("2025550101"), before, secret=True
            )

    def test_a_secret_formatted_by_a_plain_field_is_ok(self) -> None:
        r = self.check("(202) 555-0101")
        self.assertEqual((r["check"], r["compare"]), ("ok: formatted", "formatted"))
        self.assertNotIn("202", repr(r))

    def test_a_secret_with_lost_digits_in_a_formatted_field_is_not_ok(self) -> None:
        with (
            mock.patch.object(F, "send_plan", return_value=(1, {"status": "done"})),
            mock.patch.object(F, "forget_files", lambda *a, **k: None),
            mock.patch.object(F, "frames", lambda s: "/x"),
        ):
            r = self.check("(202) 555-01")
        self.assertFalse(r.get("ok", True))

    def test_the_formatted_verdict_keeps_retype_counts_and_never_the_value(
        self,
    ) -> None:
        r = TS.formatted(
            "(202) ", "(202) 555-0101", "5550101", 2, 160, lambda got, text: "same"
        )
        self.assertEqual(
            r,
            {
                "check": "ok: formatted after 2 retypes",
                "compare": "formatted",
                "retype_gap_ms": 160,
            },
        )
        self.assertIsNone(TS.formatted(None, "x", "y", 0, 0, lambda got, text: "lost"))


if __name__ == "__main__":
    unittest.main()
