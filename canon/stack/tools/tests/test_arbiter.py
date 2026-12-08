"""tenancy P3: frostline_arbiter.py, team mode's operations in the namespace service. What does not need root is a unit test: the
registry's trust and shape, who may ask for what, the slot table and its caps, the admin listing. Making accounts, units and leases
for real is proved on a lab (tests cannot be root on the check pool).
Run: python3 -m unittest canon/stack/tools/tests/test_arbiter.py"""

import contextlib
import json
import os
import pwd
import signal
import sys
import tempfile
import unittest
from collections.abc import Generator
from pathlib import Path
from typing import Any
from unittest import mock

TOOLS = Path(__file__).resolve().parents[1]
sys.dont_write_bytecode = True
sys.path.insert(0, str(TOOLS))
import frostline_arbiter as ARB  # noqa: E402
import frostline_nsd as N  # noqa: E402

ME = os.getuid()
MYNAME = pwd.getpwuid(ME).pw_name


def doc(
    members: dict[str, dict[str, Any]] | None = None, box: int = 8
) -> dict[str, Any]:
    return {"v": 1, "box_slots": box, "members": members if members is not None else {}}


def member(
    uid: int = ME, port: int = 7401, net: int = 0, slots: int = 2, admin: bool = False
) -> dict[str, Any]:
    return {"uid": uid, "port": port, "net": net, "slots": slots, "admin": admin}


def peer(uid: int = ME, device: bool = False, cgroup: str = "/user.slice/x") -> N.Peer:
    p = N.Peer(os.getpid(), uid, uid, os.pidfd_open(os.getpid()))
    p.device, p.cgroup = device, cgroup
    return p


@contextlib.contextmanager
def box(team: dict[str, Any] | None) -> Generator[str]:
    """A scratch /etc/frostline/team.json (owned by this test's user) and slot table."""
    with tempfile.TemporaryDirectory() as d:
        path = os.path.join(d, "team.json")
        if team is not None:
            with open(path, "w") as f:
                json.dump(team, f)
            os.chmod(path, 0o644)
        with (
            mock.patch.object(ARB, "REGISTRY", path),
            mock.patch.object(ARB, "OWNER", ME),
            mock.patch.object(ARB, "SLOTS_DIR", os.path.join(d, "slots")),
            mock.patch.object(ARB, "SLOT_LOCK", os.path.join(d, "slots.lock")),
            mock.patch.object(ARB, "TEAM_LOCK", os.path.join(d, "team.lock")),
            mock.patch.object(ARB, "CGROUP_USERS", os.path.join(d, "cgroup")),
            mock.patch.object(ARB, "BUILD_LEASE", os.path.join(d, "build.json")),
            mock.patch.object(ARB, "BUILD_LOCK", os.path.join(d, "build.lock")),
            mock.patch.object(ARB, "DEFERRED", os.path.join(d, "slices.deferred")),
            mock.patch.object(ARB, "SLICES_LOCK", os.path.join(d, "slices.lock")),
        ):
            yield d


def cgroup(d: str, uid: int, anon: int, ceiling: int | None) -> None:
    """The member's slice as the kernel shows it: what it holds (anonymous memory) and its MemoryMax."""
    base = os.path.join(d, "cgroup", f"user-{uid}.slice")
    os.makedirs(base, exist_ok=True)
    with open(os.path.join(base, "memory.stat"), "w") as f:
        f.write(f"anon {anon}\nfile 12345\nshmem 0\nkernel 0\n")
    with open(os.path.join(base, "memory.max"), "w") as f:
        f.write("max\n" if ceiling is None else f"{ceiling}\n")


def running(d: str, uid: int, device: str, member: str = "alice") -> None:
    os.makedirs(os.path.join(d, "slots", str(uid)), exist_ok=True)
    ARB._write_entry(
        os.path.join(d, "slots", str(uid), device),
        {
            "uid": uid,
            "member": member,
            "device": device,
            "pid": os.getpid(),
            "start": N.start_time(os.getpid()),
        },
    )


def team_members() -> dict[str, Any]:
    team = ARB.load_team()
    assert team is not None
    return team["members"]


class Registry(unittest.TestCase):
    def test_no_file_is_a_personal_box(self) -> None:
        with box(None):
            self.assertIsNone(ARB.load_team())

    def test_a_good_file_loads(self) -> None:
        with box(doc({MYNAME: member()})):
            self.assertEqual(team_members()[MYNAME]["port"], 7401)

    def test_a_file_others_can_write_stops_everything(self) -> None:
        with box(doc()) as d:
            os.chmod(os.path.join(d, "team.json"), 0o664)
            with self.assertRaises(N.Refused) as e:
                ARB.load_team()
            self.assertEqual(e.exception.code, "team-file")

    def test_a_link_is_refused(self) -> None:
        with box(doc()) as d:
            real = os.path.join(d, "real.json")
            os.rename(os.path.join(d, "team.json"), real)
            os.symlink(real, os.path.join(d, "team.json"))
            with self.assertRaises(N.Refused):
                ARB.load_team()

    def test_a_file_owned_by_another_user_is_refused(self) -> None:
        with (
            box(doc()),
            mock.patch.object(ARB, "OWNER", ME + 1),
            self.assertRaises(N.Refused),
        ):
            ARB.load_team()

    def test_duplicate_keys_and_bad_shapes(self) -> None:
        with box(None) as d:
            path = os.path.join(d, "team.json")
            for text in (
                '{"v":1,"v":1,"box_slots":1,"members":{}}',
                '{"v":2,"box_slots":1,"members":{}}',
                '{"v":1,"box_slots":-1,"members":{}}',
                '{"v":1,"box_slots":true,"members":{}}',
                '{"v":1,"box_slots":1,"members":{},"extra":1}',
                "[]",
                "not json",
            ):
                with open(path, "w") as f:
                    f.write(text)
                os.chmod(path, 0o644)
                with self.assertRaises(N.Refused, msg=text):
                    ARB.load_team()

    def test_member_rules(self) -> None:
        bad = (
            {"Alice": member()},
            {"a": member(port=7400)},
            {"a": member(port=7500)},
            {"a": member(uid=999)},
            {"a": member(slots=-1)},
            {"a": {**member(), "admin": 1}},
            {"a": member(), "b": member(uid=ME + 5, net=1)},  # same port
            {"a": member(), "b": member(port=7402, net=1)},  # same uid
            {"a": member(net=99)},
            {"a": member(), "b": member(uid=ME + 5, port=7402)},  # same net
        )
        for members in bad:
            with self.assertRaises(ValueError, msg=str(members)):
                ARB.validate(doc(members))

    def test_save_is_atomic_and_readable_back(self) -> None:
        with box(doc()) as d:
            t = doc({MYNAME: member(admin=True)})
            ARB.save_team(t)
            self.assertEqual(ARB.load_team(), t)
            self.assertFalse(os.path.exists(os.path.join(d, "team.json.new")))
            self.assertEqual(
                os.stat(os.path.join(d, "team.json")).st_mode & 0o777, 0o644
            )
            with self.assertRaises(ValueError):
                ARB.save_team(doc({"a": member(port=1)}))


