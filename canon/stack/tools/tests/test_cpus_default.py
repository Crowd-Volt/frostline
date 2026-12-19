"""density-2x r3: a device `up` without --cpus shares the host CPUs (--cpus share), and a `--cpus N` device's CPUs stay
dedicated against those default devices: a share device launched beside one leaves its CPUs out, and a
count launched beside share devices moves them off its CPUs."""

import argparse
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path
from typing import Any, cast
from unittest import mock

from _scratch import scratch_dir

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ["FROSTLINE_HOME"] = str(Path(__file__).resolve().parents[2])
os.environ.setdefault("FROSTLINE_STATE", scratch_dir(prefix="cpus-default-"))
sys.argv = ["frostline"]
import frostline_core as F  # noqa: E402
from _scratch import run_folder_tmp  # noqa: E402
from frostline_commands import up_effects  # noqa: E402
from frostline_commands.host import Host  # noqa: E402

run_folder_tmp()  # fixtures in a device run folder: its guest files are opened beneath it


def dev(
    name: str, mode: str, cpus: list[int] | None = None, **extra: object
) -> tuple[str, dict[str, Any]]:
    return (
        "k-" + name,
        dict(
            {
                "device": name,
                "id": "s-" + name,
                "t_up": 1.0,
                "cpus": cpus,
                "cpu_budget": {"mode": mode, "cpus": "0-7", "slots": 2},
            },
            **extra,
        ),
    )


def args(**kw: object) -> argparse.Namespace:
    return argparse.Namespace(**kw)


def fake_host(**kw: object) -> Host:
    return cast("Host", types.SimpleNamespace(**kw))


