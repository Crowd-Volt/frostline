"""Versioned kits (root ruling 9) and REVIEW-1430: install.sh unpacks each kit beside the active one under PREFIX-kits and
flips PREFIX, a link, in one rename. The kit folder and every kit directory are checked (real, root-owned, not writable by
others), the sudo rules name only checked, resolved kit directories (rendered without shell expansion), and a retired kit
is removed only when no process uses it. KIT_SWITCH_PY runs here on scratch trees with this account as the owner."""

import json
import os
import re
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

TOOLS = Path(__file__).resolve().parents[1]
KIT = TOOLS.parent / "kit"
# every bash here reads nothing of the caller's: no rc or profile file (a socket stdin, as over ssh, makes bash read
# /etc/bash.bashrc), no stdin, and no env beyond PATH (BASH_ENV, ENV, SHELLOPTS)
BASH = ("bash", "--norc", "--noprofile")
CLEAN_ENV = {"PATH": os.environ["PATH"]}
INSTALL = (KIT / "install.sh").read_text()
sys.path.insert(0, str(TOOLS))
ME = os.getuid()


def switch_py() -> str:
    m = re.search(r"^KIT_SWITCH_PY='\n(.*?)^'\n", INSTALL, re.S | re.M)
    if not m:
        raise AssertionError("KIT_SWITCH_PY not found in install.sh")
    return m.group(1)


def run(*args: str, ok: bool = True) -> dict:
    p = subprocess.run(
        [sys.executable, "-I", "-c", switch_py(), *args],
        capture_output=True,
        text=True,
        timeout=60,
    )
    if ok and p.returncode:
        raise AssertionError(f"{args}: {p.stdout} {p.stderr}")
    if not ok and not p.returncode:
        raise AssertionError(f"{args} was accepted: {p.stdout}")
    try:
        return (
            json.loads(p.stdout.splitlines()[-1])
            if p.stdout.strip() and p.stdout.strip().startswith("{")
            else {"lines": p.stdout.splitlines()}
        )
    except json.JSONDecodeError:
        return {"lines": p.stdout.splitlines()}


def held(answer: str) -> list[str]:
    done = subprocess.run(
        [sys.executable, "-I", "-c", switch_py(), "held"],
        input=answer,
        capture_output=True,
        text=True,
        timeout=60,
        check=True,
    )
    return done.stdout.splitlines()


def kit(path: Path, tag: str) -> Path:
    (path / "stack" / "tools").mkdir(parents=True)
    (path / "stack" / "tools" / "marker").write_text(tag)
    files = {"stack/tools/marker": "", "stack/KIT-FILES.json": ""}
    (path / "stack/KIT-FILES.json").write_text(json.dumps({"files": files}))
    os.chmod(path, 0o755)
    return path