class Admission(unittest.TestCase):
    def test_a_personal_box_lets_everyone_in(self) -> None:
        with box(None):
            ARB.admit(peer(), "spawn")
            path = ARB.take_slot(peer(), "dev")  # recorded, never refused
            self.assertTrue(os.path.exists(path))

    def test_a_team_box_refuses_a_stranger_but_not_hello_or_root(self) -> None:
        with box(doc({"someone": member(uid=ME + 1)})):
            ARB.admit(peer(), "hello")
            ARB.admit(peer(), "team.show")
            ARB.admit(peer(uid=0), "spawn")
            with self.assertRaises(N.Refused) as e:
                ARB.admit(peer(), "ns.up")
            self.assertEqual(e.exception.code, "not-member")
            self.assertIn("sudo frostline team add", str(e.exception))

    def test_an_entry_for_another_uid_under_my_name_is_not_me(self) -> None:
        with box(doc({MYNAME: member(uid=ME + 1)})), self.assertRaises(N.Refused):
            ARB.admit(peer(), "ns.up")

    def test_a_member_is_let_in(self) -> None:
        with box(doc({MYNAME: member()})):
            ARB.admit(peer(), "ns.up")

    def test_admin(self) -> None:
        with box(doc({MYNAME: member(admin=False)})):
            self.assertFalse(ARB.is_admin(peer()))
            self.assertTrue(ARB.is_admin(peer(uid=0)))
        with box(doc({MYNAME: member(admin=True)})):
            self.assertTrue(ARB.is_admin(peer()))


