"""tenancy P3: frostline_arbiter.py, team mode's operations in the namespace service. What does not need root is a unit test: the
registry's trust and shape, who may ask for what, the slot table and its caps, the admin listing. Making accounts, units and leases
for real is proved on a lab (tests cannot be root on the check pool).
Run: python3 -m unittest canon/stack/tools/tests/test_arbiter.py"""

import contextlib
import io
import json
import os
import pwd
import select
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from collections.abc import Callable, Generator
from pathlib import Path
from typing import Any, TextIO
from unittest import mock

TOOLS = Path(__file__).resolve().parents[1]
sys.dont_write_bytecode = True
sys.path.insert(0, str(TOOLS))
import frostline_arbiter as ARB  # noqa: E402
import frostline_bgbuild as BG  # noqa: E402
import frostline_launch as FLL  # noqa: E402
import frostline_nsd as N  # noqa: E402

ME = os.getuid()
MYNAME = pwd.getpwuid(ME).pw_name


def write_registry(doc: dict) -> None:
    """Replace the registry the way save_team does (a new file, then rename): a waiter that reads it meanwhile sees the old
    document or the new one, never an empty file."""
    tmp = ARB.REGISTRY + ".test-new"
    with open(tmp, "w") as f:
        os.fchmod(
            f.fileno(), os.stat(ARB.REGISTRY).st_mode & 0o7777
        )  # the check refuses a group-writable registry
        json.dump(doc, f)
    os.replace(tmp, ARB.REGISTRY)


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
            mock.patch.object(N, "read_record", return_value=None),
            mock.patch.object(ARB, "SLOTS_DIR", os.path.join(d, "slots")),
            mock.patch.object(ARB, "SLOT_LOCK", os.path.join(d, "slots.lock")),
            mock.patch.object(ARB, "QUEUE_DIR", os.path.join(d, "queue"), create=True),
            mock.patch.object(ARB, "TEAM_LOCK", os.path.join(d, "team.lock")),
            mock.patch.object(ARB, "CGROUP_USERS", os.path.join(d, "cgroup")),
            mock.patch.object(
                ARB, "SYSTEMD_CONTROL", os.path.join(d, "system.control")
            ),
            mock.patch.object(ARB, "BUILD_LEASE", os.path.join(d, "build.json")),
            mock.patch.object(ARB, "BUILD_LOCK", os.path.join(d, "build.lock")),
            mock.patch.object(ARB, "SLICES_LOCK", os.path.join(d, "slices.lock")),
            mock.patch.object(ARB, "PROC_KERNEL", os.path.join(d, "kernel")),
            mock.patch.object(ARB, "PROC_MOUNTS", os.path.join(d, "mounts")),
            mock.patch.object(ARB, "RUN_USER", os.path.join(d, "run-user")),
            mock.patch.object(
                ARB, "TEAM_TMPFS_WANTS", os.path.join(d, "frostline-team-tmpfs.service")
            ),
            # no test reaches the real systemctl: a test that checks the commands patches root_run again inside
            mock.patch.object(
                ARB,
                "root_run",
                return_value=mock.Mock(returncode=0, stdout="", stderr=""),
            ),
        ):
            with (
                contextlib.ExitStack() as more
            ):  # what member_leftovers reads, all in the test's folder
                for name, value in (
                    ("LINGER_DIR", os.path.join(d, "linger")),
                    ("RUNTIME_CONTROL", os.path.join(d, "run.control")),
                    ("SYSTEM_UNITS", os.path.join(d, "system")),
                    ("PROC", os.path.join(d, "proc")),
                    ("BOOST_DIR", os.path.join(d, "boost")),
                    ("PRESSURE_DIR", os.path.join(d, "pressure")),
                    ("TEAM_SYNC_DUE", os.path.join(d, "team-sync.json")),
                    ("TEAM_SYNC_KIT", os.path.join(d, "team-sync.kit")),
                    ("TEAM_SYNC_LOCK", os.path.join(d, "team-sync.lock")),
                    ("SWITCH_LOCK", os.path.join(d, "core-switch.lock")),
                ):
                    more.enter_context(mock.patch.object(ARB, name, value))
                more.enter_context(
                    mock.patch.object(N, "STANDIN_DIR", os.path.join(d, "standin"))
                )
                more.enter_context(
                    mock.patch.object(N, "RESOLVER_COPY", os.path.join(d, "conf"))
                )
                more.enter_context(
                    mock.patch.object(N, "forwards_guarded", return_value=False)
                )
                bounds(d)
                yield d


def bounds(
    d: str,
    rmid: int = 1,
    sem: str = "32000\t65536\t500\t1024",
    msgmni: int = 64,
    msgmnb: int = 16384,
    unit: bool = True,
) -> None:
    """what the kernel and systemd show of install.sh's team bounds (bounded unless told otherwise; no shared tmpfs listed)"""
    os.makedirs(os.path.join(d, "kernel"), exist_ok=True)
    Path(d, "mounts").touch()
    for name, value in (
        ("shm_rmid_forced", rmid),
        ("sem", sem),
        ("msgmni", msgmni),
        ("msgmnb", msgmnb),
    ):
        with open(os.path.join(d, "kernel", name), "w") as f:
            f.write(f"{value}\n")
    wants = os.path.join(d, "frostline-team-tmpfs.service")
    if unit:
        Path(wants).touch()
    elif os.path.exists(wants):
        os.unlink(wants)


def team_of() -> dict[str, Any]:
    """the scratch registry, read as the service reads it"""
    team = ARB.load_team()
    assert team is not None
    return team


def cgroup(d: str, uid: int, anon: int, ceiling: int | None) -> None:
    """The member's slice as the kernel shows it: what it holds (anonymous memory) and its MemoryMax."""
    base = os.path.join(d, "cgroup", f"user-{uid}.slice")
    os.makedirs(base, exist_ok=True)
    with open(os.path.join(base, "memory.stat"), "w") as f:
        f.write(f"anon {anon}\nfile 12345\nshmem 0\nkernel 0\n")
    with open(os.path.join(base, "memory.max"), "w") as f:
        f.write("max\n" if ceiling is None else f"{ceiling}\n")


def current(d: str, uid: int, cur: int, inactive: int = 0) -> None:
    """the slice's memory.current, and the cold cache (inactive_file) its working set leaves out"""
    base = os.path.join(d, "cgroup", f"user-{uid}.slice")
    with open(os.path.join(base, "memory.current"), "w") as f:
        f.write(f"{cur}\n")
    with open(os.path.join(base, "memory.stat"), "a") as f:
        f.write(f"inactive_file {inactive}\n")


def running(
    d: str, uid: int, device: str, member: str = "alice", since: int = 0
) -> None:
    os.makedirs(os.path.join(d, "slots", str(uid)), exist_ok=True)
    ARB._write_entry(
        os.path.join(d, "slots", str(uid), device),
        {
            "uid": uid,
            "member": member,
            "device": device,
            "pid": os.getpid(),
            "start": N.start_time(os.getpid()),
            "since": since,
        },
    )


def slice_calls(run: mock.Mock) -> list[list[str]]:
    """the root commands that set this member's own slice"""
    return [c.args[0] for c in run.call_args_list if f"user-{ME}.slice" in c.args[0]]


def users_calls(run: mock.Mock) -> list[list[str]]:
    """the root commands that set user.slice"""
    return [c.args[0] for c in run.call_args_list if "user.slice" in c.args[0]]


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
            path, _ = ARB.take_slot(peer(), "dev")  # recorded, never refused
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


BOB = ME + 1  # a second account (the account database is faked for it: bob_known)
ROOMY = {
    "memory_devices": 99,
    "memory_share": 1 << 40,
    "memory_cap": 1 << 40,
    "members": 2,
    "total_slots": 8,
    "box_memory": 1 << 41,
}


@contextlib.contextmanager
def bob_known() -> Generator[None]:
    real = pwd.getpwuid

    def getpwuid(uid: int) -> object:
        return mock.Mock(pw_name="bob") if uid == BOB else real(uid)

    with mock.patch.object(ARB.pwd, "getpwuid", getpwuid):
        yield


def two(box_slots: int = 1, mine: int = 4, bobs: int = 4) -> dict[str, Any]:
    return doc(
        {
            MYNAME: member(slots=mine),
            "bob": member(uid=BOB, port=7402, net=1, slots=bobs),
        },
        box=box_slots,
    )


