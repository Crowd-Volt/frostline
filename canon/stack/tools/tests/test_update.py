"""L4-0180: `frostline update` -- sha refusal, device-up refusal, atomic switch and rollback.

Run: python3 -m unittest canon/stack/tools/tests/test_update.py

The kits and tarballs here are tiny throwaway fixtures (no Apple file, no runtime, no binary); every sha256 is
computed from those fixture bytes. The module is loaded directly (not through frostline.py) with a throwaway
FROSTLINE_HOME/STATE so the update helpers run without the iOS runtime or a live session.
"""

from _scratch import scratch_dir
import ast
import contextlib
import fcntl
import hashlib
import importlib.util
import io
import json
import os
import re
import signal
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
import unittest
import unittest.mock
from pathlib import Path

_HOME = tempfile.TemporaryDirectory()
_STATE = tempfile.TemporaryDirectory()
os.environ["FROSTLINE_HOME"] = _HOME.name
os.environ["FROSTLINE_STATE"] = _STATE.name
_spec = importlib.util.spec_from_file_location(
    "frostline_update", Path(__file__).resolve().parents[1] / "frostline_update.py"
)
FU = importlib.util.module_from_spec(_spec)
sys.dont_write_bytecode = True
_spec.loader.exec_module(FU)


def sha_file(p):
    h = hashlib.sha256()
    with open(p, "rb") as f:
        while b := f.read(1 << 20):
            h.update(b)
    return h.hexdigest()


def pin_dir(kit):
    """re-seal the fixture kit the same way repin.py / verify_pin hash it (KIT-FILES.json content_sha256)."""
    files = {}
    for p in sorted(Path(kit).rglob("*")):
        if not p.is_file():
            continue
        rel = str(p.relative_to(kit))
        if rel in ("stack/KIT-FILES.json", "stack/core.json", "KIT-MANIFEST.sha256"):
            continue
        files[rel] = sha_file(p)
    return hashlib.sha256(json.dumps(files, sort_keys=True).encode()).hexdigest()


def make_kit(version):
    d = (
        Path(scratch_dir()) / "kit"
    )  # under a unique parent so sibling kit dirs never collide across tests
    (d / "bin").mkdir(parents=True)
    (d / "stack/tools").mkdir(parents=True)
    (d / "bin/frostline").write_text("#!/bin/sh\nexit 0\n")
    (d / "stack/tools/frostline.py").write_text("# frostline\n")
    (d / "stack/tools/frostline_derive.py").write_text("# derive\n")
    core = {"version": version, "kit": {"recipe_content_sha256": "placeholder"}}
    (d / "stack/core.json").write_text(json.dumps(core))
    content = pin_dir(d)
    (d / "stack/KIT-FILES.json").write_text(
        json.dumps(
            {
                "kind": "frostline-kit-files",
                "version": version,
                "content_sha256": content,
            }
        )
    )
    core["kit"]["recipe_content_sha256"] = content
    (d / "stack/core.json").write_text(json.dumps(core))
    return d, content


def tar_up(kit, dest):
    with tarfile.open(dest, "w") as t:
        for p in sorted(Path(kit).rglob("*")):
            rel = str(p.relative_to(kit))
            if p.is_file() and rel not in ("stack/KIT-FILES.json", "stack/core.json"):
                continue
            t.add(str(p), arcname="./" + rel, recursive=False)
    return dest


def make_cfg(kit):
    return FU.FC.Config(True, str(kit), _STATE.name + "/state", _STATE.name + "/cache")


class ShaRefusal(unittest.TestCase):
    def test_url_requires_sha256(self):
        work = Path(scratch_dir(self.addCleanup))
        with self.assertRaises(FU.UpdateError) as e:
            FU.fetch_tarball("https://example.invalid/kit.tar", None, work)
        self.assertIn("--sha256", str(e.exception))

    def test_path_mismatch_is_refused(self) -> None:
        work = Path(scratch_dir(self.addCleanup))
        p = Path(scratch_dir(self.addCleanup)) / "kit.tar"
        p.write_bytes(b"not a real kit")
        with self.assertRaises(FU.UpdateError) as e:
            FU.fetch_tarball(str(p), "f" * 64, work)
        self.assertIn("sha256", str(e.exception))

    def test_path_match_returns_a_private_copy_in_work(self) -> None:
        work = Path(scratch_dir(self.addCleanup))
        p = Path(scratch_dir(self.addCleanup)) / "kit.tar"
        p.write_bytes(b"not a real kit")
        got, sha = FU.fetch_tarball(str(p), sha_file(p), work)
        self.assertEqual(sha, sha_file(p))
        self.assertEqual(got.parent, work)
        self.assertEqual(os.stat(got).st_mode & 0o777, 0o600)
        p.write_bytes(
            b"something else"
        )  # what the caller named changes after the check: the copy does not
        self.assertEqual(got.read_bytes(), b"not a real kit")

    def test_a_link_or_a_folder_is_no_kit(self) -> None:
        work = Path(scratch_dir(self.addCleanup))
        d = Path(scratch_dir(self.addCleanup))
        (d / "real.tar").write_bytes(b"kit")
        (d / "link.tar").symlink_to(d / "real.tar")
        for p in (d / "link.tar", d):
            with self.assertRaises(FU.UpdateError) as e:
                FU.fetch_tarball(str(p), None, work)
            self.assertIn("no kit tarball", str(e.exception))
        self.assertEqual(list(work.iterdir()), [])

    def test_a_kit_others_can_change_needs_its_hash(self) -> None:
        work = Path(scratch_dir(self.addCleanup))
        d = Path(scratch_dir(self.addCleanup))
        p = d / "kit.tar"
        p.write_bytes(b"kit")
        os.chmod(p, 0o644)
        for loose, why in (
            (d, f"{d} can be written by every account"),
            (p, f"{p} can be written by every account"),
        ):
            os.chmod(loose, 0o777 if loose == d else 0o666)
            with self.assertRaises(FU.UpdateError) as e:
                FU.fetch_tarball(str(p), None, work)
            self.assertIn(why, str(e.exception))
            self.assertIn("--sha256", str(e.exception))
            self.assertEqual(list(work.iterdir()), [])
            os.chmod(loose, 0o700 if loose == d else 0o644)
        os.chmod(
            d, 0o777
        )  # a hash from SHA256SUMS pins the bytes: the copy is what is checked and read
        self.assertEqual(
            FU.fetch_tarball(str(p), sha_file(p), work)[0].read_bytes(), b"kit"
        )


INSTALL_SH = (Path(__file__).resolve().parents[2] / "kit" / "install.sh").read_text()


