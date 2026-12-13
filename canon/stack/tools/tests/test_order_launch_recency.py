"""w2-prewarm-order (12-07): the order-record pass after a new shared-cache generation records only the apps a caller launched
in the last FROSTLINE_ORDER_RECENT_DAYS days. MEASURED team box 12-06/07: each of three kit updates in 24 h made every member's
pass record every app again (idle members, shared apps never opened: 137 and 28 order launches in 24 h for two members).
Run: python3 -m unittest canon/stack/tools/tests/test_order_launch_recency.py"""

import argparse
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest import mock

from _scratch import scratch_dir

HERE = Path(__file__).resolve().parents[1]
os.environ.setdefault("FROSTLINE_HOME", str(HERE.parent.parent))
os.environ.setdefault("FROSTLINE_STATE", scratch_dir(prefix="fl-order-recent-"))
sys.path.insert(0, str(HERE))
sys.argv = ["frostline"]
sys.dont_write_bytecode = True
import frostline_core as F  # noqa: E402
from frostline_commands import lifecycle  # noqa: E402


class Fixture(unittest.TestCase):
    def setUp(self) -> None:
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.root = Path(t.name)
        self.ra = self.root / "readahead"
        self.ra.mkdir()
        self.apps = {}
        for name in ("Used", "Old", "Never"):
            p = self.root / "apps" / (name + ".app")
            p.mkdir(parents=True)
            self.apps[name] = str(p.resolve())
        for p in (
            mock.patch.object(F, "readahead_dir", return_value=self.ra),
            mock.patch.dict(os.environ, {"FROSTLINE_BG_REORDER": "on"}),
        ):
            p.start()
            self.addCleanup(p.stop)
        os.environ.pop("FROSTLINE_READAHEAD_TRACE", None)

    def log(self) -> dict[str, Any]:
        return json.loads((self.ra / ".launched.json").read_text())

    def run_pass(
        self, setup: tuple[str, ...] = ()
    ) -> tuple[list[dict[str, Any]], list[str]]:
        recorded: list[str] = []

        def record_one(
            me: object,
            env: object,
            rp: object,
            old: object,
            path: Path,
            *rest: object,
            **kw: object,
        ) -> dict[str, Any]:
            recorded.append(str(path))
            return {"app": str(path), "ok": True}

        with (
            mock.patch.object(
                F.H, "list_apps", return_value=[{"path": p} for p in self.apps.values()]
            ),
            mock.patch.object(
                F, "_setup_order_apps", return_value=[{"path": x} for x in setup]
            ),
            mock.patch.object(F, "_bg_record_one", side_effect=record_one),
        ):
            rows = F._bg_reorder_apps(
                ["fl"], {}, self.ra, "/dyld/" + "1" * 64 + "/", []
            )
        return rows, recorded


class PassAfterABuild(Fixture):
    def test_records_only_recently_launched_apps_and_idle_ones_are_not_pending(
        self,
    ) -> None:
        now = time.time()
        (self.ra / ".launched.json").write_text(
            json.dumps(
                {
                    "since": now - 30 * 86400,
                    "apps": {
                        self.apps["Used"]: now - 3600,
                        self.apps["Old"]: now - 8 * 86400,
                    },
                }
            )
        )
        rows, recorded = self.run_pass()
        self.assertEqual(recorded, [self.apps["Used"]])
        idle = {r["app"] for r in rows if r.get("idle")}
        self.assertEqual(idle, {self.apps["Old"], self.apps["Never"]})
        self.assertEqual(
            F._reorder_pending(rows), []
        )  # an idle app never makes the next `down` start a pass
        self.assertNotIn(
            self.apps["Old"], self.log()["apps"]
        )  # launches older than the window are dropped from the log

    def test_a_new_log_records_every_app_once_then_only_launched_ones(self) -> None:
        rows, recorded = self.run_pass()
        self.assertEqual(sorted(recorded), sorted(self.apps.values()))
        self.assertFalse(any(r.get("idle") for r in rows))
        self.assertIn("since", self.log())
        _, recorded = (
            self.run_pass()
        )  # the next kit's build, no launch since: nothing is recorded
        self.assertEqual(recorded, [])

    def test_window_follows_the_environment(self) -> None:
        now = time.time()
        (self.ra / ".launched.json").write_text(
            json.dumps(
                {"since": now - 86400, "apps": {self.apps["Used"]: now - 3 * 86400}}
            )
        )
        with mock.patch.object(F, "ORDER_RECENT_S", 2 * 86400):
            _, recorded = self.run_pass()
        self.assertEqual(recorded, [])

    def test_setups_deferred_app_is_recorded_while_it_has_no_record(self) -> None:
        settings = self.root / "Preferences.app"
        settings.mkdir()
        (self.ra / ".launched.json").write_text(
            json.dumps({"since": time.time(), "apps": {}})
        )  # an `up` during the build
        _, recorded = self.run_pass(setup=(str(settings),))
        self.assertEqual(recorded, [str(settings.resolve())])
        (
            self.ra / (F.readahead_order_key(str(settings), None) + ".order.marshal")
        ).write_bytes(b"x")
        rows, recorded = self.run_pass(
            setup=(str(settings),)
        )  # recorded once: the next generation's pass leaves it
        self.assertEqual(recorded, [])
        self.assertIn(
            str(settings.resolve()), {r["app"] for r in rows if r.get("idle")}
        )

    def test_an_added_app_counts_as_launched(self) -> None:
        (self.ra / ".launched.json").write_text(
            json.dumps({"since": time.time(), "apps": {}})
        )
        host = mock.MagicMock(_order_launches=F._order_launches)
        with mock.patch.object(lifecycle, "_ls_prep", return_value={}):
            lifecycle.warm_app(
                argparse.Namespace(
                    app=self.apps["Never"], no_warm=True, bundle_id=None
                ),
                host,
            )
        _, recorded = self.run_pass()
        self.assertEqual(recorded, [self.apps["Never"]])