class Queue(unittest.TestCase):
    """`up --queue` (ARBITER.md "The queue"): a refused `supervise` waits in line in its own worker; members take turns."""

    def setUp(self) -> None:
        for p in (
            mock.patch.object(ARB, "QUEUE_TICK_S", 0.05, create=True),
            mock.patch.object(ARB, "share_of", return_value=ROOMY),
        ):
            p.start()
            self.addCleanup(p.stop)
        self.enterContext(bob_known())

    def tickets(self) -> list[dict[str, Any]]:
        with ARB.locked(ARB.SLOT_LOCK):
            return ARB._tickets()

    def wait_for(self, what: Callable[[], object], seconds: float = 20) -> None:
        end = time.monotonic() + seconds
        while not what():
            if time.monotonic() > end:
                self.fail("timed out waiting")
            time.sleep(0.02)

    def answers(self, fd: int, n: int, seconds: float) -> list[str]:
        """up to N `PID DEVICE said` lines from the workers, or fewer after SECONDS: a regression fails, it does not hang"""
        out, buf, end = [], b"", time.monotonic() + seconds
        while len(out) < n and (left := end - time.monotonic()) > 0:
            if not select.select([fd], [], [], left)[0]:
                break
            chunk = os.read(fd, 4096)
            if not chunk:
                break
            buf += chunk
            while b"\n" in buf:
                line, buf = buf.split(b"\n", 1)
                out.append(line.decode())
        return out

    def queued(
        self, uid: int, device: str, out_w: int, queue: float = 60
    ) -> tuple[int, int]:
        """a forked worker that asks for a slot with --queue and says `PID DEVICE ok|REFUSAL` when it has an answer, then holds the
        slot until its release pipe is written (as the service's worker holds it for its supervisor) -> (pid, release pipe)"""
        rel_r, rel_w = os.pipe()
        pid = os.fork()
        if pid == 0:  # pragma: no cover - the child
            code = 0
            try:
                os.close(rel_w)
                try:
                    path, _ = ARB.take_slot(peer(uid), device, queue=queue)
                    said = "ok"
                except N.Refused as e:
                    path, said = None, f"{e.code}: {e}"
                os.write(
                    out_w,
                    f"{os.getpid()} {device} {said}".replace("\n", " ").encode()
                    + b"\n",
                )
                os.read(rel_r, 1)
                if path:
                    ARB.release_slot(path)
            except BaseException:  # noqa: BLE001
                code = 1
            finally:
                os._exit(code)
        os.close(rel_r)
        self.addCleanup(Slots.end, [(pid, rel_w)])
        return pid, rel_w

    def test_members_take_turns_oldest_first(self) -> None:
        """fairness across two accounts: alice queues three launches, then bob one; as slots free one at a time the grants go
        alice, bob, alice, alice (a member's second ticket waits behind every member's first), never above the box's cap"""
        with box(two(box_slots=1)) as d:
            running(
                d, ME + 7, "blocker"
            )  # the box's one slot is held (another account's device)
            out_r, out_w = os.pipe()
            workers = {}
            for uid, dev in ((ME, "a1"), (ME, "a2"), (ME, "a3"), (BOB, "b1")):
                workers[dev] = self.queued(uid, dev, out_w)
                n = len(workers)
                self.wait_for(
                    lambda n=n: len(self.tickets()) == n
                )  # filed in this order
            os.close(out_w)
            order = []
            answers = os.fdopen(out_r)
            os.unlink(
                os.path.join(d, "slots", str(ME + 7), "blocker")
            )  # the device ends: one slot frees
            for _ in range(4):
                pid, dev, said = answers.readline().split(" ", 2)
                self.assertEqual(said.strip(), "ok", said)
                order.append(dev)
                self.assertEqual(ARB.counts(ME)[1], 1)  # never above the box's cap
                self.assertEqual(len(self.tickets()), 3 - len(order) + 1)
                Slots.end(
                    [workers[dev]]
                )  # that device ends: the next in line gets the slot
            self.assertEqual(order, ["a1", "b1", "a2", "a3"])
            self.assertEqual(self.tickets(), [])

    def test_a_dead_ticket_is_swept_and_blocks_nobody(self) -> None:
        with box(two(box_slots=1)) as d:
            running(d, ME + 7, "blocker")
            out_r, out_w = os.pipe()
            dead, _ = self.queued(ME, "a1", out_w)
            self.wait_for(lambda: len(self.tickets()) == 1)
            os.kill(
                dead, signal.SIGKILL
            )  # the waiting worker dies without a word (its launcher's unit was stopped)
            os.waitpid(dead, 0)
            self.queued(BOB, "b1", out_w)
            self.wait_for(
                lambda: [t["uid"] for t in self.tickets()] == [BOB]
            )  # the dead one is gone
            os.close(out_w)
            os.unlink(os.path.join(d, "slots", str(ME + 7), "blocker"))
            with os.fdopen(out_r) as answers:
                self.assertEqual(answers.readline().split(" ", 2)[1:], ["b1", "ok\n"])
            self.assertEqual(ARB.counts(BOB), (1, 1))

    def test_a_caller_that_goes_drops_its_ticket_and_gets_nothing(self) -> None:
        with box(two(box_slots=1)) as d:
            running(d, ME + 7, "blocker")
            seen: list[dict[str, Any]] = []

            def waiting(progress: dict[str, Any]) -> bool:
                seen.append(progress)
                return len(seen) < 3  # the third look finds the caller gone

            with self.assertRaises(N.Refused) as e:
                ARB.take_slot(peer(), "a1", queue=60, waiting=waiting)
            self.assertEqual(e.exception.code, "gone")
            self.assertEqual(
                (
                    seen[0]["position"],
                    seen[0]["ahead"],
                    seen[0]["box_held"],
                    seen[0]["box_slots"],
                ),
                (1, 0, 1, 1),
            )
            self.assertEqual(self.tickets(), [])
            self.assertEqual(ARB.counts(ME), (0, 1))  # no slot was taken for it

    def test_the_bound_ends_the_wait_with_the_refusal_and_the_time_waited(self) -> None:
        def stuck(_n: int, _f: object) -> None:
            raise AssertionError(
                "the wait did not end at its bound"
            )  # SEC-2646 N4: fail, not hang

        old = signal.signal(signal.SIGALRM, stuck)
        self.addCleanup(signal.signal, signal.SIGALRM, old)
        self.addCleanup(signal.setitimer, signal.ITIMER_REAL, 0)
        signal.setitimer(signal.ITIMER_REAL, 10)
        with box(two(box_slots=1)) as d:
            running(d, ME + 7, "blocker")
            t0 = time.monotonic()
            with self.assertRaises(N.Refused) as e:
                ARB.take_slot(peer(), "a1", queue=0.4)
            self.assertLess(time.monotonic() - t0, 5)
            self.assertEqual(e.exception.code, "slots")
            self.assertIn(
                "this box already runs 1 devices, its limit", str(e.exception)
            )
            self.assertRegex(str(e.exception), r"\(waited \d+ s in line\)$")
            self.assertEqual(self.tickets(), [])
            self.assertEqual(ARB.counts(ME), (0, 1))

    def test_without_queue_nothing_changes(self) -> None:
        """no --queue: the refusal is today's, at once, and nothing is filed; a box with room grants as before"""
        with box(two(box_slots=1)) as d:
            running(d, ME + 7, "blocker")
            t0 = time.monotonic()
            with self.assertRaises(N.Refused) as e:
                ARB.take_slot(peer(), "a1")
            self.assertLess(time.monotonic() - t0, 1)
            self.assertEqual(e.exception.code, "slots")
            self.assertEqual(
                str(e.exception),
                "this box already runs 1 devices, its limit (`frostline team ls --devices` shows who holds them)",
            )
            self.assertFalse(os.path.exists(os.path.join(d, "queue")))
            os.unlink(os.path.join(d, "slots", str(ME + 7), "blocker"))
            path, _ = ARB.take_slot(peer(), "a1")
            self.assertTrue(os.path.exists(path))

    def test_a_figure_past_the_members_memory_is_refused_and_never_queued(self) -> None:
        """a launch whose own memory figure no box state can meet files no ticket: it would never be granted, and while it waited
        the line would hold free slots against the other members' launches"""
        with (
            box(two(box_slots=2)) as d,
            mock.patch.object(ARB, "memory_total", return_value=16 << 30),
        ):
            running(d, ME + 7, "blocker")
            looks: list[dict[str, Any]] = []

            def waiting(progress: dict[str, Any]) -> bool:
                looks.append(progress)
                return False

            with self.assertRaises(N.Refused) as e:
                ARB.take_slot(peer(), "a1", reserve=1 << 39, queue=60, waiting=waiting)
            self.assertEqual(looks, [], "a ticket was filed and waited on")
            self.assertNotIn(e.exception.code, ("slots", "gone"))
            self.assertIn("more than all the members' memory", str(e.exception))
            self.assertFalse(os.path.exists(os.path.join(d, "queue")))
            path, _ = ARB.take_slot(peer(BOB), "b1")  # the free slot is bob's at once
            self.assertTrue(os.path.exists(path))

    def test_an_unqueued_launch_cannot_jump_the_line(self) -> None:
        """a free slot belongs to the line first: while a ticket waits, a launch without --queue is refused full"""
        with box(two(box_slots=2)) as d:
            running(d, ME + 7, "blocker")
            running(d, ME + 8, "blocker2")
            out_r, out_w = os.pipe()
            self.queued(ME, "a1", out_w)
            self.wait_for(lambda: len(self.tickets()) == 1)
            with ARB.locked(
                ARB.SLOT_LOCK
            ):  # one slot frees while a1 sleeps between looks
                os.unlink(os.path.join(d, "slots", str(ME + 8), "blocker2"))
                team = ARB.load_team()
                assert team is not None
                with self.assertRaises(N.Refused) as e:
                    ARB.line_ahead(team, BOB)
            self.assertIn("1 launch waiting in line", str(e.exception))
            self.assertEqual(e.exception.code, "slots")
            os.close(out_w)
            with os.fdopen(out_r) as answers:
                self.assertEqual(answers.readline().split(" ", 2)[1:], ["a1", "ok\n"])

    def test_take_slot_without_queue_is_refused_while_a_ticket_waits(self) -> None:
        """SEC-2646 L1(a): the rule through take_slot itself, not only line_ahead: a slot that frees while the line sleeps between
        looks is not a plain launch's"""
        with box(two(box_slots=2)) as d:
            running(d, ME + 7, "blocker")
            running(d, ME + 8, "blocker2")
            out_r, out_w = os.pipe()
            with mock.patch.object(
                ARB, "QUEUE_TICK_S", 2.0
            ):  # the worker's looks are 2 s apart
                self.queued(ME, "a1", out_w)
            self.wait_for(lambda: len(self.tickets()) == 1)
            time.sleep(0.3)  # past its first look
            os.unlink(os.path.join(d, "slots", str(ME + 8), "blocker2"))
            with self.assertRaises(N.Refused) as e:
                ARB.take_slot(peer(BOB), "b1")
            self.assertIn("1 launch waiting in line", str(e.exception))
            os.close(out_w)
            self.assertEqual(
                [a.split(" ", 2)[1:] for a in self.answers(out_r, 1, 10)],
                [["a1", "ok"]],
            )

    def test_a_name_given_to_another_account_mid_wait_is_refused(self) -> None:
        """SEC-2646 L1(c) (probe P2): the member check at every look is by name AND uid"""
        with box(two(box_slots=1)) as d:
            running(d, ME + 7, "blocker")
            out_r, out_w = os.pipe()
            self.queued(ME, "a1", out_w, queue=30)
            self.wait_for(lambda: len(self.tickets()) == 1)
            with ARB.locked(ARB.SLOT_LOCK):
                team = ARB.load_team()
                assert team is not None
                team["members"][MYNAME]["uid"] = (
                    ME + 9
                )  # an administrator gave the name to another account
                write_registry(team)
                os.unlink(
                    os.path.join(d, "slots", str(ME + 7), "blocker")
                )  # and a slot frees
            os.close(out_w)
            got = self.answers(out_r, 1, 5)
            self.assertTrue(got and "not-member" in got[0], got)
            self.assertEqual(ARB.counts(ME)[0], 0)

    def test_one_ticket_per_member_and_device(self) -> None:
        """SEC-2646 L1(d) (probe P3)"""
        with box(two(box_slots=1)) as d:
            running(d, ME + 7, "blocker")
            out_r, out_w = os.pipe()
            self.queued(ME, "a1", out_w, queue=30)
            self.wait_for(lambda: len(self.tickets()) == 1)
            self.queued(ME, "a1", out_w, queue=30)
            got = self.answers(out_r, 1, 5)
            self.assertTrue(got and "already waits in line" in got[0], got)
            self.assertEqual(len(self.tickets()), 1)
            os.unlink(
                os.path.join(d, "slots", str(ME + 7), "blocker")
            )  # the first ends here, granted, not at teardown
            os.close(out_w)
            self.assertEqual(
                [a.split(" ", 2)[1:] for a in self.answers(out_r, 1, 10)],
                [["a1", "ok"]],
            )

    def test_a_ticket_without_the_memory_at_its_turn_is_not_granted_and_the_next_goes(
        self,
    ) -> None:
        """SEC-2646 L1(b) (probe P4): the cap and memory check holds at a ticket's turn; the ticket behind it is not held up"""
        real = ARB.inside_room

        def inside(
            team: dict[str, Any],
            uid: int,
            name: str,
            reserve: int | None,
            uncached: bool,
            dirpath: str | None = None,
        ) -> None:
            if uid == ME:
                raise N.Refused("no memory for this device", "slots")
            real(team, uid, name, reserve, uncached, dirpath)

        with box(two(box_slots=1)) as d, mock.patch.object(ARB, "inside_room", inside):
            running(d, ME + 7, "blocker")
            out_r, out_w = os.pipe()
            self.queued(ME, "a1", out_w, queue=3)
            self.wait_for(lambda: len(self.tickets()) == 1)
            self.queued(BOB, "b1", out_w, queue=3)
            self.wait_for(lambda: len(self.tickets()) == 2)
            os.unlink(os.path.join(d, "slots", str(ME + 7), "blocker"))
            os.close(out_w)
            got = self.answers(out_r, 2, 10)
            self.assertEqual(ARB.counts(ME)[0], 0)
            self.assertIn(["b1", "ok"], [g.split(" ", 2)[1:] for g in got])

    def test_a_ticket_its_own_cap_held_says_so_at_its_bound(self) -> None:
        """SEC-2646 N1 (probe P1): filed when the box was full, then the box had room but the member was at its own cap: the
        timeout names the member's cap and `frostline down`, not the box"""
        with box(two(box_slots=2, mine=1)) as d:
            running(d, ME + 7, "blk1")
            running(d, ME + 8, "blk2")
            out_r, out_w = os.pipe()
            self.queued(ME, "a1", out_w, queue=1.5)
            self.wait_for(lambda: len(self.tickets()) == 1)
            with ARB.locked(ARB.SLOT_LOCK):
                os.unlink(os.path.join(d, "slots", str(ME + 7), "blk1"))
                os.unlink(os.path.join(d, "slots", str(ME + 8), "blk2"))
                running(
                    d, ME, "mine", member=MYNAME
                )  # alice's own device: she is at her cap of 1
            os.close(out_w)
            got = self.answers(out_r, 1, 10)
            self.assertTrue(got, "no answer")
            self.assertIn("already runs 1 device, the limit for this account", got[0])
            self.assertRegex(got[0], r"\(waited \d+ s in line\)$")

    def test_a_member_at_its_own_cap_waits_out_of_line(self) -> None:
        with box(two(box_slots=2, mine=1)) as d:
            running(d, ME, "mine", member=MYNAME)  # alice is at her own cap of 1
            out_r, out_w = os.pipe()
            waiter, _ = self.queued(ME, "a2", out_w)
            self.wait_for(lambda: len(self.tickets()) == 1)
            path, _ = ARB.take_slot(
                peer(BOB), "b1"
            )  # bob, under his cap, takes the box's free slot at once: alice blocks nobody
            self.assertTrue(os.path.exists(path))
            self.assertEqual(ARB.counts(BOB), (1, 2))
            os.kill(
                waiter, signal.SIGKILL
            )  # still waiting for alice's own device to end: ended here, before the box goes
            os.waitpid(waiter, 0)
            os.close(out_w)
            os.close(out_r)

    def test_in_line_order(self) -> None:
        team = two(box_slots=4, mine=4, bobs=1)
        t: list[dict[str, Any]] = [
            {"uid": u, "seq": s, "path": f"p{s}"}
            for u, s in ((ME, 1), (ME, 2), (BOB, 3), (ME, 4), (BOB, 5))
        ]
        self.assertEqual([x["seq"] for x in ARB.in_line(team, t, {})], [1, 3, 2, 5, 4])
        self.assertEqual(
            [x["seq"] for x in ARB.in_line(team, t, {BOB: 1})], [1, 2, 4]
        )  # bob at his cap of 1
        # alice had the last grant from the line: in every round bob goes first
        self.assertEqual(
            [x["seq"] for x in ARB.in_line(team, t, {}, turns={ME: 2, BOB: 1})],
            [3, 1, 5, 2, 4],
        )
        # had its turn but not the memory just now: out of the others' way, never its own
        t[0]["stuck"] = time.time()
        self.assertEqual([x["seq"] for x in ARB.in_line(team, t, {})], [2, 3, 4, 5])
        self.assertEqual(
            [x["seq"] for x in ARB.in_line(team, t, {}, me="p1")], [1, 3, 2, 5, 4]
        )

    def test_a_member_that_refills_one_ticket_at_a_time_cannot_starve_another(
        self,
    ) -> None:
        # REV-2646 #2: alice files a1 and a2; bob keeps exactly one fresh ticket waiting (a CI loop), refilling after each grant.
        # Turns are the member's, not the ticket's: after a1, bob's ticket goes once, then a2 (it waited longest among the
        # members not served since), never bob, bob, bob...
        with box(two(box_slots=1)) as d:
            team = ARB.load_team()
            assert team is not None
            qdir = os.path.join(d, "queue")
            os.makedirs(qdir)
            t: list[dict[str, Any]] = [
                {"uid": ME, "seq": 1, "path": "a1"},
                {"uid": ME, "seq": 2, "path": "a2"},
            ]
            seq, granted = 2, []
            for _ in range(6):
                if not any(x["uid"] == BOB for x in t):
                    seq += 1
                    t.append({"uid": BOB, "seq": seq, "path": f"b{seq}"})
                if not t:
                    break
                first = ARB.in_line(team, t, {}, turns=ARB._turns(qdir))[0]
                granted.append(first["path"])
                ARB._turn_taken(qdir, first["uid"], {ME, BOB})
                t.remove(first)
            self.assertEqual(granted[:4], ["a1", "b3", "a2", "b4"])

    def test_a_new_member_on_a_removed_members_uid_starts_as_never_served(self) -> None:
        # REV-2646-delta LOW-5: turns are kept for the registry's uids only
        with tempfile.TemporaryDirectory() as qdir:
            ARB._turn_taken(
                qdir, BOB, {ME, BOB}
            )  # bob served last (2), me before (1)... then bob is removed
            ARB._turn_taken(qdir, ME, {ME, BOB})
            ARB._turn_taken(qdir, BOB, {ME, BOB})
            ARB._turn_taken(
                qdir, ME, {ME}
            )  # a grant after bob left: his number is dropped
            self.assertEqual(ARB._turns(qdir), {ME: 3})
            self.assertEqual(
                ARB._turns(qdir).get(BOB, 0), 0
            )  # a new account given bob's uid goes first in its round

    def test_a_cap_set_to_0_while_waiting_refuses_at_once(self) -> None:
        # REV-2646 #7: no wait lifts a cap of 0; the waiter is told now, not after its whole bound
        with box(two(box_slots=1)) as d:
            running(d, ME + 7, "blocker")
            out_r, out_w = os.pipe()
            self.queued(ME, "a1", out_w, queue=60)
            self.wait_for(lambda: len(self.tickets()) == 1)
            os.close(out_w)
            with open(ARB.REGISTRY) as f:
                doc = json.load(f)
            doc["members"][MYNAME]["slots"] = 0
            write_registry(doc)
            t0 = time.monotonic()
            said = os.fdopen(out_r).readline()
            self.assertLess(time.monotonic() - t0, 5)
            self.assertIn("may not run devices on this box now", said)
            self.wait_for(lambda: self.tickets() == [])

    def test_a_ticket_past_its_bound_is_out_of_line_whatever_its_worker_does(
        self,
    ) -> None:
        # REV-2646 #1, defence in depth: a worker stuck (a caller that stopped reading) cannot keep its place past the bound
        with box(two(box_slots=1)) as d:
            qdir = os.path.join(d, "queue", str(ME))
            os.makedirs(qdir)
            me = {
                "uid": ME,
                "member": MYNAME,
                "pid": os.getpid(),
                "start": N.start_time(os.getpid()),
                "seq": 1,
            }
            for n, until in (
                ("1", time.time() - ARB.QUEUE_GRACE_S - 5),
                ("2", time.time() + 60),
            ):
                with open(os.path.join(qdir, n), "w") as f:
                    json.dump(dict(me, seq=int(n), until=until), f)
            self.assertEqual([t["seq"] for t in self.tickets()], [2])
            self.assertTrue(
                os.path.exists(os.path.join(qdir, "1"))
            )  # left for its own worker's finally

    def test_caps_on_the_line(self) -> None:
        with box(two(box_slots=1)) as d:
            os.makedirs(os.path.join(d, "queue", str(ME)))
            for n in range(ARB.QUEUE_PER_MEMBER):
                ARB._write_entry(
                    os.path.join(d, "queue", str(ME), str(n + 1)),
                    {
                        "uid": ME,
                        "pid": os.getpid(),
                        "start": N.start_time(os.getpid()),
                        "seq": n + 1,
                        "device": f"x{n}",
                    },
                )
            with ARB.locked(ARB.SLOT_LOCK), self.assertRaises(N.Refused) as e:
                ARB.file_ticket(peer(), MYNAME, "y", 60, "full")
            self.assertIn("the most a member may", str(e.exception))
            with ARB.locked(ARB.SLOT_LOCK):
                t = ARB.file_ticket(
                    peer(BOB), "bob", "x0", 60, "full"
                )  # bob may: the caps are a member's own
            self.assertEqual((t["uid"], t["seq"]), (BOB, ARB.QUEUE_PER_MEMBER + 1))
            os.unlink(t["path"])
            with (
                mock.patch.object(ARB, "QUEUE_PER_BOX", ARB.QUEUE_PER_MEMBER),
                ARB.locked(ARB.SLOT_LOCK),
                self.assertRaises(N.Refused) as e,
            ):
                ARB.file_ticket(peer(BOB), "bob", "z", 60, "full")
            self.assertIn("the most this box takes", str(e.exception))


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
            first, _ = ARB.take_slot(peer(), "a")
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
                        path, _ = ARB.take_slot(peer(), f"d{os.getpid()}")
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
            "memory_share": 1 << 40,
            "memory_cap": 1 << 40,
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
            "memory_share": 1 << 40,
            "memory_cap": 1 << 40,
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

    @contextlib.contextmanager
    def written_while(self, look: Callable[[], object]) -> Generator[list[object]]:
        """each slot written in here stands half written (still empty) while another process runs LOOK, as the worker of
        another command does -> what LOOK gave, in order"""
        real, seen = json.dump, []

        def dump(entry: object, f: TextIO) -> None:
            r, w = os.pipe()
            pid = os.fork()
            if pid == 0:  # pragma: no cover - the child
                out: object = None
                try:
                    out = look()
                except BaseException as e:  # noqa: BLE001 - said, so the test shows it
                    out = repr(e)
                finally:
                    os.write(w, json.dumps(out).encode())
                    os._exit(0)
            os.close(w)
            with os.fdopen(r) as answer:
                seen.append(json.loads(answer.read()))
            os.waitpid(pid, 0)
            real(entry, f)

        with mock.patch.object(ARB.json, "dump", dump):
            yield seen

    def test_a_status_asked_during_a_start_does_not_cost_the_start(self) -> None:
        class Asked(Exception):
            pass

        def status() -> object:
            # up to the first lock it takes (the start holds it): what it does to the table is done by then
            with (
                mock.patch.object(ARB, "locked", side_effect=Asked),
                contextlib.suppress(Asked),
            ):
                ARB.op_slot_status(None, peer(), {}, [])
            return ARB.counts(ME)

        with box(doc({MYNAME: member(slots=2)}, box=8)) as d:
            self.worker(d, os.getppid())  # a device that is up
            with self.written_while(status) as seen:
                path, _ = ARB.take_slot(peer(), "second")
                ARB.slot_child(path, os.getppid())
            self.assertEqual(
                seen, [[1, 1], [2, 2]]
            )  # the half-written slot is no device, and does not count twice once it is one
            assert path is not None
            slot = json.loads(Path(path).read_text())
            self.assertEqual((slot["device"], slot["child"]), ("second", os.getppid()))
            self.assertEqual(ARB.counts(ME), (2, 2))

    def test_a_half_written_slot_goes_with_its_writer(self) -> None:
        with box(doc({MYNAME: member()})) as d:
            mine = os.path.join(d, "slots", str(ME))
            os.makedirs(mine)
            me, start = os.getpid(), N.start_time(os.getpid())
            whole = {"uid": ME, "pid": me, "start": start}
            # the last three: its writer ended, its number is another process's now, no number at all
            for name in (
                f"{me}",
                f"{me}.{start}.new",
                f"0.{start}.new",
                f"{me}.1.new",
                "x.new",
            ):
                Path(mine, name).write_text(json.dumps(whole))
            self.assertEqual(
                len(ARB._entries_read()), 1
            )  # a slot written again is one slot
            self.assertEqual(len(ARB._entries()), 1)
            self.assertEqual(
                sorted(os.listdir(mine)),
                [f"{me}", f"{me}.{start}.new"],
            )

    def test_a_half_written_slot_is_no_used_place_whoever_has_its_number(self) -> None:
        other = os.getppid()
        for start in (1, N.start_time(other)):  # its writer ended, or writes it now
            with box(doc({MYNAME: member(slots=1)}, box=1)) as d:
                mine = Path(d, "slots", str(ME))
                mine.mkdir(parents=True)
                whole = {"uid": ME, "pid": other, "start": N.start_time(other)}
                (mine / f"{other}.{start}.new").write_text(json.dumps(whole))
                self.assertEqual(ARB.counts(ME), (0, 0))
                self.assertIsNotNone(ARB.take_slot(peer(), "first")[0])
                self.assertEqual(ARB.counts(ME), (1, 1))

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
            chore, _ = ARB.take_slot(peer(), "bgcache")  # a cache build runs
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
            with self.assertRaises(N.Refused) as second:
                ARB.take_slot(peer(), "bgls")  # a second chore waits for the first
            self.assertTrue(BG.chore_first(str(second.exception)))
        with (
            box(doc({MYNAME: member(slots=0)}, box=4)),
            self.assertRaises(N.Refused) as paused,
        ):
            ARB.take_slot(peer(), "bgcache")
        self.assertFalse(BG.chore_first(str(paused.exception)))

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
                self.assertFalse(ARB.check_room(peer(), team, MYNAME, entry))
            with (
                mock.patch.object(ARB, "counts", return_value=(3, 3)),
                mock.patch.object(
                    ARB,
                    "borrow_terms",
                    return_value=((1 << 30) // 2, 20 << 30, 20 << 30),
                ),
            ):
                with self.assertRaises(N.Refused) as e:
                    ARB.check_room(peer(), team, MYNAME, entry)
                refused = ARB.op_slot_status(None, peer(), {}, [])
        self.assertEqual(e.exception.code, "slots")
        for said in (
            "5.6 GiB: 6 of 30 device slots among 5 members of the box's 31.3 GiB",
            "holds at most 3 devices and 3 are up, and the box is short: 0.5 GiB free to borrow, 2 GiB needed. More would thrash.",
            "Retry when the box has room",
            "memory share",
            "That bound is for light apps",
            "about 4.5 GiB a device",
            "sudo frostline team remove NAME",
            "frostline limits",
        ):
            self.assertIn(said, str(e.exception))
        self.assertEqual((refused["free"], refused["code"]), (False, "slots"))

    def test_a_refusal_during_a_shared_cache_build_says_to_retry_after_it(self) -> None:
        """root 12-10 (lab 9 canary-lite: "0.0 GiB free to borrow" while the box's cache build held 11 GB): the refusal says the build
        holds that memory only until it ends, and to retry then; with no build in flight it says what it said."""
        gib = 1 << 30
        with box(doc({MYNAME: member(slots=6)}, box=24)):
            team = ARB.load_team()
            assert team is not None
            entry = team["members"][MYNAME]

            def refusal() -> str:
                with (
                    mock.patch.object(ARB, "counts", return_value=(3, 3)),
                    mock.patch.object(
                        ARB,
                        "share_of",
                        return_value={
                            "memory_devices": 3,
                            "memory_share": 5 * gib,
                            "memory_cap": 27 * gib,
                            "members": 2,
                            "total_slots": 12,
                            "box_memory": 31 * gib,
                        },
                    ),
                    mock.patch.object(
                        ARB, "borrow_terms", return_value=(0, 20 * gib, 20 * gib)
                    ),
                ):
                    with self.assertRaises(N.Refused) as e:
                        ARB.check_room(peer(), team, MYNAME, entry)
                return str(e.exception)

            def as_admin() -> str:
                with mock.patch.object(ARB, "is_admin", return_value=True):
                    return refusal()

            self.assertIn("Retry when the box has room", refusal())
            self.assertNotIn("shared-cache build", refusal())
            lease = {
                "uid": ME + 1,
                "name": "b",
                "pid": os.getpid(),
                "start": N.start_time(os.getpid()),
                "ceiling": 22 * gib,
                "need": 20 * gib,
            }
            Path(ARB.BUILD_LEASE).write_text(json.dumps(lease))
            said = refusal()
            # a member that is no administrator is not told whose build it is
            self.assertIn(
                "More would thrash. another member's shared-cache build holds up to 22 GiB until it ends (a build runs at most 30"
                " minutes): that memory comes back when it ends, not as an owner's use.",
                said,
            )
            self.assertNotIn("b's", said)
            self.assertIn("Retry when the shared-cache build ends", said)
            self.assertIn("b's shared-cache build holds up to 22 GiB", as_admin())
            Path(ARB.BUILD_LEASE).write_text(json.dumps(lease | {"uid": ME}))
            self.assertIn(
                "b's shared-cache build holds up to 22 GiB", refusal()
            )  # its own build names it
            Path(ARB.BUILD_LEASE).write_text(json.dumps(lease | {"ceiling": 0}))
            self.assertIn(
                "b's shared-cache build waits for 20 GiB (at most 25 minutes, then it runs at most 30)",
                as_admin(),
            )
            Path(ARB.BUILD_LEASE).write_text(
                json.dumps(lease | {"start": 1})
            )  # its worker is gone: nobody's build
            self.assertNotIn("shared-cache build", refusal())
            Path(ARB.BUILD_LEASE).write_text("[1]")
            self.assertEqual(ARB.build_note(peer()), "")

    def test_past_its_share_a_device_runs_on_idle_memory_and_says_so(self) -> None:
        """A team box member: refused by the fixed share while 26 GB of the box sat idle. Past the share a device borrows what the
        box has free (less the box's own part); the slot says borrowed."""
        five = {MYNAME: member(slots=6)} | {
            f"other{i}": member(uid=ME + i, port=7401 + i, net=i, slots=6)
            for i in range(1, 5)
        }
        gib = 1 << 30
        with (
            box(doc(five, box=24)) as d,
            mock.patch.object(ARB, "memory_total", return_value=32 * gib),
            mock.patch.object(ARB, "mem_available", return_value=26 * gib),
        ):
            for i in range(3):
                running(d, ME, f"d{i}", MYNAME)
            path, borrowed = ARB.take_slot(peer(), "d3")
            self.assertTrue(borrowed)
            with open(path) as f:
                e = json.load(f)
            self.assertTrue(e["borrowed"])
            ARB._write_entry(
                path, e | {"since": 0}
            )  # started long ago: below, the room is not lessened by a device still starting
            cgroup(
                d, ME, anon=gib, ceiling=None
            )  # the slice exists: `up` reads its line from the pressure report
            status = ARB.op_slot_status(None, peer(), {}, [])
            self.assertIn(
                "1 of your devices started past your 5.8 GiB memory share",
                status["borrowed"],
            )
            self.assertIn("run on borrowed memory", status["borrowed"])
            self.assertEqual(status["pressure"]["warn"], status["borrowed"])
            os.unlink(os.path.join(d, "cgroup", f"user-{ME}.slice", "memory.stat"))
            # what the box keeps for its own services is not borrowed, and neither is room under user.slice's cap that members fill
            cap = int(0.9 * 32 * gib)
            self.assertEqual(
                ARB.borrow_room(32 * gib, cap, ME), 26 * gib - (32 * gib - cap)
            )
            os.makedirs(os.path.join(d, "cgroup"), exist_ok=True)
            with open(os.path.join(d, "cgroup", "memory.stat"), "w") as f:
                f.write(f"anon {cap - gib}\nshmem 0\nkernel 0\n")
            self.assertEqual(ARB.borrow_room(32 * gib, cap, ME), gib)
            cgroup(
                d, ME, anon=3 * gib, ceiling=4 * gib
            )  # its own ceiling: its share and what the others leave idle
            self.assertEqual(ARB.borrow_room(32 * gib, cap, ME), gib)
            cgroup(d, ME, anon=3 * gib + gib // 2, ceiling=4 * gib)
            self.assertEqual(ARB.borrow_room(32 * gib, cap, ME), gib // 2)
            with self.assertRaises(N.Refused) as e:
                ARB.take_slot(peer(), "d4")
            # REV-SEC-2532 L2: the member's own ceiling is the bound here, not the box: the refusal says the others' shares hold it
            said = str(e.exception)
            self.assertIn(
                "and the other members' shares hold the rest of the box, cached files included (what a member holds inside its share is"
                f" not lent): 0.5 GiB is left under {MYNAME}'s ceiling, 2 GiB needed.",
                said,
            )
            self.assertIn("Retry when the other members use less", said)
            self.assertNotIn("short", said)
            self.assertNotIn("thrash", said)

    def test_an_owner_inside_its_share_is_admitted_while_a_borrower_fills_the_box(
        self,
    ) -> None:
        """DESIGN-team-mem F1: a borrower at its ceiling leaves the box about 1 GiB available. The owner's devices inside its share
        are admitted all the same (the borrower's ceiling falls for them); past its share the box is short and it is refused."""
        five = {MYNAME: member(slots=6)} | {
            f"other{i}": member(uid=ME + i, port=7401 + i, net=i, slots=6)
            for i in range(1, 5)
        }
        gib = 1 << 30
        with (
            box(doc(five, box=24)) as d,
            mock.patch.object(ARB, "memory_total", return_value=32 * gib),
            mock.patch.object(ARB, "mem_available", return_value=gib),
        ):
            for i in range(6):
                running(d, ME + 1, f"b{i}", "other1")
            for i in range(2):
                running(d, ME, f"d{i}", MYNAME)
            # the borrower holds 12 GiB past its share: what its falling ceiling gives back
            share = ARB.share_of(team_of(), five["other1"])["memory_share"]
            cgroup(d, ME + 1, anon=share + 12 * gib, ceiling=share + 13 * gib)
            self.assertFalse(
                ARB.take_slot(peer(), "d2")[1]
            )  # in its share: no borrow test, not borrowed
            with self.assertRaises(N.Refused) as e:
                ARB.take_slot(
                    peer(), "d3"
                )  # the slot of d2 (this process) counts: 3 are up
        self.assertEqual(e.exception.code, "slots")
        self.assertIn(
            "holds at most 3 devices and 3 are up, and the box is short",
            str(e.exception),
        )

    def inside_box(self, d: str, avail: int, over: int) -> dict[str, Any]:
        """MYNAME with one device up inside a share of 3; other1 holds OVER past its share; the box has AVAIL available"""
        gib = 1 << 30
        running(d, ME, "d0", MYNAME)
        team = team_of()
        share = ARB.share_of(team, team["members"]["other1"])["memory_share"]
        cgroup(d, ME + 1, anon=share + over, ceiling=share + over + gib)
        return team

    def five(self) -> dict[str, Any]:
        return {MYNAME: member(slots=6)} | {
            f"other{i}": member(uid=ME + i, port=7401 + i, net=i, slots=6)
            for i in range(1, 5)
        }

    def test_inside_its_share_a_device_needs_memory_the_borrowers_can_give_back(
        self,
    ) -> None:
        """SEC-2510-12 MED-1: memory held outside the members' slices (cron/at in system.slice, root's work) is not given back by a falling
        ceiling. A box short of it refuses a device inside its share, instead of admitting it into a box-wide memory kill."""
        gib = 1 << 30
        with (
            box(doc(self.five(), box=24)) as d,
            mock.patch.object(ARB, "memory_total", return_value=32 * gib),
            mock.patch.object(ARB, "mem_available", return_value=gib // 2),
        ):
            team = self.inside_box(d, gib // 2, 0)
            with self.assertRaises(N.Refused) as e:
                ARB.take_slot(peer(), "d1")  # nobody borrows: 0.5 GiB is all there is
            self.assertEqual(e.exception.code, "slots")
            self.assertIn(
                "device fits its memory share, but the box is short of memory: 0.5 GiB free",
                str(e.exception),
            )
            self.assertIn("2.5 GiB needed", str(e.exception))
            with self.assertRaises(
                N.Refused
            ):  # a figure under the cached device's is raised to it
                ARB.take_slot(peer(), "d1", reserve=gib // 4)
            self.assertEqual(  # the unit's refusal reads as a memory-share refusal with `frostline limits`
                FLL.refusal_answer(str(e.exception), "slots")["failure_reason"],
                "memory-share",
            )
            # a borrower that holds 3 GiB past its share gives it back: admitted, not borrowed
            cgroup(
                d,
                ME + 1,
                anon=ARB.share_of(team, team["members"]["other1"])["memory_share"]
                + 3 * gib,
                ceiling=None,
            )
            self.assertFalse(ARB.take_slot(peer(), "d1")[1])
            # a member holding the build lease does not give its memory back (its ceiling is the lease's)
            with open(ARB.BUILD_LEASE, "w") as f:
                json.dump(
                    {
                        "uid": ME + 1,
                        "pid": os.getpid(),
                        "start": N.start_time(os.getpid()),
                        "ceiling": 22 * gib,
                    },
                    f,
                )
            self.assertEqual(ARB.returnable(team, ME), 0)

    def test_inside_its_share_the_cores_figure_for_the_device_holds(self) -> None:
        """REV-2510-12 N1: the core's reserve for an uncached device, its own starting devices and its build reach check_room
        (frostline_launch supervise --reserve); an uncached device short of it is told to wait for the shared cache. A figure under the
        cached device's is raised to it."""
        gib = 1 << 30
        with (
            box(doc(self.five(), box=24)) as d,
            mock.patch.object(ARB, "memory_total", return_value=32 * gib),
            mock.patch.object(ARB, "mem_available", return_value=3 * gib),
        ):
            self.inside_box(d, 3 * gib, 0)
            uncached = (
                7 * gib // 2
            )  # frostline_core: UNCACHED_DEVICE_RAM_GB 2.5 + RAM_RESERVE_GB 1.0
            with self.assertRaises(N.Refused) as e:
                ARB.take_slot(peer(), "d1", reserve=uncached, uncached=True)
            self.assertIn("3.5 GiB needed", str(e.exception))
            self.assertIn(
                "frostline wait --for cache-ready, then the same up", str(e.exception)
            )
            self.assertRegex(
                str(FLL.refusal_answer(str(e.exception), "slots")["failure_next"]),
                r"\Afrostline wait --for cache-ready",
            )
            self.assertFalse(
                ARB.take_slot(peer(), "d1", reserve=gib)[1]
            )  # raised to 2.5 GiB: 3 GiB covers it
            # REV-SEC-2510-12-delta LOW-1: the floor counts the member's own devices still starting (d1 above and s1), whatever
            # figure its caller sends; another member's starting devices lessen the room
            team = team_of()
            running(d, ME, "s1", MYNAME, since=int(time.time()))
            with mock.patch.object(ARB, "mem_available", return_value=9 * gib // 2):
                ARB.inside_room(
                    team, ME, MYNAME, 5 * gib // 2, False
                )  # 4.5 >= 2.5 + 2 x 0.75
                ARB.inside_room(team, ME, MYNAME, None, False)
                running(d, ME + 2, "s0", "other2", since=int(time.time()))
                with self.assertRaises(N.Refused) as e:
                    ARB.inside_room(team, ME, MYNAME, None, False)  # 4.5 - 0.75 < 4.0
            self.assertIn(
                "3.8 GiB free once the members past their shares give back what they borrowed and the devices still"
                " starting have theirs, 4.0 GiB needed",
                str(e.exception),
            )

    def test_a_caller_that_is_not_the_core_gets_one_device_at_the_floor_not_a_run(
        self,
    ) -> None:
        """REV-SEC-2510-12-delta LOW-1: supervise called without the core (no RESERVE) twice in a row inside the share: the second
        device is measured against the same MemAvailable, so the floor must count the first one, still starting."""
        gib = 1 << 30
        with (
            box(doc(self.five(), box=24)) as d,
            mock.patch.object(ARB, "memory_total", return_value=32 * gib),
            mock.patch.object(ARB, "mem_available", return_value=3 * gib),
        ):
            self.inside_box(d, 3 * gib, 0)
            self.assertFalse(ARB.take_slot(peer(), "d1")[1])
            with self.assertRaises(N.Refused) as e:
                ARB.take_slot(peer(), "d2")
            self.assertIn("3.2 GiB needed", str(e.exception))

    def test_devices_still_starting_lessen_the_room_to_borrow(self) -> None:
        """DESIGN-team-mem F2: a device just admitted has not charged its memory yet, so MemAvailable and the slices' usage do not show
        it. Two `up`s past a share in a row must not both pass against the same free memory."""
        five = {MYNAME: member(slots=6)} | {
            f"other{i}": member(uid=ME + i, port=7401 + i, net=i, slots=6)
            for i in range(1, 5)
        }
        gib = 1 << 30
        cap = int(0.9 * 32 * gib)
        with (
            box(doc(five, box=24)) as d,
            mock.patch.object(ARB, "memory_total", return_value=32 * gib),
            mock.patch.object(  # 2.5 GiB to lend past the box's own part: room for one device (2 GiB), not two
                ARB, "mem_available", return_value=32 * gib - cap + 5 * gib // 2
            ),
        ):
            for i in range(3):
                running(d, ME, f"d{i}", MYNAME)
            self.assertEqual(ARB.borrow_room(32 * gib, cap, ME), 5 * gib // 2)
            self.assertTrue(
                ARB.take_slot(peer(), "d3")[1]
            )  # past its share, on borrowed memory
            with self.assertRaises(N.Refused) as e:
                ARB.take_slot(peer(), "d4")  # the same 2.5 GiB, less what d3 will take
            self.assertIn("the box is short: 1.8 GiB free to borrow", str(e.exception))
            self.assertIn(  # REV-2510-12 N6: the room held for a starting device comes back by itself
                "(1 device still starting holds part of it: it comes back within about 2 minutes",
                str(e.exception),
            )
            self.assertEqual(
                ARB.borrow_room(32 * gib, cap, ME),
                5 * gib // 2 - ARB.STARTING_DEVICE,
            )
            # another member's device still starting lessens the box's room too, not that member's own ceiling room
            running(d, ME + 1, "b0", "other1", since=int(time.time()))
            self.assertEqual(
                ARB.starting(per=ARB.STARTING_DEVICE),
                {ME: ARB.STARTING_DEVICE, ME + 1: ARB.STARTING_DEVICE},
            )
            # REV-2510-12 F1: user.slice's room binds (the box has memory, user.slice is near its cap): less every starting device
            os.makedirs(os.path.join(d, "cgroup"), exist_ok=True)
            with open(os.path.join(d, "cgroup", "memory.stat"), "w") as f:
                f.write(f"anon {cap - 3 * gib}\nshmem 0\nkernel 0\n")
            with mock.patch.object(ARB, "mem_available", return_value=32 * gib):
                self.assertEqual(
                    ARB.borrow_room(32 * gib, cap, ME),
                    3 * gib - 2 * ARB.STARTING_DEVICE,
                )
                # the member's own ceiling binds: less BORROW_NEED for each of its own starting devices (the room member_ceilings
                # put in its ceiling for them), and another member's starting device does not lessen it
                os.remove(os.path.join(d, "cgroup", "memory.stat"))
                cgroup(d, ME, anon=10 * gib, ceiling=13 * gib)
                self.assertEqual(
                    ARB.borrow_room(32 * gib, cap, ME), 3 * gib - ARB.BORROW_NEED
                )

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
    def test_a_slices_ceiling_is_the_box_cap_and_its_share_is_protected(self) -> None:
        """A team box member: 41.8k memory.high events at a 4.6 GiB share while the box had 26 GB available. The share is now the
        slice's MemoryLow (kept for it under contention); its MemoryMax is the members' cap whatever the slots, so idle memory is borrowed."""
        gib = 1 << 30
        total = 64 * gib
        cap = int(0.9 * total)
        for slots, among in ((6, 18), (6, 6), (1, 36), (0, 6)):
            self.assertEqual(
                ARB.slice_limits(slots, among, total)[0], cap, (slots, among)
            )
        self.assertEqual(
            ARB.slice_limits(6, 18, total)[1], cap // 3
        )  # three members of 6 slots: a third of the cap each, so the shares add up to the cap
        self.assertEqual(ARB.slice_limits(6, 6, total)[1], cap)  # alone: all of it
        self.assertEqual(
            sum(ARB.slice_limits(s, 13, total)[1] for s in (0, 1, 2, 4, 6)), cap - 1
        )  # never more than the cap together (rounded down)
        self.assertEqual(
            ARB.slice_limits(0, 6, total)[1], 0
        )  # a paused member keeps no share: the others' add up to the cap
        self.assertEqual(ARB.slice_limits(3, 6, total)[2], 4 * 4096)
        self.assertEqual(
            ARB.slice_limits(0, 0, total)[2], 8192
        )  # a cap of 0 still lets the account's own shell live

    def test_every_share_and_user_slices_ceiling_are_applied_together(self) -> None:
        gib = 1 << 30
        members = {
            MYNAME: member(slots=2),
            "other": member(uid=ME + 1, port=7402, net=1, slots=6),
        }
        with (
            box(doc(members)),
            mock.patch.object(ARB, "root_run") as run,
            mock.patch.object(ARB, "memory_total", return_value=32 * gib),
        ):
            run.return_value = mock.Mock(returncode=0)
            ARB.reapply_slices()
            cap = int(0.9 * 32 * gib)
            argvs = [c.args[0] for c in run.call_args_list]
            users = next(a for a in argvs if "user.slice" in a)
            low = cap * 2 // 8 + cap * 6 // 8
            self.assertEqual(users[-2:], [f"MemoryMax={cap}", f"MemoryLow={low}"])
            self.assertFalse(
                any("MemoryHigh" in w for w in users)
            )  # no throttling of every account
            mine = next(a for a in argvs if f"user-{ME}.slice" in a)
            self.assertIn(f"MemoryLow={cap * 2 // 8}", mine)
            self.assertIn(
                f"MemoryMax={cap * 2 // 8}", mine
            )  # nobody uses memory yet: each has its share, and lends once it uses over half of it
            self.assertIn(
                "MemoryHigh=infinity", mine
            )  # no throttling: it stalled the member's core into its watchdog
        with box(doc({})), mock.patch.object(ARB, "root_run") as run:
            run.return_value = mock.Mock(returncode=0)
            ARB.reapply_slices()  # the last member left: user.slice has no limit again
            self.assertEqual(
                run.call_args.args[0][-2:], ["MemoryMax=infinity", "MemoryLow=0"]
            )

    def test_the_forward_range_of_an_account(self) -> None:
        with box(doc({MYNAME: member(net=7)})):
            self.assertEqual(ARB.net_of(ME), 7)
            self.assertEqual(ARB.net_of(ME + 1), (ME + 1) % ARB.NETS)
        with box(
            None
        ):  # a personal box: a range by uid, so two attached accounts never share one
            self.assertEqual(ARB.net_of(ME), ME % ARB.NETS)


class OomScores(unittest.TestCase):
    """Inside a slice, and when the box runs out between two ticks, the kernel ends the largest process by rss + oom_score_adj: a device
    goes before a core, a user manager or a box service, and a borrower's device before one inside its share."""

    def test_a_member_over_its_share_has_its_devices_ended_first(self) -> None:
        gib = 1 << 30
        with box(doc({MYNAME: member()})) as d:
            cgroup(d, ME, anon=3 * gib, ceiling=None)
            base = os.path.join(d, "cgroup", f"user-{ME}.slice")
            self.assertFalse(
                ARB.over_share(ME)
            )  # no share (a personal box): never a borrower
            self.assertEqual(ARB.device_oom_score(ME, False), ARB.OOM_DEVICE)
            with open(os.path.join(base, "memory.low"), "w") as f:
                f.write(f"{4 * gib}\n")
            self.assertEqual(ARB.device_oom_score(ME, False), ARB.OOM_DEVICE)
            self.assertEqual(
                ARB.device_oom_score(ME, True), ARB.OOM_BORROWED
            )  # admitted past its share
            cgroup(d, ME, anon=5 * gib, ceiling=None)
            self.assertTrue(ARB.over_share(ME))
            self.assertEqual(ARB.device_oom_score(ME, False), ARB.OOM_BORROWED)
        # each step is larger than any one app on a 31 GiB box (cap 28 GiB: 300 per mille is 8.4 GiB), and a user manager starts at 100
        self.assertGreater((ARB.OOM_BORROWED - ARB.OOM_DEVICE) * 28 / 1000, 8)
        self.assertGreater(
            ARB.OOM_DEVICE - 200, 0
        )  # a user manager's units start at 100 or 200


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
            mock.patch.object(
                N,
                "make_account_dir",
                side_effect=lambda uid: os.makedirs(f"{d}/acct", exist_ok=True),
            ),
            mock.patch.object(N, "account_dir", return_value=f"{d}/acct"),
            mock.patch.object(ARB, "reapply_slices"),
        ):
            dropins = os.path.join(ARB.SYSTEMD_CONTROL, f"user@{ME + 50}.service.d")
            os.makedirs(dropins)
            for name in ("50-MemoryMin.conf", "50-TasksMax.conf"):
                Path(dropins, name).write_text("[Service]\n")
            problems = ARB.end_member(ME + 50, "gone")
            # SEC-2510-12 LOW-2: only the protection's own drop-in goes; an administrator's other settings for the uid stay
            self.assertEqual(os.listdir(dropins), ["50-TasksMax.conf"])
        self.assertEqual(len(problems), 1)
        self.assertIn("stop the user manager", problems[0])
        words = [" ".join(c) for c in calls]
        self.assertTrue(any("detach --uid" in w for w in words))
        self.assertTrue(any("disable-linger" in w for w in words))
        self.assertNotIn(f"/usr/bin/systemctl revert user@{ME + 50}.service", words)
        self.assertIn(
            f"/usr/bin/systemctl set-property --runtime user@{ME + 50}.service MemoryMin=0",
            words,
        )

    def test_a_removed_member_leaves_nothing_and_what_is_left_is_named(self) -> None:
        uid = ME + 50
        with (
            box(doc({MYNAME: member()})) as d,
            mock.patch.object(N, "down_ns"),
            mock.patch.object(
                N,
                "make_account_dir",
                side_effect=lambda uid: os.makedirs(f"{d}/acct", exist_ok=True),
            ),
            mock.patch.object(N, "account_dir", return_value=f"{d}/acct"),
            mock.patch.object(ARB, "reapply_slices"),
        ):
            manager = os.path.join(ARB.SYSTEMD_CONTROL, f"user@{uid}.service.d")
            sliced = os.path.join(ARB.SYSTEMD_CONTROL, f"user-{uid}.slice.d")
            for folder in (manager, sliced):
                os.makedirs(folder)
            Path(manager, "50-MemoryMin.conf").write_text(
                "[Service]\n"
            )  # the protection: end_member removes it
            runtime = os.path.join(ARB.RUNTIME_CONTROL, f"user@{uid}.service.d")
            os.makedirs(runtime)
            Path(runtime, "50-MemoryMin.conf").write_text(
                "[Service]\n"
            )  # its runtime value, for a manager that is gone
            os.makedirs(ARB.SYSTEM_UNITS)
            store_unit = os.path.join(
                ARB.SYSTEM_UNITS, f"frostline-store@{uid}.service"
            )
            Path(store_unit).write_text(
                ARB.STORE_UNIT_HEAD + " (frostline_store.py attach).\n[Unit]\n"
            )
            mine = os.path.join(ARB.SYSTEM_UNITS, f"frostline-store@{uid + 1}.service")
            Path(mine).write_text("# an administrator's own unit\n")
            # a removal that worked: nothing of the member's is left, and the folders it emptied go too
            self.assertEqual(ARB.end_member(uid, "gone"), [])
            self.assertFalse(
                os.path.exists(manager)
                or os.path.exists(sliced)
                or os.path.exists(runtime)
            )
            self.assertFalse(os.path.exists(store_unit) or os.path.exists(f"{d}/acct"))
            self.assertTrue(
                os.path.exists(mine)
            )  # another uid's unit, and not ours by its first line
            self.assertEqual(ARB.member_leftovers(uid, "gone"), [])
            # every kind of leftover, as a removal that went wrong would leave it, is named
            os.makedirs(ARB.LINGER_DIR)
            Path(ARB.LINGER_DIR, "gone").write_text("")
            procs = os.path.join(
                ARB.CGROUP_USERS, f"user-{uid}.slice", f"user@{uid}.service"
            )
            os.makedirs(procs)
            Path(procs, "cgroup.procs").write_text("4242\n")
            os.makedirs(sliced)
            Path(sliced, "50-MemoryMax.conf").write_text("[Slice]\n")
            os.makedirs(manager)
            Path(manager, "50-MemoryMin.conf").write_text("[Service]\n")
            Path(manager, "60-admin.conf").write_text(
                "[Service]\n"
            )  # an administrator's own: not ours, not named
            wants = os.path.join(ARB.SYSTEM_UNITS, "multi-user.target.wants")
            os.makedirs(wants)
            os.symlink(
                "/nonexistent", os.path.join(wants, f"frostline-store@{uid}.service")
            )
            unit = os.path.join(ARB.SYSTEM_UNITS, f"frostline-store@{uid}.service")
            Path(unit).write_text(ARB.STORE_UNIT_HEAD + "\n")
            os.makedirs(f"{d}/acct")
            Path(f"{d}/acct", "core").write_text("")
            left = ARB.member_leftovers(uid, "gone")
        self.assertEqual(
            left,
            [
                f"lingering ({d}/linger/gone)",
                f"processes in {d}/cgroup/user-{uid}.slice",
                f"{sliced}: 50-MemoryMax.conf",
                f"{manager}: 50-MemoryMin.conf",
                f"the store view's boot unit file ({unit})",
                f"the namespace service's folder ({d}/acct)",
                f"the store view's boot unit ({wants}/frostline-store@{uid}.service)",
            ],
        )

    def test_the_store_unit_is_known_by_the_first_line_attach_writes(self) -> None:
        import frostline_store as STORE

        self.assertTrue(STORE.UNIT_TEXT.startswith(ARB.STORE_UNIT_HEAD))

    def removal(self, d: str) -> contextlib.ExitStack:
        stack = contextlib.ExitStack()
        stack.enter_context(mock.patch.object(N, "down_ns"))
        stack.enter_context(
            mock.patch.object(
                N,
                "make_account_dir",
                side_effect=lambda uid: os.makedirs(f"{d}/acct", exist_ok=True),
            )
        )
        stack.enter_context(
            mock.patch.object(N, "account_dir", return_value=f"{d}/acct")
        )
        stack.enter_context(mock.patch.object(ARB, "reapply_slices"))
        return stack

    def test_a_store_unit_of_the_removed_uid_that_is_not_ours_stays_and_is_named(
        self,
    ) -> None:
        uid = ME + 50
        with box(doc({MYNAME: member()})) as d, self.removal(d):
            os.makedirs(ARB.SYSTEM_UNITS)
            unit = os.path.join(ARB.SYSTEM_UNITS, f"frostline-store@{uid}.service")
            Path(unit).write_text(
                "# an administrator's own unit for this uid\n[Unit]\n"
            )
            problems = ARB.end_member(uid, "gone")
            self.assertTrue(os.path.exists(unit))  # only attach's own file goes
        self.assertEqual(problems, [f"left: the store view's boot unit file ({unit})"])

    def test_the_removal_takes_the_accounts_emptied_run_folders(self) -> None:
        # MEASURED on a lab: a member that had run devices left an empty supervisors/ in its folder, and empty slot and stand-in folders
        uid = ME + 50
        with box(doc({MYNAME: member()})) as d, self.removal(d):
            folders = [
                os.path.join(f"{d}/acct", "supervisors"),
                os.path.join(ARB.SLOTS_DIR, str(uid)),
                os.path.join(N.STANDIN_DIR, str(uid)),
            ]
            for folder in folders:
                os.makedirs(folder)
            other = os.path.join(N.STANDIN_DIR, str(uid + 1))
            os.makedirs(other)  # another member's
            self.assertEqual(ARB.end_member(uid, "gone"), [])
            self.assertEqual([f for f in folders if os.path.lexists(f)], [])
            self.assertFalse(os.path.lexists(f"{d}/acct"))
            self.assertTrue(os.path.isdir(other))

    def test_the_service_s_own_files_go_with_the_accounts_folder(self) -> None:
        # MEASURED on a lab: walk, walk.now and root-wait.0 stayed, so `team remove` answered "left: the namespace service's folder"
        # (exit 1) for every member that had run a device
        uid = ME + 50
        names = ["lock", "core", "walk", "walk.now", "walk.now.new", "walk.held"]
        names += [f"root-wait.{i}" for i in range(N.ROOT_WAITERS)]
        with box(doc({MYNAME: member()})) as d, self.removal(d):
            os.makedirs(f"{d}/acct")
            for name in names:
                Path(d, "acct", name).write_text("")
            self.assertEqual(ARB.end_member(uid, "gone"), [])
            self.assertFalse(os.path.lexists(f"{d}/acct"))

    def test_a_walk_that_does_not_end_keeps_its_files_and_is_named(self) -> None:
        uid = ME + 50
        with box(doc({MYNAME: member()})) as d, self.removal(d):
            os.makedirs(f"{d}/acct")
            Path(d, "acct", "walk").write_text("")
            N.note_held(os.getpid(), uid)  # a process that lives
            self.assertEqual(
                ARB.end_member(uid, "gone"),
                [f"left: the namespace service's folder ({d}/acct)"],
            )
            self.assertTrue(Path(d, "acct", "walk").exists())

    def test_a_run_folder_that_still_holds_a_file_stays_and_is_named(self) -> None:
        uid = ME + 50
        with box(doc({MYNAME: member()})) as d, self.removal(d):
            supervisors = os.path.join(f"{d}/acct", "supervisors")
            slots = os.path.join(ARB.SLOTS_DIR, str(uid))
            standin = os.path.join(N.STANDIN_DIR, str(uid))
            for folder in (supervisors, standin):
                os.makedirs(folder)
                Path(folder, "note").write_text("1\n")  # not a process record
            os.makedirs(
                os.path.join(slots, "kept")
            )  # the slot table tidies a file that names no live process; a folder it cannot
            problems = ARB.end_member(uid, "gone")
            for folder, held in (
                (supervisors, "note"),
                (slots, "kept"),
                (standin, "note"),
            ):
                self.assertTrue(os.path.lexists(os.path.join(folder, held)), folder)
        self.assertEqual(
            problems,
            [
                f"left: the namespace service's folder ({d}/acct)",
                f"left: the namespace service's slot folder ({slots})",
                f"left: the namespace service's stand-in folder ({standin})",
            ],
        )

    def test_the_records_of_processes_the_removal_ended_go_with_their_folders(
        self,
    ) -> None:
        # MEASURED on a lab: a member removed while its background build started kept a supervise and a stand-in record of
        # processes the removal had just killed, so the folders stayed
        uid = ME + 50
        with box(doc({MYNAME: member()})) as d, self.removal(d):
            supervisors = os.path.join(f"{d}/acct", "supervisors")
            standin = os.path.join(N.STANDIN_DIR, str(uid))
            for folder in (supervisors, standin):
                os.makedirs(folder)
                Path(folder, "4242").write_text("1\n")  # its process is gone
            self.assertEqual(ARB.end_member(uid, "gone"), [])
            self.assertFalse(os.path.lexists(f"{d}/acct"))
            self.assertFalse(os.path.lexists(standin))

    def test_the_members_build_turn_boost_and_pressure_files_go(self) -> None:
        # MEASURED on a lab: build.q/<uid>, boost/uid-<uid> and boost/held-<uid> outlived a removed member
        uid = ME + 50
        with box(doc({MYNAME: member()})) as d, self.removal(d):
            files = ARB._member_run_files(uid)
            for path in files:
                os.makedirs(os.path.dirname(path), exist_ok=True)
                Path(path).write_text("")
            Path(d, "boost", f"uid-{uid + 1}").write_text("")  # another member's
            self.assertEqual(ARB.end_member(uid, "gone"), [])
            self.assertEqual([p for p in files if os.path.lexists(p)], [])
            self.assertTrue(Path(d, "boost", f"uid-{uid + 1}").exists())

    def test_a_link_in_place_of_a_run_file_stays_and_is_named(self) -> None:
        uid = ME + 50
        with box(doc({MYNAME: member()})) as d, self.removal(d):
            turn = ARB._member_run_files(uid)[0]
            os.makedirs(os.path.dirname(turn))
            Path(d, "elsewhere").write_text("kept")
            os.symlink(os.path.join(d, "elsewhere"), turn)
            self.assertEqual(
                ARB.end_member(uid, "gone"),
                [f"left: the namespace service's file ({turn})"],
            )
            self.assertEqual(Path(d, "elsewhere").read_text(), "kept")

    def test_a_record_of_a_live_process_or_a_link_stays(self) -> None:
        uid = ME + 50
        with box(doc({MYNAME: member()})) as d, self.removal(d):
            standin = os.path.join(N.STANDIN_DIR, str(uid))
            os.makedirs(standin)
            Path(standin, "4242").write_text("1\n")
            os.symlink(os.path.join(d, "elsewhere"), os.path.join(standin, "4243"))
            Path(d, "elsewhere").write_text("kept")
            with mock.patch.object(ARB, "_uid_processes", return_value=[4242]):
                ARB._drop_account_dir(uid)
            self.assertEqual(sorted(os.listdir(standin)), ["4242", "4243"])
            self.assertEqual(Path(d, "elsewhere").read_text(), "kept")

    def test_the_runtime_protection_stays_while_the_manager_runs(self) -> None:
        uid = ME + 50
        with box(doc({MYNAME: member()})):
            runtime = os.path.join(
                ARB.RUNTIME_CONTROL, f"user@{uid}.service.d", "50-MemoryMin.conf"
            )
            manager = os.path.join(
                ARB.CGROUP_USERS, f"user-{uid}.slice", f"user@{uid}.service"
            )
            os.makedirs(os.path.dirname(runtime))
            os.makedirs(manager)
            for populated, kept in (("1", True), ("0", False)):
                Path(runtime).write_text("[Service]\n")
                Path(manager, "cgroup.events").write_text(
                    f"populated {populated}\nfrozen 0\n"
                )
                ARB._drop_dropins(uid)
                # a manager with a process keeps its protection; the empty folder systemd may leave after the stop does not
                self.assertEqual(os.path.exists(runtime), kept, populated)

    def test_a_live_slot_of_the_removed_uid_is_named_and_another_members_write_is_left_alone(
        self,
    ) -> None:
        uid = ME + 50
        with box(doc({MYNAME: member()})):
            mine = os.path.join(ARB.SLOTS_DIR, str(uid))
            os.makedirs(mine)
            me = os.getpid()
            Path(mine, f"{me}.json").write_text(
                json.dumps({"uid": uid, "pid": me, "start": N.start_time(me)})
            )
            other = os.path.join(ARB.SLOTS_DIR, str(uid + 1))
            os.makedirs(other)
            Path(other, "777.new").write_text(
                '{"uid": '
            )  # another member's slot, still being written
            self.assertEqual(
                ARB.member_leftovers(uid, "gone"),
                [
                    "a device slot or lease worker",
                    f"the namespace service's slot folder ({mine})",
                ],
            )
            self.assertTrue(os.path.exists(os.path.join(other, "777.new")))

    def test_a_process_of_the_uid_outside_its_slice_is_named_by_pid(self) -> None:
        uid = ME + 50
        with box(doc({MYNAME: member()})):
            for pid, uids in (
                ("4242", f"0\t{uid}\t{uid}\t{uid}"),
                ("4243", "0\t0\t0\t0"),
                ("4244", f"{uid}\t{uid}\t{uid}\t{uid}"),
            ):
                os.makedirs(os.path.join(ARB.PROC, pid))
                Path(ARB.PROC, pid, "status").write_text(f"Name:\tx\nUid:\t{uids}\n")
            os.makedirs(os.path.join(ARB.PROC, "self"))
            self.assertEqual(
                ARB.member_leftovers(uid, "gone"),
                [f"2 processes of uid {uid} (pid 4242 4244)"],
            )

    def test_a_forward_table_that_cannot_be_read_is_named(self) -> None:
        import frostline_forward_lease as FL

        class Unreadable(FL.Firewall):
            def __init__(self) -> None:
                pass

            def rules(self) -> list[tuple[str, int, str]]:
                raise FL.Refused("nft", "nft list timed out")

        with (
            box(doc({MYNAME: member()})),
            mock.patch.object(N, "forwards_guarded", return_value=True),
            mock.patch.object(FL, "Firewall", Unreadable),
        ):
            left = ARB.member_leftovers(ME + 50, "gone")
        self.assertEqual(len(left), 1)
        self.assertTrue(left[0].startswith("forward rules could not be read: "), left)

    def test_the_removal_deletes_its_ended_lease_workers_rules_before_the_check(
        self,
    ) -> None:
        import frostline_forward_lease as FL

        order: list[str] = []

        class Swept(FL.Firewall):
            def __init__(self) -> None:
                pass

            def guard_up(self) -> None:
                order.append("sweep")

            def rules(self) -> list[tuple[str, int, str]]:
                order.append("check")
                return []

        with (
            box(doc({MYNAME: member()})) as d,
            self.removal(d),
            mock.patch.object(N, "forwards_guarded", return_value=True),
            mock.patch.object(FL, "Firewall", Swept),
        ):
            self.assertEqual(ARB.end_member(ME + 50, "gone"), [])
        self.assertEqual(order, ["sweep", "check"])

    def test_a_store_unit_link_is_not_followed_or_removed(self) -> None:
        uid = ME + 50
        with box(doc({MYNAME: member()})) as d:
            os.makedirs(ARB.SYSTEM_UNITS)
            target = Path(d, "elsewhere.service")
            target.write_text(ARB.STORE_UNIT_HEAD + "\n")
            link = os.path.join(ARB.SYSTEM_UNITS, f"frostline-store@{uid}.service")
            os.symlink(target, link)
            with self.assertRaises(
                OSError
            ):  # ELOOP: the step reports it, and neither the link nor its target goes
                ARB._drop_store_unit(uid)
            self.assertTrue(os.path.islink(link) and target.exists())

    def test_a_removal_that_leaves_something_says_so(self) -> None:
        with (
            box(doc({MYNAME: member()})) as d,
            mock.patch.object(N, "down_ns"),
            mock.patch.object(
                N,
                "make_account_dir",
                side_effect=lambda uid: os.makedirs(f"{d}/acct", exist_ok=True),
            ),
            mock.patch.object(N, "account_dir", return_value=f"{d}/acct"),
            mock.patch.object(ARB, "reapply_slices"),
        ):
            os.makedirs(ARB.LINGER_DIR)
            Path(ARB.LINGER_DIR, "gone").write_text(
                ""
            )  # disable-linger ran (faked) and the file is still there
            problems = ARB.end_member(ME + 50, "gone")
        self.assertEqual(problems, [f"left: lingering ({d}/linger/gone)"])

    def test_a_removed_members_forward_rules_are_named(self) -> None:
        import frostline_forward_lease as FL

        class Rules(FL.Firewall):
            def __init__(self) -> None:
                pass

            def rules(self) -> list[tuple[str, int, str]]:
                return [
                    ("fwd_nat", 1, f"fwd:{ME + 50}:127.101.0.2:8080:40000:1:2"),
                    ("fwd_in", 2, f"fwd:{ME + 50}:127.101.0.2:8080:40000:1:2"),
                    ("fwd_in", 3, f"fwd:{ME + 51}:127.102.0.2:8080:40001:1:2"),
                    ("fwd_in", 4, FL.GUARD),
                ]

        with (
            box(doc({MYNAME: member()})),
            mock.patch.object(N, "forwards_guarded", return_value=True),
            mock.patch.object(FL, "Firewall", Rules),
        ):
            self.assertEqual(
                ARB.member_leftovers(ME + 50, "gone"),
                [f"2 forward rules of uid {ME + 50}"],
            )

    def test_the_store_view_goes_for_good_and_its_unit_stops(self) -> None:
        """a unit that ran at boot stays "active" after its file is gone, and `install.sh --runtime` gives a view to each folder"""
        with (
            box(doc({MYNAME: member()})) as d,
            mock.patch.object(ARB, "root_run") as root_run,
            mock.patch.object(N, "down_ns"),
            mock.patch.object(
                N,
                "make_account_dir",
                side_effect=lambda uid: os.makedirs(f"{d}/acct", exist_ok=True),
            ),
            mock.patch.object(N, "account_dir", return_value=f"{d}/acct"),
            mock.patch.object(ARB, "reapply_slices"),
        ):
            root_run.return_value.returncode = 0
            ARB.end_member(ME + 50, "gone")
        ran = [" ".join(call.args[0]) for call in root_run.call_args_list]
        detach = next(i for i, one in enumerate(ran) if "detach" in one)
        self.assertTrue(ran[detach].endswith(f"detach --uid {ME + 50} --for-good"))
        stop = f"/usr/bin/systemctl disable --now frostline-store@{ME + 50}.service"
        self.assertIn(stop, ran[detach:])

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
            mock.patch.object(
                N,
                "make_account_dir",
                side_effect=lambda uid: os.makedirs(f"{d}/acct", exist_ok=True),
            ),
            mock.patch.object(N, "account_dir", return_value=f"{d}/acct"),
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

    def test_add_says_whether_the_account_joined_now(self) -> None:
        """an account that was not on the team starts with no unused invites, a member keeps its own: `team add` tells them apart by this"""
        with (
            box({"v": 1, "box_slots": 4, "members": {}}),
            mock.patch.object(ARB, "account", return_value=pwd.getpwuid(ME)),
            mock.patch.object(ARB, "prepare_member", return_value="a" * 64),
            mock.patch.object(ARB, "serve_state", return_value="active"),
        ):
            for joined in (True, None):
                r = ARB.op_team_add(None, peer(uid=0), {"name": MYNAME}, [])
                self.assertEqual(r["member"].get("joined"), joined)

    def test_add_of_an_account_with_the_number_of_a_deleted_one(self) -> None:
        """deleted without `team remove`, the old member stayed on the list, and the new account's add was an internal error"""
        old = {
            "carol": member(uid=ME, admin=True),
            "bob": member(uid=BOB, port=7402, net=1),
        }
        for gone in (True, False):
            with (
                self.subTest(gone=gone),
                box({"v": 1, "box_slots": 4, "members": dict(old)}),
                mock.patch.object(ARB, "account", return_value=pwd.getpwuid(ME)),
                mock.patch.object(ARB, "prepare_member", return_value="a" * 64),
                mock.patch.object(ARB, "serve_state", return_value="active"),
                mock.patch.object(ARB, "end_member") as ended,
                mock.patch.object(
                    ARB.pwd, "getpwnam", side_effect=KeyError if gone else None
                ),
            ):
                if gone:
                    r = ARB.op_team_add(None, peer(uid=0), {"name": MYNAME}, [])
                    self.assertEqual(r["member"]["replaced"], "carol")
                    now = (ARB.load_team() or {})["members"]
                    self.assertEqual(set(now), {MYNAME, "bob"})
                    self.assertFalse(now[MYNAME]["admin"])
                else:
                    with self.assertRaises(N.Refused) as e:
                        ARB.op_team_add(None, peer(uid=0), {"name": MYNAME}, [])
                    self.assertEqual(e.exception.code, "exists")
                    now = (ARB.load_team() or {})["members"]
                    self.assertEqual(set(now), {"carol", "bob"})
                ended.assert_not_called()

    def asked_of_logind(self, closing: int) -> list[str]:
        """start_manager where logind starts the manager only after CLOSING calls; -> the commands"""
        pw, asked, clock = pwd.getpwuid(ME), list[str](), iter(range(10**6))

        def logind(argv: list[str], timeout: float = 0) -> mock.Mock:
            asked.append(" ".join(argv))
            if len(asked) > closing:
                bus = Path(ARB.RUN_USER) / str(ME) / "bus"
                bus.parent.mkdir(parents=True, exist_ok=True)
                bus.touch()
            return mock.Mock(returncode=0, stdout="", stderr="")

        with (
            box(None),
            mock.patch.object(ARB, "root_run", logind),
            mock.patch.object(ARB.time, "monotonic", lambda: next(clock)),
            mock.patch.object(ARB.time, "sleep"),
        ):
            ARB.start_manager(pw)
        return asked

    def test_the_manager_starts_right_after_a_removal_too(self) -> None:
        """logind keeps the account's record for 10 s after the removal ended its manager, and starts none in that time: `team add` ended
        with 1 after 30 s ("user manager did not start") when it came right after a `team remove` of somebody who had a phone up"""
        linger = f"/usr/bin/loginctl enable-linger {MYNAME}"
        self.assertEqual(self.asked_of_logind(0), [linger])
        self.assertEqual(self.asked_of_logind(3), [linger] * 4)
        with self.assertRaisesRegex(N.Refused, "did not start"):
            self.asked_of_logind(99)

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
            tempfile.TemporaryDirectory() as cg,
            mock.patch.object(  # REV-2510-12 N8: never the host's own cgroup (a team member's manager has its 256M already)
                ARB, "CGROUP_USERS", cg
            ),
            mock.patch.object(ARB, "SYSTEMD_CONTROL", os.path.join(cg, "control")),
            mock.patch.object(
                ARB, "_a_member", return_value=True
            ),  # the registry has it by now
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

    def test_joining_bounds_the_members_runtime_folder(self) -> None:
        """REV-2425-r7 LOW-5: a member added before logind read install.sh's setting gets its /run/user bound at `team add`."""
        with mock.patch.object(ARB, "cap_runtime_dir") as cap:
            self.run_prepare(held=0)
        cap.assert_called_once_with(ME)

    def test_joining_protects_the_members_user_manager(self) -> None:
        """DESIGN-team-mem §3 A: at the member's own ceiling a child's protection is its own, so the user manager gets MemoryMin and
        the core's MemoryMin holds. Set once, by root, before the member's units start."""
        calls = self.run_prepare(held=0)
        protect = [i for i, c in enumerate(calls) if f"user@{ME}.service" in c]
        self.assertEqual(
            [calls[i] for i in protect],
            [f"/usr/bin/systemctl set-property user@{ME}.service MemoryMin=268435456"],
        )
        enable = next(i for i, c in enumerate(calls) if " enable --now " in c)
        self.assertLess(protect[0], enable, calls)

    def test_a_manager_already_protected_is_left(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            base = os.path.join(d, f"user-{ME}.slice", f"user@{ME}.service")
            os.makedirs(base)
            with open(os.path.join(base, "memory.min"), "w") as f:
                f.write("268435456\n")
            with (
                mock.patch.object(ARB, "CGROUP_USERS", d),
                mock.patch.object(ARB, "SYSTEMD_CONTROL", os.path.join(d, "control")),
                mock.patch.object(ARB, "_a_member", return_value=True),
                mock.patch.object(ARB, "root_run") as run,
            ):
                ARB.protect_manager(ME)
                run.assert_not_called()
                with open(os.path.join(base, "memory.min"), "w") as f:
                    f.write("0\n")
                run.return_value = mock.Mock(returncode=1, stdout="", stderr="no bus")
                ARB.protect_manager(ME)  # a failure is logged, not raised
                self.assertEqual(
                    run.call_args.args[0][-2:],
                    [f"user@{ME}.service", "MemoryMin=268435456"],
                )

    def test_a_manager_not_running_costs_one_call_not_one_a_pass(self) -> None:
        """REV-SEC-2510-12-delta LOW-2: a member whose user manager is not running has no memory.min to read. The first pass writes
        the persistent property (the manager gets it when it starts); later passes see our drop-in and make no systemctl call, so no
        pass waits on systemd for it under SLICES_LOCK."""
        calls: list[str] = []

        def fake(argv: list[str], timeout: float = 0) -> mock.Mock:
            calls.append(" ".join(argv))
            if "MemoryMin=268435456" in argv:  # what systemctl set-property leaves
                Path(ARB._manager_dropin(ME)).parent.mkdir(parents=True, exist_ok=True)
                Path(ARB._manager_dropin(ME)).write_text(
                    "[Service]\nMemoryMin=268435456\n"
                )
            return mock.Mock(returncode=0, stdout="", stderr="")

        with (
            box(doc({MYNAME: member()})),
            mock.patch.object(ARB, "root_run", side_effect=fake),
        ):
            self.assertFalse(
                os.path.exists(os.path.join(ARB.CGROUP_USERS, f"user-{ME}.slice"))
            )
            for _ in range(3):
                ARB.protect_manager(ME)
            self.assertEqual(
                calls,
                [
                    f"/usr/bin/systemctl set-property user@{ME}.service MemoryMin=268435456"
                ],
            )
            ARB.unprotect_manager(
                ME
            )  # fair_shares or end_member: the next pass protects again
            calls.clear()
            ARB.protect_manager(ME)
            self.assertEqual(
                calls,
                [
                    f"/usr/bin/systemctl set-property user@{ME}.service MemoryMin=268435456"
                ],
            )

    def test_a_team_remove_during_a_sync_leaves_no_protection(self) -> None:
        """SEC-2510-12 LOW-1: `team sync` (or a tick) works from the registry it read earlier. An account removed before it reaches
        protect_manager is left alone; one removed while its set-property runs has it taken off again."""
        calls: list[str] = []

        def fake(argv: list[str], timeout: float = 0) -> mock.Mock:
            calls.append(" ".join(argv))
            if (
                "MemoryMin=268435456" in argv
            ):  # the remove lands now: the registry no longer names the account
                write_registry(doc({}))
            return mock.Mock(returncode=0, stdout="", stderr="")

        with (
            box(doc({MYNAME: member()})),
            mock.patch.object(ARB, "root_run", side_effect=fake),
        ):
            ARB.protect_manager(ME)
            self.assertEqual(
                calls,
                [
                    f"/usr/bin/systemctl set-property user@{ME}.service MemoryMin=268435456",
                    "/usr/bin/systemctl daemon-reload",
                    f"/usr/bin/systemctl set-property --runtime user@{ME}.service MemoryMin=0",
                ],
            )
            calls.clear()
            ARB.protect_manager(ME)  # not a member any more: nothing
            self.assertEqual(calls, [])

    def test_fair_shares_takes_the_protection_off_and_the_service_puts_it_back(
        self,
    ) -> None:
        """REV-2510-12 N9: a kit that does not lend finds no manager protection (fair_shares runs before it starts); the lending
        service's next pass over the slices puts it back, and a retired worker never does."""
        with (
            box(doc({MYNAME: member(slots=4)})) as d,
            mock.patch.object(
                ARB,
                "root_run",
                return_value=mock.Mock(returncode=0, stdout="", stderr=""),
            ),
            mock.patch.object(ARB, "apply_slice", return_value=False),
            mock.patch.object(ARB, "apply_users_slice"),
            mock.patch.object(ARB, "unprotect_managers") as off,
            mock.patch.object(ARB, "protect_manager") as on,
        ):
            cgroup(d, ME, anon=0, ceiling=None)
            ARB.fair_shares()
            off.assert_called_once_with([ME])
            with mock.patch.object(N, "orphaned", return_value=True):
                ARB.apply_slices(team_of())
            on.assert_not_called()
            with mock.patch.object(N, "orphaned", return_value=False):
                ARB.apply_slices(team_of())
            on.assert_called_once_with(ME)

    def test_fair_shares_reloads_systemd_once_for_every_member(self) -> None:
        """REV-SEC-2510-12-delta NIT-5: fair_shares runs after a watchdog failure, under memory pressure: every member's drop-in goes,
        then one daemon-reload, then each live value. An administrator's own drop-in for a manager stays."""
        calls: list[str] = []
        three = {MYNAME: member(slots=4)} | {
            f"other{i}": member(uid=ME + i, port=7401 + i, net=i, slots=4)
            for i in (1, 2)
        }
        with (
            box(doc(three)),
            mock.patch.object(
                ARB,
                "root_run",
                side_effect=lambda argv, timeout=0: (
                    calls.append(" ".join(argv))
                    or mock.Mock(returncode=0, stdout="", stderr="")
                ),
            ),
            mock.patch.object(ARB, "apply_slice", return_value=False),
        ):
            for uid in (ME, ME + 1, ME + 2):
                Path(ARB._manager_dropin(uid)).parent.mkdir(parents=True)
                Path(ARB._manager_dropin(uid)).write_text("[Service]\n")
            admin = Path(ARB._manager_dropin(ME)).with_name("50-TasksMax.conf")
            admin.write_text("[Service]\n")
            ARB.fair_shares()
            self.assertEqual(
                [c for c in calls if "user@" in c or "daemon-reload" in c],
                ["/usr/bin/systemctl daemon-reload"]
                + [
                    f"/usr/bin/systemctl set-property --runtime user@{uid}.service MemoryMin=0"
                    for uid in (ME, ME + 1, ME + 2)
                ],
            )
            for uid in (ME, ME + 1, ME + 2):
                self.assertFalse(os.path.exists(ARB._manager_dropin(uid)))
            self.assertTrue(admin.exists())

    def test_the_cores_unit_keeps_its_pages_at_the_members_ceiling(self) -> None:
        unit = (
            Path(ARB.__file__).resolve().parents[1]
            / "kit"
            / "systemd"
            / "frostline-core.service"
        ).read_text()
        lines = unit.splitlines()
        self.assertIn("MemoryMin=256M", lines)  # 256M = ARB.MANAGER_MIN
        self.assertIn("MemoryLow=256M", lines)
        self.assertEqual(ARB.MANAGER_MIN, 256 << 20)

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

    def sync_alone(
        self, accounts: object, marked: str | None = MYNAME
    ) -> tuple[dict[str, Any], list[str], mock.Mock]:
        """team.sync on a machine without a team, for the ACCOUNTS the installer names; STORE.a/UID.name says MARKED"""
        calls: list[str] = []

        def fake(argv: list[str], timeout: float = 0) -> mock.Mock:
            calls.append(" ".join(argv))
            return mock.Mock(returncode=0, stdout="", stderr="")

        with (
            box(None) as d,
            mock.patch.object(ARB, "TEAM_SYNC_DUE", os.path.join(d, "due.json")),
            mock.patch.object(ARB, "TEAM_SYNC_LOCK", os.path.join(d, "due.lock")),
            mock.patch.object(N, "store_root", return_value=f"{d}/store"),
            mock.patch.object(ARB, "root_run", side_effect=fake),
            mock.patch.object(
                ARB, "as_member", side_effect=lambda pw, argv, *a, **k: fake(argv)
            ),
            mock.patch.object(ARB, "counts", return_value=(0, 0)),
            mock.patch.object(ARB, "internal_work", return_value=self.work) as work,
            mock.patch.object(ARB, "hide_processes") as hide,
            mock.patch.object(ARB.os.path, "exists", return_value=True),
        ):
            os.mkdir(f"{d}/store.a")
            if marked is not None:
                Path(f"{d}/store.a/{ME}.name").write_text(marked + "\n")
            reply = ARB.op_team_sync(
                None, peer(uid=0), {"accounts": accounts} if accounts else {}, []
            )
            if reply["deferred"]:
                work.return_value = (0, False)
                reply["later"] = ARB.team_sync_waiting(time.time() + 1)
        return reply, calls, hide

    work = (0, False)

    def test_without_a_team_the_accounts_named_move_to_the_new_kit(self) -> None:
        reply, calls, hide = self.sync_alone([MYNAME])
        self.assertEqual(reply["restarted"], [MYNAME], reply)
        self.assertTrue([c for c in calls if c.endswith(f"attach --account {MYNAME}")])
        self.assertTrue([c for c in calls if "try-restart frostline-core" in c], calls)
        self.assertFalse([c for c in calls if "MemoryMin" in c], calls)
        self.assertFalse([c for c in calls if "first-setup" in c], calls)  # no turns
        hide.assert_not_called()  # /proc is hidden between the members of a team only
        self.assertNotIn("processes", reply)

    def test_without_a_team_one_whose_own_jobs_run_is_restarted_when_they_end(
        self,
    ) -> None:
        self.work = (1, False)
        reply, calls, _ = self.sync_alone([MYNAME])
        self.assertEqual((reply["restarted"], reply["deferred"]), ([], [MYNAME]))
        self.assertEqual(reply["later"], [MYNAME])

    def test_without_a_team_only_an_account_with_a_view_is_touched(self) -> None:
        nobody: dict[str, list[str]] = {
            k: [] for k in ("restarted", "skipped", "deferred", "silent")
        }
        self.assertEqual(self.sync_alone(None)[:2], ({"ok": True, **nobody}, []))
        # what counts is root's own note of the name; how a name looks is no reason to refuse the others
        reply, _, _ = self.sync_alone(["first.last", "DOM ana", MYNAME])
        self.assertEqual(reply["restarted"], [MYNAME])
        for accounts, marked in (
            ([MYNAME], None),
            ([MYNAME], "somebody"),
            (["no-such-account"], MYNAME),
            (["../ana"], MYNAME),
        ):
            reply, calls, _ = self.sync_alone(accounts, marked)
            self.assertEqual((reply["skipped"], calls), (accounts, []))
        for bad in ("ana", [1], [["ana"]]):
            with self.assertRaises(N.Refused):
                self.sync_alone(bad)

    def test_a_kit_switch_protects_every_members_manager_devices_up_or_not(
        self,
    ) -> None:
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
            mock.patch.object(ARB, "counts", return_value=(2, 2)),
            mock.patch.object(ARB, "hide_processes", return_value="already"),
            mock.patch.object(ARB.os.path, "exists", return_value=True),
        ):
            reply = ARB.op_team_sync(None, peer(uid=0), {}, [])
        self.assertEqual(
            reply["skipped"], [MYNAME], reply
        )  # its units stay: devices are up
        self.assertIn(
            f"/usr/bin/systemctl set-property user@{ME}.service MemoryMin=268435456",
            calls,
        )

    def test_a_sync_never_mounts_again_the_view_of_a_member_removed_during_it(
        self,
    ) -> None:
        """REV-2510-12 (stale sync): `team sync` read the registry once, then attached each member's store view (up to 300 s each). A
        `team remove zzz` that landed while it was on an earlier member detached zzz's view, and the sync then mounted it again. Each
        attach now reads membership again under TEAM_LOCK, the lock `remove` holds while it takes the entry out."""
        calls: list[str] = []
        zzz = ME + 1
        held_lock: list[bool] = []

        def fake(argv: list[str], timeout: float = 0) -> mock.Mock:
            calls.append(" ".join(argv))
            if argv[-3:] == ["attach", "--account", MYNAME]:
                with ARB.locked(ARB.TEAM_LOCK, wait=False) as free:
                    held_lock.append(not free)
                # `team remove zzz --force` lands now: the entry goes, then end_member detaches zzz's view
                team = ARB.load_team()
                assert team is not None
                del team["members"]["zzz"]
                ARB.save_team(team)
                calls.append(
                    f"/usr/bin/python3 -B frostline_store.py detach --uid {zzz}"
                )
            return mock.Mock(returncode=0, stdout="", stderr="")

        real_getpwuid = pwd.getpwuid

        def getpwuid(uid: int) -> pwd.struct_passwd:
            if uid == zzz:
                return pwd.struct_passwd(
                    ("zzz", "x", zzz, zzz, "", "/nonexistent", "/bin/sh")
                )
            return real_getpwuid(uid)

        members = {
            MYNAME: member(slots=6),
            "zzz": member(uid=zzz, port=7402, net=1, slots=6),
        }
        self.assertLess(MYNAME, "zzz")  # the sync reaches zzz after the remove
        with (
            box(doc(members)),
            mock.patch.object(ARB, "root_run", side_effect=fake),
            mock.patch.object(
                ARB, "as_member", side_effect=lambda pw, argv, *a, **k: fake(argv)
            ),
            mock.patch.object(ARB.pwd, "getpwuid", side_effect=getpwuid),
            mock.patch.object(ARB, "counts", return_value=(0, 0)),
            mock.patch.object(ARB, "hide_processes", return_value="already"),
            mock.patch.object(ARB.os.path, "exists", return_value=True),
        ):
            reply = ARB.op_team_sync(None, peer(uid=0), {}, [])
        detach = calls.index(
            f"/usr/bin/python3 -B frostline_store.py detach --uid {zzz}"
        )
        self.assertFalse(
            [c for c in calls[detach:] if c.endswith("attach --account zzz")], calls
        )
        self.assertIn("zzz", reply["skipped"])
        self.assertEqual(
            held_lock, [True]
        )  # the attach ran under the lock remove takes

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

    def test_lowering_slots_lowers_the_share_and_never_under_it(self) -> None:
        """Round 3 (lab 9): `team set alice --slots 1` put a 1.6 GiB ceiling on a slice holding a 3 GiB device and the kernel killed it.
        Now fewer slots lower the protected share (MemoryLow, which ends nothing) and the ceiling stays what the member uses plus what is
        free on the box: on a quiet box a running device keeps its room."""
        gib = 1 << 30
        members = {
            MYNAME: member(slots=6),
            "other": member(uid=ME + 1, port=7402, net=1, slots=6),
        }
        with (
            box(doc(members)) as d,
            mock.patch.object(ARB, "root_run") as run,
            mock.patch.object(ARB, "memory_total", return_value=32 * gib),
        ):
            run.return_value = mock.Mock(returncode=0)
            cap = int(0.9 * 32 * gib)
            cgroup(d, ME, anon=3 * gib, ceiling=cap)
            current(d, ME, 3 * gib)
            running(d, ME, "d1", MYNAME)
            r = ARB.op_team_set(None, peer(uid=0), {"name": MYNAME, "slots": 1}, [])
            self.assertEqual(r["member"]["slots"], 1)
            mine = slice_calls(run)[-1]
            self.assertIn(f"MemoryLow={cap // 7}", mine)  # 1 of 7 slots
            # it uses 3 GiB, over half its new share; the other member nothing: all that is free is its to borrow
            self.assertIn(f"MemoryMax={cap - cap // 8}", mine)

    def test_a_ceiling_lends_what_is_free_once_and_takes_it_back(self) -> None:
        """A team box member: held at 4.6 GiB with 26 GB idle. What is free under the cap (less a return buffer of cap/8) is lent once,
        to the members using memory; when owners use theirs, the shortfall comes off the members over their share, never under it."""
        gib = 1 << 30
        members = {
            MYNAME: member(slots=2),
            "b": member(uid=ME + 1, port=7402, net=1, slots=2),
            "c": member(uid=ME + 2, port=7403, net=2, slots=2),
        }
        box_mem = 32 * gib
        cap = int(0.9 * box_mem)
        share = int(cap * 2 / 6)
        buf = cap // 8  # literal: a buffer of 0 must fail here
        with box(doc(members)) as d:
            team = ARB.load_team()
            assert team is not None

            def holds(a: int, b: int, c: int) -> dict[str, tuple[int, int, int]]:
                for uid, n in ((ME, a), (ME + 1, b), (ME + 2, c)):
                    cgroup(d, uid, anon=n, ceiling=None)
                    current(
                        d, uid, n + gib, inactive=gib
                    )  # a GiB of cold cache each: not a working set, but inside the share it is the owner's (§7)
                return ARB.member_ceilings(team, box_mem)

            q = gib // 4
            got = holds(q, q, q)  # a quiet box: everyone keeps its share
            self.assertEqual(
                [got[n][:2] for n in (MYNAME, "b", "c")], [(share, share)] * 3
            )
            held = (
                q + gib
            )  # a quiet owner's working set and its cold cache, all inside its share
            got = holds(18 * gib, q, q)  # a borrows: all that is free is a's to use
            self.assertEqual(got[MYNAME][0], cap - buf - 2 * held)
            self.assertEqual(got["b"][0], share)
            # b's runtime pages count as used, and so does its cold cache inside its share
            cgroup(d, ME + 1, anon=q, ceiling=None)
            current(d, ME + 1, q + 3 * gib, inactive=0)
            self.assertEqual(
                ARB.member_ceilings(team, box_mem)[MYNAME][0],
                cap - buf - held - q - 3 * gib,
            )
            got = holds(
                18 * gib, 9 * gib, q
            )  # b comes back inside its share: a's ceiling falls under what a holds (b holds its whole share)
            self.assertEqual(got[MYNAME][0], cap - buf - share - held)
            self.assertLess(got[MYNAME][0], 18 * gib)
            self.assertEqual(got["b"][0], share)
            got = holds(14 * gib, q, 14 * gib)  # two borrowers: lent once, never twice
            short = 28 * gib + held - (cap - buf)
            for n in (MYNAME, "c"):
                self.assertEqual(got[n][0], 14 * gib + -short // 2)
            self.assertLessEqual(got[MYNAME][0] + got["c"][0] + held, cap - buf)
            got = holds(
                30 * gib, 9 * gib, 9 * gib
            )  # however far over a is, b and c keep their share
            self.assertEqual(
                (got["b"][0], got["c"][0], got[MYNAME][0]), (share, share, share)
            )
            # a device about to start counts as used: a's ceiling falls before it needs the room
            holds(18 * gib, q, q)
            self.assertEqual(
                ARB.member_ceilings(team, box_mem, reserve={ME + 1: 2 * gib})[MYNAME][
                    0
                ],
                cap - buf - held - q - 2 * gib,
            )
            # a build lease's ceiling holds while it lives
            with open(ARB.BUILD_LEASE, "w") as f:
                json.dump(
                    {
                        "uid": ME,
                        "pid": os.getpid(),
                        "start": N.start_time(os.getpid()),
                        "ceiling": cap,
                    },
                    f,
                )
            self.assertEqual(holds(30 * gib, 9 * gib, 9 * gib)[MYNAME][0], cap)

    def test_an_owners_cache_inside_its_share_is_not_lent(self) -> None:
        """lab 6, 12-10 (DESIGN-team-mem §7): the owners' cold cache inside their shares was lent; when the borrower filled user.slice,
        the kernel reclaimed the owners under their low and the borrower's core with them. What a member holds inside its share is now
        used; only cache past the share is lent; cuts and `pressing` still read the working set."""
        gib = 1 << 30
        members = {
            MYNAME: member(slots=2),
            "b": member(uid=ME + 1, port=7402, net=1, slots=2),
            "c": member(uid=ME + 2, port=7403, net=2, slots=2),
        }
        box_mem = 32 * gib
        cap = int(0.9 * box_mem)
        share = int(cap * 2 / 6)
        buf, q = cap // 8, gib // 4
        with box(doc(members)) as d:
            team = ARB.load_team()
            assert team is not None

            def ceilings(
                a: tuple[int, int], b: tuple[int, int]
            ) -> dict[str, tuple[int, int, int]]:
                for uid, (ws, cache) in ((ME, a), (ME + 1, b), (ME + 2, (q, 0))):
                    cgroup(d, uid, anon=ws, ceiling=None)
                    current(d, uid, ws + cache, inactive=cache)
                return ARB.member_ceilings(team, box_mem, reserve={})

            busy = (
                8 * gib,
                0,
            )  # a uses memory (a working set over half its share): a is the borrower
            # b: a GiB working set and 3 GiB of cold cache, all inside its share: a's ceiling is 3 GiB lower than when cache was lent
            got = ceilings(busy, (gib, 3 * gib))
            self.assertEqual(got[MYNAME][0], cap - buf - 4 * gib - q)
            self.assertEqual(got["b"][0], share)
            # b's cache reaches 2 GiB past its share: only those 2 GiB are lent
            got = ceilings(busy, (gib, share + 2 * gib - gib))
            self.assertEqual(got[MYNAME][0], cap - buf - share - q)
            # a quiet owner with a big cache is not pressing: a takes all that is free
            got = ceilings((share, 0), (gib, share - gib))
            self.assertEqual(got[MYNAME][0], cap - buf - share - q)
            self.assertEqual(got["b"][0], share)
            # past its share, a member is cut on its working set as before, never below its share
            got = ceilings((20 * gib, gib), (share - gib, gib))
            self.assertEqual(got["b"][0], share)
            self.assertEqual(got[MYNAME][0], cap - buf - share - q)
            self.assertLess(got[MYNAME][0], 20 * gib)

    def test_a_member_close_to_a_ceiling_that_could_be_higher_has_it_made_at_once(
        self,
    ) -> None:
        """lab 8, 12-08: a member alone, an anonymous allocation of 512 MiB/s, was ended at its share (the ceiling set at the last tick)
        with two thirds of the box idle. The service checks every 2 s and makes the ceilings again when a member is within 2 GiB of one
        the box could raise; not when it has room, nor when nothing is free to lend."""
        gib = 1 << 30
        members = {
            MYNAME: member(slots=2),
            "b": member(uid=ME + 1, port=7402, net=1, slots=2),
        }
        box_mem = 32 * gib
        cap = int(0.9 * box_mem)
        share = int(cap * 2 / 4)
        with box(doc(members)) as d:

            def at(used: int, ceiling: int, other: int = gib // 4) -> bool:
                cgroup(d, ME, anon=used, ceiling=ceiling)
                current(d, ME, used)
                cgroup(d, ME + 1, anon=other, ceiling=share)
                current(d, ME + 1, other)
                return ARB.ceiling_short(box_mem)

            self.assertTrue(
                at(share - gib, share)
            )  # growing into its share's end with the box idle
            self.assertFalse(at(share // 2 - gib, share))  # room left
            self.assertFalse(at(share - gib, cap))  # already lent all there is
            self.assertFalse(
                at(share - gib, share, other=share + 4 * gib)
            )  # the other uses the rest: nothing to lend
        with box(None):
            self.assertFalse(ARB.ceiling_short(box_mem))  # a personal box

    def test_what_is_lent_leaves_out_young_devices_build_leases_and_other_accounts(
        self,
    ) -> None:
        """Round 4 review: three kinds of memory in use were lent. A device that started in the last 2 minutes (its 2 GiB counted at every
        computation, not only at its start), a build lease's room (its holder's while it lives, never cut), and what accounts that are not
        members hold under user.slice."""
        gib = 1 << 30
        members = {
            MYNAME: member(slots=2),
            "b": member(uid=ME + 1, port=7402, net=1, slots=2),
        }
        box_mem = 32 * gib
        cap = int(0.9 * box_mem)
        buf = cap // 8
        q = gib // 4
        with box(doc(members)) as d:
            team = ARB.load_team()
            assert team is not None
            cgroup(d, ME, anon=12 * gib, ceiling=None)
            current(d, ME, 12 * gib)
            cgroup(d, ME + 1, anon=q, ceiling=None)
            current(d, ME + 1, q)
            self.assertEqual(
                ARB.member_ceilings(team, box_mem)[MYNAME][0], cap - buf - q
            )
            # b starts a device: counted at every computation for 2 minutes, then by what it holds
            running(d, ME + 1, "b1", "b", since=int(time.time()))
            self.assertEqual(
                ARB.member_ceilings(team, box_mem)[MYNAME][0], cap - buf - q - 2 * gib
            )
            self.assertEqual(
                ARB.member_ceilings(team, box_mem)[MYNAME][0], cap - buf - q - 2 * gib
            )
            later = time.time() + ARB.START_WINDOW_S + 1
            self.assertEqual(ARB.starting(now=later), {})
            self.assertEqual(ARB.starting(), {ME + 1: 2 * gib})
            # an administrator's 6 GiB under user.slice is not free
            with open(os.path.join(d, "cgroup", "memory.current"), "w") as f:
                f.write(f"{12 * gib + q + 6 * gib}\n")
            with open(os.path.join(d, "cgroup", "memory.stat"), "w") as f:
                f.write("inactive_file 0\n")
            self.assertEqual(
                ARB.member_ceilings(team, box_mem, reserve={})[MYNAME][0],
                cap - buf - q - 6 * gib,
            )
            os.unlink(os.path.join(d, "cgroup", "memory.current"))
            # b holds the build lease: its room is b's, not lent; and b is never cut under it
            with open(ARB.BUILD_LEASE, "w") as f:
                json.dump(
                    {
                        "uid": ME + 1,
                        "pid": os.getpid(),
                        "start": N.start_time(os.getpid()),
                        "ceiling": 20 * gib,
                    },
                    f,
                )
            got = ARB.member_ceilings(team, box_mem, reserve={})
            self.assertEqual(got["b"][0], 20 * gib)
            self.assertEqual(
                got[MYNAME][0],
                max(
                    ARB.slice_limits(2, 4, box_mem)[1],
                    12 * gib + (cap - buf - 12 * gib - 20 * gib),
                ),
            )

    def test_the_fast_check_lowers_a_borrower_when_user_slice_nears_its_cap(
        self,
    ) -> None:
        """Round 5 review: owners growing inside their shares took user.slice past its cap between two ticks, where the kernel picks one
        process across all accounts. The 2 s check now also fires when a ceiling should fall and user.slice is within the return buffer of
        its cap; and it reads working sets (a slice full of cold cache is not about to be ended)."""
        gib = 1 << 30
        members = {
            MYNAME: member(slots=2),
            "b": member(uid=ME + 1, port=7402, net=1, slots=2),
        }
        box_mem = 32 * gib
        cap = int(0.9 * box_mem)
        share = int(cap * 2 / 4)
        with box(doc(members)) as d:

            def at(b_uses: int, users: int) -> bool:
                cgroup(d, ME, anon=16 * gib, ceiling=cap - cap // 8)
                current(d, ME, 16 * gib)
                cgroup(d, ME + 1, anon=b_uses, ceiling=share)
                current(d, ME + 1, b_uses)
                with open(os.path.join(d, "cgroup", "memory.current"), "w") as f:
                    f.write(f"{users}\n")
                with open(os.path.join(d, "cgroup", "memory.stat"), "w") as f:
                    f.write("inactive_file 0\n")
                return ARB.ceiling_short(box_mem)

            self.assertTrue(
                at(9 * gib, 26 * gib)
            )  # b takes its share back, user.slice near the cap: a's ceiling falls now
            self.assertFalse(
                at(9 * gib, 16 * gib)
            )  # far from the cap: the tick lowers it
            # a slice at its ceiling with 4 GiB of cold cache is not short
            cgroup(d, ME, anon=gib, ceiling=share)
            current(d, ME, share - gib, inactive=4 * gib)
            cgroup(d, ME + 1, anon=gib // 4, ceiling=share)
            current(d, ME + 1, gib // 4)
            os.unlink(os.path.join(d, "cgroup", "memory.current"))
            self.assertFalse(ARB.ceiling_short(box_mem))

    def test_a_lease_holder_is_not_cut_and_the_cut_falls_on_the_others_over_their_share(
        self,
    ) -> None:
        gib = 1 << 30
        members = {
            MYNAME: member(slots=2),
            "b": member(uid=ME + 1, port=7402, net=1, slots=2),
            "c": member(uid=ME + 2, port=7403, net=2, slots=2),
        }
        box_mem = 32 * gib
        cap = int(0.9 * box_mem)
        buf = cap // 8
        with box(doc(members)) as d:
            team = ARB.load_team()
            assert team is not None
            for uid, n in ((ME, 12 * gib), (ME + 1, 14 * gib), (ME + 2, gib)):
                cgroup(d, uid, anon=n, ceiling=None)
                current(d, uid, n)
            with open(ARB.BUILD_LEASE, "w") as f:
                json.dump(
                    {
                        "uid": ME + 1,
                        "pid": os.getpid(),
                        "start": N.start_time(os.getpid()),
                        "ceiling": 14 * gib,
                    },
                    f,
                )
            got = ARB.member_ceilings(team, box_mem, reserve={})
            free = cap - buf - 12 * gib - 14 * gib - gib
            self.assertEqual(got["b"][0], 14 * gib)  # the holder keeps its lease
            self.assertEqual(
                got[MYNAME][0], 12 * gib + free
            )  # the whole shortfall is a's, the one over its share without a lease

    def test_a_device_start_makes_the_ceilings_again_and_falling_ones_go_first(
        self,
    ) -> None:
        with (
            box(doc({MYNAME: member(slots=2)}, box=8)),
            mock.patch.object(ARB, "reapply_slices") as again,
        ):
            ARB.take_slot(peer(), "a")
            again.assert_called_once_with()
        members = {
            MYNAME: member(slots=2),
            "b": member(uid=ME + 1, port=7402, net=1, slots=2),
        }
        with (
            box(doc(members)),
            mock.patch.object(
                ARB, "member_ceilings", return_value={MYNAME: (9, 1, 1), "b": (3, 1, 1)}
            ),
            mock.patch.object(ARB, "slice_ceiling", side_effect=lambda uid: 5),
            mock.patch.object(ARB, "apply_slice") as made,
            mock.patch.object(ARB, "apply_users_slice"),
        ):
            ARB.apply_slices(ARB.load_team())
            self.assertEqual(
                [c.args[1] for c in made.call_args_list], ["b", MYNAME]
            )  # b falls 5 -> 3 before a rises 5 -> 9

    def test_a_new_members_runtime_folder_is_bounded_once(self) -> None:
        """SEC-2425-r2 HIGH-1: a tmpfs keeps what it holds charged after the processes end; install.sh bounds the shared ones at boot and
        logind's folders, and a member added before logind read that gets it at `team add` (once: no growing cap)."""
        with (
            box(doc({MYNAME: member()})),
            mock.patch.object(ARB, "root_run") as run,
            mock.patch.object(ARB.os.path, "ismount") as mnt,
        ):
            run.return_value = mock.Mock(returncode=0, stdout="", stderr="")
            mnt.return_value = True
            ARB.cap_runtime_dir(ME)
            run.assert_called_once_with(
                [
                    "/usr/bin/mount",
                    "-o",
                    "remount,size=512M,nr_inodes=16384",
                    f"/run/user/{ME}",
                ],
                30,
            )
            run.reset_mock()
            mnt.return_value = False
            ARB.cap_runtime_dir(ME)  # no runtime folder mounted: nothing
            run.assert_not_called()

    def test_fair_shares_put_every_ceiling_back_to_its_share(self) -> None:
        """SEC-2425-r2 MEDIUM-1: before a kit that does not lend memory is activated, and when the service ends by a failure."""
        gib = 1 << 30
        members = {
            MYNAME: member(slots=2),
            "b": member(uid=ME + 1, port=7402, net=1, slots=0),
        }
        with (
            box(doc(members)),
            mock.patch.object(ARB, "root_run") as run,
            mock.patch.object(ARB, "memory_total", return_value=32 * gib),
        ):
            run.return_value = mock.Mock(returncode=0, stdout="", stderr="")
            ARB.fair_shares()
            argvs = [c.args[0] for c in run.call_args_list]
            share = ARB.slice_limits(2, 2, 32 * gib)[1]
            mine = next(a for a in argvs if f"user-{ME}.slice" in a)
            self.assertIn(f"MemoryMax={share}", mine)
            paused = next(a for a in argvs if f"user-{ME + 1}.slice" in a)
            self.assertIn(
                f"MemoryMax={gib}", paused
            )  # never 0: its manager and core stay
            self.assertEqual(
                argvs[-1][-3:], ["user.slice", "MemoryMax=infinity", "MemoryLow=0"]
            )

    def test_a_lease_raises_nothing_while_the_team_bounds_do_not_hold(self) -> None:
        """SEC-2425-r3 MED-1: fair_shares and user.slice's cap honour a granted lease only on a box whose bounds hold."""
        gib = 1 << 30
        with (
            box(
                doc(
                    {
                        MYNAME: member(slots=2),
                        "b": member(uid=ME + 1, port=7402, net=1, slots=6),
                    }
                )
            ) as d,
            mock.patch.object(ARB, "root_run") as run,
            mock.patch.object(ARB, "memory_total", return_value=32 * gib),
        ):
            run.return_value = mock.Mock(returncode=0, stdout="", stderr="")
            with open(ARB.BUILD_LEASE, "w") as f:
                json.dump(
                    {
                        "uid": ME,
                        "pid": os.getpid(),
                        "start": N.start_time(os.getpid()),
                        "ceiling": 30 * gib,
                    },
                    f,
                )
            share = ARB.slice_limits(2, 8, 32 * gib)[1]
            for rmid, want, cap in (
                (1, 30 * gib, 30 * gib),
                (0, share, ARB.members_cap(32 * gib)),
            ):
                bounds(d, rmid=rmid)
                run.reset_mock()
                ARB.fair_shares()
                mine = next(
                    c.args[0]
                    for c in run.call_args_list
                    if f"user-{ME}.slice" in c.args[0]
                )
                self.assertIn(f"MemoryMax={want}", mine, rmid)
                run.reset_mock()
                ARB.apply_users_slice(ARB.load_team())
                self.assertIn(f"MemoryMax={cap}", run.call_args.args[0], rmid)

    def test_a_build_that_waits_for_memory_takes_only_what_is_free(self) -> None:
        """SEC-2425-r2 MEDIUM-2, as root ruled 12-10 (a): while a lease waits (ceiling 0), what it needs takes what is free, so a borrower
        is lent nothing more, but no borrower is cut for it: the build waits for the rest (lab 9 b1: the cut ended a whole slice)."""
        gib = 1 << 30
        members = {
            MYNAME: member(slots=2),
            "b": member(uid=ME + 1, port=7402, net=1, slots=2),
        }
        box_mem = 32 * gib
        with box(doc(members)) as d:
            team = ARB.load_team()
            assert team is not None
            cgroup(d, ME, anon=18 * gib, ceiling=None)
            current(d, ME, 18 * gib)
            cgroup(d, ME + 1, anon=gib, ceiling=None)
            current(d, ME + 1, gib)
            before = ARB.member_ceilings(team, box_mem, reserve={})[MYNAME][0]
            with open(ARB.BUILD_LEASE, "w") as f:
                json.dump(
                    {
                        "uid": ME + 1,
                        "pid": os.getpid(),
                        "start": N.start_time(os.getpid()),
                        "ceiling": 0,
                        "need": 20 * gib,
                    },
                    f,
                )
            self.assertEqual(
                (ARB.build_lease_of(ME + 1), ARB.build_wait_of(ME + 1)),
                (None, 20 * gib),
            )
            got = ARB.member_ceilings(team, box_mem, reserve={})
            share = ARB.slice_limits(2, 4, box_mem)[1]
            # what it uses, and no part of the free memory: the build's need took all of it, and cut nothing
            self.assertEqual(got[MYNAME][0], 18 * gib)
            self.assertLess(got[MYNAME][0], before)
            self.assertEqual(
                got["b"][0], share
            )  # a lease that only waits gets no ceiling: that comes with the grant

    def test_a_stale_waiting_record_lowers_nobody(self) -> None:
        """REV-2425-r7 LOW-5: a waiting record whose worker is gone (another process now has its pid) is nobody's wait."""
        gib = 1 << 30
        with box(doc({MYNAME: member()})):
            with open(ARB.BUILD_LEASE, "w") as f:
                json.dump(
                    {
                        "uid": ME,
                        "pid": os.getpid(),
                        "start": 1,
                        "ceiling": 0,
                        "need": 20 * gib,
                    },
                    f,
                )
            self.assertEqual(ARB.build_wait_of(ME), 0)

    def test_a_paused_member_that_holds_memory_keeps_1_gib_when_the_box_is_short(
        self,
    ) -> None:
        """REV-2425-r7 MED-3: a member with 0 slots has no share; when the free part is negative its ceiling fell to 0, and MemoryMax=0
        ends its ssh session and its manager. Never under 1 GiB, as fair_shares."""
        gib = 1 << 30
        members = {
            MYNAME: member(slots=8),
            "b": member(uid=ME + 1, port=7402, net=1, slots=8),
            "c": member(uid=ME + 2, port=7403, net=2, slots=0),
        }
        box_mem = 31 * gib
        with box(doc(members)) as d:
            team = ARB.load_team()
            assert team is not None
            share = ARB.slice_limits(8, 16, box_mem)[1]
            for uid, n in ((ME, share), (ME + 1, share), (ME + 2, gib // 2)):
                cgroup(d, uid, anon=n, ceiling=None)
                current(d, uid, n)
            got = ARB.member_ceilings(team, box_mem, reserve={})
            self.assertEqual(got["c"][0], gib)
            self.assertEqual((got[MYNAME][0], got["b"][0]), (share, share))
            # REV-2425-r8 nit: a member at or under 1 GiB takes no part of a cut (its floor would discard it): it all falls on A
            held = {
                ME: share + 10 * gib,
                ME + 1: share - 8 * gib,
                ME + 2: gib - gib // 10,
            }
            for uid, n in held.items():
                cgroup(d, uid, anon=n, ceiling=None)
                current(d, uid, n)
            cap = ARB.members_cap(box_mem)
            free = cap - ARB.return_buffer(cap) - sum(held.values())
            self.assertLess(free, 0)
            got = ARB.member_ceilings(team, box_mem, reserve={})
            self.assertEqual(
                (got[MYNAME][0], got["b"][0], got["c"][0]),
                (held[ME] + free, share, gib),
            )

    def test_nothing_is_lent_until_the_team_bounds_are_in_force(self) -> None:
        """REV-2425-r7 MED-1, r8 M1: a box made a team box with `team box` (no installer), whose bounds were taken away, or whose shared
        tmpfs kept more than its bound (the kernel refuses that remount) would lend memory a member can strand in shared memory. It lends
        nothing past a share, and refuses a device past one, until all of install.sh's bounds hold: SysV segments end with their
        creator, few semaphores and message queues, the boot unit, and the bounds in force on every shared tmpfs and runtime folder.
        A build lease and the 1 GiB floor hold then too."""
        gib = 1 << 30
        members = {
            MYNAME: member(slots=2),
            "b": member(uid=ME + 1, port=7402, net=1, slots=2),
            "c": member(uid=ME + 2, port=7403, net=2, slots=0),
        }
        box_mem = 32 * gib
        bounded = mock.Mock(
            f_blocks=(512 << 20) // 4096, f_frsize=4096, f_files=16384
        )  # within both bounds
        with box(doc(members)) as d:
            team = ARB.load_team()
            assert team is not None
            for uid, n in ((ME, 10 * gib), (ME + 1, gib), (ME + 2, gib // 2)):
                cgroup(d, uid, anon=n, ceiling=None)
                current(d, uid, n)
            shm, odd, mine = (
                os.path.join(d, "shm"),
                os.path.join(d, "x y"),
                os.path.join(d, "run-user", str(ME)),
            )
            for path in (shm, odd, mine):
                os.makedirs(path)
            os.chmod(shm, 0o1777)
            os.chmod(odd, 0o1777)
            with open(os.path.join(d, "mounts"), "w") as f:
                f.write(
                    f"tmpfs {d}/gone tmpfs rw 0 0\n"
                )  # unmounted since: r9 LOW-2 (listed first: r10)
                f.write(f"tmpfs {shm} tmpfs rw 0 0\n")
                f.write(
                    f"tmpfs {d}/x\\040y tmpfs rw 0 0\n"
                )  # the kernel escapes a space
                f.write(
                    f"tmpfs {d} tmpfs rw 0 0\n"
                )  # not world-writable: not a shared tmpfs
                f.write(f"/dev/sda1 {d}/disk ext4 rw 0 0\n")
            share = ARB.slice_limits(2, 4, box_mem)[1]
            ismount = os.path.ismount

            def over_shm(path: str) -> mock.Mock:
                return (
                    mock.Mock(f_blocks=gib // 4096, f_frsize=4096, f_files=4 << 20)
                    if path == shm
                    else bounded
                )

            def run_dir(path: str) -> mock.Mock:
                return (
                    mock.Mock(
                        f_blocks=(600 << 20) // 4096, f_frsize=4096, f_files=16384
                    )
                    if path == mine
                    else bounded
                )

            def unlimited(path: str) -> mock.Mock:
                return (
                    mock.Mock(f_blocks=0, f_frsize=4096, f_files=0)
                    if path == shm
                    else bounded
                )

            cases: tuple[tuple[dict[str, Any], Any, str], ...] = (
                ({"rmid": 0}, bounded, "shm_rmid_forced"),
                ({"sem": "32000\t1024000000\t500\t1024"}, bounded, "kernel.sem"),
                ({"sem": "32000\t65536\t500\t32000"}, bounded, "kernel.sem"),
                ({"msgmni": 32000}, bounded, "msgmni"),
                ({"msgmnb": 1 << 20}, bounded, "msgmnb"),
                ({"unit": False}, bounded, "not enabled"),
                ({}, over_shm, f"{shm} has no bound or holds more"),
                ({}, run_dir, f"{mine} has no bound or holds more"),
                (
                    {},
                    unlimited,
                    f"{shm} has no bound",
                ),  # size=0,nr_inodes=0 reports 0 (SEC-2425-r3 LOW-1)
            )
            with (
                mock.patch.object(
                    ARB.os,
                    "statvfs",
                    side_effect=lambda p: (
                        mock.Mock(f_blocks=1 << 30, f_frsize=4096, f_files=1 << 30)
                        if p == d
                        else bounded
                    ),
                ),  # a tmpfs nobody else may write in is root's own: any size
                mock.patch.object(
                    ARB.os.path,
                    "ismount",
                    side_effect=lambda p: p == mine or ismount(p),
                ),
            ):
                self.assertIsNone(ARB.unbounded(team))
                self.assertGreater(
                    ARB.member_ceilings(team, box_mem, reserve={})[MYNAME][0], share
                )
            with open(ARB.BUILD_LEASE, "w") as f:
                json.dump(
                    {
                        "uid": ME + 1,
                        "pid": os.getpid(),
                        "start": N.start_time(os.getpid()),
                        "ceiling": 20 * gib,
                    },
                    f,
                )
            for broken, statvfs, why in cases:
                bounds(d, **broken)
                with (
                    mock.patch.object(
                        ARB.os,
                        "statvfs",
                        side_effect=statvfs if callable(statvfs) else lambda p: bounded,
                    ),
                    mock.patch.object(
                        ARB.os.path,
                        "ismount",
                        side_effect=lambda p: p == mine or ismount(p),
                    ),
                ):
                    self.assertIn(why, ARB.unbounded(team) or "", broken)
                    got = ARB.member_ceilings(team, box_mem, reserve={})
                    self.assertEqual(
                        (got[MYNAME][0], got["b"][0], got["c"][0]),
                        (share, share, gib),
                        why,
                    )  # not even a granted build lease lends (SEC-2425-r3 MED-1); a paused member keeps 1 GiB
                    with (
                        mock.patch.object(ARB, "counts", return_value=(9, 9)),
                        mock.patch.object(ARB, "memory_total", return_value=8 * gib),
                        mock.patch.object(
                            ARB, "borrow_terms", return_value=(20 * gib,) * 3
                        ),
                        self.assertRaisesRegex(N.Refused, "install.sh --team"),
                    ):
                        ARB.check_room(
                            peer(), doc(members, box=24), MYNAME, member(slots=12)
                        )
                bounds(d)
            with (
                mock.patch.object(ARB.os, "statvfs", side_effect=run_dir),
                mock.patch.object(
                    ARB.os.path,
                    "ismount",
                    side_effect=lambda p: p == mine or ismount(p),
                ),
            ):  # REV-2425-r10 LOW-1: another member is told no uid, the folder's own member and root are
                self.assertEqual(
                    ARB.unbounded(team, ME + 1),
                    "another member's runtime folder has no bound or holds more than 512 MiB or 16,384 files",
                )
                self.assertIn(mine, ARB.unbounded(team, ME) or "")

            def broken_dir(path: str) -> mock.Mock:
                if path == mine:
                    raise PermissionError(13, "Permission denied", path)
                return bounded

            with (
                mock.patch.object(ARB.os, "statvfs", side_effect=broken_dir),
                mock.patch.object(
                    ARB.os.path,
                    "ismount",
                    side_effect=lambda p: p == mine or ismount(p),
                ),
            ):  # SEC-2425-r3 nit-1: an OSError names its path; members get the same redaction
                self.assertEqual(
                    ARB.unbounded(team, ME + 1),
                    "another member's runtime folder could not be read (Permission denied)",
                )
                self.assertEqual(
                    ARB.unbounded(team), f"{mine} could not be read (Permission denied)"
                )
            os.unlink(ARB.BUILD_LEASE)
            bounds(d, rmid=0)  # r9 LOW-3: with no lease, the open path would lend to A
            with mock.patch.object(ARB.os, "statvfs", return_value=bounded):
                self.assertEqual(
                    ARB.member_ceilings(team, box_mem, reserve={})[MYNAME][0], share
                )
            bounds(d)
            with (
                mock.patch.object(ARB.os, "statvfs", return_value=bounded),
                mock.patch.object(ARB, "counts", return_value=(9, 9)),
                mock.patch.object(ARB, "memory_total", return_value=8 * gib),
                mock.patch.object(ARB, "borrow_terms", return_value=(20 * gib,) * 3),
            ):
                self.assertTrue(
                    ARB.check_room(
                        peer(), doc(members, box=24), MYNAME, member(slots=12)
                    )
                )

    def test_team_ls_says_a_personal_box_is_one_to_anyone(self) -> None:
        """a personal box answers `team ls` with that it has no team, to an account that is no administrator too; a team
        box still lists its members to an administrator only"""
        with box(None), self.assertRaises(N.Refused) as e:
            ARB.op_team_ls(None, peer(), {}, [])
        self.assertEqual(e.exception.code, "no-team")
        with box(doc({MYNAME: member()})), self.assertRaises(N.Refused) as e:
            ARB.op_team_ls(None, peer(), {}, [])
        self.assertEqual(  # a team box answers an account that is no administrator exactly as before
            (e.exception.code, str(e.exception)),
            ("permission", "only an administrator may list the team"),
        )

    def test_members_and_administrators_see_that_nothing_is_lent(self) -> None:
        """root 12-09: `frostline limits` (slot.status) and `team ls` say lending is off, and why."""
        with (
            box(doc({MYNAME: member(admin=True)})) as d,
            mock.patch.object(ARB, "serve_state", return_value="active"),
        ):
            self.assertNotIn("lending_off", ARB.op_slot_status(None, peer(), {}, []))
            self.assertNotIn("lending_off", ARB.op_team_ls(None, peer(), {}, []))
            bounds(d, unit=False)
            why = "frostline-team-tmpfs.service is not enabled"
            self.assertEqual(
                ARB.op_slot_status(None, peer(), {}, [])["lending_off"], why
            )
            self.assertEqual(ARB.op_team_ls(None, peer(), {}, [])["lending_off"], why)

    def test_the_journal_says_why_nothing_is_lent_when_a_ceiling_changes(self) -> None:
        """REV-2425-r8 LOW-2: a gate that closes cuts borrowers to their shares; the journal names the bound that does not hold."""
        with (
            box(doc({MYNAME: member()})) as d,
            mock.patch.object(ARB, "apply_users_slice"),
            mock.patch.object(ARB, "apply_slice", return_value=True),
            mock.patch("sys.stderr") as err,
        ):
            bounds(d, rmid=0)
            ARB.apply_slices(ARB.load_team())
            said = "".join(c.args[0] for c in err.write.call_args_list)
        self.assertIn("nothing is lent: kernel.shm_rmid_forced is not 1", said)

    def test_the_serving_process_names_itself_for_its_workers(self) -> None:
        """REV-2425-r8 LOW-4 (M14): without SERVE_PID every worker would count as its service's, and one left by a restart would raise."""
        with (
            mock.patch.object(N, "SERVE_PID", None),
            mock.patch.object(N, "check_root_path"),
            mock.patch.object(N.os, "geteuid", return_value=0),
            mock.patch.object(
                N, "listening_sockets", side_effect=RuntimeError("stop here")
            ),
            self.assertRaises(RuntimeError),
        ):
            try:
                N.serve()
            finally:
                self.assertEqual(N.SERVE_PID, os.getpid())

    def test_a_worker_whose_service_ended_only_lowers_ceilings(self) -> None:
        """REV-2425-r7 MED-2: the service's workers outlive a restart (KillMode=process). After a rollback the old kit's service makes the
        ceilings; a worker of the kit before it (a build lease that ends, a device start) must never raise one again."""
        self.assertFalse(N.orphaned())  # not a worker of a serving process
        with mock.patch.object(N, "SERVE_PID", os.getppid()):
            self.assertFalse(N.orphaned())
        with mock.patch.object(N, "SERVE_PID", os.getppid() + 1):
            self.assertTrue(N.orphaned())
        members = {
            MYNAME: member(slots=2),
            "b": member(uid=ME + 1, port=7402, net=1, slots=2),
        }
        now = {ME: 5, ME + 1: 5}
        with (
            box(doc(members)),
            mock.patch.object(
                ARB, "member_ceilings", return_value={MYNAME: (9, 1, 1), "b": (3, 1, 1)}
            ),
            mock.patch.object(ARB, "slice_ceiling", side_effect=lambda uid: now[uid]),
            mock.patch.object(ARB, "apply_slice") as made,
            mock.patch.object(ARB, "apply_users_slice") as users,
            mock.patch.object(N, "orphaned", return_value=True),
        ):
            ARB.apply_slices(ARB.load_team())
            self.assertEqual(
                sorted((c.args[1], c.args[2]) for c in made.call_args_list),
                [("b", 3), (MYNAME, 5)],
            )  # b falls to 3; a stays at 5, never 9
            users.assert_not_called()

    def test_a_slice_that_has_its_values_is_not_set_again(self) -> None:
        gib = 1 << 30
        with (
            box(doc({MYNAME: member()})) as d,
            mock.patch.object(ARB, "root_run") as run,
        ):
            run.return_value = mock.Mock(returncode=0)
            base = os.path.join(d, "cgroup", f"user-{ME}.slice")
            os.makedirs(base)
            low = (
                2 * gib + 1234
            )  # not page-aligned: the kernel shows it rounded down to a page
            for name, value in (
                ("memory.max", 8 * gib),
                ("memory.low", low - low % 4096),
                ("pids.max", 8192),
                ("memory.high", "max"),
            ):
                with open(os.path.join(base, name), "w") as f:
                    f.write(f"{value}\n")
            ARB.apply_slice(ME, MYNAME, 8 * gib + (32 << 20), low, 8192)
            run.assert_not_called()  # within the slack: the tick does not rewrite systemd's drop-ins every 30 s
            ARB.apply_slice(ME, MYNAME, 7 * gib, low, 8192)
            self.assertIn(f"MemoryMax={7 * gib}", run.call_args.args[0])
            with open(os.path.join(base, "memory.high"), "w") as f:
                f.write(f"{gib}\n")  # an old MemoryHigh is cleared
            run.reset_mock()
            ARB.apply_slice(ME, MYNAME, 8 * gib, low, 8192)
            self.assertIn("MemoryHigh=infinity", run.call_args.args[0])

    def test_the_tick_makes_every_ceiling_again_on_a_team_box_and_never_queues(
        self,
    ) -> None:
        with (
            box(doc({MYNAME: member()})),
            mock.patch.object(ARB, "reapply_slices") as again,
        ):
            ARB.reconcile()
            again.assert_called_once_with(wait=False)
        with box(None), mock.patch.object(ARB, "reapply_slices") as again:
            ARB.reconcile()  # a personal box: nothing to share
            again.assert_not_called()
        with (
            box(doc({MYNAME: member()})),
            mock.patch.object(ARB, "apply_slices") as made,
        ):
            with ARB.locked(ARB.SLICES_LOCK):
                pid = os.fork()
                if (
                    pid == 0
                ):  # pragma: no cover - the child: another worker while this one holds the lock
                    os._exit(0 if ARB.reapply_slices(wait=False) is False else 1)
                _, status = os.waitpid(pid, 0)
            self.assertEqual(os.waitstatus_to_exitcode(status), 0)
            made.assert_not_called()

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

            with (
                mock.patch.object(ARB, "end_member", ended),
                mock.patch.object(ARB, "withdraw_invites", return_value=False),
            ):
                self.assertEqual(
                    ARB.op_team_remove(
                        None, peer(uid=0), {"name": MYNAME, "force": True}, []
                    )["removed"],
                    MYNAME,
                )
            self.assertEqual(seen, [{}])
            self.assertEqual(team_members(), {})

    def test_unused_invites_of_a_person_are_withdrawn_when_they_leave_the_team(
        self,
    ) -> None:
        done = subprocess.CompletedProcess
        late = N.Refused("too slow", "timeout")
        for core, answer, want in (
            (0, done([], 0, '{"revoked":2}', ""), "withdrawn"),
            (0, done([], 1, "", "no"), "kept"),
            (0, late, "kept"),
            (3, None, "kept"),  # its core does not run: it is not started for this
            (late, None, "kept"),
        ):
            said = mock.Mock()
            ran = core if isinstance(core, Exception) else done([], core, "", "")
            said.core.side_effect, said.front.side_effect = [ran], [answer]
            said.end.return_value = []
            with (
                self.subTest(core=core, want=want),
                box(doc({MYNAME: member()})),
                mock.patch.object(ARB, "systemctl_user", said.core),
                mock.patch.object(ARB, "in_user_manager", said.front),
                mock.patch.object(ARB, "end_member", said.end),
            ):
                out = ARB.op_team_remove(None, peer(uid=0), {"name": MYNAME}, [])
                self.assertEqual((out["invites"], out["problems"]), (want, []))
                self.assertEqual(said.core.call_args.args[1], "is-active")
                for asked in said.front.call_args_list:
                    self.assertEqual(
                        asked.args[1][1:], ["_team-enroll", "revoke", "all"]
                    )
                order = [call[0] for call in said.mock_calls]
                self.assertEqual(order, ["core", *["front"] * (core == 0), "end"])
                self.assertEqual(team_members(), {})

    def test_a_command_for_a_member_ends_at_its_limit(self) -> None:
        """also when something that it started keeps its output open"""
        start, root_only = subprocess.Popen, ("user", "group", "extra_groups")
        as_this_account = mock.Mock(
            side_effect=lambda argv, **how: start(
                argv, **{k: v for k, v in how.items() if k not in root_only}
            )
        )
        begun = time.monotonic()
        with (
            mock.patch.object(ARB.subprocess, "Popen", as_this_account),
            self.assertRaisesRegex(N.Refused, "took more than 1 s"),
        ):
            words = ["/bin/sh", "-c", "setsid sleep 20 & exec sleep 20"]
            ARB.as_member(pwd.getpwuid(os.getuid()), words, 1)
        self.assertLess(time.monotonic() - begun, 10)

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


class IdleReclaim(unittest.TestCase):
    """REV-SEC-2532 M1 (root 12-10): an idle owner's cache inside its share is used (F3) and nothing else reclaims it, so before a
    borrower's ceiling falls under what it needs, the idle owners' cache is reclaimed: only what the cut needs, at most RECLAIM_PASS a
    pass, never from an owner with a device up. A failed reclaim leaves the ceilings to fall as they would have."""

    GIB = 1 << 30
    SHARE = 6 << 30

    def members(self) -> dict[str, dict[str, Any]]:
        return {
            MYNAME: member(slots=2),
            "b": member(uid=ME + 1, port=7402, net=1, slots=2),
            "c": member(uid=ME + 2, port=7403, net=2, slots=2),
        }

    def slices(
        self, d: str, now: int, ws: int, cache: tuple[int, int] = (3 << 30, 3 << 30)
    ) -> None:
        """the borrower (this member) at ceiling NOW holding WS; b and c idle, each a GiB of working set and CACHE inside its share"""
        cgroup(d, ME, anon=ws, ceiling=now)
        current(d, ME, ws)
        for uid, c in ((ME + 1, cache[0]), (ME + 2, cache[1])):
            cgroup(d, uid, anon=self.GIB, ceiling=self.SHARE)
            current(d, uid, self.GIB + c, inactive=c)

    def want(self, mine: int) -> dict[str, tuple[int, int, int]]:
        return {
            name: (mine if name == MYNAME else self.SHARE, self.SHARE, 100)
            for name in self.members()
        }

    @contextlib.contextmanager
    def kernel(
        self, d: str, fail: OSError | None = None
    ) -> Generator[list[tuple[int, int]]]:
        """a fake memory.reclaim: it takes what is asked from the slice's memory.current, or raises FAIL; yields (uid, amount) asked"""
        asked: list[tuple[int, int]] = []

        def reclaim(base: str, amount: int) -> None:
            uid = int(os.path.basename(base)[len("user-") : -len(".slice")])
            asked.append((uid, amount))
            if fail is not None:
                raise fail
            cur = ARB._read_int(os.path.join(base, "memory.current")) or 0
            with open(os.path.join(base, "memory.current"), "w") as f:
                f.write(f"{max(0, cur - amount)}\n")

        with mock.patch.object(ARB, "_reclaim", side_effect=reclaim):
            yield asked

    def test_only_what_the_cut_needs_is_reclaimed_from_the_idle_owners(self) -> None:
        g = self.GIB
        with (
            box(doc(self.members())) as d,
            self.kernel(d) as asked,
            mock.patch("sys.stderr") as err,
        ):
            self.slices(d, now=20 * g, ws=12 * g)
            # the ceiling would fall 20 -> 12 GiB, on a 12 GiB working set. The borrower needs that and GROW_ROOM (14 GiB), not all of its
            # 20: the cut needs 2 GiB, taken from b and c by their cache (3 and 3 GiB)
            gave = ARB.reclaim_for_cuts(team_of(), self.want(12 * g))
            self.assertEqual(sorted(asked), [(ME + 1, g), (ME + 2, g)])
            self.assertEqual(gave, {"b": g, "c": g})
            said = "".join(c.args[0] for c in err.write.call_args_list)
            self.assertIn(
                "frostline-nsd: slices: reclaimed 2048 MiB of idle members' cache (b 1024 MiB, c 1024 MiB)",
                said,
            )
            self.assertIn(f"before cutting {MYNAME}: the cut needed 2048 MiB", said)

    def test_an_owner_with_a_device_up_keeps_its_cache(self) -> None:
        g = self.GIB
        with (
            box(doc(self.members())) as d,
            self.kernel(d) as asked,
            mock.patch("sys.stderr"),
        ):
            self.slices(d, now=20 * g, ws=12 * g)
            running(d, ME + 1, "d1", member="b")
            self.assertEqual(
                ARB.reclaim_for_cuts(team_of(), self.want(10 * g)), {"c": 3 * g}
            )
            self.assertEqual(
                asked, [(ME + 2, 3 * g)]
            )  # all of c's cache inside its share: b's stays
            running(d, ME + 2, "d1", member="c")
            asked.clear()
            self.assertEqual(ARB.reclaim_for_cuts(team_of(), self.want(10 * g)), {})
            self.assertEqual(asked, [])
            # the box's own chores (the shared-cache build) are no device of the member's: it is idle
            os.unlink(os.path.join(d, "slots", str(ME + 2), "d1"))
            running(d, ME + 2, "bgcache", member="c")
            self.assertEqual(
                sorted(ARB.reclaim_for_cuts(team_of(), self.want(10 * g))), ["c"]
            )

    def test_a_build_leases_holder_keeps_its_cache(self) -> None:
        g = self.GIB
        with (
            box(doc(self.members())) as d,
            self.kernel(d) as asked,
            mock.patch("sys.stderr"),
            mock.patch.object(
                ARB,
                "build_lease_of",
                side_effect=lambda uid: 14 * g if uid == ME + 1 else None,
            ),
        ):
            self.slices(d, now=20 * g, ws=12 * g)
            self.assertEqual(
                ARB.reclaim_for_cuts(team_of(), self.want(10 * g)), {"c": 3 * g}
            )
            self.assertEqual(asked, [(ME + 2, 3 * g)])

    def test_a_pass_reclaims_at_most_reclaim_pass(self) -> None:
        g = self.GIB
        with (
            box(doc(self.members())) as d,
            self.kernel(d) as asked,
            mock.patch("sys.stderr"),
        ):
            self.slices(d, now=27 * g, ws=26 * g, cache=(5 * g, 3 * g))
            # the cut needs 27 - 6 = 21 GiB; the idle owners hold 8 GiB; a pass takes 4, by their cache (5:3)
            ARB.reclaim_for_cuts(team_of(), self.want(6 * g))
            self.assertEqual(
                sorted(asked), [(ME + 1, 4 * g * 5 // 8), (ME + 2, 4 * g * 3 // 8)]
            )
            self.assertEqual(sum(a for _, a in asked), ARB.RECLAIM_PASS)

    def test_cache_past_a_share_goes_with_it(self) -> None:
        """reclaim takes the cache past the share first (the kernel's oldest pages), and that helps no ceiling: it is asked on top"""
        g = self.GIB
        with (
            box(doc(self.members())) as d,
            self.kernel(d) as asked,
            mock.patch("sys.stderr"),
        ):
            self.slices(
                d, now=20 * g, ws=12 * g, cache=(7 * g, 0)
            )  # b: 1 GiB working set + 7 GiB cache, 2 GiB past its share
            ARB.reclaim_for_cuts(team_of(), self.want(10 * g))
            self.assertEqual(asked, [(ME + 1, 4 * g + 2 * g)])

    def test_no_cut_no_reclaim(self) -> None:
        g = self.GIB
        with box(doc(self.members())) as d, self.kernel(d) as asked:
            self.slices(d, now=20 * g, ws=12 * g)
            for mine in (
                20 * g,
                24 * g,
                20 * g - (32 << 20),
            ):  # the same ceiling, a higher one, one within APPLY_SLACK
                self.assertEqual(ARB.reclaim_for_cuts(team_of(), self.want(mine)), {})
            self.slices(d, now=22 * g, ws=6 * g)
            self.assertEqual(
                ARB.reclaim_for_cuts(team_of(), self.want(15 * g)), {}
            )  # 15 GiB still holds 6 + GROW_ROOM
            self.slices(d, now=self.SHARE, ws=12 * g)
            self.assertEqual(
                ARB.reclaim_for_cuts(team_of(), self.want(self.SHARE)), {}
            )  # at its share: no borrower
            self.slices(d, now=20 * g, ws=12 * g, cache=(0, 0))
            self.assertEqual(
                ARB.reclaim_for_cuts(team_of(), self.want(10 * g)), {}
            )  # no idle cache to take
            self.assertEqual(asked, [])

    def test_a_failed_reclaim_is_logged_and_the_ceilings_fall_as_before(self) -> None:
        g = self.GIB
        with (
            box(doc(self.members())) as d,
            self.kernel(d, fail=OSError(5, "Input/output error")) as asked,
            mock.patch("sys.stderr") as err,
        ):
            self.slices(d, now=20 * g, ws=12 * g)
            self.assertEqual(
                ARB.reclaim_for_cuts(team_of(), self.want(10 * g)), {"b": 0, "c": 0}
            )
            self.assertEqual(len(asked), 2)
            said = "".join(c.args[0] for c in err.write.call_args_list)
            self.assertIn(
                "reclaiming b's idle cache failed: [Errno 5] Input/output error", said
            )
            self.assertIn("reclaimed 0 MiB", said)

    def test_the_ceilings_are_made_again_after_a_reclaim(self) -> None:
        first, second = (
            {MYNAME: (10, 6, 1), "b": (6, 6, 1)},
            {MYNAME: (14, 6, 1), "b": (6, 6, 1)},
        )
        with (
            box(
                doc(
                    {
                        MYNAME: member(slots=2),
                        "b": member(uid=ME + 1, port=7402, net=1, slots=2),
                    }
                )
            ),
            mock.patch.object(ARB, "member_ceilings", side_effect=[first, second]),
            mock.patch.object(
                ARB, "reclaim_for_cuts", return_value={"b": 4}
            ) as reclaim,
            mock.patch.object(ARB, "slice_ceiling", return_value=20),
            mock.patch.object(ARB, "apply_slice") as made,
            mock.patch.object(ARB, "apply_users_slice"),
        ):
            ARB.apply_slices(ARB.load_team())
            reclaim.assert_called_once()
            self.assertEqual(reclaim.call_args.args[1], first)
            self.assertEqual(
                {c.args[1]: c.args[2] for c in made.call_args_list},
                {MYNAME: 14, "b": 6},
            )
        # a retired worker only lowers; nothing is lent while unbounded
        for why in ("retired", "unbounded"):
            with (
                box(doc({MYNAME: member(slots=2)})),
                mock.patch.object(
                    ARB, "member_ceilings", return_value={MYNAME: (10, 6, 1)}
                ),
                mock.patch.object(ARB, "reclaim_for_cuts") as reclaim,
                mock.patch.object(ARB.N, "orphaned", return_value=why == "retired"),
                mock.patch.object(
                    ARB, "unbounded", return_value="why" if why == "unbounded" else None
                ),
                mock.patch.object(ARB, "apply_slice"),
                mock.patch.object(ARB, "apply_users_slice"),
                mock.patch("sys.stderr"),
            ):
                ARB.apply_slices(ARB.load_team())
                reclaim.assert_not_called()

    def test_reclaim_asks_for_cached_files_only(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            Path(d, "memory.reclaim").touch()
            meminfo = os.path.join(d, "meminfo")
            with mock.patch.object(ARB, "PROC_MEMINFO", meminfo):
                ARB._reclaim(d, 4096)
                self.assertEqual(
                    Path(d, "memory.reclaim").read_text(), "4096 swappiness=0"
                )
                real = os.write
                for swap, errno_, plain in (
                    (0, 22, True),
                    (1024, 22, False),
                    (0, 11, False),
                ):
                    Path(meminfo).write_text(f"MemTotal: 1 kB\nSwapTotal: {swap} kB\n")
                    wrote: list[bytes] = []

                    def write(
                        fd: int, data: bytes, e: int = errno_, out: list[bytes] = wrote
                    ) -> int:
                        out.append(data)
                        if len(out) == 1:
                            raise OSError(e, os.strerror(e))
                        return real(fd, data)

                    with mock.patch.object(ARB.os, "write", side_effect=write):
                        if errno_ == 22 and swap:
                            # a kernel without swappiness= on a box with swap: nothing
                            with self.assertRaises(OSError):
                                ARB._reclaim(d, 4096)
                        else:
                            ARB._reclaim(d, 4096)  # EAGAIN: less than asked is no error
                    self.assertEqual(wrote[1:], [b"4096"] if plain else [])
            Path(meminfo).unlink()
            with mock.patch.object(ARB, "PROC_MEMINFO", meminfo):
                self.assertEqual(ARB._swap_total(), 1)  # unknown counts as swap


class StepFloor(unittest.TestCase):
    """Root 12-10 (lab 9 b1: a waiting build's need cut a borrower from 22.4 to 5.6 GiB in one pass, and the kernel ended 55 of its
    processes, its manager among them). (b) a ceiling falls at most CUT_STEP a pass and never under the member's working set plus
    GROW_ROOM; (a) a waiting build takes only what is free and cuts nobody. Leases here are forged records of a live worker."""

    GIB = 1 << 30
    BOX = 32 << 30

    def members(self) -> dict[str, dict[str, Any]]:
        return {
            MYNAME: member(slots=2),
            "b": member(uid=ME + 1, port=7402, net=1, slots=6),
        }  # this member's share: 7.2 GiB

    def lease(self, ceiling: int, need: int = 0) -> None:
        with open(ARB.BUILD_LEASE, "w") as f:
            json.dump(
                {
                    "uid": ME + 1,
                    "pid": os.getpid(),
                    "start": N.start_time(os.getpid()),
                    "ceiling": ceiling,
                    "need": need,
                },
                f,
            )

    def passes(
        self, d: str, now: int, ws: int, cache: int = 0, n: int = 4
    ) -> tuple[list[int], list[int]]:
        """N passes of the ceilings for this member (the borrower) at ceiling NOW holding WS and CACHE (cold): each pass's ceiling is put
        in force before the next. Returns (the ceilings, the ceilings before the floor)."""
        team = ARB.load_team()
        assert team is not None
        got, raws = [], []
        for _ in range(n):
            cgroup(d, ME, anon=ws, ceiling=now)
            current(d, ME, ws + cache, inactive=cache)
            raw: dict[str, tuple[int, int, int]] = {}
            now = ARB.member_ceilings(team, self.BOX, reserve={}, raw=raw)[MYNAME][0]
            got.append(now)
            raws.append(raw[MYNAME][0])
        return got, raws

    def owner(self, d: str, held: int) -> None:
        cgroup(d, ME + 1, anon=held, ceiling=None)
        current(d, ME + 1, held)

    def test_a_granted_lease_cuts_a_borrower_in_steps_down_to_its_floor(self) -> None:
        gib = self.GIB
        with box(doc(self.members())) as d:
            self.owner(d, gib)
            self.lease(
                ARB.members_cap(self.BOX)
            )  # a forged grant of the whole cap: the cut is as deep as it gets
            share = ARB.slice_limits(2, 8, self.BOX)[1]
            got, raws = self.passes(d, now=22 * gib, ws=8 * gib)
            self.assertEqual(got, [18 * gib, 14 * gib, 10 * gib, 10 * gib])
            self.assertEqual(
                set(raws), {share}
            )  # unfloored, it fell to its share at once, as on lab 9

    def test_the_floor_never_raises_a_ceiling(self) -> None:
        gib = self.GIB
        with box(doc(self.members())) as d:
            self.owner(d, gib)
            self.lease(ARB.members_cap(self.BOX))
            got, _ = self.passes(d, now=9 * gib, ws=8 * gib, n=1)
            self.assertEqual(
                got, [9 * gib]
            )  # under its working set plus GROW_ROOM already: kept, not raised to 10

    def test_a_rising_ceiling_is_not_held(self) -> None:
        gib = self.GIB
        with box(doc(self.members())) as d:
            self.owner(d, gib)
            got, raws = self.passes(d, now=6 * gib, ws=8 * gib, n=1)
            self.assertEqual(got, raws)
            self.assertGreater(got[0], 10 * gib)

    def test_a_waiting_build_takes_a_borrowers_cache_down_to_its_floor_and_no_further(
        self,
    ) -> None:
        gib = self.GIB
        with box(doc(self.members())) as d:
            self.owner(d, gib)
            self.lease(0, need=20 * gib)
            got, raws = self.passes(
                d, now=14 * gib + gib // 2, ws=6 * gib, cache=8 * gib
            )
            self.assertEqual(got, [10 * gib + gib // 2, 8 * gib, 8 * gib, 8 * gib])
            self.assertTrue(all(r < 8 * gib for r in raws))

    def test_a_forged_waiting_need_past_the_box_cuts_nobody(self) -> None:
        gib = self.GIB
        with box(doc(self.members())) as d:
            self.owner(d, gib)
            self.lease(0, need=1 << 50)
            got, raws = self.passes(d, now=22 * gib, ws=18 * gib, n=2)
            # what it uses (all free memory went to the wait), floored at 20: never a cut into what it uses
            self.assertEqual(raws, [18 * gib, 18 * gib])
            self.assertEqual(got, [20 * gib, 20 * gib])

    def test_a_dead_lease_record_is_nobodys(self) -> None:
        gib = self.GIB
        with box(doc(self.members())) as d:
            self.owner(d, gib)
            with open(
                ARB.BUILD_LEASE, "w"
            ) as f:  # a forged record whose pid is not its worker (start ticks differ)
                json.dump(
                    {
                        "uid": ME + 1,
                        "pid": os.getpid(),
                        "start": 1,
                        "ceiling": ARB.members_cap(self.BOX),
                        "need": 0,
                    },
                    f,
                )
            got, raws = self.passes(d, now=22 * gib, ws=8 * gib, n=1)
            self.assertEqual(got, raws)
            self.assertGreater(got[0], 18 * gib)

    def test_apply_slices_says_why_a_cut_is_held_and_reclaims_for_the_unfloored_cut(
        self,
    ) -> None:
        gib = self.GIB
        with box(doc(self.members())) as d:
            self.owner(d, gib)
            self.lease(ARB.members_cap(self.BOX))
            cgroup(d, ME, anon=8 * gib, ceiling=22 * gib)
            current(d, ME, 8 * gib)
            share = ARB.slice_limits(2, 8, self.BOX)[1]
            err = io.StringIO()
            with (
                mock.patch.object(ARB, "reclaim_for_cuts", return_value={}) as reclaim,
                mock.patch.object(ARB, "memory_total", return_value=self.BOX),
                mock.patch.object(ARB.N, "orphaned", return_value=False),
                mock.patch.object(ARB, "apply_users_slice"),
                mock.patch.object(ARB, "protect_manager"),
                mock.patch.object(
                    ARB,
                    "root_run",
                    return_value=mock.Mock(returncode=0, stdout="", stderr=""),
                ) as run,
                contextlib.redirect_stderr(err),
            ):
                ARB.apply_slices(ARB.load_team())
            self.assertEqual(reclaim.call_args.args[1][MYNAME][0], share)
            self.assertIn(f"MemoryMax={18 * gib}", run.call_args_list[0].args[0])
            said = err.getvalue()
            self.assertIn(
                f"{MYNAME}'s ceiling falls to 18.00 GiB, not {share / gib:.2f} GiB",
                said,
            )
            self.assertIn("at most 4 GiB a pass and stays 2 GiB over what", said)
            self.assertIn("(8.00 GiB)", said)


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


class TeamOff(unittest.TestCase):
    """docs/install.md, Uninstall: what a team changed outside Frostline's folders is taken back, and nothing that somebody else wrote"""

    ROOT = "UUID=x / ext4 defaults 0 1\n"

    def test_fstab_is_as_it_was_before_the_team(self) -> None:
        own = "proc /proc proc nosuid,nodev,noexec 0 0\n"
        for before in (self.ROOT, self.ROOT + own, "# /proc below\n" + self.ROOT + own):
            hidden = ARB.fstab_hiding(before, 997)
            self.assertIn("hidepid=invisible,gid=997", hidden)
            self.assertEqual(ARB.fstab_shown(hidden, 997), before)

    def test_a_proc_line_that_somebody_wrote_stays(self) -> None:
        for line in (
            "proc /proc proc defaults,hidepid=2 0 0\n",
            "proc /proc proc defaults,hidepid=invisible,gid=4 0 0\n",
            "proc   /proc\tproc defaults 0 0\n",
            "#proc /proc proc defaults,hidepid=invisible,gid=997 0 0\n",
            "proc /srv/jail/proc proc hidepid=invisible,gid=997 0 0",  # nor its missing newline
        ):
            self.assertEqual(ARB.fstab_shown(self.ROOT + line, 997), self.ROOT + line)

    def off(self, members: dict[str, Any]) -> tuple[Path, list[str], list[str]]:
        """team_off on a machine with the files of a team, and beside each a file of somebody else; -> (its folder, problems, commands)"""
        d = Path(self.enterContext(tempfile.TemporaryDirectory()))
        control = d / "control" / "user.slice.d"
        for name in ("50-MemoryMax.conf", "50-MemoryLow.conf", "50-CPUWeight.conf"):
            control.mkdir(parents=True, exist_ok=True)
            (control / name).touch()
        team = [d / "team.service", d / "60-frostline-team.conf", d / "logind" / "60"]
        for path in (*team, d / "logind" / "50-somebody.conf"):
            path.parent.mkdir(exist_ok=True)
            path.touch()
        (d / "fstab").write_text(ARB.fstab_hiding(self.ROOT, 997))
        (d / "mountinfo").write_text(
            "90 22 0:21 / /proc rw,relatime shared:12 - proc proc rw,gid=997,hidepid=invisible\n"
        )
        ran: list[str] = []

        def root_run(argv: list[str], timeout: float = 600) -> mock.Mock:
            ran.append(" ".join([os.path.basename(argv[0]), *argv[1:]]))
            if argv[0].endswith("systemctl"):  # the limits' own lock is held by then
                with ARB.locked(ARB.SLICES_LOCK, wait=False) as free:
                    self.assertFalse(free, ran[-1])
            return mock.Mock(returncode=0, stdout="", stderr="")

        with (
            box({"v": 1, "box_slots": 4, "members": members}),
            mock.patch.object(ARB, "root_run", root_run),
            mock.patch.object(ARB, "SYSTEMD_CONTROL", str(d / "control")),
            mock.patch.object(ARB, "TEAM_TMPFS_FILES", tuple(map(str, team))),
            mock.patch.object(ARB, "FSTAB", str(d / "fstab")),
            mock.patch.object(ARB, "MOUNTINFO", str(d / "mountinfo")),
            mock.patch.object(
                ARB.grp, "getgrnam", return_value=mock.Mock(gr_gid=997, gr_mem=[])
            ),
        ):
            problems = ARB.team_off()
            self.assertFalse(os.path.exists(ARB.REGISTRY))
        return d, problems, ran

    def test_only_what_the_team_wrote_goes(self) -> None:
        d, problems, ran = self.off({})
        self.assertEqual(problems, [])
        left = sorted(str(p.relative_to(d)) for p in d.rglob("*") if p.is_file())
        somebody = ["control/user.slice.d/50-CPUWeight.conf", "logind/50-somebody.conf"]
        self.assertEqual(left, [somebody[0], "fstab", somebody[1], "mountinfo"])
        self.assertEqual((d / "fstab").read_text(), self.ROOT)
        self.assertEqual(
            ran,
            [
                "systemctl set-property user.slice MemoryMax=infinity MemoryLow=0",
                "systemctl disable --now team.service",
                "systemctl daemon-reload",
                "mount --options-source=mtab -o remount,hidepid=off,gid=0 /proc",
                "groupdel frostline-proc",
            ],
        )

    def test_a_machine_without_a_team_keeps_the_administrators_limits(self) -> None:
        """`systemctl set-property user.slice MemoryMax=...` writes the file that a team box has too"""
        with (
            box(None),
            mock.patch.object(ARB, "root_run") as root_run,
            mock.patch.object(ARB, "TEAM_TMPFS_FILES", ()),
            mock.patch.object(ARB.grp, "getgrnam", side_effect=KeyError),
        ):
            limit = Path(ARB.SYSTEMD_CONTROL, "user.slice.d", "50-MemoryMax.conf")
            limit.parent.mkdir(parents=True)
            limit.touch()
            self.assertEqual(ARB.team_off(), [])
            self.assertTrue(limit.exists())
            root_run.assert_not_called()

    def test_a_proc_that_the_team_did_not_hide_stays_as_it_is(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            info, fstab = Path(d, "mountinfo"), Path(d, "fstab")
            info.write_text(
                "90 22 0:21 / /proc rw shared:12 - proc proc rw,gid=4,hidepid=invisible\n"
            )
            fstab.write_text(self.ROOT)
            with (
                mock.patch.object(ARB, "root_run") as root_run,
                mock.patch.object(ARB, "FSTAB", str(fstab)),
                mock.patch.object(ARB, "MOUNTINFO", str(info)),
                mock.patch.object(
                    ARB.grp, "getgrnam", return_value=mock.Mock(gr_gid=997)
                ),
            ):
                root_run.return_value.returncode = 0
                ARB.show_processes()
            root_run.assert_called_once_with(
                ["/usr/sbin/groupdel", "frostline-proc"], 60
            )

    def test_the_command_says_what_it_could_not_take_back(self) -> None:
        for uid, left, code in ((0, [], 0), (0, ["/proc: busy"], 1), (ME or 1, [], 2)):
            err = io.StringIO()
            with (
                self.subTest(uid=uid, left=left),
                mock.patch.object(N.os, "geteuid", return_value=uid),
                mock.patch.object(ARB, "team_off", return_value=left) as off,
                contextlib.redirect_stderr(err),
            ):
                self.assertEqual(N.main(["team-off"]), code)
                self.assertEqual(off.called, uid == 0)
                self.assertEqual("/proc: busy" in err.getvalue(), bool(left))

    def test_a_team_with_members_is_left_alone(self) -> None:
        entry = {"uid": 1001, "port": 7401, "net": 0, "slots": 4, "admin": True}
        with self.assertRaisesRegex(N.Refused, "on the team: ana .*team remove NAME"):
            self.off({"ana": entry})


class SyncWaitsForTheMembersOwnJobs(unittest.TestCase):
    """Lab 7, 12-14: the installer's admin setup started that account's shared-cache build, and the team sync's core restart two
    seconds later ended it (core_lost; users-check found no cache). counts() leaves the runtime's own chores out, so the sync took
    the account for idle. Such a member's restart now waits for them (deferred), and the tick restarts it when they end, or when
    it has waited TEAM_SYNC_WAIT_S."""

    failed = 1  # what `is-failed` answers: 1, the member's socket is well
    hangs = ""  # the word of a member's systemctl that does not answer

    def setUp(self) -> None:
        self.limits: list[float] = []  # how long each member command may take

    def sync(
        self, d: str, now: float | None = None
    ) -> tuple[dict[str, Any] | list[str], list[str]]:
        """op_team_sync (NOW None) or the tick's pass at NOW -> (its answer, the member commands it ran)"""
        calls: list[str] = []

        def fake(argv: list[str], timeout: float = 0) -> mock.Mock:
            calls.append(" ".join(argv))
            if self.hangs and self.hangs in argv:
                raise N.Refused("it did not answer")
            code = self.failed if "is-failed" in argv else 0
            return mock.Mock(returncode=code, stdout="", stderr="")

        def as_member(pw: object, argv: list[str], timeout: float = 60) -> mock.Mock:
            self.limits.append(timeout)
            return fake(argv)

        with (
            mock.patch.object(ARB, "root_run", side_effect=fake),
            mock.patch.object(ARB, "as_member", side_effect=as_member),
            mock.patch.object(ARB, "hide_processes", return_value="already"),
            mock.patch.object(
                ARB.os.path,
                "exists",
                side_effect=lambda p: p.endswith("/bus") or os.access(p, os.F_OK),
            ),
            contextlib.redirect_stderr(io.StringIO()) as said,
        ):
            reply = (
                ARB.op_team_sync(None, peer(uid=0), {}, [])
                if now is None
                else ARB.team_sync_waiting(now)
            )
        self.said = said.getvalue()
        return reply, calls

    @staticmethod
    def restarted(calls: list[str]) -> bool:
        return any("try-restart frostline-core.service" in c for c in calls)

    def deferred(self, d: str) -> float:
        """the member's sync, while its shared-cache build runs: deferred, nothing restarted -> when it began to wait"""
        reply, calls = self.sync(d)
        assert isinstance(reply, dict)
        self.calls = [c.removeprefix("/usr/bin/") for c in calls]
        self.assertEqual((reply["restarted"], reply["deferred"]), ([], [MYNAME]), reply)
        self.assertFalse(self.restarted(calls), calls)
        self.assertFalse([c for c in calls if "frostline-first-setup" in c], calls)
        return json.loads(Path(ARB.TEAM_SYNC_DUE).read_text())[str(ME)]

    def of_kit(self, kit: str) -> contextlib.AbstractContextManager[object]:
        """the member's core runs in a namespace of KIT"""
        return mock.patch.object(N, "read_record", return_value={"kit": kit})

    def test_a_core_of_another_kit_does_not_wait_for_what_it_builds(self) -> None:
        """12-23: an update came while a core of the kit before built its cache. The restart waited, and each `up` until then was
        refused by the old core: `unknown up argument "app_logs"`"""
        with box(doc({MYNAME: member(slots=6)})) as d:
            running(d, ME, "bgcache", member=MYNAME)
            with self.of_kit(N.KIT):
                self.deferred(d)
            os.unlink(ARB.TEAM_SYNC_DUE)
            with self.of_kit("/kits/before"):
                reply, calls = self.sync(d)
        assert isinstance(reply, dict)
        self.assertEqual(reply["restarted"], [MYNAME], reply)
        self.assertTrue(self.restarted(calls), calls)
        self.assertTrue([c for c in calls if "frostline-first-setup" in c], calls)

    def test_a_core_of_another_kit_waits_for_its_devices_however_long(self) -> None:
        """a phone that started while the installer worked: its core was left on the old kit until the next update"""
        with box(doc({MYNAME: member(slots=6)})) as d, self.of_kit("/kits/before"):
            running(d, ME, "d1", member=MYNAME)
            since = self.deferred(d)
            self.assertIn("systemctl --user daemon-reload", self.calls)
            reply, calls = self.sync(d, now=since + 10 * ARB.TEAM_SYNC_WAIT_S)
            self.assertEqual((reply, calls), ([], []))  # nor an attach each tick
            os.unlink(os.path.join(d, "slots", str(ME), "d1"))
            running(d, ME, "bgcache", member=MYNAME)
            reply, calls = self.sync(d, now=since + 60)
            self.assertFalse(os.path.exists(ARB.TEAM_SYNC_DUE))
        self.assertEqual((reply, self.restarted(calls)), ([MYNAME], True))

    def test_a_socket_that_failed_under_the_installers_lock_listens_again(self) -> None:
        """a command typed while the lock was there woke a core that may not start. Also with a device up, or work of its own"""
        start = "systemctl --user start frostline-core.socket"
        for failed, device in ((0, "d1"), (0, "bgcache"), (0, ""), (1, "")):
            with (
                self.subTest(failed=failed, device=device),
                box(doc({MYNAME: member(slots=6)})) as d,
            ):
                if device:
                    running(d, ME, device, member=MYNAME)
                self.failed = failed
                _, calls = self.sync(d)
                self.assertEqual(any(start in c for c in calls), failed == 0, calls)
                if not failed:  # five refused starts leave the service at its limit too
                    said = [c.split("--user ")[-1] for c in calls]
                    at = said.index("start frostline-core.socket")
                    both = "frostline-core.service frostline-core.socket"
                    self.assertEqual(said[at - 1], f"reset-failed {both}")
                order = [c.split("--user ")[-1].split()[0] for c in calls]
                self.assertLess(order.index("daemon-reload"), order.index("is-failed"))

    def test_a_manager_that_hangs_ends_no_sync_and_is_tried_again(self) -> None:
        for kit in (N.KIT, "/kits/before"):
            for hangs in ("daemon-reload", "is-failed"):
                with (
                    self.subTest(kit=kit, hangs=hangs),
                    box(doc({MYNAME: member(slots=6)})) as d,
                    self.of_kit(kit),
                ):
                    self.hangs, self.limits = hangs, []
                    reply, calls = self.sync(d)
                    assert isinstance(reply, dict)
                    self.assertEqual(reply["silent"], [MYNAME])
                    self.assertEqual(max(self.limits), ARB.SILENT_S)
                    self.assertFalse(self.restarted(calls), calls)
                    since = json.loads(Path(ARB.TEAM_SYNC_DUE).read_text())[str(ME)]
                    self.assertEqual(self.sync(d, now=since + 30)[0], [])
                    self.hangs = ""  # it answers again
                    self.assertEqual(self.sync(d, now=since + 60)[0], [MYNAME])
                    self.assertFalse(os.path.exists(ARB.TEAM_SYNC_DUE))

    def test_twenty_that_hang_cost_half_a_minute(self) -> None:
        limits: list[float] = []

        def silent(name: str, uid: int, now: float, since: None, limit: float) -> str:
            limits.append(limit)
            return "silent"

        team = doc({f"m{i}": member(uid=2000 + i) for i in range(20)})
        with (
            box(doc({})) as d,
            mock.patch.object(ARB, "load_team", return_value=team),
            mock.patch.object(ARB, "_sync_member", side_effect=silent),
        ):
            reply, _ = self.sync(d)
        assert isinstance(reply, dict)
        self.assertEqual((len(reply["silent"]), limits[0]), (20, ARB.SILENT_S))
        self.assertLess(sum(limits), 35)

    def test_the_time_for_a_silent_manager_begins_when_the_devices_end(self) -> None:
        """a phone that stayed up longer than TEAM_SYNC_WAIT_S, and then one look without an answer"""
        with box(doc({MYNAME: member(slots=6)})) as d, self.of_kit("/kits/before"):
            running(d, ME, "d1", member=MYNAME)
            end = self.deferred(d) - 60  # the record takes no time to come
            due = {str(ME): end - 4 * ARB.TEAM_SYNC_WAIT_S}
            Path(ARB.TEAM_SYNC_DUE).write_text(json.dumps(due))
            self.assertEqual(self.sync(d, now=end - 30)[0], [])
            os.unlink(os.path.join(d, "slots", str(ME), "d1"))
            self.hangs = "daemon-reload"
            self.assertEqual(self.sync(d, now=end)[0], [])
            self.hangs = ""
            self.assertEqual(self.sync(d, now=end + 30)[0], [MYNAME])

    def test_a_silent_manager_whose_wait_is_over_is_given_up(self) -> None:
        with box(doc({MYNAME: member(slots=6)})) as d:
            self.hangs = "daemon-reload"
            self.sync(d)
            Path(ARB.TEAM_SYNC_DUE).write_text("not json")  # reads 0: over
            self.sync(d, now=time.time())
            self.assertFalse(os.path.exists(ARB.TEAM_SYNC_DUE))

    def test_the_installer_hears_who_was_silent(self) -> None:
        """through the program that the installer calls"""
        with box(doc({MYNAME: member(slots=6)})) as d:
            self.hangs = "daemon-reload"
            reply, _ = self.sync(d)
        with (
            mock.patch.object(FLL, "ask", return_value=reply),
            contextlib.redirect_stdout(io.StringIO()) as said,
        ):
            self.assertEqual(FLL.op_sync([]), 0)
        self.assertEqual(json.loads(said.getvalue())["silent"], [MYNAME])

    def test_a_manager_that_never_answers_is_given_up(self) -> None:
        with box(doc({MYNAME: member(slots=6)})) as d:
            self.hangs = "daemon-reload"
            self.sync(d)
            since = json.loads(Path(ARB.TEAM_SYNC_DUE).read_text())[str(ME)]
            self.sync(d, now=since + ARB.TEAM_SYNC_WAIT_S)
            self.assertFalse(os.path.exists(ARB.TEAM_SYNC_DUE))

    def test_the_tick_leaves_a_member_who_waits_alone_while_the_next_kit_goes_in(
        self,
    ) -> None:
        """12-23: the installer had started the new kit's service under its lock; the tick found the member waiting from the update
        before and restarted the core, which could not start"""
        with box(doc({MYNAME: member(slots=6)})) as d:
            running(d, ME, "bgcache", member=MYNAME)
            since = self.deferred(d)
            due = Path(ARB.TEAM_SYNC_DUE).read_text()
            with mock.patch.object(N, "KIT", "/kits/next"), self.of_kit("/kits/now"):
                Path(ARB.SWITCH_LOCK).touch()
                self.assertEqual(self.sync(d, now=since + 30), ([], []))
                os.unlink(ARB.SWITCH_LOCK)  # its self-test has not run yet
                self.assertEqual(self.sync(d, now=since + 60), ([], []))
                self.assertEqual(Path(ARB.TEAM_SYNC_DUE).read_text(), due)
                reply, calls = self.sync(d)  # the installer's own sync
            assert isinstance(reply, dict)
            self.assertEqual(reply["restarted"], [MYNAME])
            self.assertTrue(self.restarted(calls), calls)

    def test_the_tick_waits_for_the_lock_of_an_install_of_the_same_kit(self) -> None:
        with box(doc({MYNAME: member(slots=6)})) as d:
            running(d, ME, "bgcache", member=MYNAME)
            since = self.deferred(d)
            os.unlink(os.path.join(d, "slots", str(ME), "bgcache"))
            Path(ARB.SWITCH_LOCK).touch()
            self.assertEqual(self.sync(d, now=since + 30), ([], []))
            os.unlink(ARB.SWITCH_LOCK)
            self.assertEqual(self.sync(d, now=since + 60)[0], [MYNAME])

    def test_the_tick_does_not_wait_for_an_installer_that_was_killed(self) -> None:
        """its lock is a link to a folder that went with it, and nothing takes that link away before the next install"""
        with box(doc({MYNAME: member(slots=6)})) as d:
            running(d, ME, "bgcache", member=MYNAME)
            since = self.deferred(d)
            os.unlink(os.path.join(d, "slots", str(ME), "bgcache"))
            runs = Path(d, "frostline-switch-1")
            runs.mkdir()
            Path(ARB.SWITCH_LOCK).symlink_to(runs)
            self.assertEqual(self.sync(d, now=since + 30), ([], []))
            runs.rmdir()
            self.assertEqual(self.sync(d, now=since + 60)[0], [MYNAME])

    def test_a_list_from_a_kit_that_did_not_say_whose_it_is_waits_for_the_installer(
        self,
    ) -> None:
        with box(doc({MYNAME: member(slots=6)})) as d:
            running(d, ME, "bgcache", member=MYNAME)
            since = self.deferred(d)
            os.unlink(ARB.TEAM_SYNC_KIT)
            self.assertEqual(
                self.sync(d, now=since + 2 * ARB.TEAM_SYNC_WAIT_S), ([], [])
            )

    def test_a_core_of_this_kit_keeps_its_units_while_a_device_is_up(self) -> None:
        with box(doc({MYNAME: member(slots=6)})) as d, self.of_kit(N.KIT):
            running(d, ME, "d1", member=MYNAME)
            reply, calls = self.sync(d)
        assert isinstance(reply, dict)
        self.assertEqual(reply["skipped"], [MYNAME], reply)
        self.assertFalse(self.restarted(calls), calls)

    def test_a_running_shared_cache_build_defers_the_restart_counts_do_not_see_it(
        self,
    ) -> None:
        with box(doc({MYNAME: member(slots=6)})) as d:
            running(d, ME, "bgcache", member=MYNAME)
            self.assertEqual(
                (ARB.counts(ME)[0], ARB.internal_held(ME)), (0, 1)
            )  # what the sync read before: idle
            self.deferred(d)

    def test_a_build_that_waits_for_memory_before_its_slot_defers_it_too(self) -> None:
        with box(doc({MYNAME: member(slots=6)})) as d:
            Path(ARB.BUILD_LEASE).write_text(
                json.dumps(
                    {
                        "uid": ME,
                        "name": MYNAME,
                        "pid": os.getpid(),
                        "start": N.start_time(os.getpid()),
                        "ceiling": 0,
                        "need": 20 << 30,
                    }
                )
            )
            self.assertEqual(ARB.internal_work(ME), (0, True))
            self.deferred(d)

    def test_the_tick_restarts_it_once_its_jobs_end_and_starts_its_first_setup(
        self,
    ) -> None:
        with box(doc({MYNAME: member(slots=6)})) as d:
            running(d, ME, "bgcache", member=MYNAME)
            since = self.deferred(d)
            reply, calls = self.sync(d, now=since + 60)
            self.assertEqual(reply, [])  # still building: it still waits
            self.assertFalse(self.restarted(calls), calls)
            os.unlink(os.path.join(d, "slots", str(ME), "bgcache"))
            reply, calls = self.sync(d, now=since + 90)
            self.assertFalse(
                os.path.exists(ARB.TEAM_SYNC_DUE)
            )  # SEC-3148 F1: in the box's folder, not /run
        self.assertEqual(reply, [MYNAME])
        self.assertTrue(self.restarted(calls), calls)
        self.assertTrue(
            [c for c in calls if "--unit=frostline-first-setup" in c], calls
        )

    def test_the_wait_is_bounded_then_the_core_restarts_whatever_runs(self) -> None:
        with box(doc({MYNAME: member(slots=6)})) as d:
            running(d, ME, "bgcache", member=MYNAME)
            since = self.deferred(d)
            again, _ = self.sync(
                d
            )  # a second update while it waits keeps its first time: the bound is from then
            assert isinstance(again, dict)
            self.assertEqual(again["deferred"], [MYNAME])
            self.assertEqual(
                json.loads(Path(ARB.TEAM_SYNC_DUE).read_text())[str(ME)], since
            )
            reply, calls = self.sync(d, now=since + ARB.TEAM_SYNC_WAIT_S - 1)
            self.assertFalse(self.restarted(calls), calls)
            reply, calls = self.sync(d, now=since + ARB.TEAM_SYNC_WAIT_S)
        self.assertEqual(reply, [MYNAME])
        self.assertTrue(self.restarted(calls), calls)

    def test_an_idle_member_is_restarted_at_once_and_the_tick_has_nothing_to_do(
        self,
    ) -> None:
        with box(doc({MYNAME: member(slots=6)})) as d:
            reply, calls = self.sync(d)
            assert isinstance(reply, dict)
            self.assertEqual((reply["restarted"], reply["deferred"]), ([MYNAME], []))
            self.assertTrue(self.restarted(calls), calls)
            self.assertFalse(os.path.exists(ARB.TEAM_SYNC_DUE))
            self.assertEqual(self.sync(d, now=time.time())[0], [])

    def test_a_member_who_left_while_it_waited_is_forgotten(self) -> None:
        with box(doc({MYNAME: member(slots=6)})) as d:
            running(d, ME, "bgcache", member=MYNAME)
            since = self.deferred(d)
            write_registry(doc({}))
            reply, calls = self.sync(d, now=since + ARB.TEAM_SYNC_WAIT_S)
            self.assertFalse(os.path.exists(ARB.TEAM_SYNC_DUE))
        self.assertEqual((reply, self.restarted(calls)), ([], False))

    def test_the_service_ticks_while_a_member_waits(self) -> None:
        with (
            box(doc({MYNAME: member(slots=6)})),
            mock.patch.object(ARB, "limits_due", return_value=False),
            mock.patch.object(ARB, "pressure_due", return_value=False),
            mock.patch.object(N, "forwards_guarded", return_value=False),
            mock.patch.object(N, "keep_table"),
        ):
            self.assertFalse(N.tick_due())
            Path(ARB.TEAM_SYNC_DUE).write_text(json.dumps({str(ME): 1.0}))
            self.assertTrue(N.tick_due())
            with mock.patch.object(ARB, "team_sync_waiting") as waiting:
                N.tick_work()
            waiting.assert_called_once()

    def test_the_wait_is_half_an_hour_a_build_leases_longest(self) -> None:
        """SEC-3148 F2: the bound is a number, not just a name"""
        self.assertEqual(ARB.TEAM_SYNC_WAIT_S, 1800)

    def test_the_record_is_roots_alone(self) -> None:
        """SEC-3148 F3: who was building at an update is no member's to read (the build lease is 0600 for the same reason)"""
        with box(doc({MYNAME: member(slots=6)})) as d:
            running(d, ME, "bgcache", member=MYNAME)
            Path(ARB.TEAM_SYNC_DUE + ".new").write_text("{}")
            os.chmod(
                ARB.TEAM_SYNC_DUE + ".new", 0o644
            )  # a temp file left from before keeps no wider mode
            self.deferred(d)
            self.assertEqual(os.stat(ARB.TEAM_SYNC_DUE).st_mode & 0o777, 0o600)

    def test_a_time_that_is_not_one_ends_the_wait_and_says_so(self) -> None:
        """SEC-3148 F4 (root: fail toward restart): Infinity, a future time or a word is a wait that is over"""
        for since in ("Infinity", time.time() + 3600, "NaN", "soon"):
            with box(doc({MYNAME: member(slots=6)})) as d:
                running(d, ME, "bgcache", member=MYNAME)
                Path(ARB.TEAM_SYNC_KIT).write_text(N.KIT)
                Path(ARB.TEAM_SYNC_DUE).write_text(json.dumps({str(ME): since}))
                reply, calls = self.sync(d, now=time.time())
            self.assertEqual(reply, [MYNAME], since)
            self.assertTrue(self.restarted(calls), since)
            self.assertIn("restarts now", self.said, since)

    def test_a_record_that_cannot_be_read_restarts_every_member_now(self) -> None:
        with box(doc({MYNAME: member(slots=6)})) as d:
            running(d, ME, "bgcache", member=MYNAME)
            Path(ARB.TEAM_SYNC_KIT).write_text(N.KIT)
            Path(ARB.TEAM_SYNC_DUE).write_text("{not json")
            reply, calls = self.sync(d, now=time.time())
            self.assertFalse(os.path.exists(ARB.TEAM_SYNC_DUE))
        self.assertEqual(reply, [MYNAME])
        self.assertTrue(self.restarted(calls), calls)
        self.assertIn("cannot be read", self.said)

    def test_a_device_started_while_it_waits_drops_the_wait_and_says_whose(
        self,
    ) -> None:
        with box(doc({MYNAME: member(slots=6)})) as d:
            running(d, ME, "bgcache", member=MYNAME)
            since = self.deferred(d)
            os.unlink(os.path.join(d, "slots", str(ME), "bgcache"))
            running(d, ME, "d1", member=MYNAME)
            reply, calls = self.sync(d, now=since + 60)
            self.assertFalse(os.path.exists(ARB.TEAM_SYNC_DUE))
        self.assertEqual((reply, self.restarted(calls)), ([], False))
        self.assertIn(
            f"(uid {ME}) started a device while its restart waited", self.said
        )

    def test_the_tick_does_no_root_attach_while_the_member_waits(self) -> None:
        """SEC-3148 F5: the tick reads the member's own jobs before the store attach it would make every 30 s"""
        with box(doc({MYNAME: member(slots=6)})) as d:
            running(d, ME, "bgcache", member=MYNAME)
            since = self.deferred(d)
            _, calls = self.sync(d, now=since + 60)
        self.assertFalse([c for c in calls if "attach" in c], calls)


if __name__ == "__main__":
    unittest.main()