class OthersCanWriteParity(unittest.TestCase):
    """frostline_update.others_can_write and install.sh's OTHERS_CAN_WRITE_PY give one answer."""

    def shell_answer(self, path: str, uid: int) -> str:
        i = INSTALL_SH.index("OTHERS_CAN_WRITE_PY='") + len("OTHERS_CAN_WRITE_PY='")
        code = INSTALL_SH[i : INSTALL_SH.index("\n'\n", i)]
        r = subprocess.run(
            ["python3", "-I", "-c", code, path, str(uid)],
            capture_output=True,
            text=True,
            timeout=60,
        )
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout.strip()

    def test_same_answer_for_each_case(self) -> None:
        d = Path(scratch_dir(self.addCleanup))
        os.chmod(d, 0o700)
        (d / "own.tar").write_bytes(b"kit")
        os.chmod(d / "own.tar", 0o644)
        (d / "loose.tar").write_bytes(b"kit")
        os.chmod(d / "loose.tar", 0o666)
        (d / "link.tar").symlink_to(d / "own.tar")
        (d / "sticky").mkdir(mode=0o700)
        os.chmod(d / "sticky", 0o1777)
        (d / "sticky" / "kit.tar").write_bytes(b"kit")
        os.chmod(d / "sticky" / "kit.tar", 0o644)
        (d / "open").mkdir(mode=0o700)
        os.chmod(d / "open", 0o777)
        (d / "open" / "kit.tar").write_bytes(b"kit")
        me, other = os.getuid(), os.getuid() + 4242
        cases = {
            ("own.tar", me): "",
            (
                "link.tar",
                me,
            ): "",  # a link's own 0777 mode is not a way in: only its owner counts
            ("sticky/kit.tar", me): "",
            ("loose.tar", me): f"{d}/loose.tar can be written by every account",
            ("open/kit.tar", me): f"{d}/open can be written by every account",
            ("link.tar", other): f"{d}/link.tar belongs to ",
        }
        for (rel, uid), want in cases.items():
            got = FU.others_can_write(f"{d}/{rel}", uid)
            self.assertEqual(got, self.shell_answer(f"{d}/{rel}", uid), (rel, uid))
            self.assertTrue(
                got.startswith(want) if want else got == "", (rel, uid, got)
            )


def fake_front(
    test: unittest.TestCase, rows: list[dict[str, str | bool]]
) -> list[list[str]]:
    """the installed front as the updater asks it (`device list`, `--device D down --session S --only-unclaimed`): never the real
    one. Each call must parse with the product's own parser: a flag the CLI does not have fails here, as it would on a box"""
    calls: list[list[str]] = []
    import frostline_core

    def answer(
        _home: object, args: list[str], _interactive: bool, capture: bool = True
    ) -> dict[str, object]:
        with unittest.mock.patch("sys.stderr"):
            try:
                verb = list(
                    args[2:] if args[:1] == ["--device"] else args
                )  # --device is the front's, taken before the verb
                frostline_core.parser().parse_args(verb)
            except SystemExit:
                test.fail(f"the CLI refuses {args}")
        calls.append(list(args))
        return (
            {"ok": True, "devices": rows}
            if args[:2] == ["device", "list"]
            else {"ok": True}
        )

    patch = unittest.mock.patch.object(FU, "_as_account", answer)
    patch.start()
    test.addCleanup(patch.stop)
    return calls


class RollbackRefusal(unittest.TestCase):
    """root ruling 2 (11-28): no rollback below the session store kit while a session is live"""

    def setUp(self) -> None:
        fake_front(self, [])

    MESSAGE = "A rollback below this kit needs every session down first: run `frostline down --all`, then roll back."

    def test_a_live_supervisor_refuses_with_the_rulings_words(self) -> None:
        import subprocess
        import sys

        kit, _ = make_kit("4.32")
        cfg = make_cfg(kit)
        root = FU.kits_root(cfg)
        root.mkdir(parents=True, exist_ok=True)
        (root / "prev").symlink_to("old")
        script = Path(kit).parent / "frostline.py"
        script.write_text("import time\ntime.sleep(30)\n")
        supervisor = subprocess.Popen(
            [sys.executable, str(script), "_supervise", "sid-1"]
        )
        self.addCleanup(supervisor.wait)
        self.addCleanup(supervisor.kill)
        deadline = time.monotonic() + 5
        while supervisor.pid not in FU.current_piece() and time.monotonic() < deadline:
            time.sleep(0.02)
        args = FU.argparse.Namespace(
            no_derive=True,
            force_derive=False,
            xctest_platform=None,
            verbose=False,
            quiet=False,
        )
        with self.assertRaises(FU.UpdateError) as refused:
            FU.cmd_rollback(args, cfg)
        self.assertEqual(str(refused.exception), self.MESSAGE)
        self.assertEqual(os.readlink(root / "prev"), "old")  # nothing was switched


class DeviceUpRefusal(unittest.TestCase):
    def setUp(self):
        self.kit, _ = make_kit("4.32")
        self.root = Path(self.kit).parent / ".kits"
        self.calls = fake_front(self, [])

    def test_a_free_standby_is_stopped_and_does_not_refuse(self) -> None:
        """root 12-13: a free warm-pool standby is nobody's device; a claimed one (`ready`) is not stopped"""
        rows = [
            {"device": "a-2", "state": "standby", "internal": False, "session": "s-2"},
            {"device": "a-3", "state": "ready", "internal": False, "session": "s-3"},
        ]
        calls = fake_front(self, rows)
        down = ["--device", "a-2", "down", "--session", "s-2", "--only-unclaimed"]
        patch = unittest.mock.patch.object(
            FU, "current_piece", lambda fed=None: [] if down in calls else [4242]
        )
        patch.start()
        self.addCleanup(patch.stop)
        cfg = make_cfg(self.kit)
        Path(cfg.state).mkdir(parents=True, exist_ok=True)
        with self.assertRaises(FU.UpdateError) as e:  # the missing tarball is next
            FU.cmd_update(self._args(), cfg)
        self.assertNotIn("device is up", str(e.exception))
        self.assertEqual(calls, [["device", "list"], down])

    def _args(self):
        return FU.argparse.Namespace(
            src=str(self.kit / "missing.tar"),
            sha256=None,
            no_derive=True,
            force_derive=False,
            xctest_platform=None,
            only_tarball=False,
            verbose=False,
            quiet=False,
        )

    def test_device_process_refuses_before_touching_the_tarball(self):
        cfg = make_cfg(self.kit)
        orig = FU.current_piece
        FU.current_piece = lambda fed=None: [
            4242
        ]  # a darlingserver left behind by a killed parent
        try:
            with self.assertRaises(FU.UpdateError) as e:
                FU.cmd_update(self._args(), cfg)
            self.assertIn("device is up", str(e.exception))
            self.assertIn("down", str(e.exception))
        finally:
            FU.current_piece = orig

    def test_switches_when_no_device_is_up(self):
        cfg = make_cfg(self.kit)
        sdir = Path(cfg.state) / "frostline-agent"
        sdir.mkdir(parents=True)
        orig = FU.current_piece
        FU.current_piece = lambda fed=None: []
        try:
            with self.assertRaises(FU.UpdateError) as e:
                FU.cmd_update(
                    self._args(), cfg
                )  # the source tarball does not exist -> this is the *next* refusal
            self.assertNotIn("device is up", str(e.exception))
        finally:
            FU.current_piece = orig