class LaunchLog(Fixture):
    def spawn(self, run: str, **s: object) -> None:
        with (
            mock.patch.object(F, "INSTALLED", True),
            mock.patch.object(F, "_order_check", return_value={}),
            mock.patch.dict(os.environ, {"FROSTLINE_ORDER_CHECK": "sync"}),
        ):
            F._order_check_spawn(
                dict({"run": "/state/runs/" + run, "id": "x"}, **s),
                SimpleNamespace(app=self.apps["Used"], variant=None),
            )

    def test_a_callers_launch_is_noted_the_kits_own_are_not(self) -> None:
        for run in (
            "prewarm-order-089f53ff-1796577899",
            "prewarm-order-again-089f53ff-1",
            "prewarm-20261207T115733-089f53",
            "bgcache-20261207T115812",
            "lsprep-20261129T051909",
        ):
            self.spawn(run)
        self.assertFalse((self.ra / ".launched.json").exists())
        with mock.patch.dict(os.environ, {"FROSTLINE_READAHEAD_TRACE": "1"}):
            self.spawn("agent-20261207T000034-260709566")
        self.assertFalse((self.ra / ".launched.json").exists())
        self.spawn("agent-20261207T000034-260709566-jl89-a1")
        self.assertIn(self.apps["Used"], self.log()["apps"])

    def test_a_launch_that_records_its_own_order_is_noted(self) -> None:
        self.spawn("agent-1", readahead_trace_stop="/ra/.trace-1.stop")
        self.assertIn(self.apps["Used"], self.log()["apps"])

    def test_since_is_kept_across_launches(self) -> None:
        self.spawn("agent-1")
        since = self.log()["since"]
        (self.ra / ".launched.json").write_text(
            json.dumps(dict(self.log(), since=since - 100))
        )
        self.spawn("agent-2")
        self.assertEqual(self.log()["since"], since - 100)


class KickAfterDown(Fixture):
    def kick(self, stale: list[dict[str, Any]]) -> tuple[object, mock.MagicMock]:
        with (
            mock.patch.multiple(
                F,
                INSTALLED=True,
                DEVICE="d1",
                _bg_busy=lambda: False,
                _bg_record=lambda: {"state": "done", "app": "/s"},
                _order_stale_edit=lambda fn: list(stale),
                _kbd_needed=lambda: None,
            ),
            mock.patch.object(
                F, "_cache_spawn", return_value={"state": "building"}
            ) as spawn,
        ):
            return F._cache_reorder_kick(), spawn

    def test_items_left_to_their_apps_next_launch_start_no_job(self) -> None:
        none = [
            {
                "app": self.apps["Old"],
                "variant": "",
                "key": "none",
                "why": "provisional",
                "at": 1796426406,
            }
        ]
        out, spawn = self.kick(none)
        self.assertIsNone(out)
        spawn.assert_not_called()

    def test_items_the_pass_records_start_it(self) -> None:
        items = [
            {
                "app": self.apps["Old"],
                "variant": "",
                "key": "none",
                "why": "provisional",
                "at": 1,
            },
            {
                "app": self.apps["Used"],
                "variant": "",
                "key": "1" * 64,
                "why": "generation",
                "at": 2,
            },
        ]
        out, spawn = self.kick(items)
        self.assertEqual(out, {"state": "building", "stale": 1})
        self.assertEqual(spawn.call_args.args[0], self.apps["Used"])
        self.assertTrue(spawn.call_args.kwargs["reorder_only"])


if __name__ == "__main__":
    unittest.main()
