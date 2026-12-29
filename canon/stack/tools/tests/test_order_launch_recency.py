"""w2-prewarm-order (12-07): the order-record pass after a new shared-cache generation records only the apps a caller launched
in the last FROSTLINE_ORDER_RECENT_DAYS days. MEASURED team box 12-06/07: each of three kit updates in 24 h made every member's
pass record every app again (idle members, shared apps never opened: 137 and 28 order launches in 24 h for two members).
Run: python3 -m unittest canon/stack/tools/tests/test_order_launch_recency.py"""

import argparse
import json
import os
import plistlib
import sys
import tempfile
import time
import unittest
from collections.abc import Callable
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
                _order_stale=lambda: list(stale),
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

    def test_items_the_pass_records_are_due(self) -> None:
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
        self.addCleanup(lambda: F.BG_DUE.unlink(missing_ok=True))
        out, spawn = self.kick(items)
        assert isinstance(out, dict)
        self.assertEqual(
            (out["state"], out["apps"]), ("due", [Path(self.apps["Used"]).name])
        )
        spawn.assert_not_called()  # the core starts it after a long pause


G1, G2 = "8" * 64, "d" * 64


class RestaleAfterANewGeneration(Fixture):
    """perf-blitz (MEASURED sealed 4.38.38, 12-14): an item queued under generation G1 was judged against G1 after G2 was
    admitted, so the record the order pass had just taken for G2 looked stale and the app was launched again, with G1's
    cache files as seeds, and its record stayed stale against G1 even after that launch."""

    def setUp(self) -> None:
        super().setUp()
        for key in (G1, G2):
            d = self.root / "dyld" / key
            d.mkdir(parents=True)
            (d / "dyld_sim_shared_cache_arm64").write_bytes(b"c")
        self.recorded: list[tuple[str, list[str]]] = []

    def record(self, name: str, key: str) -> Path:
        """the app's order record, named for the generation it maps (the fake freshness reads it back)"""
        rp = self.ra / (F.readahead_order_key(self.apps[name], None) + ".order.marshal")
        rp.write_text(key)
        return rp

    def freshness(self, record: str, dyld_root: str, key: str) -> dict[str, Any]:
        self.assertEqual(dyld_root, str(self.root / "dyld"))
        return {"stale": None if Path(record).read_text() == key else "generation"}

    def restale(
        self, items: list[tuple[str, str]], admitted: str | None
    ) -> list[dict[str, Any]]:
        for name, key in items:
            F._order_queue(self.apps[name], "", key, "generation")

        def record_one(
            me: object,
            env: object,
            rp: Path,
            old: object,
            path: Path,
            variant: object,
            gen_seeds: list[str],
            *rest: object,
            **kw: object,
        ) -> dict[str, Any]:
            seeds = [
                f
                for s in gen_seeds
                for (f,) in F.marshal.loads(Path(s).read_bytes())["files"]
            ]
            self.recorded.append((str(path), seeds))
            rp.write_text(
                Path(seeds[0]).parent.name
            )  # recorded against the generation of its seeds
            return {"app": str(path), "ok": True}

        with (
            mock.patch.multiple(
                F,
                INSTALLED=True,
                _admitted_shared_cache=lambda: admitted,
                _ra=lambda: SimpleNamespace(freshness=self.freshness),
                _bg_record_one=mock.DEFAULT,
            ) as m,
            mock.patch.object(F.CFG, "protected", self.root),
        ):
            m["_bg_record_one"].side_effect = record_one
            return F._bg_restale(["fl"], {}) or []

    def seeds(self, key: str) -> list[str]:
        return [str(self.root / "dyld" / key / "dyld_sim_shared_cache_arm64")]

    def test_an_old_generation_item_whose_record_is_current_for_the_admitted_one_is_dropped_without_a_launch(
        self,
    ) -> None:
        self.record("Used", G2)  # the order pass after the build recorded it against G2
        rows = self.restale([("Used", G1)], G2)
        self.assertEqual(self.recorded, [])
        self.assertEqual(
            rows,
            [
                {
                    "app": self.apps["Used"],
                    "variant": "",
                    "dropped": "current",
                    "rekeyed_from": G1[:12],
                }
            ],
        )
        self.assertEqual(F._order_stale_edit(lambda items: items), [])

    def test_an_old_generation_item_still_stale_is_recorded_once_with_the_admitted_generations_seeds(
        self,
    ) -> None:
        self.record("Used", G1)
        rows = self.restale([("Used", G1)], G2)
        self.assertEqual(self.recorded, [(self.apps["Used"], self.seeds(G2))])
        self.assertEqual(
            [(r["dropped"], r["now"], r["rekeyed_from"]) for r in rows],
            [("recorded", "current", G1[:12])],
        )
        self.assertEqual(F._order_stale_edit(lambda items: items), [])

    def test_none_items_admitted_key_items_and_no_admission_are_as_before(self) -> None:
        self.record("Used", G2)
        self.record("Old", G1)
        rows = self.restale([("Never", "none"), ("Used", G2), ("Old", G1)], None)
        # no admitted generation: each item is judged against its own key; 'none' is left to the app's next launch (L4-0140)
        self.assertEqual(self.recorded, [])
        self.assertEqual(
            sorted((r["app"], r["dropped"], r.get("rekeyed_from")) for r in rows),
            sorted(
                [
                    (self.apps["Used"], "current", None),
                    (self.apps["Old"], "current", None),
                ]
            ),
        )
        self.assertEqual(
            [x["key"] for x in F._order_stale_edit(lambda items: items)], ["none"]
        )
        self.recorded.clear()
        rows = self.restale([("Used", G2)], G2)
        self.assertEqual(self.recorded, [])
        self.assertEqual(
            [(r["dropped"], r.get("rekeyed_from")) for r in rows], [("current", None)]
        )
        self.assertEqual(
            [x["key"] for x in F._order_stale_edit(lambda items: items)], ["none"]
        )