class Switch(unittest.TestCase):
    def setUp(self) -> None:
        top = Path(self.enterContext(tempfile.TemporaryDirectory()))
        os.chmod(top, 0o755)
        self.top = Path(os.path.realpath(top))
        self.prefix = str(self.top / "frostline")
        self.kits = str(self.top / "frostline-kits")

    def marker(self) -> str:
        return (Path(self.prefix) / "stack" / "tools" / "marker").read_text()

    def install(self, kit_id: str, tag: str) -> dict:
        run("kits", self.kits, str(ME))
        kit(Path(self.kits) / (kit_id + ".partial"), tag)
        run("place", self.kits, kit_id, str(ME))
        return run("activate", self.prefix, self.kits, kit_id, str(ME))

    def test_an_unversioned_prefix_is_adopted_then_flipped(self) -> None:
        kit(Path(self.prefix), "old")
        run("adopt", self.prefix, self.kits, "old-1", str(ME))
        self.assertTrue(os.path.islink(self.prefix))
        out = self.install("new-2", "new")
        self.assertEqual(self.marker(), "new")
        self.assertEqual(out["prev"], os.path.join(self.kits, "old-1"))
        self.assertFalse(os.path.exists(os.path.join(self.kits, "new-2.partial")))

    # MEASURED 12-23: the power went 9 s after an update; the link led to the new kit, and 1915 of its 1953 files were empty
    def test_a_new_kit_is_on_the_disk_before_a_name_leads_to_it(self) -> None:
        self.install("old-1", "old")
        kit(Path(self.kits) / "new-2.partial", "new")
        flushed = self.top / "flushed"
        watch = f"""
import ctypes, os
class Libc:
    def syncfs(self, fd):
        with open({str(flushed)!r}, "a") as f:
            f.write("%s placed=%s active=%s\\n" % (os.path.basename(os.readlink("/proc/self/fd/%d" % fd)),
                os.path.exists({self.kits + "/new-2"!r}), os.path.basename(os.path.realpath({self.prefix!r}))))
        return int(os.environ.get("NO_DISK", "0"))
ctypes.CDLL = lambda *a, **k: Libc()
"""

        def verb(*args: str, **env: str) -> "subprocess.CompletedProcess[str]":
            return subprocess.run(
                [sys.executable, "-I", "-c", watch + switch_py(), *args],
                capture_output=True,
                text=True,
                timeout=60,
                env=CLEAN_ENV | env,
            )

        place = ("place", self.kits, "new-2", str(ME))
        activate = ("activate", self.prefix, self.kits, "new-2", str(ME))
        # a disk that does not take it: no name, and the kit before stays the active one
        self.assertIn("could not be written", verb(*place, NO_DISK="-1").stdout)
        self.assertFalse(os.path.exists(os.path.join(self.kits, "new-2")))
        self.assertEqual(verb(*place).returncode, 0)
        self.assertNotEqual(verb(*activate, NO_DISK="-1").returncode, 0)
        self.assertEqual(self.marker(), "old")
        self.assertEqual(verb(*activate).returncode, 0)
        self.assertEqual(self.marker(), "new")
        self.assertEqual(
            flushed.read_text().splitlines(),
            ["new-2.partial placed=False active=old-1"] * 2
            + ["new-2 placed=True active=old-1"] * 2,
        )

    # canary 12-01 r16, check 4w: the verb `roots` went with the sudo rules, and stop_old_cache_session still called it. The helper
    # answered "usage" as JSON, which the installer took for the only kit directory, so it never stopped an old warm-up again.
    def test_roots_lists_the_kit_directories_that_are_the_owners_and_closed(
        self,
    ) -> None:
        self.install("a-1", "a")
        self.install("b-2", "b")
        out = run("roots", self.prefix, self.kits, str(ME))
        self.assertEqual(
            out["lines"],
            [os.path.join(self.kits, "a-1"), os.path.join(self.kits, "b-2")],
        )
        os.chmod(os.path.join(self.kits, "b-2"), 0o777)
        self.assertEqual(
            run("roots", self.prefix, self.kits, str(ME))["lines"],
            [os.path.join(self.kits, "a-1")],
        )
        os.chmod(os.path.join(self.kits, "b-2"), 0o755)
        run(
            "roots", self.prefix, self.kits, str(ME + 1), ok=False
        )  # the kit folder is not that owner's
        run(
            "roots", "/not allowed", self.kits, str(ME), ok=False
        )  # a prefix with a space

    def test_every_verb_the_installer_asks_of_the_kit_switch_helper_is_one_it_has(
        self,
    ) -> None:
        verbs = set(re.findall(r'"\$KIT_SWITCH_PY"\s+([a-z-]+)', INSTALL))
        self.assertIn("roots", verbs)
        for verb in sorted(verbs):
            p = subprocess.run(
                [sys.executable, "-I", "-c", switch_py(), verb],
                stdin=subprocess.DEVNULL,  # a verb that reads its stdin gets EOF, never the caller's (a socket over ssh)
                capture_output=True,
                text=True,
                timeout=60,
                check=False,
            )
            self.assertNotIn(
                "usage:",
                p.stdout,
                f"install.sh asks the kit switch helper for {verb!r}, which it does not have",
            )

    # F1: a kit folder that is a link, or writable by others, is refused; a kit dir of another owner is not authorized
    def test_the_kit_folder_and_kit_dirs_are_checked(self) -> None:
        self.install("a-1", "a")
        os.chmod(os.path.join(self.kits, "a-1"), 0o777)
        os.chmod(os.path.join(self.kits, "a-1"), 0o755)
        os.chmod(self.kits, 0o777)
        run("prune", self.prefix, self.kits, "0", str(ME), ok=False)
        os.chmod(self.kits, 0o755)
        os.rename(self.kits, str(self.top / "kits-real"))
        os.symlink(
            str(self.top / "kits-real"), self.kits
        )  # PREFIX-kits replaced by a link
        run("prune", self.prefix, self.kits, "0", str(ME), ok=False)
        run(
            "prune", self.prefix, self.kits, "0", str(ME + 1), ok=False
        )  # another owner

    # F5: rules are literal and only for allowed paths; a glob, space or "&" in a path is refused
    # F3: the active kit and a kit a live sudo helper names (cmdline) are never pruned; an unused one is
    def test_prune_keeps_the_active_kit_and_a_live_helpers_kit(self) -> None:
        self.install("a-1", "a")
        self.install("b-2", "b")
        self.install("c-3", "c")
        a_dir = os.path.join(self.kits, "a-1")
        helper = subprocess.Popen(
            [
                sys.executable,
                "-c",
                "import time; time.sleep(30)",
                os.path.join(a_dir, "stack/tools/frostline_mount.py"),
            ],
            cwd="/",
            env={"PATH": os.environ["PATH"]},
        )  # a sudo-run helper: only its cmdline names the kit
        self.addCleanup(helper.wait)
        self.addCleanup(helper.kill)
        time.sleep(0.2)
        out = run("prune", self.prefix, self.kits, "0", str(ME))
        self.assertIn(a_dir, out["in_use"])
        self.assertEqual(out["removed"], [os.path.join(self.kits, "b-2")])
        self.assertEqual(out["active"], os.path.join(self.kits, "c-3"))
        self.assertTrue(os.path.isdir(os.path.join(self.kits, "c-3")))
        self.assertEqual(self.marker(), "c")

    def test_a_long_running_client_keeps_its_kit_by_its_environment(self) -> None:
        self.install("a-1", "a")
        a_dir = os.path.join(self.kits, "a-1")
        client = subprocess.Popen(
            ["sleep", "30"],
            cwd="/",
            env={"PATH": os.environ["PATH"], "FROSTLINE_HOME": a_dir},
        )
        self.addCleanup(client.wait)
        self.addCleanup(client.kill)
        self.install("b-2", "b")
        time.sleep(0.2)
        self.assertIn(
            a_dir, run("prune", self.prefix, self.kits, "0", str(ME))["in_use"]
        )

    def test_a_kept_kit_is_reused_only_when_its_whole_tree_is_closed(self) -> None:
        # REVIEW-1430 r2: checked BEFORE any chown; anything else is unpacked again
        run("kits", self.kits, str(ME))
        d = kit(Path(self.kits) / "k-1", "k")
        (d / "stack/KIT-FILES.json").write_text(
            json.dumps({"content_sha256": "s" * 64})
        )
        subprocess.run(
            ["chmod", "-R", "go-w", str(d)], check=True
        )  # whatever this account's umask is
        run("kept", self.kits, "k-1", "s" * 64, str(ME))
        run(
            "kept", self.kits, "k-1", "t" * 64, str(ME), ok=False
        )  # another kit's content
        os.chmod(
            d / "stack/tools/marker", 0o664
        )  # one group-writable file deep in the tree
        run("kept", self.kits, "k-1", "s" * 64, str(ME), ok=False)
        os.chmod(d / "stack/tools/marker", 0o644)
        os.chmod(d / "stack/tools", 0o777)
        run("kept", self.kits, "k-1", "s" * 64, str(ME), ok=False)
        os.chmod(d / "stack/tools", 0o755)
        run("kept", self.kits, "k-1", "s" * 64, str(ME + 1), ok=False)  # another owner
        (Path(self.kits) / "k-2").symlink_to(d)
        run(
            "kept", self.kits, "k-2", "s" * 64, str(ME), ok=False
        )  # a link is never a kit
        run("kept", self.kits, "missing", "s" * 64, str(ME), ok=False)

    def test_keep_prev_keeps_the_previous_kit(self) -> None:
        self.install("a-1", "a")
        self.install("b-2", "b")
        self.assertEqual(
            run("prune", self.prefix, self.kits, "1", str(ME))["removed"], []
        )

    # alpha-4.38.5 team box: after the third install the first kit goes; the active kit and the rollback target never do
    def test_a_third_install_prunes_the_oldest_and_never_active_or_prev(self) -> None:
        for kit_id in ("a-1", "b-2", "c-3"):
            self.install(kit_id, kit_id)
        answer = run("prune", self.prefix, self.kits, "1", str(ME))
        self.assertEqual(answer["removed"], [os.path.join(self.kits, "a-1")])
        self.assertEqual(sorted(os.listdir(self.kits)), ["b-2", "c-3", "prev"])
        self.assertEqual(
            os.path.realpath(os.path.join(self.kits, "prev")),
            os.path.join(self.kits, "b-2"),
        )
        self.assertEqual(self.marker(), "c-3")

    def trial(self, kit_id: str) -> Path:
        path = Path(self.kits) / kit_id
        (path / "stack/KIT-RELEASE.json").write_text(
            '{"release": null, "not_a_release": "your clone"}'
        )
        return path

    # a contributor's clone under trial (clone_on_phone.py): trial after trial, the release stays the way back
    def test_a_kit_that_is_no_release_never_takes_the_way_back_from_one(self) -> None:
        self.install("release-1", "r")
        prev = os.path.join(self.kits, "prev")
        for kit_id in ("clone-1", "clone-2", "clone-3"):
            self.install(kit_id, kit_id)
            self.trial(kit_id)
            run("prune", self.prefix, self.kits, "1", str(ME))
            self.assertEqual(self.marker(), kit_id)
            self.assertEqual(os.path.basename(os.path.realpath(prev)), "release-1")
            self.assertEqual(
                sorted(os.listdir(self.kits)), [kit_id, "prev", "release-1"]
            )
        self.install("release-2", "r2")  # an update while the clone is in
        run("prune", self.prefix, self.kits, "1", str(ME))
        self.assertEqual(
            sorted(os.listdir(self.kits)), ["prev", "release-1", "release-2"]
        )
        self.install("release-3", "r3")  # releases follow each other as before
        self.assertEqual(os.path.basename(os.path.realpath(prev)), "release-2")

    # nor when a phone started and the installer was not asked to keep the kit before (prune's 0)
    def test_a_trial_leaves_the_release_whoever_cleans_up(self) -> None:
        self.install("release-1", "r")
        self.install("clone-1", "c")
        self.trial("clone-1")
        run("prune", self.prefix, self.kits, "0", str(ME))
        self.assertEqual(self.back(), "release-1")
        self.install(
            "release-2", "r2"
        )  # a release takes the clone out, and then the way back goes as it always did
        run("prune", self.prefix, self.kits, "0", str(ME))
        self.assertEqual(sorted(os.listdir(self.kits)), ["release-2"])

    def test_a_trials_clean_up_does_not_keep_what_is_left_of_a_release(self) -> None:
        self.install("release-1", "r")
        self.install("clone-1", "c")
        (self.trial("clone-1").parent / "release-1/stack/tools/marker").unlink()
        run("prune", self.prefix, self.kits, "0", str(ME))
        self.assertEqual([k for k in os.listdir(self.kits) if k != "prev"], ["clone-1"])

    def test_the_way_back_from_a_clone_leaves_the_clone_to_return_to(self) -> None:
        self.install("release-1", "r")
        self.install("clone-1", "c")
        self.trial("clone-1")
        run("activate", self.prefix, self.kits, "release-1", str(ME))
        self.assertEqual((self.marker(), self.back()), ("r", "clone-1"))
        run("activate", self.prefix, self.kits, "clone-1", str(ME))
        self.assertEqual((self.marker(), self.back()), ("c", "release-1"))

    def test_what_is_left_of_a_release_is_no_way_back(self) -> None:
        def half(release: Path) -> None:
            (release / "stack/tools/marker").unlink()

        def no_list(release: Path) -> None:
            (release / "stack/KIT-FILES.json").write_text("")

        def empty_list(release: Path) -> None:
            (release / "stack/KIT-FILES.json").write_text('{"files": {}}')

        def anybodys(release: Path) -> None:
            release.chmod(0o777)  # check_kits' own rule: not a kit any more

        for n, spoil in enumerate((half, no_list, empty_list, anybodys)):
            with self.subTest(spoil.__name__):
                self.prefix = str(self.top / f"frostline{n}")
                self.kits = self.prefix + "-kits"
                self.install("release-1", "r")
                self.install("clone-1", "c")
                spoil(self.trial("clone-1").parent / "release-1")
                self.install("clone-2", "c2")
                self.assertEqual(self.back(), "clone-1")

    def back(self) -> str:
        return os.path.basename(os.path.realpath(os.path.join(self.kits, "prev")))

    # with no release to keep, the kit before stays the way back, whatever it is
    def test_a_kit_that_is_no_release_is_the_way_back_when_no_release_is(self) -> None:
        for kit_id in ("clone-1", "clone-2", "clone-3"):
            self.install(kit_id, kit_id)
            self.trial(kit_id)
        self.assertEqual(
            os.path.basename(os.path.realpath(os.path.join(self.kits, "prev"))),
            "clone-2",
        )

    # a kit unpacked for the install that is about to run is neither active nor prev yet
    def test_prune_leaves_the_kit_being_installed(self) -> None:
        for kit_id in ("a-1", "b-2", "c-3"):
            self.install(kit_id, kit_id)
        kit(Path(self.kits) / "d-4", "d")
        answer = run("prune", self.prefix, self.kits, "1", str(ME), "d-4")
        self.assertEqual(answer["removed"], [os.path.join(self.kits, "a-1")])
        self.assertTrue(os.path.isdir(os.path.join(self.kits, "d-4")))

    def test_a_retired_kit_that_stays_is_said_with_the_process_that_holds_it(
        self,
    ) -> None:
        for kit_id in ("a-1", "b-2", "c-3"):
            self.install(kit_id, kit_id)
        a_dir = os.path.join(self.kits, "a-1")
        holder = subprocess.Popen(["sleep", "60"], cwd=a_dir)
        try:
            answer = run("prune", self.prefix, self.kits, "1", str(ME))
            self.assertEqual(answer["removed"], [])
            said = held(json.dumps(answer))
        finally:
            holder.kill()
            holder.wait()
        self.assertEqual(len(said), 1, said)
        self.assertIn(a_dir + " stays: a process still uses it", said[0])
        self.assertRegex(said[0], rf"PID {holder.pid} sleep of \S+")
        # once it ended, the next prune removes the kit and has nothing to say
        answer = run("prune", self.prefix, self.kits, "1", str(ME))
        self.assertEqual(answer["removed"], [a_dir])
        self.assertEqual(held(json.dumps(answer)), [])

    def test_a_holders_own_name_reaches_the_output_without_control_bytes(self) -> None:
        # SEC-3499-delta D1: any account names its process (prctl PR_SET_NAME, 15 bytes); a name with ESC and BEL in it must
        # not put terminal control into root's install output
        for kit_id in ("a-1", "b-2", "c-3"):
            self.install(kit_id, kit_id)
        a_dir = os.path.join(self.kits, "a-1")
        name = b"\x1b[2K\x1b]0;t\x07ok\x7f\xc2\x9b"  # ESC, BEL, DEL and C1 CSI (U+009B): 14 of comm's 15 bytes
        holder = subprocess.Popen(
            [
                sys.executable,
                "-I",
                "-c",
                "import ctypes, sys, time\n"
                "ctypes.CDLL(None).prctl(15, ctypes.c_char_p(sys.argv[1].encode()), 0, 0, 0)\n"
                "print('named', flush=True)\ntime.sleep(60)\n",
                name.decode(),
            ],
            cwd=a_dir,
            stdout=subprocess.PIPE,
            text=True,
        )
        named = holder.stdout
        assert named is not None
        try:
            self.assertEqual(named.readline().strip(), "named")
            with open(f"/proc/{holder.pid}/comm", "rb") as f:
                self.assertEqual(
                    f.read().rstrip(b"\n"), name
                )  # the name really holds the bytes
            said = held(json.dumps(run("prune", self.prefix, self.kits, "1", str(ME))))
        finally:
            holder.kill()
            holder.wait()
            named.close()
        self.assertEqual(len(said), 1, said)
        self.assertIn(f"PID {holder.pid} ?[2K?]0;t?ok?? of ", said[0])
        self.assertFalse(
            any(ord(c) < 32 or 127 <= ord(c) < 160 for c in said[0]), repr(said[0])
        )

    def test_a_prune_that_broke_is_said(self) -> None:
        self.assertIn("could not be pruned: Traceback", held("Traceback")[0])


