"""tenancy P5: frostline_migrate_team.py, the plan that moves a 4.38 team box to per-member state. The plan is pure data: every rule that
decides where a member's apps, app data and runs go is a test here; the copy itself is proved on a lab (a real tar between two users).
Run: python3 -m unittest canon/stack/tools/tests/test_migrate_team.py"""

import sys
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

TOOLS = Path(__file__).resolve().parents[1]
sys.dont_write_bytecode = True
sys.path.insert(0, str(TOOLS))
import frostline_migrate_team as M  # noqa: E402

MEMBERS: list[dict[str, Any]] = [
    {"name": "alice", "uid": 1003, "home": "/home/alice"},
    {"name": "bob", "uid": 1005, "home": "/home/bob"},
    {"name": "rowan", "uid": 1000, "home": "/home/user"},
]
GB = 2**30


def listing(**over: object) -> dict[str, Any]:
    base: dict[str, Any] = {
        "apps": ["Ice.app", "Wiki.app"],
        "private": {},
        "appdata": [],
        "snapshots": {},
        "runs": [],
        "owners": {"device": {}, "run": {}},
        "manifest": ["client-manifest.key", "client-manifest.seq"],
        "folders": [],
        "sizes": {"apps/Ice.app": GB, "apps/Wiki.app": GB // 2},
    }
    return base | over


def copies(doc: dict[str, Any], member: str, kind: str | None = None) -> dict[str, str]:
    return {
        c["dst"]: c["src"]
        for c in doc["members"][member]["copy"]
        if kind in (None, c["kind"])
    }


class Apps(unittest.TestCase):
    def test_a_shared_app_goes_to_every_member(self) -> None:
        doc = M.plan(MEMBERS, ["rowan"], listing())
        self.assertTrue(doc["ok"], doc["problems"])
        for m in ("alice", "bob", "rowan"):
            self.assertEqual(
                copies(doc, m, "app"),
                {"apps/Ice.app": "apps/Ice.app", "apps/Wiki.app": "apps/Wiki.app"},
            )
            self.assertEqual(doc["members"][m]["gb"], 1.5)

    def test_a_private_app_wins_over_a_shared_one_of_its_name_and_goes_nowhere_else(
        self,
    ) -> None:
        doc = M.plan(
            MEMBERS, ["rowan"], listing(private={"alice": ["Ice.app", "Mine.app"]})
        )
        self.assertEqual(
            copies(doc, "alice", "app")["apps/Ice.app"], "apps/alice/Ice.app"
        )
        self.assertEqual(
            copies(doc, "alice", "app")["apps/Mine.app"], "apps/alice/Mine.app"
        )
        self.assertNotIn("apps/Mine.app", copies(doc, "bob", "app"))
        self.assertEqual(copies(doc, "bob", "app")["apps/Ice.app"], "apps/Ice.app")

    def test_private_apps_of_a_stranger_are_left_over_and_listed(self) -> None:
        doc = M.plan(MEMBERS, ["rowan"], listing(private={"ghost": ["X.app"]}))
        self.assertTrue(doc["ok"])
        self.assertIn(
            "apps/ghost: private apps of ghost, who is not a member", doc["leftover"]
        )


class AppData(unittest.TestCase):
    def test_the_names_of_a_member_become_their_own(self) -> None:
        raw = [
            "@alice",
            "@alice@u1003-lap1",
            "@alice@alice-2",
            "@alice@flb-u1003",
            "@bob",
            "@bob@u1005-b1",
        ]
        doc = M.plan(MEMBERS, ["rowan"], listing(appdata=raw))
        self.assertEqual(
            copies(doc, "alice", "appdata"),
            {
                "appdata/default": "appdata/@alice",
                "appdata/lap1": "appdata/@alice@u1003-lap1",
                "appdata/alice-2": "appdata/@alice@alice-2",
                "appdata/flb-u1003": "appdata/@alice@flb-u1003",
            },
        )
        self.assertEqual(
            copies(doc, "bob", "appdata"),
            {"appdata/default": "appdata/@bob", "appdata/b1": "appdata/@bob@u1005-b1"},
        )

    def test_another_members_prefix_is_not_stripped(self) -> None:
        self.assertEqual(M.device_name("u1005-x", 1003), "u1005-x")
        self.assertEqual(M.device_name("u1003-x", 1003), "x")
        self.assertEqual(M.device_name("u1003-", 1003), "u1003-")

    def test_two_sources_for_one_name_keep_both_and_say_so(self) -> None:
        doc = M.plan(
            MEMBERS, ["rowan"], listing(appdata=["@alice@lap1", "@alice@u1003-lap1"])
        )
        self.assertTrue(doc["ok"], doc["problems"])
        got = copies(doc, "alice", "appdata")
        self.assertEqual(sorted(got), ["appdata/lap1", "appdata/lap1-alt1"])
        self.assertTrue(any("kept as appdata/lap1-alt1" in n for n in doc["notes"]))

    def test_data_without_an_owner_goes_to_the_first_administrator_and_says_so(
        self,
    ) -> None:
        doc = M.plan(
            MEMBERS,
            ["rowan", "alice"],
            listing(appdata=["default", "lap9", "bgcache", "bgls"]),
        )
        self.assertEqual(
            copies(doc, "rowan", "appdata"),
            {"appdata/default": "appdata/default", "appdata/lap9": "appdata/lap9"},
        )
        self.assertEqual(copies(doc, "alice", "appdata"), {})
        self.assertEqual(len(doc["notes"]), 2)

    def test_unowned_data_never_lands_over_a_members_own_of_that_name(self) -> None:
        doc = M.plan(
            MEMBERS,
            ["rowan"],
            listing(appdata=["default", "@rowan", "smoke", "@rowan@smoke"]),
        )
        self.assertTrue(doc["ok"], doc["problems"])
        self.assertEqual(
            copies(doc, "rowan", "appdata"),
            {
                "appdata/default": "appdata/@rowan",
                "appdata/smoke": "appdata/@rowan@smoke",
                "appdata/default-pre-team": "appdata/default",
                "appdata/smoke-pre-team": "appdata/smoke",
            },
        )

    def test_a_removed_members_data_stays_and_is_listed(self) -> None:
        doc = M.plan(MEMBERS, ["rowan"], listing(appdata=["@r27m", "@r27m@u1100-x"]))
        self.assertEqual(len(doc["leftover"]), 2)
        for m in MEMBERS:
            self.assertEqual(copies(doc, m["name"], "appdata"), {})

    def test_snapshots_land_in_the_members_local_folder(self) -> None:
        doc = M.plan(
            MEMBERS,
            ["rowan"],
            listing(snapshots={"@alice": ["before"], "@gone": ["x"]}),
        )
        self.assertEqual(
            copies(doc, "alice", "snapshot"),
            {"appdata-snapshots/local/before": "appdata-snapshots/@alice/before"},
        )
        self.assertIn(
            "appdata-snapshots/@gone: snapshots of @gone, who is not a member",
            doc["leftover"],
        )


class Runs(unittest.TestCase):
    def test_a_run_goes_to_its_owner_an_unowned_one_to_the_administrator(self) -> None:
        doc = M.plan(
            MEMBERS,
            ["rowan"],
            listing(
                runs=["r1", "r2", "r3"],
                owners={"device": {}, "run": {"r1": "alice", "r2": "bob"}},
            ),
        )
        self.assertEqual(copies(doc, "alice", "run"), {"runs/r1": "runs/r1"})
        self.assertEqual(copies(doc, "bob", "run"), {"runs/r2": "runs/r2"})
        self.assertEqual(copies(doc, "rowan", "run"), {"runs/r3": "runs/r3"})

    def test_a_run_of_a_stranger_stays_and_is_listed(self) -> None:
        doc = M.plan(
            MEMBERS,
            ["rowan"],
            listing(runs=["r9"], owners={"device": {}, "run": {"r9": "ghost"}}),
        )
        self.assertEqual(copies(doc, "rowan", "run"), {})
        self.assertTrue(any("runs/r9" in x for x in doc["leftover"]))

    def test_run_names_that_are_not_names_are_ignored(self) -> None:
        doc = M.plan(MEMBERS, ["rowan"], listing(runs=["../x", "a b"]))
        self.assertEqual(copies(doc, "rowan", "run"), {})

    def test_logs_and_snapshots_go_to_the_administrator(self) -> None:
        doc = M.plan(MEMBERS, ["alice"], listing(folders=["logs", "snapshots"]))
        self.assertEqual(
            copies(doc, "alice", "folder"), {"logs": "logs", "snapshots": "snapshots"}
        )


class Refusals(unittest.TestCase):
    def test_no_administrator_is_a_problem(self) -> None:
        doc = M.plan(MEMBERS, ["nobody"], listing())
        self.assertFalse(doc["ok"])
        self.assertTrue(any("no administrator" in p for p in doc["problems"]))

    def test_too_little_room_refuses_and_names_the_member(self) -> None:
        free = {"/home/alice": 3.0, "/home/bob": 100.0, "/home/user": 100.0}
        doc = M.plan(
            MEMBERS, ["rowan"], listing(), free.__getitem__, disk=lambda home: home
        )  # three disks
        self.assertFalse(doc["ok"])
        self.assertEqual(len(doc["problems"]), 1)
        self.assertIn(
            "alice: 1.5 GB to copy into /home/alice, 3 GB free", doc["problems"][0]
        )

    def test_members_on_one_disk_share_its_room(self) -> None:
        ok = M.plan(
            MEMBERS, ["rowan"], listing(), lambda home: 20.0, disk=lambda home: "one"
        )  # 3 x 1.5 GB in 20 GB: 15.5 stay free
        self.assertTrue(ok["ok"], ok["problems"])
        full = M.plan(
            MEMBERS, ["rowan"], listing(), lambda home: 14.0, disk=lambda home: "one"
        )  # 4.5 GB to copy, 9.5 GB would stay
        self.assertFalse(full["ok"])
        self.assertIn(
            "alice, bob, rowan: 4.5 GB to copy into one", full["problems"][0]
        )

    def test_the_plan_remembers_where_the_old_state_was(self) -> None:
        doc = M.plan(
            MEMBERS,
            ["rowan"],
            listing(),
            where={"state": "/var/lib/frostline", "svc": "frostline"},
        )
        self.assertEqual(
            doc["where"], {"state": "/var/lib/frostline", "svc": "frostline"}
        )

    def test_the_manifest_key_goes_to_everyone_when_there_is_one(self) -> None:
        self.assertTrue(
            M.plan(MEMBERS, ["rowan"], listing())["members"]["bob"]["manifest"]
        )
        self.assertFalse(
            M.plan(MEMBERS, ["rowan"], listing(manifest=[]))["members"]["bob"][
                "manifest"
            ]
        )

    def test_one_members_failure_stops_nobody_else_and_names_the_member(self) -> None:
        doc = M.plan(MEMBERS, ["rowan"], listing(manifest=[]))
        calls: list[str] = []

        def copy(
            state: str,
            svc: str,
            member: dict[str, object],
            dest: str,
            item: dict[str, str],
            run: object = None,
        ) -> None:
            calls.append(f"{member['name']}:{item['dst']}")
            if member["name"] == "alice":
                raise M.Refused("alice's home is a file")

        with (
            mock.patch.object(M, "copy_one", copy),
            mock.patch.object(M, "ensure_state"),
        ):
            result = M.apply(doc, "/old", "frostline", MEMBERS)
        self.assertFalse(result["ok"])
        self.assertEqual(list(result["failed"]), ["alice"])
        self.assertEqual(sorted(result["copied"]), ["bob", "rowan"])
        self.assertTrue(any(c.startswith("rowan:") for c in calls))

    def test_a_member_added_to_the_group_after_the_plan_is_named_and_not_copied(
        self,
    ) -> None:
        doc = M.plan(MEMBERS, ["rowan"], listing(manifest=[]))
        late = [*MEMBERS, {"name": "carol", "uid": 1007, "home": "/home/carol"}]
        with mock.patch.object(M, "copy_one"), mock.patch.object(M, "ensure_state"):
            result = M.apply(doc, "/old", "frostline", late)
        self.assertEqual(result["unplanned"], ["carol"])
        self.assertNotIn("carol", result["copied"])

    def test_a_member_taken_out_of_the_group_since_the_plan_is_not_registered(
        self,
    ) -> None:
        doc = M.plan(MEMBERS, ["rowan"], listing(), ports={"alice": 7401, "bob": 7402})
        calls: list[tuple[str, dict[str, object]]] = []
        M.register(
            doc,
            "rowan",
            12,
            lambda op, **f: calls.append((op, f)) or {"ok": True},
            live={"rowan", "alice"},
        )
        self.assertEqual(
            [c[1].get("name") for c in calls if c[0] == "team.add"], ["alice"]
        )

    def test_snapshots_and_names_that_are_not_folders_are_never_listed(self) -> None:
        src = M.COLLECT_PY
        self.assertIn('not e.startswith(".")', src)
        self.assertIn("LIMIT 200000", src)

    def test_a_plan_with_problems_is_not_applied(self) -> None:
        doc = M.plan(MEMBERS, [], listing())
        with self.assertRaises(M.Refused):
            M.apply(doc, "/old", "frostline", MEMBERS)


class Register(unittest.TestCase):
    def test_the_first_admin_makes_the_team_the_others_are_added_with_their_old_ports(
        self,
    ) -> None:
        doc = M.plan(MEMBERS, ["rowan"], listing(), ports={"alice": 7401, "bob": 7402})
        calls: list[tuple[str, dict[str, object]]] = []
        M.register(
            doc, "rowan", 12, lambda op, **f: calls.append((op, f)) or {"ok": True}
        )
        self.assertEqual(
            calls[0], ("team.set", {"box_slots": 12, "init": "rowan", "port": 7403})
        )  # nobody's laptop dials 7403
        self.assertEqual(
            calls[1], ("team.add", {"name": "alice", "admin": False, "port": 7401})
        )
        self.assertEqual(
            calls[2], ("team.add", {"name": "bob", "admin": False, "port": 7402})
        )

    def test_the_account_that_runs_the_installer_must_be_an_administrator(self) -> None:
        doc = M.plan(MEMBERS, ["rowan"], listing())
        with self.assertRaises(M.Refused):
            M.register(doc, "alice", 12, lambda op, **f: {"ok": True})


class Copy(unittest.TestCase):
    def test_the_commands_read_as_the_service_user_and_write_as_the_member(
        self,
    ) -> None:
        seen: list[tuple[list[str], list[str]]] = []
        m = MEMBERS[0]
        M.copy_one(
            "/var/lib/frostline",
            "frostline",
            m,
            "/home/alice/.local/state/frostline",
            {"src": "appdata/@alice@u1003-lap1", "dst": "appdata/lap1"},
            lambda r, w: seen.append((r, w)),
        )
        reader, writer = seen[0]
        self.assertEqual(reader[:4], ["/usr/sbin/runuser", "-u", "frostline", "--"])
        self.assertIn("/var/lib/frostline/appdata", reader)
        self.assertEqual(reader[-1], "@alice@u1003-lap1")
        self.assertEqual(writer[:4], ["/usr/sbin/runuser", "-u", "alice", "--"])
        self.assertIn("--no-same-owner", writer)
        self.assertIn("/home/alice/.local/state/frostline/appdata/lap1.moving", writer)


if __name__ == "__main__":
    unittest.main()