class MissingRecord(Fixture):
    """a launch by name whose app has no order record queues one, but not from another iOS: the recording starts the app on
    the default one, which it may not run on"""

    def check(self, variant: str) -> tuple[dict[str, Any], list[Any]]:
        queued: list[Any] = []
        caches = {"dyld_cache": {"state": "admitted", "key": "k"}}
        with (
            mock.patch.object(F, "INSTALLED", True),
            mock.patch.object(F, "own_app_run", return_value=str(self.root)),
            mock.patch.object(F, "_launch_caches", return_value=caches),
            mock.patch.object(F, "_is_added_app", return_value=True),
            mock.patch.object(F, "_order_variant", return_value={"decided": None}),
            mock.patch.object(
                F, "_order_queue", side_effect=lambda *a: queued.append(a)
            ),
        ):
            got = F._order_check(
                {}, SimpleNamespace(app=self.apps["Used"], variant=variant)
            )
        return got, queued

    def test_the_default_iOS_queues_it(self) -> None:
        for variant in ("", "axlazy"):
            got, queued = self.check(variant)
            self.assertEqual((got["state"], got.get("queued")), ("missing", True))
            self.assertEqual(queued, [(self.apps["Used"], "", "k", "missing")])

    def test_another_iOS_does_not(self) -> None:
        for variant in ("runtime.x", "axlazy+runtime.x"):
            got, queued = self.check(variant)
            self.assertEqual(
                (got["state"], got.get("queued"), queued), ("missing", None, [])
            )

    def started(
        self, runtime: str | None, variant: str | None = None
    ) -> tuple[str, str]:
        """(what the reader does, the record it does it with) at the beginning of an `up` of Used, before its variant is staged"""
        made: list[list[str]] = []
        with (
            mock.patch.object(F, "INSTALLED", True),
            mock.patch.object(F, "readahead_dir", return_value=self.ra),
            mock.patch.object(
                F.subprocess, "Popen", side_effect=lambda argv, **_: made.append(argv)
            ),
        ):
            F.readahead_start(
                SimpleNamespace(app=self.apps["Used"], variant=variant, runtime=runtime)
            )
        verb = made[0][made[0].index(str(F.READAHEAD_TOOL)) + 1]
        at = made[0].index(verb) + (1 if verb == "trace" else 2)
        return verb, Path(made[0][at]).name.removesuffix(".order.marshal")

    def test_a_start_on_another_iOS_reads_and_writes_a_record_of_its_own(self) -> None:
        app = self.apps["Used"]
        here, there = (F.readahead_order_key(app, v) for v in (None, "runtime.x"))
        self.assertEqual(self.started(None), ("replay-order", here))
        self.assertEqual(self.started("x"), ("replay-order", there))
        self.assertEqual(
            self.started("x", "axlazy")[1],
            F.readahead_order_key(app, "axlazy+runtime.x"),
        )
        stale = [{"app": app, "variant": "", "key": "k", "why": "cache", "at": 1}]
        with mock.patch.object(
            F, "_order_stale_edit", side_effect=lambda fn: fn(stale)
        ):
            # the default iOS's record is due: a start on the other one leaves it alone, and does not record in its place
            self.assertEqual(self.started("x"), ("replay-order", there))
            self.assertEqual(self.started(None), ("trace", here))
            stale[0]["variant"] = "runtime.x"
            self.assertEqual(self.started("x"), ("trace", there))
            self.assertEqual(self.started(None), ("replay-order", here))

    def test_a_start_on_another_iOS_takes_its_own_item_and_its_own_cache(self) -> None:
        both = [
            {"app": self.apps["Used"], "variant": v, "why": "cache"}
            for v in ("", "runtime.x")
        ]
        for runtime, left in ((None, "runtime.x"), ("x", "")):
            kept = list(both)

            def edit(
                fn: Callable[[list[Any]], list[Any]], kept: list[Any] = kept
            ) -> list[Any]:
                kept[:] = fn(kept)
                return kept

            with mock.patch.object(F, "_order_stale_edit", side_effect=edit):
                self.assertEqual(self.started(runtime)[0], "trace")
            self.assertEqual([x["variant"] for x in kept], [left])
        with mock.patch.object(F, "_order_gen_last", return_value=None) as last:
            self.started("x")
            self.started(None)
        self.assertEqual([c.args[1] for c in last.call_args_list], ["runtime.x", None])

    def spawned(self, variant: str) -> dict[str, Any]:
        """the launch log after a start of Used with VARIANT"""
        F._order_launches()
        with (
            mock.patch.object(F, "INSTALLED", True),
            mock.patch.object(F, "_order_check"),
            mock.patch.dict(os.environ, {"FROSTLINE_ORDER_CHECK": "sync"}),
        ):
            F._order_check_spawn(
                {"run": str(self.root / "run")},
                SimpleNamespace(app=self.apps["Used"], variant=variant),
            )
        return self.log()["apps"]

    def test_only_a_start_on_the_default_iOS_is_noted_for_the_pass(self) -> None:
        self.assertEqual(self.spawned("axlazy+runtime.x"), {})
        self.assertEqual(list(self.spawned("axlazy")), [self.apps["Used"]])

    def test_a_version_with_a_zero_more_is_the_same_version(self) -> None:
        app = Path(self.apps["Used"])
        with mock.patch.object(F, "R", self.root):
            for here, needs, newer in (
                ("26.5", "26.5.0", False),
                ("26.5", "26.5.1", True),
                ("26.5.1", "26.5", False),
                ("26.5", "26", False),
                ("26.5", "26.10", True),
                ("26.5", "27", True),
            ):
                machine = {"generation": {"runtime_version": here}}
                (self.root / "machine.json").write_text(json.dumps(machine))
                info = plistlib.dumps({"MinimumOSVersion": needs})
                (app / "Info.plist").write_bytes(info)
                self.assertEqual(
                    F._too_new_here(app), needs if newer else None, (here, needs)
                )

    def test_the_pass_leaves_out_an_app_that_needs_a_later_iOS(self) -> None:
        for name, needs in (("Used", "27.0"), ("Old", "26.5"), ("Never", "x")):
            info = {"MinimumOSVersion": needs}
            (Path(self.apps[name]) / "Info.plist").write_bytes(plistlib.dumps(info))
        machine = {"generation": {"runtime_version": "26.5"}}
        (self.root / "machine.json").write_text(json.dumps(machine))
        started: list[str] = []

        def record(
            me: object, env: object, path: Path, *rest: object, **k: object
        ) -> dict[str, Any]:
            started.append(path.name)
            return {"app": str(path), "ok": True}

        def one(name: str, variant: str | None) -> dict[str, Any]:
            rp = self.ra / "r.order.marshal"
            return F._bg_record_one(
                [], {}, rp, None, Path(self.apps[name]), variant, []
            )

        with (
            mock.patch.object(F, "R", self.root),
            mock.patch.object(F, "_order_held", return_value=None),
            mock.patch.object(F, "_prewarm_order", side_effect=record),
            mock.patch.object(F, "_kbd_foreground_since", return_value=False),
            mock.patch.object(F, "_bg_cpus", return_value="0"),
        ):
            left = one("Used", None)
            self.assertIn("needs iOS 27.0", left["current"])
            self.assertEqual(F._reorder_pending([left]), [])
            one("Used", "axlazy+runtime.x")  # that one is recorded on its own iOS
            one("Old", None)
            one("Never", None)
            (self.root / "machine.json").unlink()
            one("Used", None)
        self.assertEqual(
            started, [n + ".app" for n in ("Used", "Old", "Never", "Used")]
        )


if __name__ == "__main__":
    unittest.main()
