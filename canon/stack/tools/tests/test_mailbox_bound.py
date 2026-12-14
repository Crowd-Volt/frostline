"""density-6: a device's frames folder only grew. Every answered text command left its claim
(.taken), its start mark (.started) and its result, every plan its result: ~87 names per 9-step flow run, never removed. Under
Darling a guest lookup of a name that is not there yet lists the whole folder, so the device's CPU per step rose with its age
(+23 % at ~6.6k names, +92 % at ~22k, MEASURED). The mailbox now keeps its newest MAILBOX_KEEP commands' files and prunes the
consumed ones below that. These tests drive text_cmd and _send_plan end to end on a pinned frames folder, with a thread playing
the in-app observer and the touch injector, and check that many commands leave a bounded folder; that nothing a reader still
needs goes (the newest results record_tree_changed reads, a command the guest has not claimed, a hosted channel's files); and
that a link the guest put at a consumed name is removed, never followed."""

import importlib.util
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
TOOLS = HERE.parent
os.environ.setdefault("FROSTLINE_HOME", str(TOOLS.parent))
_state = tempfile.TemporaryDirectory()
os.environ.setdefault("FROSTLINE_STATE", _state.name)
spec = importlib.util.spec_from_file_location(
    "fl_mailbox_bound", TOOLS / "frostline_core.py"
)
assert spec is not None and spec.loader is not None
fl = importlib.util.module_from_spec(spec)
sys.argv = ["frostline"]
spec.loader.exec_module(fl)
from _scratch import run_folder_tmp  # noqa: E402

run_folder_tmp()  # fixtures in a device run folder: its guest files are opened beneath it

TEXT_COMMANDS = 300
PLANS = 100
# frostline_core.MAILBOX_KEEP, MAILBOX_PRUNE_EVERY and MAILBOX_REACH (the Go mailbox and resident worker use the same)
KEEP, EVERY, REACH = 64, 32, 128


class Guest:
    """the in-app observer and the touch injector, as the guest runs them: claim in order by exact name, answer whole"""

    def __init__(self, fr: Path, first: int = 1) -> None:
        self.fr, self.first = fr, first
        self.stop = threading.Event()
        self.threads = [
            threading.Thread(target=self.text, daemon=True),
            threading.Thread(target=self.plans, daemon=True),
        ]
        for t in self.threads:
            t.start()

    def answer(self, name: str, body: str) -> None:
        tmp = self.fr / (name + ".tmp")
        tmp.write_text(body)
        os.rename(tmp, self.fr / name)

    def text(self) -> None:
        n = self.first
        while not self.stop.is_set():
            try:
                os.rename(
                    self.fr / f"frostline-text-cmd-{n}.txt",
                    self.fr / f"frostline-text-cmd-{n}.taken",
                )
            except FileNotFoundError:
                time.sleep(0.0005)
                continue
            (self.fr / f"frostline-text-cmd-{n}.started").write_text('{"queued_ms":1}')
            self.answer(f"frostline-text-result-{n}.json", '{"status":"ok","nodes":[]}')
            n += 1

    def plans(self) -> None:
        n = 1
        while not self.stop.is_set():
            taken = self.fr / f"frostline-input-plan-{n}.taken"
            try:
                os.rename(self.fr / f"frostline-input-plan-{n}.bin", taken)
            except FileNotFoundError:
                time.sleep(0.0005)
                continue
            self.answer(
                f"frostline-plan-result-{n}.json",
                f'{{"plan":{n},"status":"done","errno":0}}',
            )
            taken.unlink()
            n += 1

    def close(self) -> None:
        self.stop.set()
        for t in self.threads:
            t.join(5)