class InstallScript(unittest.TestCase):
    def short_of_space(self, **changed: str) -> list[str]:
        """Runs the installer's early prune with df and the kit helper stubbed: what it asked to prune."""
        start = INSTALL.index('if [ "$MODE" = install ] && [ "$FAIL" -eq 0 ]')
        block = INSTALL[start : INSTALL.index("\nfi\n", start) + len("\nfi\n")]
        with tempfile.TemporaryDirectory() as top:
            Path(top, "kits").mkdir()
            Path(top, "prefix").symlink_to("kits")
            env = dict(
                MODE="install",
                FAIL="0",
                free_gb="19",
                need_gb="20",
                recover_prev="",
                PREFIX=top + "/prefix",
                KITS=top + "/kits",
                KIT_ID="canon-9.9.9-new",
                dfp=top,
            )
            env.update(changed)
            done = subprocess.run(
                [
                    *BASH,
                    "-c",
                    'prune_retired_kits(){ echo "prune $*"; }\nprune_shared_caches(){ :; }\ndf(){ echo 33G; }\nwarn(){ echo "$2"; }\n'
                    + block
                    + 'echo "free $free_gb"\n',
                ],
                env=dict(CLEAN_ENV, **env),
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                check=True,
                timeout=30,
            )
        return done.stdout.splitlines()

    def test_an_upgrade_short_of_space_prunes_before_the_disk_floor(self) -> None:
        # keep-prev is forced: the rollback target survives even when the install was not given --keep-prev
        pruned, said, free = self.short_of_space()
        self.assertEqual((pruned, free), ("prune 1 canon-9.9.9-new", "free 33"))
        self.assertIn("only 19 GB were free", said)
        for changed in (
            {"free_gb": "20"},
            {"MODE": "check"},
            {"FAIL": "1"},
            {"PREFIX": "/nonexistent"},
        ):
            with self.subTest(changed):
                self.assertEqual(
                    self.short_of_space(**changed),
                    ["free " + changed.get("free_gb", "19")],
                )
        self.assertLess(
            INSTALL.index("  prune_retired_kits 1 "),
            INSTALL.index('  bad "disk" "This install needs about $need_gb GB free'),
        )
        self.assertLess(
            INSTALL.index("\nprune_retired_kits() {"),
            INSTALL.index("  prune_retired_kits 1 "),
        )

    def test_prefix_parents_ok(self) -> None:
        # the real system's root-owned folders: nothing is created; ROOT_UID is the real root
        m = re.search(r"^state_parents_ok\(\) \{.*?^\}\n", INSTALL, re.S | re.M)
        n = re.search(r"^prefix_parents_ok\(\) \{.*?^\}\n", INSTALL, re.S | re.M)
        assert m is not None and n is not None

        def ok(prefix: str) -> bool:
            script = "ROOT_UID=0\n" + m.group(0) + n.group(0) + 'prefix_parents_ok "$1"'
            return (
                subprocess.run(
                    [*BASH, "-c", script, "_", prefix],
                    env=CLEAN_ENV,
                    stdin=subprocess.DEVNULL,
                    capture_output=True,
                ).returncode
                == 0
            )

        self.assertTrue(ok("/opt/frostline-test-prefix"))  # / and /opt: root's, 0755
        self.assertTrue(ok("/usr/local/frostline-test"))
        self.assertFalse(ok("/tmp/frostline"))  # /tmp is writable by everyone
        if os.path.islink("/bin"):
            self.assertFalse(
                ok("/bin/frostline")
            )  # a parent that is a link (merged /usr)
        for bad in (
            "/opt/a b",
            "/opt/a&b",
            "/opt/a*",
            "/opt//x",
            "/opt/x/",
            "relative",
            "/",
        ):
            self.assertFalse(ok(bad), bad)

    def test_the_prefix_check_runs_before_anything(self) -> None:
        self.assertIn('if ! bad_prefix=$(prefix_parents_ok "$PREFIX"); then', INSTALL)

    def test_a_refused_prefix_names_the_one_command_that_fixes_a_root_owned_folder(
        self,
    ) -> None:
        # GitHub-hosted runners ship /opt as 777: the first thing a CI user sees
        block = re.search(
            r'^if ! bad_prefix=\$\(prefix_parents_ok "\$PREFIX"\); then\n.*?^fi\n',
            INSTALL,
            re.S | re.M,
        )
        assert block is not None

        def refusal(why: str) -> "subprocess.CompletedProcess[str]":
            script = f'ROOT_UID=0; PREFIX=/opt/frostline\nprefix_parents_ok(){{ echo "{why}"; return 1; }}\n'
            return subprocess.run(
                [*BASH, "-c", script + block.group(0)],
                env=CLEAN_ENV,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
            )

        out = refusal(
            "/opt (owner uid 0, mode 777: must be root-owned and not writable by group or others)"
        )
        self.assertEqual(out.returncode, 2)
        self.assertIn("Fix: sudo chmod go-w /opt", out.stderr)
        # another owner's folder is not fixed by a mode change: no command is offered
        self.assertNotIn(
            "chmod",
            refusal("/home/x (owner uid 1000, mode 755: must be root-owned)").stderr,
        )

    def wrapper_script(self) -> str:
        mark = re.search(r'^WRAP_MARK="[^\n]*"\n', INSTALL, re.M)
        ours = re.search(r"^ours\(\)\{[^\n]*\n", INSTALL, re.M)
        text = re.search(r'^WRAPPER="#!/bin/sh\n.*?^"\n', INSTALL, re.S | re.M)
        write = re.search(r"^write_wrapper\(\)\{\n.*?^\}\n", INSTALL, re.S | re.M)
        doit = re.search(r"^doit\(\) \{.*?^\}\n", INSTALL, re.S | re.M)
        assert mark and ours and text and write and doit
        return (
            "log(){ :; }; would(){ :; }; PHASE=apply; VERBOSE=0; LOG=/dev/null; exec {LOGFD}>>/dev/null; G= R= N= D= OKM= BADM=\n"
            + mark.group(0)
            + ours.group(0)
            + text.group(0)
            + write.group(0)
            + doit.group(0)
        )

    def test_the_wrapper_is_written_checked_and_runs_the_resolved_kit(self) -> None:
        # REVIEW-1430 r2 blocker 1: an apostrophe in the text once broke a single-quoted sh -c printf (root ran the client
        # and the wrapper was never written, exit 0). Here the real block writes it, and the result is run.
        with tempfile.TemporaryDirectory() as top:
            t = Path(os.path.realpath(top))
            real = kit(t / "frostline-kits" / "k-1", "k")
            front = real / "libexec/frostline-client/frostline-linux-arm64"
            front.parent.mkdir(parents=True)
            front.write_text('#!/bin/sh\nprintf "%s\\n" "$0" "$@"\n')
            front.chmod(0o755)
            prefix = t / "frostline"
            prefix.symlink_to(real)
            wrap = t / "bin" / "frostline"
            wrap.parent.mkdir()
            env = dict(
                CLEAN_ENV,
                PREFIX=str(prefix),
                STATE=str(t / "state"),
                SVC_USER="nobody-flt",
                WRAP=str(wrap),
            )
            script = self.wrapper_script()
            done = subprocess.run(
                [
                    *BASH,
                    "-c",
                    "set -u\n" + script + 'doit "The frostline command" write_wrapper\n'
                    'ours "$WRAP" && echo OURS\nprintf %s "$WRAPPER" | cmp -s - "$WRAP" && echo SAME\n',
                ],
                env=env,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=60,
            )
            self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
            self.assertIn("OURS", done.stdout)
            self.assertIn("SAME", done.stdout)
            self.assertEqual(os.stat(wrap).st_mode & 0o777, 0o755)
            self.assertEqual(subprocess.run(["sh", "-n", str(wrap)]).returncode, 0)
            self.assertEqual(
                [p.name for p in wrap.parent.iterdir()], ["frostline"]
            )  # no temp file left
            got = subprocess.run(
                [str(wrap), "status", "it's"],
                capture_output=True,
                text=True,
                timeout=60,
            )
            self.assertEqual(got.stdout.split(), [str(front), "status", "it's"])

    def test_a_wrapper_that_cannot_be_written_fails_the_install(self) -> None:
        with tempfile.TemporaryDirectory() as top:
            env = dict(
                CLEAN_ENV,
                PREFIX="/opt/frostline",
                STATE="/var/lib/frostline",
                SVC_USER="frostline",
                WRAP=str(Path(top) / "missing-dir" / "frostline"),
            )
            done = subprocess.run(
                [
                    *BASH,
                    "-c",
                    self.wrapper_script()
                    + 'doit "The frostline command" write_wrapper\necho NOT-REACHED\n',
                ],
                env=env,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=60,
            )
            self.assertNotEqual(done.returncode, 0)
            self.assertNotIn("NOT-REACHED", done.stdout)
        self.assertIn('doit "The frostline command" write_wrapper', INSTALL)
        self.assertNotIn("printf '%s' '$WRAPPER'", INSTALL)

    def test_each_post_write_check_failing_fails_the_install_and_keeps_the_old_wrapper(
        self,
    ) -> None:
        # REVIEW-1430 r3: each check in write_wrapper (sh -n, the marker, the exact text) must on its own stop the install,
        # leave the existing wrapper untouched and remove the temp file. Each case breaks one check after the real block loads.
        breaks = {
            "sh -n": 'sh(){ if [ "$1" = -n ]; then return 1; fi; command sh "$@"; }\n',
            "marker": "ours(){ return 1; }\n",
            "exact text": 'cat(){ command cat "$@"; printf drift; }\n',
        }
        for name, shim in breaks.items():
            with self.subTest(check=name), tempfile.TemporaryDirectory() as top:
                wrap = Path(top) / "bin" / "frostline"
                wrap.parent.mkdir()
                wrap.write_text("#!/bin/sh\necho old\n")
                env = dict(
                    CLEAN_ENV,
                    PREFIX="/opt/frostline",
                    STATE="/var/lib/frostline",
                    SVC_USER="frostline",
                    WRAP=str(wrap),
                )
                done = subprocess.run(
                    [
                        *BASH,
                        "-c",
                        self.wrapper_script()
                        + shim
                        + 'doit "The frostline command" write_wrapper\necho NOT-REACHED\n',
                    ],
                    env=env,
                    stdin=subprocess.DEVNULL,
                    capture_output=True,
                    text=True,
                    timeout=60,
                )
                self.assertNotEqual(done.returncode, 0, done.stdout + done.stderr)
                self.assertNotIn("NOT-REACHED", done.stdout)
                self.assertEqual(wrap.read_text(), "#!/bin/sh\necho old\n")
                self.assertEqual([p.name for p in wrap.parent.iterdir()], ["frostline"])

    def test_ours_knows_the_new_wrapper_and_the_one_before_versioned_kits(self) -> None:
        # REVIEW-1430 r2 blocker 2: the next upgrade after the new wrapper is written must recognise it
        with tempfile.TemporaryDirectory() as top:
            t = Path(top)
            old = t / "old"
            old.write_text(
                "#!/bin/sh\n# frostline (install.sh): the CLI runs as the service user; from any other account it is handed"
                " over with sudo\nexport FROSTLINE_HOME=/opt/frostline FROSTLINE_STATE=/var/lib/frostline\n"
                'exec python3 -B /opt/frostline/stack/tools/frostline_client.py "$@"\n'
            )
            other = t / "other"
            other.write_text('#!/bin/sh\nexec /usr/bin/something-else "$@"\n')
            env = dict(
                CLEAN_ENV,
                PREFIX="/opt/frostline",
                STATE="/var/lib/frostline",
                SVC_USER="frostline",
                WRAP=str(t / "new"),
            )
            done = subprocess.run(
                [
                    *BASH,
                    "-c",
                    self.wrapper_script() + "write_wrapper || exit 9\n"
                    'for f in "$WRAP" "$1" "$2"; do ours "$f" && echo yes || echo no; done\n'
                    'PREFIX=/opt/frostline2; WRAP_MARK="# frostline-wrapper prefix=$PREFIX"; ours "$WRAP" && echo yes || echo no\n',
                    "_",
                    str(old),
                    str(other),
                ],
                env=env,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=60,
            )
            self.assertEqual(
                done.stdout.split(), ["yes", "yes", "no", "no"], done.stderr
            )

    def test_an_older_installer_recognises_the_new_wrapper(self) -> None:
        # the drill (r13): B10's installer refused the new wrapper ("not Frostline's"), so going back to an older kit by
        # its tarball failed. These are the checks of every installer before versioned kits (canon4.37.18 and main).
        old_ours = (
            'ours(){ [ -f "$1" ] && [ ! -L "$1" ] && grep -qF "$PREFIX/" "$1" && '
            "grep -qF 'frostline (install.sh)' \"$1\"; }\n"
        )
        with tempfile.TemporaryDirectory() as top:
            env = dict(
                CLEAN_ENV,
                PREFIX="/opt/frostline",
                STATE="/var/lib/frostline",
                SVC_USER="frostline",
                WRAP=str(Path(top) / "frostline"),
            )
            done = subprocess.run(
                [
                    *BASH,
                    "-c",
                    self.wrapper_script()
                    + "write_wrapper || exit 9\n"
                    + old_ours
                    + 'ours "$WRAP" && echo OLD-INSTALLER-OK\n',
                ],
                env=env,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=60,
            )
            self.assertIn("OLD-INSTALLER-OK", done.stdout, done.stderr)

    def test_an_adopted_kit_and_a_kit_dir_get_the_same_id(self) -> None:
        # REVIEW-1430 r2 blocker 3: rollback to an adopted kit passes the --kit DIR name check
        name = re.search(r"^kit_name\(\)\{[^\n]*\n", INSTALL, re.M)
        kid = re.search(r"^kit_id\(\)\{[^\n]*\n", INSTALL, re.M)
        adopt = re.search(r"^\s*LEGACY=1; (OLD_ID=[^\n]*)\n", INSTALL, re.M)
        kdir = re.search(
            r'^\s*(KIT_VER=\$\(kit_name < "\$kd/stack/KIT-FILES.json"\))\n',
            INSTALL,
            re.M,
        )
        tar = re.search(
            r'^\s*(KIT_VER=\$\(tar -xOf "\$KIT" ./stack/KIT-FILES.json \| kit_name\))\n',
            INSTALL,
            re.M,
        )
        assert name and kid and adopt and kdir and tar
        self.assertIn('KIT_ID=$(kit_id "$KIT_VER" "$KIT_SHA")', INSTALL)
        with tempfile.TemporaryDirectory() as top:
            for files in (
                {"release": "canon4.37.18", "version": "4.12.0"},
                {"version": "4.12.0"},
            ):
                sha = "b1651739e417" + "0" * 52
                files["content_sha256"] = sha
                (Path(top) / "stack").mkdir(exist_ok=True)
                (Path(top) / "stack/KIT-FILES.json").write_text(json.dumps(files))
                script = (
                    name.group(0)
                    + kid.group(0)
                    + f"PREFIX={top}; kd={top}; cur={sha}; KIT_SHA={sha}\n"
                    + adopt.group(1)
                    + "\n"
                    + kdir.group(1)
                    + '\nKIT_ID=$(kit_id "$KIT_VER" "$KIT_SHA")\n'
                    'echo "$OLD_ID" "$KIT_ID"\n'
                )
                out = subprocess.run(
                    [*BASH, "-c", script],
                    env=CLEAN_ENV,
                    stdin=subprocess.DEVNULL,
                    capture_output=True,
                    text=True,
                    timeout=60,
                ).stdout.split()
                self.assertEqual(len(out), 2, script)
                self.assertEqual(out[0], out[1])
                self.assertTrue(out[0].endswith("-b1651739e417"), out)
                if "release" in files:
                    self.assertEqual(out[0], "canon-4.37.18-b1651739e417")

    def test_the_wrapper_resolves_prefix_once(self) -> None:
        self.assertIn("K=\\$(readlink -f $PREFIX) || exit 1", INSTALL)
        self.assertIn(
            r"exec \"\$K/libexec/frostline-client/frostline-linux-arm64\"", INSTALL
        )

    def test_the_user_manager_is_stopped_only_for_an_unversioned_kit(self) -> None:
        stops = [m.start() for m in re.finditer(r'systemctl stop "user@', INSTALL)]
        self.assertEqual(len(stops), 1)
        self.assertLess(INSTALL.index('if [ "$LEGACY" = 1 ]; then'), stops[0])