class Alloc(unittest.TestCase):
    def alloc(
        self, want: str, live: list[tuple[str, dict[str, Any]]]
    ) -> tuple[Any, dict[str, Any], list[Any]]:
        moved = []
        with (
            mock.patch.object(F, "host_cpus", return_value=list(range(8))),
            mock.patch.object(F, "_sessions_reserving", return_value=live),
            mock.patch.object(F, "DEVICE", "new"),
            mock.patch.object(
                F,
                "repin_device",
                side_effect=lambda k, x, b, n: (
                    moved.append((x["device"], b)) or {"to": b}
                ),
            ),
        ):
            cpus, rec = F.allocate_cpus(want, 0)
        return cpus, rec, moved

    def test_share_alone_keeps_the_runner_default(self) -> None:
        # density-5 R3: a device that starts alone leaves the host its reserved CPUs
        cpus, rec, moved = self.alloc("share", [])
        self.assertEqual((cpus, rec["mode"], moved), (None, "share", []))

    def test_share_beside_other_devices_runs_on_every_cpu(self) -> None:
        # density-5 R3: the default list left CPUs 0-1 idle at 2-8 devices; a share device still on it moves too
        cpus, rec, moved = self.alloc(
            "share", [dev("d1", "share"), dev("d2", "auto", [4, 5, 6, 7])]
        )
        self.assertEqual(
            (cpus, rec["mode"], rec["cpus"]), (list(range(8)), "share", "0-7")
        )
        self.assertEqual(moved, [("d1", list(range(8)))])

    def test_a_second_share_device_beside_one_on_the_default_list(self) -> None:
        # SEC-REV-2519 C2: the common case, device 2 beside a device 1 that started alone and holds no list
        cpus, rec, moved = self.alloc("share", [dev("d1", "share")])
        self.assertEqual((cpus, rec["cpus"]), (list(range(8)), "0-7"))
        self.assertEqual(moved, [("d1", list(range(8)))])

    def test_a_share_device_already_on_a_list_is_not_moved_again(self) -> None:
        cpus, rec, moved = self.alloc("share", [dev("d1", "share", list(range(8)))])
        self.assertEqual((cpus, moved), (list(range(8)), []))

    def test_cpus_all_runs_on_every_host_cpu(self) -> None:
        cpus, rec, moved = self.alloc("all", [])
        self.assertEqual(
            (cpus, rec["mode"], rec["cpus"]), (list(range(8)), "all", "0-7")
        )

    def test_a_count_treats_an_all_device_as_shared(self) -> None:
        cpus, rec, moved = self.alloc("2", [dev("d1", "all", list(range(8)))])
        self.assertEqual(cpus, [6, 7])
        self.assertEqual(moved, [("d1", [0, 1, 2, 3, 4, 5])])

    def test_auto_does_not_treat_an_all_list_as_fixed(self) -> None:
        cpus, rec, moved = self.alloc("auto", [dev("d1", "all", list(range(8)))])
        self.assertEqual(rec["shared_with_fixed"], 0)

    def test_share_beside_a_count_leaves_the_counted_cpus_out(self) -> None:
        cpus, rec, moved = self.alloc(
            "share", [dev("d1", "count", [6, 7]), dev("d2", "list", [0, 1])]
        )
        self.assertEqual(
            cpus, [0, 1, 2, 3, 4, 5]
        )  # only a count is dedicated; a list is not
        self.assertEqual(
            (rec["mode"], rec["cpus"], rec["dedicated"]), ("share", "0-5", "6-7")
        )
        self.assertLessEqual(rec["pool_cpus"], len(cpus))
        self.assertEqual(moved, [])

    def test_share_when_every_cpu_is_counted_is_refused(self) -> None:
        with self.assertRaises(F.Fail) as e:
            self.alloc("share", [dev("d1", "count", list(range(8)))])
        self.assertEqual(e.exception.kind, "full")

    def test_a_count_moves_share_devices_off_its_cpus(self) -> None:
        with (
            tempfile.TemporaryDirectory() as td
        ):  # d1's runner chose 2-7 (its result.json); d2 was already re-listed to 0-5
            (Path(td) / "result.json").write_text('{"cpu_list": {"cpus": "2-7"}}')
            cpus, rec, moved = self.alloc(
                "2",
                [
                    dev("d1", "share", app_run=td),
                    dev("d2", "share", [0, 1, 2, 3, 4, 5]),
                ],
            )
        self.assertEqual(cpus, [6, 7])
        self.assertEqual(
            moved, [("d1", [2, 3, 4, 5])]
        )  # d2 already holds none of 6,7: nothing to move
        self.assertEqual(set(rec["moved"]), {"d1"})

    def test_a_share_device_wholly_on_the_counted_cpus_moves_to_every_free_cpu_left(
        self,
    ) -> None:
        cpus, rec, moved = self.alloc(
            "2", [dev("d1", "share", [6, 7]), dev("d2", "list", [0])]
        )
        self.assertEqual(
            (cpus, moved), ([6, 7], [("d1", [1, 2, 3, 4, 5])])
        )  # not the list's CPU 0 either

    def test_a_share_pool_is_never_larger_than_its_cpus(self) -> None:
        cpus, rec, _ = self.alloc("share", [dev("d1", "count", [1, 2, 3, 4, 5, 6, 7])])
        self.assertEqual((cpus, rec["pool_cpus"]), ([0], 1))

    def test_a_count_keeps_one_cpu_for_live_share_devices(self) -> None:
        with self.assertRaises(F.Fail):
            self.alloc("8", [dev("d1", "share")])

    def test_auto_does_not_treat_a_share_list_as_fixed(self) -> None:
        _, rec, _ = self.alloc(
            "auto", [dev("d1", "share", [0, 1, 2, 3, 4, 5]), dev("d2", "count", [6, 7])]
        )
        self.assertEqual(rec["mode"], "auto")
        self.assertFalse(
            set(F._cpu_set(rec["cpus"])) & {6, 7}
        )  # steered off the count only

    def test_repin_of_a_share_device_without_a_list_names_where_it_was(self) -> None:
        with (
            mock.patch.object(F, "_device_pids", return_value=([], "no unit")),
            mock.patch.object(F.SS, "read", return_value=None),
        ):
            out = F.repin_device(
                "k",
                {
                    "device": "d1",
                    "cpus": None,
                    "cpu_budget": {"mode": "share", "cpus": "0-7"},
                },
                [0, 1],
                2,
            )
        self.assertEqual((out["from"], out["to"]), ("0-7", "0-1"))

    def test_cpu_burst_never_widens_a_share_device_onto_counted_cpus(self) -> None:
        s = {"cpus": [0, 1, 2, 3, 4, 5], "cpu_budget": {"mode": "share"}}
        with (
            mock.patch.object(F, "cpu_burst_enabled", return_value=True),
            mock.patch.object(F, "host_cpus", return_value=list(range(8))),
            mock.patch.object(F, "_unit_cgroup_dir", return_value=Path("/nonexistent")),
            mock.patch.object(F, "_set_unit_affinity") as widen,
        ):
            self.assertFalse(F.CpuBurst(s).start().on)
            widen.assert_not_called()
            F.CpuBurst(
                dict(s, cpu_budget={"mode": "auto"})
            ).start()  # an auto block still bursts (unchanged)
            widen.assert_called_once()