class Slots(unittest.TestCase):
    def worker(self, d: str, pid: int, uid: int = ME, start: int | None = None) -> str:
        """A slot of a worker `pid` (a real process: this one's parent or a child) written the way take_slot writes it."""
        p = os.path.join(d, "slots", str(uid))
        os.makedirs(p, exist_ok=True)
        path = os.path.join(p, str(pid))
        ARB._write_entry(
            path,
            {
                "uid": uid,
                "member": "m",
                "pid": pid,
                "start": start if start is not None else N.start_time(pid),
                "since": 1,
                "unit": "",
                "device": "d",
            },
        )
        return path

    def test_the_member_cap(self) -> None:
        with box(doc({MYNAME: member(slots=1)}, box=8)) as d:
            first = ARB.take_slot(peer(), "a")
            self.assertTrue(first and os.path.exists(first))
            with self.assertRaises(N.Refused) as e:
                ARB.take_slot(peer(), "b")  # this very process holds the first
            self.assertEqual(e.exception.code, "slots")
            self.assertIn("the limit for this account", str(e.exception))
            ARB.release_slot(first)
            self.assertIsNotNone(ARB.take_slot(peer(), "b"))
            self.assertTrue(os.path.isdir(os.path.join(d, "slots")))

    def race(self, n: int) -> tuple[list[str], list[tuple[int, int]]]:
        """n workers (forked processes, one per launch, as the service has one per `spawn`) ask for a slot at the same moment and
        keep what they got: -> (each worker's answer, 'ok' or the refusal, in the order of [(pid, release pipe)] of the workers)"""
        go_r, go_w = os.pipe()
        out_r, out_w = os.pipe()
        workers = []
        for _ in range(n):
            rel_r, rel_w = os.pipe()
            pid = os.fork()
            if pid == 0:  # pragma: no cover - the child
                code = 0
                try:
                    os.close(go_w)
                    os.read(go_r, 1)  # all start together
                    try:
                        path = ARB.take_slot(peer(), f"d{os.getpid()}")
                        said = "ok"
                    except N.Refused as e:
                        path, said = None, str(e)
                    os.write(
                        out_w,
                        f"{os.getpid()} {said}".replace("\n", " ").encode() + b"\n",
                    )
                    os.read(rel_r, 1)  # hold the slot until told
                    if path:
                        ARB.release_slot(path)
                except BaseException as e:  # noqa: BLE001 - said, so the parent fails instead of waiting for an answer
                    code = 1
                    with contextlib.suppress(OSError):
                        os.write(
                            out_w,
                            f"{os.getpid()} ERROR {e!r}".replace("\n", " ").encode()
                            + b"\n",
                        )
                finally:
                    os._exit(code)
            os.close(rel_r)
            workers.append((pid, rel_w))
        os.close(go_r)
        os.close(out_w)
        os.close(go_w)  # EOF: every worker reads it at once
        said = {}
        with os.fdopen(out_r) as f:
            for _ in range(n):
                pid, _, text = f.readline().rstrip("\n").partition(" ")
                said[int(pid)] = text
        self.addCleanup(self.end, workers)
        return [said[pid] for pid, _ in workers], workers

    @staticmethod
    def end(workers: list[tuple[int, int]]) -> None:
        for pid, rel in workers:
            with contextlib.suppress(OSError):
                os.write(rel, b"x")
            with contextlib.suppress(OSError):
                os.close(rel)
            with contextlib.suppress(ChildProcessError):
                os.waitpid(pid, 0)

    def test_concurrent_launches_over_the_box_cap_get_exactly_the_free_slots(
        self,
    ) -> None:
        # lab 7, 12-07: 8 concurrent ups on box_slots 4: four up, four refused at the spawn with the box's words
        share = {
            "memory_devices": 99,
            "memory_high": 1 << 40,
            "members": 1,
            "total_slots": 6,
            "box_memory": 1 << 41,
        }
        with (
            box(doc({MYNAME: member(slots=6)}, box=4)),
            mock.patch.object(ARB, "share_of", return_value=share),
        ):
            answers, workers = self.race(8)
            self.assertEqual(answers.count("ok"), 4, answers)
            refused = [a for a in answers if a != "ok"]
            self.assertEqual(len(refused), 4)
            for said in refused:
                self.assertIn("this box already runs 4 devices, its limit", said)
            self.assertEqual(ARB.counts(ME), (4, 4))
            # a slot is released when its holder ends: the next launch gets it
            winners = [w for w, a in zip(workers, answers, strict=True) if a == "ok"]
            self.end([winners[0]])
            self.assertEqual(ARB.counts(ME), (3, 3))
            # and when its holder dies without a word (SIGKILL): its entry is stale and the next count sweeps it
            os.kill(winners[1][0], signal.SIGKILL)
            os.waitpid(winners[1][0], 0)
            self.assertEqual(ARB.counts(ME), (2, 2))
            self.assertIsNotNone(ARB.take_slot(peer(), "next"))

    def test_concurrent_launches_over_the_account_cap_get_exactly_its_slots(
        self,
    ) -> None:
        # lab 7, 12-07: box_slots 24, member 6, 8 concurrent ups: six up, two refused with the account's words
        share = {
            "memory_devices": 99,
            "memory_high": 1 << 40,
            "members": 1,
            "total_slots": 6,
            "box_memory": 1 << 41,
        }
        with (
            box(doc({MYNAME: member(slots=6)}, box=24)),
            mock.patch.object(ARB, "share_of", return_value=share),
        ):
            answers, workers = self.race(8)
            self.assertEqual(answers.count("ok"), 6, answers)
            for said in (a for a in answers if a != "ok"):
                self.assertIn(
                    "already runs 6 devices, the limit for this account", said
                )
            loser = next(w for w, a in zip(workers, answers, strict=True) if a != "ok")
            self.end([loser])  # a refused launch held nothing
            self.assertEqual(ARB.counts(ME), (6, 6))
            self.end(workers)  # every holder ended: no slot outlives its worker
            self.assertEqual(ARB.counts(ME), (0, 0))

    def test_the_box_cap(self) -> None:
        with box(doc({MYNAME: member(slots=5)}, box=1)) as d:
            self.worker(d, os.getppid(), uid=ME + 7)  # someone else's device
            with self.assertRaises(N.Refused) as e:
                ARB.take_slot(peer(), "a")
            self.assertEqual(e.exception.code, "slots")
            self.assertIn("this box already runs 1 devices", str(e.exception))

    def test_a_dead_holder_frees_its_slot(self) -> None:
        with box(doc({MYNAME: member(slots=1)}, box=8)) as d:
            gone = self.worker(
                d, os.getppid(), start=1
            )  # that pid, another start time: not the holder
            self.assertIsNotNone(ARB.take_slot(peer(), "a"))
            self.assertFalse(os.path.exists(gone))

    def test_the_supervisor_counts_after_its_worker_is_gone(self) -> None:
        with box(doc({MYNAME: member(slots=1)}, box=8)) as d:
            path = self.worker(d, os.getppid(), start=1)
            ARB.slot_child(
                path, os.getpid()
            )  # a service restart: the worker died, the supervisor lives
            with self.assertRaises(N.Refused):
                ARB.take_slot(peer(), "a")

    def test_the_runtimes_own_chores_are_listed_but_never_a_members_slot(self) -> None:
        with box(doc({MYNAME: member(slots=1)}, box=1)):
            chore = ARB.take_slot(peer(), "bgcache")  # a cache build runs
            self.assertTrue(chore and os.path.exists(chore))
            self.assertEqual(ARB.counts(ME), (0, 0))
            self.assertIsNotNone(
                ARB.take_slot(peer(), "mine")
            )  # the member's own device still has its slot
            self.assertEqual(ARB.counts(ME), (1, 1))

    def test_a_chore_runs_one_at_a_time_and_never_for_a_paused_member(self) -> None:
        with box(doc({MYNAME: member(slots=1)}, box=4)):
            self.assertIsNotNone(ARB.take_slot(peer(), "bgcache"))
            self.assertEqual(ARB.internal_held(ME), 1)
            with self.assertRaises(N.Refused):
                ARB.take_slot(peer(), "bgls")  # a second chore waits for the first
        with box(doc({MYNAME: member(slots=0)}, box=4)), self.assertRaises(N.Refused):
            ARB.take_slot(peer(), "bgcache")

    def test_a_zero_cap_refuses_every_launch(self) -> None:
        with box(doc({MYNAME: member(slots=0)})), self.assertRaises(N.Refused):
            ARB.take_slot(peer(), "a")

    def test_a_label_is_a_plain_name(self) -> None:
        with box(doc({MYNAME: member()})):
            for bad in ("../x", "a b", "", "x" * 80):
                with self.assertRaises(N.Refused, msg=bad):
                    ARB.take_slot(peer(), bad)

    def test_unit_label_from_the_cgroup(self) -> None:
        self.assertEqual(
            ARB._unit_of("/user.slice/u/ios-linux-app-h85-I-x.service"),
            "ios-linux-app-h85-I-x.service",
        )
        self.assertEqual(ARB._unit_of("/user.slice/u/session-3.scope"), "")