class MailboxBound(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.fr = Path(self._tmp.name) / "p" / "frames"
        self.fr.mkdir(parents=True)
        self.s = {"id": f"bound-{id(self)}", "context": 7}
        fl.STATE.mkdir(parents=True, exist_ok=True)

    def text(self) -> None:
        fl.text_cmd(
            self.s,
            "tree",
            "all",
            timeout=5,
            pinned_frames=self.fr,
            deadline=time.monotonic() + 30,
        )

    def plan(self) -> None:
        fl._send_plan(
            self.s,
            [],
            5,
            False,
            False,
            pinned_frames=self.fr,
            deadline=time.monotonic() + 30,
        )

    def run_guest(self, work) -> None:  # noqa: ANN001 - a callable
        guest = Guest(self.fr)
        try:
            work()
        finally:
            guest.close()

    def test_the_numbers_are_the_cores(self) -> None:
        self.assertEqual(
            (fl.MAILBOX_KEEP, fl.MAILBOX_PRUNE_EVERY, fl.MAILBOX_REACH),
            (KEEP, EVERY, REACH),
        )

    def test_many_commands_leave_a_bounded_folder(self) -> None:
        def work() -> None:
            for _ in range(TEXT_COMMANDS):
                self.text()
            for _ in range(PLANS):
                self.plan()

        self.run_guest(work)
        names = os.listdir(self.fr)
        text = [x for x in names if x.startswith("frostline-text-")]
        plans = [x for x in names if x.startswith("frostline-plan-result-")]
        window = KEEP + EVERY
        # 3 names an answered command (.taken, .started, result) for at most the newest KEEP + PRUNE_EVERY numbers
        self.assertLessEqual(len(text), 3 * window, sorted(text)[:6])
        self.assertLessEqual(len(plans), window, sorted(plans)[:6])
        self.assertLess(
            len(names), 4 * window
        )  # the folder, not just the mailbox names: 900 names before

    def test_what_a_reader_still_needs_stays(self) -> None:
        self.run_guest(lambda: [self.text() for _ in range(TEXT_COMMANDS)])
        n = fl.counter_get(self.s, "text")  # the next number
        for k in range(
            n - 8, n
        ):  # record_tree_changed reads the newest 8 results; the stall check reads N-1's marks
            self.assertTrue((self.fr / f"frostline-text-result-{k}.json").exists(), k)
            self.assertTrue((self.fr / f"frostline-text-cmd-{k}.taken").exists(), k)
        self.assertFalse((self.fr / "frostline-text-result-1.json").exists())

    def test_an_unclaimed_command_and_a_hosted_channel_are_never_removed(self) -> None:
        # a command the guest has not claimed (its reader claims in order: a missing one would stall it), a plan not taken, and
        # a hosted process's channel (numbered from the files present) stay, whatever their numbers
        keep = [
            "frostline-text-cmd-2.txt",
            "frostline-input-plan-3.bin",
            "frostline-hosted-41-text-cmd-1.taken",
            "frostline-hosted-41-text-result-1.json",
            "frostline-text-result-3.json.tmp",
            "uis-initialization-5.json",
        ]
        for name in keep:
            (self.fr / name).write_text("x")
        fl.counter_set(
            self.s, "text", 10
        )  # numbers 1-9 were used before: 2 is one the guest never claimed
        guest = Guest(self.fr, first=10)
        try:
            for _ in range(KEEP + EVERY):
                self.text()
        finally:
            guest.close()
        for name in keep:
            self.assertTrue((self.fr / name).exists(), name)

    def test_a_link_at_a_consumed_name_is_removed_not_followed(self) -> None:
        outside = Path(self._tmp.name) / "host-file"
        outside.write_text("host")
        (self.fr / "frostline-text-result-3.json").symlink_to(outside)
        os.symlink(self._tmp.name, self.fr / "frostline-text-cmd-4.started")
        fl.counter_set(self.s, "text", 10)  # the guest took 1-9 earlier in this session
        guest = Guest(self.fr, first=10)
        try:
            for _ in range(KEEP + EVERY):
                self.text()
        finally:
            guest.close()
        self.assertFalse(os.path.lexists(self.fr / "frostline-text-result-3.json"))
        self.assertFalse(os.path.lexists(self.fr / "frostline-text-cmd-4.started"))
        self.assertEqual(outside.read_text(), "host")
        self.assertTrue(Path(self._tmp.name).is_dir())

    def consumed(self, folder: Path, numbers: range) -> list[Path]:
        folder.mkdir(parents=True, exist_ok=True)
        paths = [
            folder / (name % k) for k in numbers for name in fl.MAILBOX_CONSUMED["text"]
        ]
        for path in paths:
            path.write_text("x")
        return paths

    def test_a_frames_folder_swapped_for_a_link_is_never_pruned_through(self) -> None:
        # SEC-2957 F1: the guest renames frames/ (or p/) away and puts a link to a host folder in its place between the read and
        # the prune. Removing by path would follow it (MEASURED: 30/30 host names gone); the prune opens the folder beneath the
        # guest root with no link followed, so nothing outside is touched.
        root = Path(self._tmp.name)
        for swapped in (self.fr, self.fr.parent):
            with self.subTest(swapped=swapped.name):
                ident = fl.mailbox_ident(self.fr)
                self.assertIsNotNone(ident)
                # the link at frames/ names a host folder of consumed names; the link at p/ names one holding such a frames/
                target = root / f"host-{swapped.name}"
                host = target if swapped == self.fr else target / "frames"
                outside = self.consumed(host, range(1, 11))
                moved = swapped.with_name(swapped.name + ".moved")
                os.rename(swapped, moved)
                swapped.symlink_to(target)
                try:
                    fl.prune_mailbox(self.fr, "text", 96, ident)
                    self.assertEqual([p for p in outside if not p.exists()], [])
                finally:
                    swapped.unlink()
                    os.rename(moved, swapped)

    def test_a_relaunchs_new_folder_is_not_pruned_with_the_old_number(self) -> None:
        # SEC-2957 F3: a relaunch between the read and the prune archives frames/ and makes a fresh one whose counters start at
        # 1. Command 96 of the old folder must not prune 1-31 of the new one (its newest results included).
        ident = fl.mailbox_ident(self.fr)
        os.rename(self.fr, self.fr.with_name("frames.g1"))
        fresh = self.consumed(self.fr, range(1, 6))
        fl.prune_mailbox(self.fr, "text", 96, ident)
        self.assertEqual([p for p in fresh if not p.exists()], [])
        fl.prune_mailbox(
            self.fr, "text", 96, fl.mailbox_ident(self.fr)
        )  # the same folder's own command does prune
        self.assertEqual([p for p in fresh if p.exists()], [])

    def test_a_relaunch_while_text_cmd_waits_never_prunes_the_new_folder(self) -> None:
        # SEC-2957-2 G1: the folder's identity is taken when command 96 is published. A relaunch while text_cmd waits archives
        # that folder and makes a fresh one, which answers 96; the prune after the read must leave the fresh folder alone (an
        # identity taken at prune time would match it and remove its 1-5).
        fl.counter_set(self.s, "text", 96)
        fresh: list[Path] = []

        def relaunch() -> None:
            command = self.fr / "frostline-text-cmd-96.txt"
            until = time.monotonic() + 10
            while not command.exists() and time.monotonic() < until:
                time.sleep(0.001)
            os.rename(self.fr, self.fr.with_name("frames.g1"))
            fresh.extend(self.consumed(self.fr, range(1, 6)))
            (self.fr / "frostline-text-result-96.json").write_text(
                '{"status":"ok","nodes":[]}'
            )

        t = threading.Thread(target=relaunch, daemon=True)
        t.start()
        self.text()
        t.join(5)
        self.assertEqual(len(fresh), 15)
        self.assertEqual([p for p in fresh if not p.exists()], [])

    def test_the_window_edge(self) -> None:
        # command 96 prunes up to 96 - 65 = 31 and keeps 32 (= 96 - 64) and above
        names = self.consumed(self.fr, range(1, 97))
        fl.prune_mailbox(self.fr, "text", 96, fl.mailbox_ident(self.fr))
        gone = {
            int(p.name.split("-")[-1].split(".")[0]) for p in names if not p.exists()
        }
        self.assertEqual(gone, set(range(1, 32)))


if __name__ == "__main__":
    unittest.main()