class Callers(unittest.TestCase):
    """F2: the remaining callers resolve PREFIX (the sudo rules name kit directories, never the link)."""

    def test_the_resolver_exports_the_resolved_kit(self) -> None:
        import frostline_config as FC

        with tempfile.TemporaryDirectory() as top:
            real = kit(Path(top) / "frostline-kits" / "k-1", "k")
            link = Path(top) / "frostline"
            link.symlink_to(real)
            saved = dict(os.environ)
            try:
                os.environ.update(
                    {
                        "FROSTLINE_HOME": str(link),
                        "FROSTLINE_STATE": str(Path(top) / "state"),
                    }
                )
                cfg = FC.resolve(export=True)
                self.assertEqual(str(cfg.home), str(real))
                self.assertEqual(os.environ["FROSTLINE_HOME"], str(real))
            finally:
                os.environ.clear()
                os.environ.update(saved)

    def test_client_setup_exec_and_views_name_the_resolved_kit(self) -> None:
        for name, needle in (
            ("frostline_client_main.py", "HOME = os.path.realpath("),
            (
                "frostline_setup.py",
                "str(Path(os.path.realpath(home)) / 'stack/tools/frostline_mount.py')",
            ),
            ("frostline_views.py", "INSTALLED_HELPER = os.path.realpath("),
        ):
            self.assertIn(needle, (TOOLS / name).read_text(), name)
        for name in (
            "frostline_views.py",
            "frostline_client_main.py",
        ):  # the kit's own files, never a fixed prefix
            self.assertNotIn("'/opt/frostline/stack", (TOOLS / name).read_text(), name)
        import frostline_views

        self.assertEqual(
            frostline_views.INSTALLED_HELPER,
            os.path.realpath(TOOLS / "frostline_mount.py"),
        )