class Listing(unittest.TestCase):
    def test_a_member_sees_only_their_own_devices_an_admin_everyone_s(self) -> None:
        other = ME + 9
        with box(
            doc(
                {
                    MYNAME: member(slots=3),
                    "bob": member(uid=other, port=7402, net=1, slots=3),
                },
                box=9,
            )
        ) as d:
            for uid, pid in ((ME, os.getppid()), (other, os.getpid())):
                path = os.path.join(d, "slots", str(uid))
                os.makedirs(path, exist_ok=True)
                ARB._write_entry(
                    os.path.join(path, str(pid)),
                    {
                        "uid": uid,
                        "member": "x",
                        "pid": pid,
                        "start": N.start_time(pid),
                        "since": 5,
                        "unit": "u.service",
                        "device": f"d{uid}",
                    },
                )
            mine = ARB.op_devices_list(None, peer(), {}, [])["devices"]
            self.assertEqual([r["uid"] for r in mine], [ME])
            with self.assertRaises(N.Refused) as e:
                ARB.op_devices_list(None, peer(), {"all": True}, [])
            self.assertEqual(e.exception.code, "permission")
            self.assertEqual(
                sorted(
                    r["uid"]
                    for r in ARB.op_devices_list(None, peer(uid=0), {"all": True}, [])[
                        "devices"
                    ]
                ),
                sorted([ME, other]),
            )

    def test_an_admin_member_may_list_all(self) -> None:
        with box(doc({MYNAME: member(admin=True)})):
            self.assertEqual(
                ARB.op_devices_list(None, peer(), {"all": True}, [])["devices"], []
            )

    def test_a_device_that_does_not_fit_the_members_memory_share_gets_no_slot(
        self,
    ) -> None:
        # F2 (CI proof, 12-05): five members of a 31 GiB box, 5.06 GiB each; four devices ran in it by re-reading the shared
        # cache without end. The member's slot cap (6) did not stop them.
        five = {MYNAME: member(slots=6)} | {
            f"other{i}": member(uid=ME + i, port=7401 + i, net=i, slots=6)
            for i in range(1, 5)
        }
        with (
            box(doc(five, box=24)),
            mock.patch.object(ARB, "memory_total", return_value=33_567_559_680),
        ):
            status = ARB.op_slot_status(None, peer(), {}, [])
            self.assertEqual(
                (status["memory_devices"], status["members"], status["total_slots"]),
                (3, 5, 30),
            )
            self.assertNotIn("other", str(status))  # sums, no other member's name
            team = ARB.load_team()
            assert team is not None
            entry = team["members"][MYNAME]
            with mock.patch.object(ARB, "counts", return_value=(2, 2)):
                ARB.check_room(peer(), team, MYNAME, entry)
            with mock.patch.object(ARB, "counts", return_value=(3, 3)):
                with self.assertRaises(N.Refused) as e:
                    ARB.check_room(peer(), team, MYNAME, entry)
                refused = ARB.op_slot_status(None, peer(), {}, [])
        self.assertEqual(e.exception.code, "slots")
        for said in (
            "5.1 GiB: 6 of 30 device slots among 5 members of the box's 31.3 GiB",
            "holds at most 3 devices and 3 are up",
            "That bound is for light apps",
            "about 4.5 GiB a device",
            "sudo frostline team remove NAME",
            "frostline limits",
        ):
            self.assertIn(said, str(e.exception))
        self.assertEqual((refused["free"], refused["code"]), (False, "slots"))

    def test_a_share_too_small_for_two_devices_still_gives_one(self) -> None:
        many = {MYNAME: member(slots=6)} | {
            f"other{i}": member(uid=ME + i, port=7401 + i, net=i, slots=6)
            for i in range(1, 12)
        }
        with (
            box(doc(many, box=24)),
            mock.patch.object(ARB, "memory_total", return_value=8 * (1 << 30)),
        ):
            self.assertEqual(
                ARB.op_slot_status(None, peer(), {}, [])["memory_devices"], 1
            )
            self.assertTrue(ARB.op_slot_status(None, peer(), {}, [])["free"])

    def test_team_show_and_slot_status(self) -> None:
        with box(None):
            self.assertEqual(
                ARB.op_team_show(None, peer(), {}, []), {"ok": True, "team": False}
            )
            self.assertTrue(ARB.op_slot_status(None, peer(), {}, [])["free"])
        with box(doc({MYNAME: member(slots=1)})):
            r = ARB.op_team_show(None, peer(), {}, [])
            self.assertEqual(
                (r["team"], r["member"]["name"], r["held"]), (True, MYNAME, 0)
            )
            self.assertTrue(ARB.op_slot_status(None, peer(), {}, [])["free"])
            ARB.take_slot(peer(), "a")
            s = ARB.op_slot_status(None, peer(), {}, [])
            self.assertEqual((s["free"], s["code"]), (False, "slots"))
            self.assertEqual((s["held"], s["slots"]), (1, 1))

    def test_a_stranger_sees_no_member_in_team_show(self) -> None:
        with box(doc({"x": member(uid=ME + 1)})):
            r = ARB.op_team_show(None, peer(), {}, [])
            self.assertEqual((r["team"], r["member"]), (True, None))