class UpDefault(unittest.TestCase):
    def test_a_device_up_asks_for_share_and_a_solo_up_for_none(self) -> None:
        dev_host, solo = (
            fake_host(DEVICE="d1"),
            fake_host(DEVICE=None),
        )
        a = args(cpus=None)
        self.assertEqual(up_effects.cpu_want(a, dev_host), "share")
        self.assertIsNone(up_effects.cpu_want(a, solo))
        self.assertEqual(up_effects.cpu_want(args(cpus="2"), dev_host), "2")

    def test_publish_session_passes_the_default_to_allocate_cpus(self) -> None:
        seen = []
        with tempfile.TemporaryDirectory() as td:
            host = fake_host(
                DEVICE="d1",
                AGENT_ROOT=Path(td),
                capacity_check=lambda evict, app=None, uncached=False: None,
                allocate_cpus=lambda want, slots: (
                    seen.append(want) or ([0, 1], {"mode": want, "pool_cpus": 1})
                ),
                write_session=lambda s: seen.append(dict(s)),
            )
            a = args(cpus=None, standby=False, label=None)
            up_effects.publish_session(
                a, host, {}, up_effects.cpu_want(a, host), 0, None
            )
        self.assertEqual(seen[0], "share")
        self.assertEqual(seen[1]["cpus"], [0, 1])

    def test_the_check_under_the_lock_prices_an_opt_in_runtime_uncached(self) -> None:
        # 3.0 GB free and no answer from the core: room for a cached device (1.5 + 1.0 GB), not an uncached one (2.5 + 1.0)
        with (
            tempfile.TemporaryDirectory() as td,
            mock.patch.object(F, "DEVICE", "d1"),
            mock.patch.object(F, "INSTALLED", True),
            mock.patch.object(F, "_admitted_shared_cache", lambda: "k" * 64),
            mock.patch.object(F, "_bg_building", lambda: False),
            mock.patch.object(F, "_mem_available_gb", lambda: 3.0),
            mock.patch.object(F, "_holders", lambda: []),
            mock.patch.object(F.FC, "team_box", lambda unreadable=True: False),
            mock.patch.object(
                F, "_admit", lambda app=None, hold=False: ("absent", "no core")
            ),
        ):
            written = []
            host = fake_host(
                DEVICE="d1",
                AGENT_ROOT=Path(td),
                capacity_check=F.capacity_check,
                allocate_cpus=lambda want, slots: ([0, 1], {"mode": want}),
                write_session=written.append,
            )
            up_effects.publish_session(
                args(runtime=None, standby=False, label=None),
                host,
                {},
                "share",
                0,
                None,
            )
            self.assertEqual(len(written), 1)
            with self.assertRaises(F.Fail) as e:
                up_effects.publish_session(
                    args(runtime="ios-99.0-99Z99-arm64", standby=False, label=None),
                    host,
                    {},
                    "share",
                    0,
                    None,
                )
        self.assertEqual(
            (e.exception.kind, e.exception.extra["limit"]["name"]), ("full", "memory")
        )
        self.assertEqual(len(written), 1)  # the refused up wrote no session

    def test_runner_env_for_each_budget(self) -> None:
        text = F.cpu_text
        cases = [
            (
                {"cpus": [0, 1], "cpu_budget": {"mode": "share", "pool_cpus": 1}},
                {"FROSTLINE_CPU_LIST": "0-1", "FROSTLINE_CPU_BUDGET": "1"},
            ),
            (
                {"cpu_budget": {"mode": "share", "pool_cpus": 2}},
                {"FROSTLINE_CPU_BUDGET": "2"},
            ),
            (
                {"cpus": [4, 5], "cpu_budget": {"mode": "auto"}},
                {"FROSTLINE_CPU_LIST": "4-5"},
            ),
        ]
        for s, want in cases:
            env = {"FROSTLINE_CPU_LIST": "stale", "FROSTLINE_CPU_BUDGET": "9", "X": "1"}
            up_effects.cpu_env(env, s, text)
            self.assertEqual(env, dict(want, X="1"))


if __name__ == "__main__":
    unittest.main()