class KilledCopies(unittest.TestCase):
    def test_only_a_killed_updates_copy_goes(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            made = {}
            for name in (
                "killed01",
                "young001",
                "running1",
                "linked01",
                "too-long-a-name",
            ):
                made[name] = Path(folder, "frostline-update-" + name)
                if name == "linked01":
                    Path(folder, "elsewhere").mkdir()
                    made[name].symlink_to(Path(folder, "elsewhere"))
                else:
                    made[name].mkdir()
                    (made[name] / "kit.tar").write_bytes(b"x")
                if name != "young001":
                    os.utime(made[name], (1, 1))
            running = os.open(made["running1"], os.O_RDONLY)
            self.addCleanup(os.close, running)
            fcntl.flock(running, fcntl.LOCK_SH)
            with unittest.mock.patch.object(FU.os, "geteuid", lambda: os.getuid() + 1):
                FU.killed_copies_go(folder)
            self.assertTrue(made["killed01"].is_dir())  # another account's
            FU.killed_copies_go(folder)
            left = [name for name, path in made.items() if path.exists()]
            self.assertEqual(
                left, ["young001", "running1", "linked01", "too-long-a-name"]
            )


class AtomicSwitch(unittest.TestCase):
    def test_first_switch_points_prev_at_the_old_home(self):
        kit, _ = make_kit("4.30")
        cfg = make_cfg(kit)
        root = FU.kits_root(cfg)
        new = Path(kit).parent / ("new-%s" % "a" * 10)
        new.mkdir()
        old_cur, old_prev = FU.switch_pointer(cfg, new, root)
        self.assertEqual(
            old_cur, str(kit)
        )  # rollback can reach the sealed kit we came from
        self.assertIsNone(old_prev)
        self.assertEqual(os.readlink(root / "current"), str(new))
        self.assertEqual(os.readlink(root / "prev"), str(kit))

    def test_second_switch_rotates_prev_and_prev2(self):
        kit, _ = make_kit("4.30")
        cfg = make_cfg(kit)
        root = FU.kits_root(cfg)
        new1 = Path(kit).parent / ("new-%s" % "a" * 10)
        new2 = Path(kit).parent / ("new-%s" % "b" * 10)
        new1.mkdir()
        new2.mkdir()
        FU.switch_pointer(cfg, new1, root)
        old_cur, old_prev = FU.switch_pointer(cfg, new2, root)
        self.assertEqual(os.readlink(root / "current"), str(new2))
        self.assertEqual(os.readlink(root / "prev"), str(new1))
        self.assertEqual(os.readlink(root / "prev2"), str(kit))
        self.assertEqual(old_cur, str(new1))
        self.assertEqual(old_prev, str(kit))


class Rollback(unittest.TestCase):
    def test_rollback_restores_prev(self):
        kit, _ = make_kit("4.30")
        cfg = make_cfg(kit)
        root = FU.kits_root(cfg)
        a = Path(kit).parent / ("a-%s" % "1" * 10)
        b = Path(kit).parent / ("b-%s" % "2" * 10)
        a.mkdir()
        b.mkdir()
        FU.switch_pointer(cfg, a, root)
        FU.switch_pointer(cfg, b, root)
        orig = FU.current_piece
        FU.current_piece = lambda fed=None: []
        try:
            res = FU.cmd_rollback(
                FU.argparse.Namespace(
                    src=None,
                    no_derive=True,
                    force_derive=False,
                    xctest_platform=None,
                    sha256=None,
                    rollback=True,
                    list=False,
                    only_tarball=False,
                    verbose=False,
                    quiet=False,
                ),
                cfg,
            )
        finally:
            FU.current_piece = orig
        self.assertEqual(os.readlink(root / "current"), str(a))
        self.assertTrue(res["ok"])

    def test_rollback_with_no_prev_refuses(self):
        kit, _ = make_kit("4.30")
        cfg = make_cfg(kit)
        root = FU.kits_root(cfg)
        root.mkdir(parents=True, exist_ok=True)
        with self.assertRaises(FU.UpdateError) as e:
            FU.cmd_rollback(
                FU.argparse.Namespace(
                    src=None,
                    no_derive=True,
                    force_derive=False,
                    xctest_platform=None,
                    sha256=None,
                    rollback=True,
                    list=False,
                    only_tarball=False,
                    verbose=False,
                    quiet=False,
                ),
                cfg,
            )
        self.assertIn("nothing to roll back", str(e.exception))


class KitsRoot(unittest.TestCase):
    def test_finds_the_kits_dir_even_from_the_current_symlink(self):
        kit, _ = make_kit("4.30")
        cfg = make_cfg(kit)
        root = FU.kits_root(cfg)
        new = root / (
            "new-%s" % "a" * 10
        )  # as cmd_update does: the new kit lands *inside* the kits dir
        new.mkdir(parents=True)
        FU.switch_pointer(cfg, new, root)
        # the operator now runs `<current>/bin/frostline update --rollback`: home is the symlink, kits_root must still resolve
        cfg2 = FU.FC.Config(True, str(root / "current"), cfg.state, cfg.cache)
        self.assertEqual(FU.kits_root(cfg2), root)
        self.assertTrue((FU.kits_root(cfg2) / "prev").is_symlink())


class PinVerify(unittest.TestCase):
    def test_verify_pin_accepts_a_sealed_kit_and_rejects_tampering(self):
        kit, content = make_kit("4.31")
        self.assertEqual(FU.verify_pin(kit)["content_sha256"], content)
        # tamper with one file: the sealed manifest no longer matches
        (kit / "stack/tools/frostline.py").write_text("# changed\n")
        with self.assertRaises(FU.UpdateError) as e:
            FU.verify_pin(kit)
        self.assertIn("not sealed", str(e.exception))

    def test_verify_pin_leaves_out_what_the_builder_writes_after_the_seal(self) -> None:
        """a released kit was refused as "not sealed": the builder's list had a file more than this one"""
        source = Path(__file__).resolve().parents[2] / "kit/kit_variant.py"
        left_out = next(
            ast.literal_eval(node.value)
            for node in ast.parse(source.read_text()).body
            if isinstance(node, ast.Assign)
            and getattr(node.targets[0], "id", "") == "PIN_FILES"
        )
        kit, content = make_kit("4.31")
        for rel in left_out:
            if not (kit / rel).exists():
                (kit / rel).write_text("{}")
        self.assertEqual(FU.verify_pin(kit)["content_sha256"], content)


if __name__ == "__main__":
    unittest.main()


class StandbyStopArgv(unittest.TestCase):
    """root 12-13 (#2863 shipped `down --unclaimed`, a flag the CLI never had: its tests mocked the call). Every place the product
    or labctl writes a standby's `down` is read here and its flags checked against the real `down` parser; `--only-unclaimed`
    alone would stop a real device (it refuses a claimed standby only), so it never goes without `--session`."""

    def test_every_standby_down_uses_flags_the_cli_has(self) -> None:
        import re

        import frostline_core

        sub = next(
            a
            for a in frostline_core.parser()._actions
            if a.__class__.__name__ == "_SubParsersAction"
        )
        known = set(sub.choices["down"]._option_string_actions)
        canon = Path(__file__).resolve().parents[3]
        sources = [
            canon / "stack/tools/frostline_update.py",
            canon / "stack/kit/install.sh",
        ] + sorted(
            p
            for p in (canon / "valtools/labctl").glob("*.go")
            if not p.name.endswith("_test.go")
        )
        seen = 0
        for src in sources:
            for n, line in enumerate(src.read_text().splitlines(), 1):
                if "unclaimed" not in line or not re.search(
                    r"""['"\s]down['"\s]""", line
                ):
                    continue
                seen += 1
                flags = set(re.findall(r"(?<![\w-])--[a-z][a-z-]*", line)) - {
                    "--device"
                }
                self.assertLessEqual(
                    flags,
                    known,
                    f"{src.name}:{n} sends a flag `down` does not have: {line.strip()}",
                )
                if "--only-unclaimed" in flags:
                    self.assertIn(
                        "--session",
                        flags,
                        f"{src.name}:{n}: --only-unclaimed without --session stops a real device",
                    )
        # labctl is lab tooling: the public tree has the updater's and the installer's downs only
        labctl = (canon / "valtools/labctl").is_dir()
        self.assertGreaterEqual(
            seen,
            2 + labctl,
            "the updater's, the installer's%s standby downs were not found"
            % (" and labctl's" if labctl else ""),
        )


class InstalledRouteDevicesUp(unittest.TestCase):
    """root 12-14 (lab 9, 4.38.38): `update --from` runs the TARGET kit's installer, and a rollback lands on an older kit: one
    with no devices-up guard (or one that reads only its caller's devices) replaced the kit under three parked devices and left
    the core dead. The ACTIVE kit's installer checks every account first, as root (`--devices-check`: free standbys ended, exit 3
    with the devices still up named); nothing is handed off while a device is up. The target here has no guard at all."""

    UP = (
        "2 devices are up (device/session a-3/s-3, m2:b-1/s-9): as each of me, m2 run frostline down --all, "
        "then this installer again (the core was not touched)"
    )

    def setUp(self) -> None:
        top = Path(scratch_dir(self.addCleanup))
        self.top = top
        kits = top / "frostline-kits"
        self.active, prev = self.kit(kits / "b-2", "b"), self.kit(kits / "a-1", "a")
        self.home = top / "frostline"
        self.home.symlink_to(self.active)
        (kits / "prev").symlink_to(prev)
        sudo = (
            top / "sudo"
        )  # the real sudo is never called: this one drops -n and runs the command as the test
        sudo.write_text('#!/bin/sh\n[ "$1" = -n ] && shift\nexec "$@"\n')
        sudo.chmod(0o755)
        self.handed: list[list[str]] = []
        for name, fake in (
            ("SUDO", str(sudo)),
            ("_account", lambda: "me"),
            ("_root", lambda argv, *_: self.handed.append(argv) or 0),
            ("_warm_installed", lambda *_a: None),
            ("stop_free_standbys", lambda: None),  # the installed front is never asked
        ):
            patch = unittest.mock.patch.object(FU, name, fake)
            patch.start()
            self.addCleanup(patch.stop)

    def kit(self, d: Path, tag: str) -> Path:
        (d / "stack").mkdir(parents=True)
        (d / "stack/KIT-FILES.json").write_text(
            json.dumps({"release": "canon " + tag, "content_sha256": tag * 64})
        )
        (d / "install").mkdir()
        return d

    def answer(self, rc: int, said: str = "") -> Path:
        """the active kit's installer: logs its arguments, and answers --devices-check with RC and SAID on stderr"""
        log = self.top / "check.log"
        (self.active / "install/install.sh").write_text(
            f'printf "%s\\n" "$*" >> {log}\n'
            f'case " $* " in *" --devices-check "*) printf "%s\\n" "noise" {json.dumps(said)} >&2; exit {rc} ;; esac\n'
        )
        return log

    def guardless_target(self) -> str:
        """a sealed kit whose installer keeps the previous kit and has no devices-up guard (4.38.37 and older)"""
        src = Path(scratch_dir(self.addCleanup)) / "kit"
        for rel in (
            "bin/frostline",
            "stack/tools/frostline.py",
            "stack/tools/frostline_derive.py",
        ):
            (src / rel).parent.mkdir(parents=True, exist_ok=True)
            (src / rel).write_text("#\n")
        (src / "stack/KIT-FILES.json").write_text(
            json.dumps({"version": "4.12.0", "content_sha256": "c" * 64})
        )
        (src / "stack/core.json").write_text(json.dumps({"version": "4.12.0"}))
        (src / "install").mkdir()
        (src / "install/install.sh").write_text(
            '#!/bin/bash\ncase "$1" in --keep-prev) KEEP_PREV=1 ;; esac\n'
        )
        dest = self.top / "target.tar"
        with tarfile.open(dest, "w") as t:
            for p in sorted(src.rglob("*")):
                t.add(str(p), arcname="./" + str(p.relative_to(src)), recursive=False)
        return str(dest)

    def update(self, **kw: object) -> dict[str, object]:
        base: dict[str, object] = dict(
            list=False,
            rollback=False,
            src=None,
            sha256=None,
            no_warm=False,
            lab_validation=False,
        )
        base.update(kw)
        return FU.installed_update(FU.argparse.Namespace(**base), self.home)

    def release(self, version: str, have: str | None) -> None:
        """a release VERSION on disk, signed by a key of the test, for the get.sh of the active kit, which is release HAVE (None: none)"""
        key, rel, bin_ = self.top / "key.pem", self.top / "rel", self.top / "bin"
        for folder in (rel, bin_):
            folder.mkdir(exist_ok=True)
        openssl = ["openssl", "genpkey", "-algorithm", "EC", "-pkeyopt"]
        subprocess.run(
            [*openssl, "ec_paramgen_curve:P-256", "-out", str(key)],
            check=True,
            capture_output=True,
        )
        pub = subprocess.run(
            ["openssl", "pkey", "-in", str(key), "-pubout"],
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()
        get = (Path(__file__).resolve().parents[4] / "get.sh").read_text()
        (self.active / FU.GET).write_text(
            re.sub(
                r"^RELEASE_KEY='[^']*'$",
                f"RELEASE_KEY='{pub}'",
                get,
                count=1,
                flags=re.M,
            )
        )
        kit = Path(self.guardless_target()).read_bytes()
        self.kit_sha = hashlib.sha256(kit).hexdigest()
        (rel / f"frostline-kit-canon{version}.tar").write_bytes(kit)
        (rel / "SHA256SUMS").write_text(
            f"{'0' * 64}  install-canon{version}.sh\n{self.kit_sha}  frostline-kit-canon{version}.tar\n"
        )
        sign = ["openssl", "dgst", "-sha256", "-sign", str(key), "-out"]
        subprocess.run(
            [*sign, str(rel / "SHA256SUMS.sig"), str(rel / "SHA256SUMS")],
            check=True,
            capture_output=True,
        )
        for name, body in (
            ("uname", '[ "$1" = -m ] && echo aarch64 || echo Linux'),
            ("sudo", "exit 9"),
            ("frostline", f'echo \'{{"version": "{have}"}}\''),
        ):
            (bin_ / name).write_text(f"#!/bin/sh\n{body}\n")
            (bin_ / name).chmod(0o755)
        (self.active / "stack/KIT-FILES.json").write_text(
            json.dumps({"release": have and "canon" + have, "content_sha256": "b" * 64})
        )
        self.enterContext(
            unittest.mock.patch.dict(
                os.environ,
                PATH=f"{bin_}:{os.environ['PATH']}",
                FROSTLINE_RELEASE_URL=rel.as_uri(),
            )
        )

    def said(self, **kw: object) -> tuple[object, str]:
        said = io.StringIO()
        with contextlib.redirect_stderr(said):
            try:
                return self.update(**kw), said.getvalue()
            except FU.UpdateError as e:
                return e, said.getvalue()

    def bare(self, version: str, have: str | None) -> tuple[object, str]:
        self.release(version, have)
        return self.said(yes=True)

    def test_update_alone_installs_the_newest_release(self) -> None:
        log = self.answer(0)
        out, said = self.bare("4.38.50", "4.38.49")
        assert isinstance(out, dict), out
        self.assertTrue(out["ok"])
        self.assertRegex(
            said,
            r"^frostline update: a release, kit 4\.38\.50 \(this box has 4\.38\.49, \d+ MB to download\)\n",
        )
        self.assertEqual(len(self.handed), 1)
        self.assertEqual(self.handed[0][:3], ["sh", "-c", FU.PINNED_RUN])
        self.assertIn(self.kit_sha, self.handed[0])
        self.assertEqual(
            len(log.read_text().splitlines()), 2
        )  # before, and after the download

    def test_update_alone_finishes_an_install_that_stopped_after_its_switch(
        self,
    ) -> None:
        """12-23: the kit was switched, then the installer stopped; the same command said "already on the newest release" and left it so"""
        log = self.answer(0)
        self.release("4.38.50", "4.38.50")
        kits = Path(str(self.home) + "-kits")
        active, before = os.path.realpath(self.home), os.path.realpath(kits / "prev")
        mark = {
            "from": os.path.basename(before),
            "to": os.path.basename(active),
            "by": os.path.basename(active),
            "runs": str(kits / "gone"),
        }

        def cut(**changed: str) -> None:
            (kits / FU.UNFINISHED).write_text(json.dumps(mark | changed))

        cut()
        # it stops every account's phones, so it is asked as a newer release is
        out, _ = self.said()
        self.assertIsInstance(out, FU.UpdateError)
        self.assertRegex(str(out), "^the last install of .* did not finish")
        self.assertIn("a person decides this", str(out))
        self.assertEqual((self.handed, log.exists()), ([], False))
        out, said = self.said(yes=True)
        assert isinstance(out, dict), out
        self.assertIn("did not finish", said)
        self.assertNotIn("Downloading", said)
        self.assertTrue(FU.words(out)[0].startswith("Finished the last install of "))
        folder = ["bash", f"{active}/install/install.sh", "--yes", "--kit", active]
        self.assertEqual(self.handed[0][:5], folder)
        self.assertIn("--keep-prev", self.handed[0])
        self.assertEqual(len(log.read_text().splitlines()), 1)  # the devices-up check
        self.assertNotIn("--no-prewarm", self.handed[0])
        self.said(yes=True, no_warm=True)
        self.assertIn("--no-prewarm", self.handed[1])
        # one that fails says so, and never that all is well
        with unittest.mock.patch.object(FU, "_root", lambda *_: 1):
            out, _ = self.said(yes=True)
        self.assertIn("the kit installer failed", str(out))
        # at work, of other kits, or none: the kit is the newest, and nothing is changed
        self.handed.clear()
        for change in ({"runs": str(kits)}, {"from": "x", "to": "y"}, None):
            (kits / FU.UNFINISHED).unlink()
            if change:
                cut(**change)
            out, _ = self.said(yes=True)
            assert isinstance(out, dict), out
            self.assertTrue(out["unchanged"], change)
            (kits / FU.UNFINISHED).touch()
        self.assertEqual(self.handed, [])

    def test_update_alone_changes_nothing_off_a_terminal_without_yes(self) -> None:
        """many of our answers name `frostline update` as the next step, and an agent that follows one moves the machine for everybody"""
        log = self.answer(0)
        self.release("4.38.50", "4.38.49")
        out, said = self.said()
        assert isinstance(out, FU.UpdateError), out
        self.assertRegex(
            str(out),
            r"^there is a release, kit 4\.38\.50 \(this box has 4\.38\.49, \d+ MB to download\)\. It changes the kit of the whole machine, "
            r"for every account on it, and every device has to be down\. Nothing was changed: a person decides this$",
        )
        # an agent runs the `next` it is given: this answer has none
        self.assertEqual(
            out.step(),
            {
                "hint": "ask the person whose machine this is; after their yes, give the same command with --yes"
            },
        )
        self.assertEqual((said, self.handed, log.exists()), ("", [], False))
        self.release("4.38.49", "4.38.49")  # nothing to decide
        out, _ = self.said()
        assert isinstance(out, dict), out
        self.assertTrue(out["unchanged"])

    def test_a_download_that_is_ended_leaves_nothing_and_ends(self) -> None:
        """an agent's time limit sends SIGTERM to `frostline update` alone: the folder stayed, and curl went on into it. A terminal that
        closes sends SIGHUP, which get.sh no longer hears by itself; under nohup nothing ends."""
        self.answer(0)
        self.release("4.38.50", "4.38.49")
        curl, began = self.top / "bin/curl", self.top / "began"
        curl.write_text(
            '#!/bin/bash\nfor a in "$@"; do case $a in *.tar.part) echo "$$ $FROSTLINE_DIR" > '
            f'"{began}.new"; mv "{began}.new" "{began}"; exec sleep 100;; esac; done\n'
            'exec /usr/bin/curl "$@"\n'
        )
        curl.chmod(0o755)
        code = (
            f"import sys; sys.path.insert(0, {str(Path(__file__).resolve().parents[1])!r}); import argparse, frostline_update as U\n"
            f"U.SUDO = 'false'; U._account = lambda: 'me'\n"
            f"U.refuse_devices_up = lambda *_: None\n"
            f"U.installed_update(argparse.Namespace(list=False, rollback=False, src=None, sha256=None, yes=True), {str(self.home)!r})"
        )
        nohup = "import signal; signal.signal(signal.SIGHUP, signal.SIG_IGN); "
        for sent, first in (
            (signal.SIGTERM, ""),
            (signal.SIGINT, ""),
            (signal.SIGHUP, ""),
            (signal.SIGTERM, nohup),
        ):
            began.unlink(missing_ok=True)
            child = subprocess.Popen(
                [sys.executable, "-B", "-c", first + code],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            limit = time.monotonic() + 30
            while not began.exists() and time.monotonic() < limit:
                time.sleep(0.02)
            pid, work = began.read_text().split()
            self.assertTrue(Path(work).is_dir())
            if first:
                child.send_signal(signal.SIGHUP)
                time.sleep(0.5)
                self.assertIsNone(child.poll(), "ended under nohup")
            child.send_signal(sent)
            self.assertNotEqual(child.wait(20), 0)
            self.assertFalse(Path(work).exists(), work)
            self.assertFalse(Path("/proc", pid).exists(), "curl goes on")
        # after the download these signals are what they were: an installer that runs is not left alone by them
        signals = (signal.SIGTERM, signal.SIGHUP)
        before = [signal.getsignal(s) for s in signals]
        with FU.ended_like_ctrl_c():
            self.assertNotEqual([signal.getsignal(s) for s in signals], before)
        self.assertEqual([signal.getsignal(s) for s in signals], before)

    def test_update_alone_asks_once_at_a_terminal(self) -> None:
        self.answer(0)
        self.release("4.38.50", "4.38.49")

        class Terminal(io.StringIO):
            def isatty(self) -> bool:
                return True

        for typed, goes in (("\n", 0), ("no\n", 0), ("", 0), ("y\n", 1)):
            screen = Terminal()
            with (
                unittest.mock.patch.object(sys, "stdin", Terminal(typed)),
                contextlib.redirect_stderr(screen),
                contextlib.suppress(FU.UpdateError),
            ):
                self.update()
            self.assertEqual(screen.getvalue().count("Go ahead? [y/N]"), 1)
            self.assertIn("this box has 4.38.49", screen.getvalue())
            self.assertIn("every device has to be down", screen.getvalue())
            self.assertEqual(len(self.handed), goes, repr(typed))
        self.handed.clear()
        # Ctrl-C at the question is an answer too, and no fault of ours
        stopped, screen = unittest.mock.Mock(wraps=Terminal()), Terminal()
        stopped.readline.side_effect = KeyboardInterrupt
        with (
            unittest.mock.patch.object(FU, "installed_home", lambda: self.home),
            unittest.mock.patch.object(sys, "stdin", stopped),
            contextlib.redirect_stderr(screen),
        ):
            self.assertEqual(FU.main(["update"]), 130)
        self.assertTrue(screen.getvalue().endswith("\nfrostline update: stopped\n"))
        # nobody sees a question that goes into a file
        with (
            unittest.mock.patch.object(sys, "stdin", Terminal("y\n")),
            contextlib.redirect_stderr(io.StringIO()) as unseen,
            self.assertRaisesRegex(FU.UpdateError, "a person decides this"),
        ):
            self.update()
        self.assertEqual((unseen.getvalue(), self.handed), ("", []))

    def test_the_release_that_was_looked_at_is_the_one_fetched_and_only_into_the_work_folder(
        self,
    ) -> None:
        self.answer(0)
        self.release("4.38.50", "4.38.49")
        asked: list[tuple[str, dict[str, str]]] = []
        kit = self.guardless_target()

        def get_sh(_home: object, option: str, env: dict[str, str]) -> list[str]:
            asked.append((option, env))
            return (
                ["release", "4.38.50", "v0.3.1", "1000000"]
                if option == "--look"
                else ["kit", self.kit_sha, kit]
            )

        with unittest.mock.patch.object(FU, "_get_sh", get_sh):
            _, said = self.said(yes=True)
        self.assertIn("release v0.3.1, kit 4.38.50", said)
        (look, first), (fetch, second) = asked
        work = first["FROSTLINE_DIR"]
        self.assertTrue(work.startswith("/var/tmp/frostline-update-"), work)
        self.assertEqual((look, first), ("--look", {"FROSTLINE_DIR": work}))
        self.assertEqual(
            (fetch, second),
            ("--fetch", {"FROSTLINE_DIR": work, "FROSTLINE_VERSION": "v0.3.1"}),
        )
        # and with the real get.sh nothing appears in the home folder
        home = self.top / "somebody"
        home.mkdir()
        with unittest.mock.patch.dict(os.environ, HOME=str(home)):
            self.said(yes=True)
        self.assertEqual(len(self.handed), 2)
        self.assertEqual(list(home.iterdir()), [])

    def test_an_empty_kit_name_is_no_wish_for_the_newest_release(self) -> None:
        self.answer(0)
        self.release("4.38.50", "4.38.49")
        for kw, why in (
            ({"src": ""}, "names no kit"),
            ({"src": "", "sha256": ""}, "names no kit"),
            ({"sha256": ""}, "the kit that --from names"),
            ({"src": "", "rollback": True}, "mutually exclusive"),
        ):
            out, _ = self.said(yes=True, **kw)
            self.assertIsInstance(out, FU.UpdateError)
            self.assertIn(why, str(out))
        self.assertEqual(self.handed, [])

    def test_update_alone_on_the_newest_release_does_nothing(self) -> None:
        log = self.answer(0)
        out, said = self.bare("4.38.49", "4.38.49")
        assert isinstance(out, dict), out
        self.assertEqual((said, self.handed, log.exists()), ("", [], False))
        self.assertEqual(
            FU.words(out),
            [
                "Already on canon 4.38.49 (kit bbbbbbbbbbbb, format ?), the newest release; nothing changed."
            ],
        )

    def test_update_alone_never_goes_back_and_leaves_a_kit_of_your_own(self) -> None:
        """a kit newer than the newest release (one that is not out yet) and one that is no release: nobody typed that they should go"""
        log = self.answer(0)
        for have, why in (
            ("4.38.51", "the active kit (4.38.51) is newer than the newest release"),
            ("4.38.100", "is newer than the newest release (4.38.50)"),
            (None, "the active kit is not a release"),
        ):
            out, said = self.bare("4.38.50", have)
            assert isinstance(out, FU.UpdateError), out
            self.assertIn(why, str(out))
            self.assertNotIn("rollback", str(out.next))  # agents follow it
            self.assertEqual(said, "")  # no download began
        self.assertEqual((self.handed, log.exists()), ([], False))
        # and were the first question answered wrongly: get.sh asks the installed frostline itself before it fetches
        self.release("4.38.50", "4.38.51")
        with (
            unittest.mock.patch.object(FU, "kit_release", lambda _: "canon 4.38.49"),
            self.assertRaisesRegex(FU.UpdateError, r"\(4\.38\.51\) is newer than"),
        ):
            self.update(yes=True)
        self.assertEqual(self.handed, [])

    def test_update_alone_downloads_nothing_while_a_device_is_up(self) -> None:
        self.answer(3, self.UP)
        out, said = self.bare("4.38.50", "4.38.49")
        self.assertIn("run frostline down --all, then frostline update", str(out))
        self.assertNotIn("Download", said)
        self.assertEqual(self.handed, [])

    def test_update_alone_says_why_no_release_came(self) -> None:
        self.answer(0)
        self.release("4.38.50", "4.38.49")
        (self.top / "rel/SHA256SUMS.sig").write_text("another signature")
        with self.assertRaisesRegex(
            FU.UpdateError,
            "^SHA256SUMS is not signed by the Frostline release key; nothing was changed$",
        ):
            self.update()
        (self.active / FU.GET).unlink()  # a kit from before it had one
        with self.assertRaisesRegex(FU.UpdateError, "name a kit with --from"):
            self.update()
        with self.assertRaisesRegex(FU.UpdateError, "that --from names"):
            self.update(sha256="0" * 64)
        self.assertEqual(self.handed, [])

    def test_an_update_to_a_guardless_kit_refuses_while_a_device_is_up(self) -> None:
        self.answer(3, self.UP)
        with self.assertRaises(FU.UpdateError) as e:
            self.update(src=self.guardless_target())
        self.assertEqual(self.handed, [])  # the target's installer never ran
        self.assertEqual(
            str(e.exception),
            self.UP.replace(
                "then this installer again (the core was not touched)",
                "then frostline update again (nothing was changed)",
            ),
        )

    def test_a_rollback_refuses_while_a_device_is_up(self) -> None:
        self.answer(3, self.UP)
        with self.assertRaises(FU.UpdateError) as e:
            self.update(rollback=True)
        self.assertEqual(self.handed, [])
        self.assertIn("as each of me, m2 run frostline down --all", str(e.exception))
        self.assertIn("then frostline update --rollback again", str(e.exception))
        self.assertEqual(
            e.exception.step(),
            {
                "next": "frostline device list",
                "hint": "each account ends its own phones; then the same update again",
            },
        )

    def test_the_active_kit_checks_first_then_hands_off(self) -> None:
        log = self.answer(0)
        self.assertTrue(self.update(rollback=True)["ok"])
        self.assertEqual(
            log.read_text().splitlines()[0],
            f"--devices-check --prefix {self.home} --user me",
        )
        self.assertEqual(len(self.handed), 1)
        self.update(src=self.guardless_target())
        self.assertEqual(
            log.read_text().splitlines()[-1],
            f"--devices-check --prefix {self.home} --user me",
        )
        self.assertEqual(len(self.handed), 2)
        self.assertEqual(
            self.handed[1][:4], ["sh", "-c", FU.PINNED_RUN, "frostline-update"]
        )
        # root's own copy of the kit archive is what installs
        self.assertTrue(self.handed[1][4].endswith("/kit.tar"))

    def test_a_rollback_after_an_install_that_was_cut_off(self) -> None:
        """MEASURED 12-23: an update was killed before the link moved, and --rollback went to the kit before the active one. A rollback that
        was cut after its switch went the other way the second time."""
        self.answer(0)
        kits = Path(str(self.home) + "-kits")
        active = os.path.basename(os.path.realpath(self.home))
        before = os.path.basename(os.path.realpath(kits / "prev"))
        gone, at_work = kits.parent / "gone", kits.parent / "at-work"
        at_work.mkdir()
        for start, to, by, runs, goes, words in (
            # an update from the active kit that never switched: the active kit stays
            (active, "other", "other", gone, active, "before it switched"),
            # an update that switched: back to the kit it began with, as ever
            (before, active, active, gone, before, ""),
            # a rollback that switched already: the second one finishes it
            (before, active, before, gone, active, "finished it"),
            # a rollback that never switched
            (active, before, active, gone, before, ""),
            # the same kit once more
            (active, active, active, gone, before, ""),
            # an installer is at work: it refuses by its own lock
            (active, "other", "other", at_work, before, ""),
            # another kit is active since then
            ("other", "another", "another", gone, before, ""),
            # a rollback to a kit that is no longer here
            (active, "vanished", active, gone, before, ""),
            # nothing was cut off
            (None, "", "", gone, before, ""),
        ):
            (kits / FU.UNFINISHED).unlink(missing_ok=True)
            if start:
                mark = {"from": start, "to": to, "by": by, "runs": str(runs)}
                (kits / FU.UNFINISHED).write_text(json.dumps(mark))
            self.handed.clear()
            out = self.update(rollback=True)
            handed = self.handed[0]
            case = (start, to, by, str(runs))
            self.assertEqual(
                handed[handed.index("--kit") + 1], str(kits.resolve() / goes), case
            )
            self.assertIn(words, str(out["note"]), case)
            self.assertEqual("broke off" in str(out["note"]), bool(words), case)
            self.assertEqual("broke off" in FU.words(out)[0], bool(words), case)
        # a mark that does not read says nothing
        for body in ("", "{", "[]", json.dumps({"from": active, "to": "other"})):
            (kits / FU.UNFINISHED).write_text(body)
            self.handed.clear()
            self.assertIsNone(self.update(rollback=True)["note"], body)
            handed = self.handed[0]
            self.assertIn(str(kits.resolve() / before), handed, body)

    def test_an_update_tidies_first_and_holds_the_folder_of_its_own_copy(self) -> None:
        """the next update removes what a killed one left, and tells one that runs from it by that hold"""
        self.answer(0)
        fetch, went = FU.fetch_tarball, []

        def fetched(src: str, sha256: str | None, work: Path) -> tuple[Path, str]:
            went.append("fetch")
            fd = os.open(work, os.O_RDONLY)
            self.addCleanup(os.close, fd)
            with self.assertRaises(BlockingIOError):
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return fetch(src, sha256, work)

        with (
            unittest.mock.patch.object(
                FU, "killed_copies_go", lambda: went.append("tidy")
            ),
            unittest.mock.patch.object(FU, "fetch_tarball", fetched),
        ):
            self.update(src=self.guardless_target())
        self.assertEqual(went, ["tidy", "fetch"])

    def test_an_active_kit_older_than_the_check_falls_back_to_ending_free_standbys(
        self,
    ) -> None:
        """a newer updater over an older active kit (a canary restore runs the candidate's updater over the last candidate's
        kit): that installer answers --devices-check with its unknown-option exit, and the update goes on as before the guard"""
        self.answer(2, "install.sh: unknown option --devices-check (see --help)")
        ended: list[int] = []
        with unittest.mock.patch.object(
            FU, "stop_free_standbys", lambda: ended.append(1)
        ):
            self.assertTrue(self.update(rollback=True)["ok"])
        self.assertEqual(ended, [1])
        self.assertEqual(len(self.handed), 1)

    def test_another_exit_2_still_refuses(self) -> None:
        self.answer(
            2,
            "install.sh: --devices-check reads every account's devices: run it with sudo",
        )
        with self.assertRaises(FU.UpdateError):
            self.update(rollback=True)
        self.assertEqual(self.handed, [])

    def test_a_failed_hand_off_starts_the_ended_first_setups_again(self) -> None:
        """SEC-3084: --devices-check leaves the first setups it ended for the installer it hands off to; when that installer
        fails (an older one does not know them), the active kit's installer starts them again, on both routes"""
        self.answer(0)
        again = [
            "bash",
            os.path.realpath(self.active / "install/install.sh"),
            "--first-setup-again",
            "--prefix",
            str(self.home),
            "--user",
            "me",
        ]
        for kw in ({"rollback": True}, {"src": self.guardless_target()}):
            self.handed.clear()
            with unittest.mock.patch.object(
                FU,
                "_root",
                lambda argv, *_: self.handed.append(argv) or int(again != argv),
            ):
                with self.assertRaises(FU.UpdateError):
                    self.update(**kw)
            self.assertEqual(len(self.handed), 2, kw)
            self.assertEqual(self.handed[1], again, kw)

    def test_nothing_runs_after_an_installer_that_ended_with_the_way_back(self) -> None:
        """a failed self-test: that installer ran to its end and started them itself. MEASURED 12-23: "waiting for the install lock"
        stood under its last line, "Go back: frostline update --rollback\""""
        self.answer(0)
        for kw in ({"rollback": True}, {"src": self.guardless_target()}):
            self.handed.clear()
            with (
                unittest.mock.patch.object(FU, "doctor_said", lambda _: ("", "")),
                unittest.mock.patch.object(
                    FU,
                    "_root",
                    lambda argv, *_: self.handed.append(argv) or FU.SELFTEST_FAILED,
                ),
            ):
                with self.assertRaises(FU.UpdateError) as e:
                    self.update(**kw)
            self.assertEqual(len(self.handed), 1, kw)
            self.assertTrue(e.exception.said)

    def step_after(self, rc: int, said: list[str], per_user: bool) -> dict[str, object]:
        """the next step an update names whose installer switched the kit, said SAID and ended with RC; PER_USER: the kit before has
        per-user cores"""
        prev = Path(self.home.parent, "switched")
        nsd = prev / "stack/tools/frostline_nsd.py"
        nsd.parent.mkdir(parents=True, exist_ok=True)
        nsd.unlink(missing_ok=True)
        if per_user:
            nsd.touch()
        (prev / "stack/KIT-FILES.json").write_text("{}")
        labels = iter(["before", "after", "after", "after"])

        def root(_argv: list[str], _interactive: bool, heard: list[str]) -> int:
            heard.extend(said)
            return rc

        with (
            unittest.mock.patch.object(FU, "_root", root),
            unittest.mock.patch.object(FU, "first_setup_again", lambda *_: None),
            unittest.mock.patch.object(FU, "previous_kit", lambda _: (prev, True)),
            unittest.mock.patch.object(
                FU, "installer_failed_message", lambda *_: "failed"
            ),
            unittest.mock.patch.object(
                FU, "_kit_label", lambda p: next(labels) if p == prev else "k"
            ),
            self.assertRaises(FU.UpdateError) as e,
        ):
            self.update(src=self.guardless_target())
        return e.exception.step()

    def test_the_way_back_is_named_only_when_it_helps_and_can_be_gone(self) -> None:
        """a disk that is too full is no fault of the new kit; and a kit from before per-user cores is no way back"""
        self.answer(0)
        room = [
            "  \u2717 The kit is in, but no phone starts: 9 GB free",
            "    Next:    frostline gc --dry-run --free-to 12   (what can go)",
        ]
        bad = [
            "  \u2717 The kit is in, but its self-test failed: x",
            "    Next:    frostline look",
            "    Go back: frostline update --rollback",
        ]
        slow = [
            "  \u2717 The kit is in, but no phone has started on it yet: iOS did not reach the home screen in 420 s, twice",
            "    Next:    frostline up settings   (it says what stops it)",
            "    Go back: frostline update --rollback",
        ]
        half = ["  \u2717 step", "    Next: frostline look"]
        back = {"next": "frostline update --rollback"}
        self.assertEqual(
            self.step_after(4, room, True),
            {"next": "frostline gc --dry-run --free-to 12", "hint": "what can go"},
        )
        self.assertEqual(self.step_after(4, bad, True), back)
        self.assertEqual(
            self.step_after(4, slow, True),
            {
                "next": "frostline up settings",
                "hint": "it says what stops it",
                "or": ["frostline update --rollback"],
            },
        )
        self.assertEqual(
            self.step_after(4, slow[:2], False),
            {"next": "frostline up settings", "hint": "it says what stops it"},
        )
        with unittest.mock.patch.object(FU, "_as_account") as doctor:
            # --json with the installer on a terminal: nothing is heard, so the doctor is asked, and the way back is never the guess
            doctor.return_value = {
                "checks": [
                    {"status": "ok", "name": "core"},
                    {"status": "fail", "name": "disk", "saw": "9 GB", "fix": "gc"},
                ]
            }
            self.assertEqual(self.step_after(4, [], True), {"hint": "gc"})
            doctor.return_value = {"ok": True, "checks": []}
            self.assertEqual(
                self.step_after(4, [], True),
                {"hint": "the installer named it (see above)"},
            )
            self.assertEqual(doctor.call_count, 2)
            self.assertEqual(self.step_after(1, [], True), back)
        self.assertEqual(self.step_after(1, half, True), back)
        self.assertEqual(self.step_after(1, half, False), {"next": "frostline look"})

    def test_the_way_back_is_named_when_only_the_active_kit_changed(self) -> None:
        """an update from a clone's kit: the kit before stays the same, the active one is another. And nothing switched: no way back"""
        prev = Path(self.home.parent, "before")
        nsd = prev / "stack/tools/frostline_nsd.py"
        nsd.parent.mkdir(parents=True)
        nsd.touch()
        (prev / "stack/KIT-FILES.json").write_text("{}")
        half = ["  \u2717 step", "    Next: frostline look"]
        for active, step in (
            ("new", "frostline update --rollback"),
            ("old", "frostline look"),
        ):
            with (
                self.subTest(active),
                unittest.mock.patch.object(FU, "first_setup_again", lambda *_: None),
                unittest.mock.patch.object(
                    FU,
                    "_kit_label",
                    lambda p, now=active: "before" if p == prev else now,
                ),
            ):
                failed = FU.installer_failed(
                    self.home, prev, "old", "before", False, 1, half
                )
                self.assertEqual(failed.next, step)

    def test_a_hand_off_that_works_leaves_them_to_its_installer(self) -> None:
        self.answer(0)
        self.update(rollback=True)
        self.update(src=self.guardless_target())
        self.assertEqual(len(self.handed), 2)
        self.assertFalse(any("--first-setup-again" in argv for argv in self.handed))

    def test_a_check_that_cannot_run_refuses(self) -> None:
        """fail closed: no answer from the active kit's check (sudo refused, an installer error) hands nothing off"""
        self.answer(1, "sudo: a password is required")
        with self.assertRaises(FU.UpdateError) as e:
            self.update(src=self.guardless_target())
        self.assertEqual(self.handed, [])
        self.assertIn("could not check that every device is down", str(e.exception))
        self.assertIn("sudo: a password is required", str(e.exception))