class Limits(unittest.TestCase):
    def test_a_slice_ceiling_is_a_share_by_slots_and_never_the_whole_box(self) -> None:
        gib = 1 << 30
        total = 64 * gib
        self.assertEqual(
            ARB.slice_limits(6, 18, total)[0], int(0.9 * total / 3)
        )  # three members of 6 slots: a third of 90% each, so all together never pass 90%
        self.assertEqual(
            ARB.slice_limits(6, 6, total)[0], int(total * 0.9)
        )  # alone: the box minus a tenth
        mem, high, tasks = ARB.slice_limits(3, 6, total)
        self.assertEqual(
            (mem, high, tasks),
            (int(0.45 * total), int(0.45 * total) * 9 // 10, 4 * 4096),
        )
        self.assertEqual(
            ARB.slice_limits(0, 0, total)[2], 8192
        )  # a cap of 0 still lets the account's own shell live

    def test_the_forward_range_of_an_account(self) -> None:
        with box(doc({MYNAME: member(net=7)})):
            self.assertEqual(ARB.net_of(ME), 7)
            self.assertEqual(ARB.net_of(ME + 1), (ME + 1) % ARB.NETS)
        with box(
            None
        ):  # a personal box: a range by uid, so two attached accounts never share one
            self.assertEqual(ARB.net_of(ME), ME % ARB.NETS)


class Teardown(unittest.TestCase):
    def test_every_step_runs_even_when_one_fails_and_the_failure_is_reported(
        self,
    ) -> None:
        calls: list[list[str]] = []

        def fake(argv: list[str], timeout: float = 600) -> mock.Mock:
            calls.append(argv)
            if "stop" in argv:
                raise N.Refused("took more than 90 s", "timeout")
            return mock.Mock(returncode=0)

        with (
            box(doc({MYNAME: member()})) as d,
            mock.patch.object(ARB, "root_run", fake),
            mock.patch.object(N, "down_ns"),
            mock.patch.object(N, "make_account_dir"),
            mock.patch.object(N, "account_dir", return_value=d),
            mock.patch.object(ARB, "reapply_slices"),
        ):
            problems = ARB.end_member(ME + 50, "gone")
        self.assertEqual(len(problems), 1)
        self.assertIn("stop the user manager", problems[0])
        words = [" ".join(c) for c in calls]
        self.assertTrue(any("detach --uid" in w for w in words))
        self.assertTrue(any("disable-linger" in w for w in words))

    def test_a_store_view_that_stays_mounted_is_reported(self) -> None:
        def fake(argv: list[str], timeout: float = 600) -> mock.Mock:
            if "detach" in argv:
                return mock.Mock(
                    returncode=2, stdout="", stderr="frostline_store: still mounted: /v"
                )
            return mock.Mock(returncode=0)

        with (
            box(doc({MYNAME: member()})) as d,
            mock.patch.object(ARB, "root_run", fake),
            mock.patch.object(N, "down_ns"),
            mock.patch.object(N, "make_account_dir"),
            mock.patch.object(N, "account_dir", return_value=d),
            mock.patch.object(ARB, "reapply_slices"),
        ):
            problems = ARB.end_member(ME + 50, "gone")
        self.assertEqual(len(problems), 1)
        self.assertIn("detach the store view", problems[0])
        self.assertIn("still mounted: /v", problems[0])

    def test_a_supervisor_is_killed_only_while_it_is_the_one_the_slot_named(
        self,
    ) -> None:
        self.assertFalse(
            ARB.kill_pid(os.getpid(), 1)
        )  # this pid with another start time: not it
        self.assertFalse(ARB.kill_pid(None, 1))

    def test_a_text_for_root_has_no_control_characters(self) -> None:
        done = mock.Mock(stderr="bad \x1b[31mred\x07\n", stdout="", returncode=1)
        self.assertEqual(ARB._last(done), "bad ?[31mred?")


class Who(unittest.TestCase):
    """The table the service serves: a device process asks for none of these; the root-only ones refuse accounts."""

    def test_the_rows(self) -> None:
        for name in (
            "team.show",
            "slot.status",
            "devices.list",
            "team.ls",
            "team.add",
            "team.remove",
            "team.set",
            "team.enroll",
            "team.sync",
            "forward.lease",
        ):
            self.assertIn(name, N.OPS)
        acct, dev, root = peer(), peer(device=True), peer(uid=0)
        for name in ("slot.status",):
            self.assertTrue(N.OPS[name].who(acct))
            self.assertFalse(N.OPS[name].who(dev))
            self.assertFalse(N.OPS[name].who(root))
        for name in ("team.add", "team.remove", "team.set", "team.enroll", "team.sync"):
            self.assertTrue(N.OPS[name].who(root))
            self.assertFalse(N.OPS[name].who(acct))
            self.assertFalse(N.OPS[name].who(dev))
        for name in ("team.ls", "devices.list", "team.show"):
            self.assertTrue(N.OPS[name].who(acct) and N.OPS[name].who(root))
            self.assertFalse(N.OPS[name].who(dev))


class Add(unittest.TestCase):
    def test_names_and_accounts(self) -> None:
        for bad in ("", "Root", "a b", "../x", 5, None, "x" * 40):
            with self.assertRaises(N.Refused, msg=repr(bad)):
                ARB.account(bad)
        with self.assertRaises(N.Refused):
            ARB.account("daemon")  # a system account
        with self.assertRaises(N.Refused):
            ARB.account("no-such-login-xyz")

    def test_ports_are_the_lowest_free(self) -> None:
        self.assertEqual(ARB.first_free({7401, 7403}, 7401, 7499, "ports"), 7402)
        with self.assertRaises(N.Refused):
            ARB.first_free(set(range(7401, 7500)), 7401, 7499, "member ports")

    def test_a_personal_box_is_not_made_a_team_box_by_add(self) -> None:
        with (
            box(None),
            mock.patch.object(ARB, "account", return_value=pwd.getpwuid(ME)),
        ):
            with self.assertRaises(N.Refused) as e:
                ARB.op_team_add(None, peer(uid=0), {"name": MYNAME}, [])
            self.assertEqual(e.exception.code, "no-team")

    def test_init_makes_the_team_with_its_first_admin(self) -> None:
        with (
            box(None),
            mock.patch.object(ARB, "account", return_value=pwd.getpwuid(ME)),
            mock.patch.object(ARB, "prepare_member", return_value="a" * 64),
            mock.patch.object(ARB, "hide_processes", return_value="hidden") as hide,
        ):
            r = ARB.op_team_set(None, peer(uid=0), {"box_slots": 5, "init": MYNAME}, [])
            hide.assert_called_once()  # #2134: a new team box hides its processes between members
            self.assertEqual(r["processes"], "hidden")
            self.assertEqual(
                (
                    r["box_slots"],
                    r["member"]["admin"],
                    r["member"]["port"],
                    r["member"]["net"],
                ),
                (5, True, 7401, 0),
            )
            self.assertEqual(team_members()[MYNAME]["slots"], 5)

    def run_prepare(self, held: int) -> list[str]:
        """prepare_member for this account with every system call recorded; `held` devices of the account are up. Returns the commands."""
        calls: list[str] = []

        def fake(argv: list[str], timeout: float = 0) -> mock.Mock:
            calls.append(" ".join(argv))
            return mock.Mock(
                returncode=0, stdout='{"pin": "%s"}\n' % ("a" * 64), stderr=""
            )

        pw = pwd.getpwuid(ME)
        with (
            mock.patch.object(ARB, "root_run", side_effect=fake),
            mock.patch.object(
                ARB, "as_member", side_effect=lambda pw, argv, *a, **k: fake(argv)
            ),
            mock.patch.object(ARB, "wait_manager"),
            mock.patch.object(ARB, "reapply_slices"),
            mock.patch.object(ARB, "front", return_value="/kit/frostline"),
            mock.patch.object(ARB, "counts", return_value=(held, held)),
        ):
            ARB.prepare_member(pw)
        return calls

    def test_a_core_that_ran_before_the_account_joined_is_restarted(self) -> None:
        """Lab 9, 12-02: the installing account's core predated `team box` and its `up` never reported a first frame (the members', started
        after joining, did). Joining restarts a running core, after its units are enabled and before its first setup starts."""
        calls = self.run_prepare(held=0)
        enable = next(i for i, c in enumerate(calls) if " enable --now " in c)
        restart = [
            i for i, c in enumerate(calls) if "try-restart frostline-core.service" in c
        ]
        first_setup = next(
            i for i, c in enumerate(calls) if "--unit=frostline-first-setup" in c
        )
        self.assertEqual(len(restart), 1, calls)
        self.assertTrue(enable < restart[0] < first_setup, calls)

    def test_the_first_setup_leaves_its_background_build_running(self) -> None:
        """#2174 (lab 4, 12-05): setup spawns the member's shared-cache build and returns; the unit must not end it."""
        first_setup = next(
            c for c in self.run_prepare(held=0) if "--unit=frostline-first-setup" in c
        )
        self.assertIn("--property=KillMode=process", first_setup.split())

    def test_units_a_call_before_joining_left_failed_are_reset_before_they_start(
        self,
    ) -> None:
        calls = self.run_prepare(held=0)
        reset = next(i for i, c in enumerate(calls) if " reset-failed " in c)
        enable = next(i for i, c in enumerate(calls) if " enable --now " in c)
        for unit in ("frostline-core.service", "frostline-core.socket"):
            self.assertIn(unit, calls[reset].split())
        self.assertLess(reset, enable, calls)

    def test_a_core_is_left_while_the_account_has_a_device_up(self) -> None:
        self.assertFalse(
            any(
                "frostline-core.service" in c and "restart" in c
                for c in self.run_prepare(held=1)
            )
        )

    def test_a_member_gets_the_daily_cleanup_of_their_own_state(self) -> None:
        enable = next(c for c in self.run_prepare(held=0) if " enable --now " in c)
        self.assertIn("frostline-gc.timer", enable.split())

    def test_a_kit_switch_gives_members_who_lack_it_the_cleanup_timer(self) -> None:
        """Team box, 12-04: members moved from 4.38 had the cleanup timer disabled; only the installing account's was on."""
        calls: list[str] = []

        def fake(argv: list[str], timeout: float = 0) -> mock.Mock:
            calls.append(" ".join(argv))
            return mock.Mock(returncode=0, stdout="", stderr="")

        member = {"uid": ME, "port": 7401, "net": 0, "slots": 6, "admin": True}
        with (
            box({"v": 1, "box_slots": 24, "members": {MYNAME: member}}),
            mock.patch.object(ARB, "root_run", side_effect=fake),
            mock.patch.object(
                ARB, "as_member", side_effect=lambda pw, argv, *a, **k: fake(argv)
            ),
            mock.patch.object(ARB, "counts", return_value=(0, 0)),
            mock.patch.object(ARB, "start_first_setup"),
            mock.patch.object(ARB, "hide_processes", return_value="already"),
            mock.patch.object(ARB.os.path, "exists", return_value=True),
        ):
            reply = ARB.op_team_sync(None, peer(uid=0), {}, [])
        self.assertEqual(reply["restarted"], [MYNAME], reply)
        enabled = [c for c in calls if c.endswith("enable --now frostline-gc.timer")]
        self.assertEqual(len(enabled), 1, calls)

    def test_init_is_refused_while_another_account_runs_devices(self) -> None:
        with (
            box(None) as d,
            mock.patch.object(ARB, "account", return_value=pwd.getpwuid(ME)),
        ):
            other = os.path.join(d, "slots", str(ME + 1))
            os.makedirs(other)
            ARB._write_entry(
                os.path.join(other, "1"),
                {
                    "uid": ME + 1,
                    "member": "stranger",
                    "device": "d1",
                    "pid": os.getpid(),
                    "start": N.start_time(os.getpid()),
                },
            )
            with self.assertRaises(N.Refused) as e:
                ARB.op_team_set(None, peer(uid=0), {"box_slots": 5, "init": MYNAME}, [])
            self.assertEqual(e.exception.code, "busy")
            self.assertIsNone(ARB.load_team())

    def test_set_changes_caps_and_refuses_nonsense(self) -> None:
        with (
            box(doc({MYNAME: member()})),
            mock.patch.object(ARB, "reapply_slices") as applied,
        ):
            r = ARB.op_team_set(
                None, peer(uid=0), {"name": MYNAME, "slots": 4, "admin": True}, []
            )
            applied.assert_called_once()
            self.assertEqual((r["member"]["slots"], r["member"]["admin"]), (4, True))
            with self.assertRaises(N.Refused):
                ARB.op_team_set(None, peer(uid=0), {"name": MYNAME, "slots": -3}, [])
            with self.assertRaises(N.Refused):
                ARB.op_team_set(None, peer(uid=0), {"name": "nobody", "slots": 1}, [])
            self.assertEqual(
                ARB.op_team_set(None, peer(uid=0), {"box_slots": 3}, [])["box_slots"], 3
            )

    def test_lowering_slots_under_a_running_device_is_refused_naming_it(self) -> None:
        """Round 3 (lab 9): `team set alice --slots 1` put a 1.6 GiB ceiling on a slice holding a 3 GiB device and the kernel killed it."""
        gib = 1 << 30
        members = {
            MYNAME: member(slots=6),
            "other": member(uid=ME + 1, port=7402, net=1, slots=6),
        }
        with (
            box(doc(members)) as d,
            mock.patch.object(ARB, "root_run") as applied,
            mock.patch.object(ARB, "reapply_slices", return_value=[]),
            mock.patch.object(
                ARB,
                "slice_limits",
                side_effect=lambda s, t, m=None: (
                    s * 2 * gib,
                    s * 2 * gib * 9 // 10,
                    4096,
                ),
            ),
        ):
            cgroup(d, ME, anon=3 * gib, ceiling=12 * gib)
            running(d, ME, "d1", MYNAME)
            with self.assertRaises(N.Refused) as e:
                ARB.op_team_set(None, peer(uid=0), {"name": MYNAME, "slots": 1}, [])
            self.assertEqual(e.exception.code, "slots-in-use")
            text = str(e.exception)
            self.assertIn("d1", text)  # it names what runs
            self.assertIn("3.0 GiB in use", text)
            self.assertIn("at least 2 slots", text)  # and what would fit
            self.assertEqual(team_members()[MYNAME]["slots"], 6)  # nothing was saved
            applied.assert_not_called()  # nothing was applied
            # a number that fits is applied; once the device is down, the small one is too
            r = ARB.op_team_set(None, peer(uid=0), {"name": MYNAME, "slots": 3}, [])
            self.assertEqual(r["member"]["slots"], 3)
            os.unlink(os.path.join(d, "slots", str(ME), "d1"))
            cgroup(d, ME, anon=gib // 2, ceiling=6 * gib)
            r = ARB.op_team_set(None, peer(uid=0), {"name": MYNAME, "slots": 1}, [])
            self.assertEqual(r["member"]["slots"], 1)

    def test_a_ceiling_that_does_not_fit_waits_and_is_applied_when_it_does(
        self,
    ) -> None:
        gib = 1 << 30
        members = {MYNAME: member(slots=6)}
        with box(doc(members)) as d, mock.patch.object(ARB, "root_run") as run:
            run.return_value = mock.Mock(returncode=0)
            cgroup(d, ME, anon=5 * gib, ceiling=20 * gib)
            with mock.patch.object(
                ARB, "slice_limits", return_value=(4 * gib, 4 * gib * 9 // 10, 8192)
            ):
                late = ARB.reapply_slices()
                self.assertEqual([w["name"] for w in late], [MYNAME])
                self.assertTrue(os.path.exists(ARB.DEFERRED))
                run.assert_not_called()  # the kernel would end the 5 GiB it holds
                cgroup(d, ME, anon=2 * gib, ceiling=20 * gib)  # the work ended
                ARB.reconcile()
                self.assertFalse(os.path.exists(ARB.DEFERRED))
                self.assertIn(f"MemoryMax={4 * gib}", run.call_args.args[0])
                # a ceiling that does not lower the one in force is never held back
                cgroup(d, ME, anon=9 * gib, ceiling=2 * gib)
                self.assertEqual(ARB.reapply_slices(), [])

    def test_a_build_lease_raises_its_holders_ceiling_and_only_while_it_lives(
        self,
    ) -> None:
        gib = 1 << 30
        with (
            box(doc({MYNAME: member(slots=6)})) as d,
            mock.patch.object(ARB, "root_run") as run,
        ):
            run.return_value = mock.Mock(returncode=0)
            with open(ARB.BUILD_LEASE, "w") as f:
                json.dump(
                    {
                        "uid": ME,
                        "name": MYNAME,
                        "pid": os.getpid(),
                        "start": N.start_time(os.getpid()),
                        "ceiling": 22 * gib,
                    },
                    f,
                )
            cgroup(d, ME, anon=gib, ceiling=4 * gib)
            with mock.patch.object(
                ARB, "slice_limits", return_value=(4 * gib, 4 * gib * 9 // 10, 8192)
            ):
                ARB.reapply_slices()
                self.assertIn(f"MemoryMax={22 * gib}", run.call_args.args[0])
                # the holder died without giving it back: the tick drops the record and puts the share back
                with open(ARB.BUILD_LEASE, "w") as f:
                    json.dump(
                        {
                            "uid": ME,
                            "name": MYNAME,
                            "pid": os.getpid(),
                            "start": 1,
                            "ceiling": 22 * gib,
                        },
                        f,
                    )
                self.assertIsNone(ARB.build_lease_of(ME))
                ARB.reconcile()
                self.assertFalse(os.path.exists(ARB.BUILD_LEASE))
                self.assertIn(f"MemoryMax={4 * gib}", run.call_args.args[0])

    def test_a_ceiling_raised_for_a_build_goes_back_after_the_grace_whatever_runs(
        self,
    ) -> None:
        """Review (Opus, round 4): a member that fills its raised slice and lets go of the lease must not keep the ceiling for ever."""
        gib = 1 << 30
        with (
            box(doc({MYNAME: member(slots=6)})) as d,
            mock.patch.object(ARB, "root_run") as run,
        ):
            run.return_value = mock.Mock(returncode=0)
            cgroup(d, ME, anon=12 * gib, ceiling=22 * gib)
            with mock.patch.object(
                ARB, "slice_limits", return_value=(4 * gib, 4 * gib * 9 // 10, 8192)
            ):
                late = ARB.reapply_slices(grace=600)
                self.assertEqual(len(late), 1)
                run.assert_not_called()  # 12 GiB do not fit 4 GiB: it waits
                first = ARB.read_deferred()[MYNAME]["since"]
                with (
                    open(ARB.DEFERRED) as f
                ):  # ten minutes later (the tick: no grace argument, the entry carries it)
                    rows = json.load(f)
                rows[0]["since"] = first - 601
                with open(ARB.DEFERRED, "w") as f:
                    json.dump(rows, f)
                self.assertEqual(ARB.reapply_slices(), [])
                self.assertIn(
                    f"MemoryMax={4 * gib}", run.call_args.args[0]
                )  # now it is the share
                self.assertFalse(os.path.exists(ARB.DEFERRED))

    def test_a_dead_leases_record_is_dropped_only_while_nobody_holds_the_build_lock(
        self,
    ) -> None:
        with box(doc({MYNAME: member()})):
            with open(ARB.BUILD_LEASE, "w") as f:
                json.dump({"uid": ME, "pid": os.getpid(), "start": 1, "ceiling": 1}, f)
            fd = os.open(ARB.BUILD_LOCK, os.O_RDWR | os.O_CREAT, 0o600)
            import fcntl

            fcntl.flock(
                fd, fcntl.LOCK_EX
            )  # the next holder has the lock and has not written its record yet
            self.assertFalse(ARB.drop_stale_lease())
            self.assertTrue(os.path.exists(ARB.BUILD_LEASE))
            os.close(fd)
            self.assertTrue(ARB.drop_stale_lease())
            self.assertFalse(os.path.exists(ARB.BUILD_LEASE))

    def test_remove_refuses_while_devices_run(self) -> None:
        with box(doc({MYNAME: member()})) as d:
            p = os.path.join(d, "slots", str(ME))
            os.makedirs(p)
            ARB._write_entry(
                os.path.join(p, "1"),
                {"uid": ME, "pid": os.getpid(), "start": N.start_time(os.getpid())},
            )
            with self.assertRaises(N.Refused) as e:
                ARB.op_team_remove(None, peer(uid=0), {"name": MYNAME}, [])
            self.assertEqual(e.exception.code, "member-busy")
            seen: list[Any] = []

            def ended(uid: int, name: str) -> list[str]:
                seen.append(
                    team_members()
                )  # the entry is gone BEFORE anything is ended
                return []

            with mock.patch.object(ARB, "end_member", ended):
                self.assertEqual(
                    ARB.op_team_remove(
                        None, peer(uid=0), {"name": MYNAME, "force": True}, []
                    )["removed"],
                    MYNAME,
                )
            self.assertEqual(seen, [{}])
            self.assertEqual(team_members(), {})

    def test_enroll_takes_only_mint_or_revoke_and_a_plain_word(self) -> None:
        with box(doc({MYNAME: member()})):
            for req in (
                {"name": MYNAME, "action": "check", "value": "x"},
                {"name": MYNAME, "action": "mint", "value": "../x"},
                {"name": MYNAME, "action": "mint", "value": ""},
                {"name": "nobody", "action": "mint", "value": "x"},
            ):
                with self.assertRaises(N.Refused, msg=str(req)):
                    ARB.op_team_enroll(None, peer(uid=0), req, [])


class HideProcesses(unittest.TestCase):
    """#2134: a team box's /proc is hidepid=invisible,gid=frostline-proc, changed only while no member runs a device"""

    MOUNTS = (
        "22 1 0:21 / /proc rw,nosuid,nodev,noexec,relatime shared:12 - proc proc rw\n"
        "25 22 0:23 / /proc/sys/fs/binfmt_misc rw,relatime shared:13 - autofs systemd-1 rw,fd=29\n"
    )

    def test_the_proc_options_are_the_last_proc_mount_on_proc(self) -> None:
        self.assertEqual(ARB.proc_options(self.MOUNTS), {"rw"})
        hidden = (
            self.MOUNTS
            + "90 22 0:21 / /proc rw,relatime shared:12 - proc proc rw,gid=997,hidepid=invisible\n"
        )
        opts = ARB.proc_options(hidden)
        self.assertTrue(ARB.proc_hidden(opts, 997))
        self.assertFalse(
            ARB.proc_hidden(opts, 998)
        )  # another group shows the core nothing more
        self.assertFalse(ARB.proc_hidden({"rw", "gid=997", "hidepid=ptraceable"}, 997))

    def test_fstab_gets_one_proc_line_with_the_admins_options(self) -> None:
        text = "# comment proc /proc proc\nUUID=x / ext4 defaults 0 1\nproc /proc proc nosuid,nodev,noexec,hidepid=2,gid=5 0 0\n"
        out = ARB.fstab_hiding(text, 997)
        self.assertEqual(
            out.splitlines(),
            [
                "# comment proc /proc proc",
                "UUID=x / ext4 defaults 0 1",
                "proc /proc proc nosuid,nodev,noexec,hidepid=invisible,gid=997 0 0",
            ],
        )
        self.assertEqual(ARB.fstab_hiding(out, 997), out)
        self.assertEqual(
            ARB.fstab_hiding("UUID=x / ext4 defaults 0 1\n", 997).splitlines()[-1],
            "proc /proc proc defaults,hidepid=invisible,gid=997 0 0",
        )

    def hide(
        self,
        mounts: str,
        fstab: str,
        remount_rc: int = 0,
        members: tuple[str, ...] = (),
        primary: tuple[str, ...] = (),
    ) -> tuple[str, list[str], str]:
        """hide_processes on a box with these mounts and fstab; -> (its answer, what ran in order, fstab after)"""
        ran: list[str] = []
        with tempfile.TemporaryDirectory() as d:
            tab, info = os.path.join(d, "fstab"), os.path.join(d, "mountinfo")
            with open(tab, "w") as f:
                f.write(fstab)
            with open(info, "w") as f:
                f.write(mounts)

            def root_run(argv: list[str], timeout: float = 600) -> mock.Mock:
                with open(tab) as f:
                    ran.append(
                        f"{argv[0]} (fstab {'hidden' if 'hidepid' in f.read() else 'plain'})"
                    )
                return mock.Mock(
                    returncode=remount_rc if argv[0].endswith("mount") else 0,
                    stdout="",
                    stderr="device busy",
                )

            with (
                mock.patch.object(ARB, "root_run", root_run),
                mock.patch.object(ARB, "FSTAB", tab),
                mock.patch.object(ARB, "MOUNTINFO", info),
                mock.patch.object(
                    ARB.grp,
                    "getgrnam",
                    return_value=mock.Mock(gr_gid=997, gr_mem=list(members)),
                ),
                mock.patch.object(
                    ARB.pwd,
                    "getpwall",
                    return_value=[mock.Mock(pw_name="rowan", pw_gid=1000)]
                    + [mock.Mock(pw_name=n, pw_gid=997) for n in primary],
                ),
                mock.patch.object(
                    ARB,
                    "systemctl_user",
                    side_effect=AssertionError("no core restarts"),
                ),
                mock.patch.object(
                    ARB,
                    "counts",
                    side_effect=AssertionError("devices up do not matter"),
                ),
            ):
                said = ARB.hide_processes()
            with open(tab) as f:
                return said, ran, f.read()

    FSTAB = "UUID=x / ext4 defaults 0 1\n"

    def test_the_mount_changes_first_then_fstab_and_nothing_restarts(self) -> None:
        said, ran, tab = self.hide(self.MOUNTS, self.FSTAB)
        self.assertEqual(said, "hidden")
        self.assertEqual(
            ran, ["/usr/sbin/groupadd (fstab plain)", "/usr/bin/mount (fstab plain)"]
        )
        self.assertIn("proc /proc proc defaults,hidepid=invisible,gid=997 0 0", tab)

    def test_a_failed_remount_is_said_and_leaves_fstab(self) -> None:
        said, ran, tab = self.hide(self.MOUNTS, self.FSTAB, remount_rc=32)
        self.assertEqual(said, "failed: could not remount /proc: device busy")
        self.assertEqual(tab, self.FSTAB)

    def test_a_group_with_members_is_refused(self) -> None:
        said, ran, tab = self.hide(self.MOUNTS, self.FSTAB, members=("eve",))
        self.assertTrue(
            said.startswith("failed: frostline-proc has members (eve)"), said
        )
        self.assertEqual(ran, ["/usr/sbin/groupadd (fstab plain)"])
        self.assertEqual(tab, self.FSTAB)

    def test_an_account_whose_primary_group_it_is_is_refused(self) -> None:
        said, ran, tab = self.hide(self.MOUNTS, self.FSTAB, primary=("mallory",))
        self.assertTrue(
            said.startswith("failed: frostline-proc has members (mallory)"), said
        )
        self.assertEqual(tab, self.FSTAB)

    def test_an_already_hidden_mount_still_gets_its_fstab_line(self) -> None:
        hidden = (
            self.MOUNTS
            + "90 22 0:21 / /proc rw,relatime shared:12 - proc proc rw,gid=997,hidepid=invisible\n"
        )
        said, ran, tab = self.hide(hidden, self.FSTAB)
        self.assertEqual((said, ran), ("already", ["/usr/sbin/groupadd (fstab plain)"]))
        self.assertIn("hidepid=invisible,gid=997", tab)


if __name__ == "__main__":
    unittest.main()