class Rollback(unittest.TestCase):
    """F4: frostline update --rollback on a versioned install re-activates PREFIX-kits/prev through the installer."""

    def test_lab_validation_stays_out_of_public_help_and_code_mode_hints(self) -> None:
        from contextlib import redirect_stdout
        from io import StringIO

        import frostline_update as U

        output = StringIO()
        with redirect_stdout(output), self.assertRaises(SystemExit) as raised:
            U.main(["--help"])
        self.assertEqual(raised.exception.code, 0)
        self.assertNotIn("--lab-validation", output.getvalue())
        # Code Mode's hints drop it too: codemode/runverbs lab_validation_port_test.go

    def broken_rollback(self, marked: bool) -> dict[str, object]:
        """the step a person is told when the installer switched and then ended with 1; MARKED: its mark says where it was going"""
        from unittest import mock

        import frostline_update as U

        top = Path(self.enterContext(tempfile.TemporaryDirectory()))
        kits, home = top / "frostline-kits", top / "frostline"
        a, b = kit(kits / "a-1", "a"), kit(kits / "b-2", "b")
        for k in (a, b):
            said = {"release": f"canon4.{k.name}", "content_sha256": "x" * 64}
            (k / "stack/KIT-FILES.json").write_text(json.dumps(said))
        home.symlink_to(b)
        (kits / "prev").symlink_to(a)

        def broken(*_: object) -> int:
            for link, to in ((home, a), (kits / "prev", b)):
                link.unlink()
                link.symlink_to(to)
            if marked:
                mark = {"from": b.name, "to": a.name, "by": b.name}
                mark["runs"] = str(top / "gone")
                (kits / U.UNFINISHED).write_text(json.dumps(mark))
            return 1

        asked = mock.Mock(list=False, rollback=True, src=None, no_warm=False)
        asked.lab_validation, asked.warm_timeout = False, None
        with (
            mock.patch.object(U, "_root", side_effect=broken),
            mock.patch.object(U, "first_setup_again"),
            mock.patch.object(U, "refuse_devices_up"),
            self.assertRaises(U.UpdateError) as raised,
        ):
            U.installed_update(asked, home)
        self.assertIn("setup did not finish", str(raised.exception))
        return raised.exception.step()

    def test_a_rollback_that_broke_off_after_the_switch_names_itself(self) -> None:
        """MEASURED 12-30: the kit before was active, no phone started, and the same command once more finished it"""
        step = self.broken_rollback(marked=True)
        self.assertRegex(str(step["next"]), "update --rollback$")
        self.assertRegex(str(step["or"]), "doctor'\\]$")
        step = self.broken_rollback(marked=False)
        self.assertRegex(str(step["next"]), "doctor$")

    def test_rollback_reactivates_the_previous_kit_dir(self) -> None:
        from unittest import mock

        import frostline_update as U

        with tempfile.TemporaryDirectory() as top:
            kits = Path(top) / "frostline-kits"
            a, b = kit(kits / "a-1", "a"), kit(kits / "b-2", "b")
            for k in (a, b):
                (k / "stack/KIT-FILES.json").write_text(
                    json.dumps({"release": "canon4.37.18", "content_sha256": "x" * 64})
                )
            home = Path(top) / "frostline"
            home.symlink_to(b)
            (kits / "prev").symlink_to(a)
            prev, versioned = U.previous_kit(home)
            self.assertTrue(versioned)
            self.assertEqual(prev, kits / "prev")
            calls = []
            with (
                mock.patch.object(
                    U,
                    "_root",
                    side_effect=lambda argv, *_: calls.append(argv) or 0,
                ),
                mock.patch.object(U, "_warm_installed", return_value=None),
                mock.patch.object(U, "refuse_devices_up", return_value=None),
            ):
                out = U.installed_update(
                    mock.Mock(
                        list=False,
                        rollback=True,
                        src=None,
                        no_warm=False,
                        lab_validation=False,
                        warm_timeout=None,
                    ),
                    home,
                )
            with (
                mock.patch.object(
                    U,
                    "_root",
                    side_effect=lambda argv, *_: calls.append(argv) or 0,
                ),
                mock.patch.object(U, "_warm_installed", return_value=None),
                mock.patch.object(U, "refuse_devices_up", return_value=None),
            ):
                U.installed_update(
                    mock.Mock(
                        list=False,
                        rollback=True,
                        src=None,
                        no_warm=False,
                        lab_validation=True,
                        warm_timeout=None,
                    ),
                    home,
                )
            self.assertEqual(calls.pop(), [*calls[0], "--lab-validation"])
            self.assertEqual(
                calls,
                [
                    [
                        "bash",
                        str(b / "install/install.sh"),
                        "--yes",
                        "--kit",
                        str(a),
                        "--keep-prev",
                        "--prefix",
                        str(home),
                        "--user",
                        U._account(),
                    ]
                ],
            )
            self.assertEqual(out["kit_dir"], str(a))
            self.assertNotIn("systemctl stop", json.dumps(calls))

    def test_the_updater_calls_the_installed_front_as_the_account(self) -> None:
        # the updater asks the installed front, which resolves the active kit itself, as the account that runs it
        from unittest import mock

        import frostline_update as U

        with tempfile.TemporaryDirectory() as top:
            home = Path(top) / "frostline"
            seen = []
            done = mock.Mock(stdout='{"ok": true}\n', returncode=0, stderr="")
            with mock.patch.object(
                U.subprocess,
                "run",
                side_effect=lambda argv, **kw: seen.append(argv) or done,
            ):
                U._as_account(home, ["setup"], True)
            self.assertEqual(seen[0], ["/usr/local/bin/frostline", "setup"])


if __name__ == "__main__":
    unittest.main()
