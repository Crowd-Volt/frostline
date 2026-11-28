"""Versioned kits (root ruling 9) and REVIEW-1430: install.sh unpacks each kit beside the active one under PREFIX-kits and
flips PREFIX, a link, in one rename. The kit folder and every kit directory are checked (real, root-owned, not writable by
others), the sudo rules name only checked, resolved kit directories (rendered without shell expansion), and a retired kit
is removed only when no process uses it. KIT_SWITCH_PY runs here on scratch trees with this account as the owner."""

import fcntl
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
INSTALL = (KIT / "install.sh").read_text()
sys.path.insert(0, str(TOOLS))
ME = os.getuid()


def switch_py() -> str:
    m = re.search(r"^KIT_SWITCH_PY='\n(.*?)^'\n", INSTALL, re.S | re.M)
    if not m:
        raise AssertionError("KIT_SWITCH_PY not found in install.sh")
    return m.group(1)


def install_lock_entry() -> str:
    start = INSTALL.index("# The state, wrappers and units are host-wide.")
    end = INSTALL.index("\nfi\n", start) + len("\nfi\n")
    return INSTALL[start:end].replace("/run/frostline-install.lock", '"$1"')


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

    def roots(self, planned: str = "") -> list[str]:
        return run(
            "roots", self.prefix, self.kits, str(ME), *([planned] if planned else [])
        )["lines"]

    def test_pending_update_journal_requires_a_protected_file_and_known_kits(
        self,
    ) -> None:
        root = Path(self.kits)
        run("kits", self.kits, str(ME))
        for name in ("incoming", "active", "rollback"):
            kit(root / name, name)
        journal = root / ".update-pending.json"
        args = ("pending", self.kits, str(ME))
        fields = (
            "incoming",
            "active",
            "rollback",
            str(self.top / "state dir"),
            "frostline",
            "1",
            "0",
        )
        run(*args, "write", *fields)
        self.assertEqual(run(*args, "read")["lines"], [*fields, "switching"])
        run(*args, "write", *fields, ok=False)
        journal.chmod(0o664)
        run(*args, "read", ok=False)
        journal.chmod(0o644)
        target = journal.with_name("other.json")
        journal.rename(target)
        journal.symlink_to(target)
        run(*args, "read", ok=False)
        journal.unlink()
        target.rename(journal)
        original = json.loads(journal.read_text())
        for key, value in (
            ("candidate", "missing"),
            ("previous", ".."),
            ("state", "invalid"),
            ("service", "invalid user"),
            ("phase", "invalid phase"),
            ("admin_rule", "bad"),
            ("lab_validation", "bad"),
        ):
            with self.subTest(key=key):
                journal.write_text(json.dumps(dict(original, **{key: value})))
                run(*args, "read", ok=False)
        run(*args, "clear")
        self.assertFalse(journal.exists())

    def test_an_unversioned_prefix_is_adopted_then_flipped(self) -> None:
        kit(Path(self.prefix), "old")
        self.assertEqual(
            self.roots(), [self.prefix]
        )  # before its adoption the unversioned kit names itself
        run("adopt", self.prefix, self.kits, "old-1", str(ME))
        self.assertTrue(os.path.islink(self.prefix))
        out = self.install("new-2", "new")
        self.assertEqual(self.marker(), "new")
        self.assertEqual(out["prev"], os.path.join(self.kits, "old-1"))
        self.assertFalse(os.path.exists(os.path.join(self.kits, "new-2.partial")))

    # F2: the rules never name the PREFIX link, only the checked kit directories
    def test_the_roots_are_the_kit_directories_never_the_prefix_link(self) -> None:
        self.install("a-1", "a")
        self.install("b-2", "b")
        self.assertEqual(
            self.roots(),
            [os.path.join(self.kits, "a-1"), os.path.join(self.kits, "b-2")],
        )
        self.assertNotIn(self.prefix, self.roots())

    # F1: a kit folder that is a link, or writable by others, is refused; a kit dir of another owner is not authorized
    def test_the_kit_folder_and_kit_dirs_are_checked(self) -> None:
        self.install("a-1", "a")
        os.chmod(os.path.join(self.kits, "a-1"), 0o777)
        self.assertEqual(
            self.roots(), []
        )  # a group/other-writable kit dir is never named
        os.chmod(os.path.join(self.kits, "a-1"), 0o755)
        os.chmod(self.kits, 0o777)
        run("roots", self.prefix, self.kits, str(ME), ok=False)
        os.chmod(self.kits, 0o755)
        elsewhere = self.top / "elsewhere"
        elsewhere.mkdir(mode=0o755)
        os.rename(self.kits, str(self.top / "kits-real"))
        os.symlink(
            str(self.top / "kits-real"), self.kits
        )  # PREFIX-kits replaced by a link
        run("roots", self.prefix, self.kits, str(ME), ok=False)
        run("prune", self.prefix, self.kits, "0", str(ME), ok=False)
        run("roots", self.prefix, self.kits, str(ME + 1), ok=False)  # another owner

    # F5: rules are literal and only for allowed paths; a glob, space or "&" in a path is refused
    def test_rules_are_rendered_literally_and_refuse_odd_paths(self) -> None:
        t = "/usr/bin/python3 -B /opt/frostline/stack/tools/killrun.py *"
        out = run(
            "rules",
            "/opt/frostline",
            t,
            "/opt/frostline-kits/a-1",
            "/opt/frostline-kits/b-2",
        )["lines"][0]
        self.assertEqual(
            out.split(", "),
            [
                t.replace("/opt/frostline/", r + "/")
                for r in ("/opt/frostline-kits/a-1", "/opt/frostline-kits/b-2")
            ],
        )
        for bad in (
            "/opt/frostline-kits/a*",
            "/opt/frostline-kits/a b",
            "/opt/frostline-kits/a&b",
            "/opt//x",
            "/opt/x/../y",
        ):
            run("rules", "/opt/frostline", t, bad, ok=False)
        run("rules", "/opt/frost line", t, "/opt/frostline-kits/a-1", ok=False)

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

    def test_an_unversioned_prefix_is_named_only_when_it_is_closed(self) -> None:
        kit(Path(self.prefix), "old")
        self.assertEqual(self.roots(), [self.prefix])
        os.chmod(self.prefix, 0o777)
        run("roots", self.prefix, self.kits, str(ME), ok=False)
        os.chmod(self.prefix, 0o755)
        run("roots", self.prefix, self.kits, str(ME + 1), ok=False)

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
                    "bash",
                    "-c",
                    'prune_retired_kits(){ echo "prune $*"; }\ndf(){ echo 33G; }\nwarn(){ echo "$2"; }\n'
                    + block
                    + 'echo "free $free_gb"\n',
                ],
                env=dict(os.environ, **env),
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
            {"recover_prev": "a-1"},
            {"PREFIX": "/nonexistent"},
        ):
            with self.subTest(changed):
                self.assertEqual(
                    self.short_of_space(**changed),
                    ["free " + changed.get("free_gb", "19")],
                )
        self.assertLess(
            INSTALL.index("  prune_retired_kits 1 "),
            INSTALL.index('|| bad "disk" "${free_gb} GB free'),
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
                    ["bash", "-c", script, "_", prefix], capture_output=True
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

    def test_sudoers_are_written_before_the_flip_and_again_after_prune(self) -> None:
        place = INSTALL.index('doit "Kit in place: $KITS/$KIT_ID"')
        first = INSTALL.index(
            "write_sudoers   # the new kit is named before PREFIX points at it"
        )
        flip = INSTALL.index('doit "Active kit: $PREFIX -> $KITS/$KIT_ID"')
        self.assertLess(place, first)
        self.assertLess(first, flip)
        prune = INSTALL.index('  prune_retired_kits "$KEEP_PREV"\n')
        self.assertLess(prune, INSTALL.index("write_sudoers   # REVIEW-1430 F4", prune))

    def test_the_rules_are_rendered_by_the_helper_never_by_shell_expansion(
        self,
    ) -> None:
        self.assertNotIn("per_kit", INSTALL)
        self.assertIn(
            'render(){ python3 -I -c "$KIT_SWITCH_PY" rules "$PREFIX" "$1" "${kit_roots[@]}"; }',
            INSTALL,
        )
        self.assertIn('bin_rule=$(render "$PREFIX/bin/frostline")', INSTALL)
        self.assertNotRegex(INSTALL, r"NOPASSWD: \$PREFIX/bin/frostline")

    def wrapper_script(self) -> str:
        mark = re.search(r'^WRAP_MARK="[^\n]*"\n', INSTALL, re.M)
        ours = re.search(r"^ours\(\)\{[^\n]*\n", INSTALL, re.M)
        text = re.search(r'^WRAPPER="#!/bin/sh\n.*?^"\n', INSTALL, re.S | re.M)
        write = re.search(r"^write_wrapper\(\)\{\n.*?^\}\n", INSTALL, re.S | re.M)
        doit = re.search(r"^doit\(\) \{.*?^\}\n", INSTALL, re.S | re.M)
        assert mark and ours and text and write and doit
        return (
            "log(){ :; }; would(){ :; }; PHASE=apply; VERBOSE=0; LOG=/dev/null; G= R= N= D= OKM= BADM=\n"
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
                os.environ,
                PREFIX=str(prefix),
                STATE=str(t / "state"),
                SVC_USER="nobody-flt",
                WRAP=str(wrap),
            )
            script = self.wrapper_script()
            done = subprocess.run(
                [
                    "bash",
                    "-c",
                    "set -u\n" + script + 'doit "The frostline command" write_wrapper\n'
                    'ours "$WRAP" && echo OURS\nprintf %s "$WRAPPER" | cmp -s - "$WRAP" && echo SAME\n',
                ],
                env=env,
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

    def test_the_wrapper_runs_legacy_client_after_rollback(self) -> None:
        with tempfile.TemporaryDirectory() as top:
            t = Path(os.path.realpath(top))
            old = kit(t / "frostline-kits" / "sealed", "old")
            client = old / "stack/tools/frostline_client.py"
            client.write_text(
                "import os, sys\nprint(os.environ['FROSTLINE_HOME'], *sys.argv[1:])\n"
            )
            current = kit(t / "frostline-kits" / "candidate", "new")
            prefix = t / "frostline"
            prefix.symlink_to(current)
            wrapper = t / "bin/frostline"
            wrapper.parent.mkdir()
            prefix.unlink()
            prefix.symlink_to(old)
            env = dict(
                os.environ,
                PREFIX=str(prefix),
                STATE=str(t / "state"),
                SVC_USER="nobody-flt",
                WRAP=str(wrapper),
            )
            subprocess.run(
                ["bash", "-c", self.wrapper_script() + "write_wrapper"],
                env=env,
                check=True,
                timeout=60,
            )
            for args in (("--version",), ("update", "--list")):
                with self.subTest(args=args):
                    got = subprocess.run(
                        [str(wrapper), *args],
                        env=dict(env, FROSTLINE_HOME="/untrusted"),
                        capture_output=True,
                        text=True,
                        check=True,
                        timeout=60,
                    )
                    self.assertEqual(got.stdout.split(), [str(old), *args])

    def test_a_wrapper_that_cannot_be_written_fails_the_install(self) -> None:
        with tempfile.TemporaryDirectory() as top:
            env = dict(
                os.environ,
                PREFIX="/opt/frostline",
                STATE="/var/lib/frostline",
                SVC_USER="frostline",
                WRAP=str(Path(top) / "missing-dir" / "frostline"),
            )
            done = subprocess.run(
                [
                    "bash",
                    "-c",
                    self.wrapper_script()
                    + 'doit "The frostline command" write_wrapper\necho NOT-REACHED\n',
                ],
                env=env,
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
                    os.environ,
                    PREFIX="/opt/frostline",
                    STATE="/var/lib/frostline",
                    SVC_USER="frostline",
                    WRAP=str(wrap),
                )
                done = subprocess.run(
                    [
                        "bash",
                        "-c",
                        self.wrapper_script()
                        + shim
                        + 'doit "The frostline command" write_wrapper\necho NOT-REACHED\n',
                    ],
                    env=env,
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
                os.environ,
                PREFIX="/opt/frostline",
                STATE="/var/lib/frostline",
                SVC_USER="frostline",
                WRAP=str(t / "new"),
            )
            done = subprocess.run(
                [
                    "bash",
                    "-c",
                    self.wrapper_script() + "write_wrapper || exit 9\n"
                    'for f in "$WRAP" "$1" "$2"; do ours "$f" && echo yes || echo no; done\n'
                    'PREFIX=/opt/frostline2; WRAP_MARK="# frostline-wrapper prefix=$PREFIX"; ours "$WRAP" && echo yes || echo no\n',
                    "_",
                    str(old),
                    str(other),
                ],
                env=env,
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
                os.environ,
                PREFIX="/opt/frostline",
                STATE="/var/lib/frostline",
                SVC_USER="frostline",
                WRAP=str(Path(top) / "frostline"),
            )
            done = subprocess.run(
                [
                    "bash",
                    "-c",
                    self.wrapper_script()
                    + "write_wrapper || exit 9\n"
                    + old_ours
                    + 'ours "$WRAP" && echo OLD-INSTALLER-OK\n',
                ],
                env=env,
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
                    ["bash", "-c", script], capture_output=True, text=True, timeout=60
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
        self.assertIn("'$WRAP' > /etc/frostline/wrapper", INSTALL)

    def test_a_reused_kit_has_its_ownership_enforced_and_the_guard_monitor_restarts(
        self,
    ) -> None:
        # REVIEW-1430 r2: checked before reuse (kept), never chown-ed into shape
        self.assertNotIn("chown -R root:root '$KITS/$KIT_ID' &&", INSTALL)
        kept = INSTALL.index(
            'python3 -I -c "$KIT_SWITCH_PY" kept "$KITS" "$KIT_ID" "$KIT_SHA" "$ROOT_UID"'
        )
        self.assertLess(kept, INSTALL.index('mkdir -m 0755 -- "$1"', kept))
        self.assertIn(
            "systemctl try-restart frostline-forward-guard-monitor.service", INSTALL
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
            (
                "frostline_exec.py",
                "Path(os.path.realpath(os.environ.get('FROSTLINE_HOME')",
            ),
            ("frostline_views.py", "INSTALLED_HELPER = os.path.realpath("),
        ):
            self.assertIn(needle, (TOOLS / name).read_text(), name)


class Rollback(unittest.TestCase):
    """F4: frostline update --rollback on a versioned install re-activates PREFIX-kits/prev through the installer."""

    def test_lab_validation_stays_out_of_public_help_and_code_mode_hints(self) -> None:
        from contextlib import redirect_stdout
        from io import StringIO

        import frostline_update as U
        from frostline_run_verbs import project

        output = StringIO()
        with redirect_stdout(output), self.assertRaises(SystemExit) as raised:
            U.main(["--help"])
        self.assertEqual(raised.exception.code, 0)
        self.assertNotIn("--lab-validation", output.getvalue())
        self.assertNotIn(
            "next", project({"next": "frostline update --rollback --lab-validation"})
        )
        self.assertEqual(
            project({"next": "frostline status"})["next"], "frostline status"
        )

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
                    side_effect=lambda argv, interactive: calls.append(argv) or 0,
                ),
                mock.patch.object(U, "_warm_installed", return_value=None),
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
                    side_effect=lambda argv, interactive: calls.append(argv) or 0,
                ),
                mock.patch.object(U, "_warm_installed", return_value=None),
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
                    ]
                ],
            )
            self.assertEqual(out["kit_dir"], str(a))
            self.assertNotIn("systemctl stop", json.dumps(calls))

    def test_the_service_command_is_the_resolved_kits(self) -> None:
        # REVIEW-1430 r2: sudo rules name kit directories only, so _as_service runs the resolved kit's bin/frostline
        from unittest import mock

        import frostline_update as U

        with tempfile.TemporaryDirectory() as top:
            real = kit(Path(top) / "frostline-kits" / "k-1", "k")
            home = Path(top) / "frostline"
            home.symlink_to(real)
            seen = []
            done = mock.Mock(stdout='{"ok": true}\n', returncode=0, stderr="")
            with mock.patch.object(
                U.subprocess,
                "run",
                side_effect=lambda argv, **kw: seen.append(argv) or done,
            ):
                U._as_service(home, ["setup"], False)
            self.assertIn(
                os.path.join(os.path.realpath(real), "bin/frostline"), seen[0]
            )
            self.assertNotIn(str(home / "bin/frostline"), seen[0])


class TeamUpdateCache(unittest.TestCase):
    def test_team_update_requires_an_admitted_cache_before_installer_success(
        self,
    ) -> None:
        start = INSTALL.index("warm_team_update() {")
        end = INSTALL.index("# ---- 8. runtime", start)
        setup = INSTALL.index("  if ! setup_ok; then", end)
        selftest = INSTALL.index('  doit "Self-test"', setup)
        restore_start = INSTALL.index("restore_previous_kit() {")
        restore_end = INSTALL.index('KITS="${PREFIX}-kits"', restore_start)
        restore = INSTALL[restore_start:restore_end]
        recovery_entry = INSTALL[
            restore_end : INSTALL.index(
                "# ---- 0. kit and machine identity", restore_end
            )
        ]
        warm = INSTALL[start:end]
        decision_start = INSTALL.index("team_update=0\n")
        decision = INSTALL[
            decision_start : INSTALL.index(
                "echo\nexport DEBIAN_FRONTEND", decision_start
            )
        ]
        sequence = INSTALL[setup:selftest]
        switch_start = INSTALL.index("    activate_prev=()")
        switch_end = INSTALL.index("    # REVIEW-1430 F3:", switch_start)
        activation = INSTALL[switch_start:switch_end]
        prune = INSTALL[
            INSTALL.index("# Once versioned, the legacy rollback") : INSTALL.index(
                "ELAPSED=$(("
            )
        ]
        mode = INSTALL[INSTALL.index("set +e") :].splitlines()[0]
        for team, update, kit_dir, receipt, success, calls in (
            (
                "1",
                "1",
                "0",
                {"ok": True, "state": "done", "dyld_cache": "admitted"},
                True,
                True,
            ),
            (
                "1",
                "1",
                "0",
                {"ok": False, "state": "failed", "no_switch": True},
                False,
                True,
            ),
            (
                "1",
                "1",
                "0",
                {"ok": False, "state": "failed", "changed_active": True},
                False,
                True,
            ),
            (
                "1",
                "1",
                "0",
                {"ok": False, "state": "failed", "signal": "INT"},
                False,
                True,
            ),
            (
                "1",
                "1",
                "0",
                {"ok": False, "state": "failed", "signal": "TERM"},
                False,
                True,
            ),
            (
                "1",
                "1",
                "0",
                {"ok": False, "state": "failed", "signal": "HUP"},
                False,
                True,
            ),
            (
                "1",
                "1",
                "0",
                {
                    "ok": False,
                    "state": "still running",
                    "message": "a busy host delayed the cache build",
                },
                False,
                True,
            ),
            ("1", "1", "0", {"ok": False, "state": "failed"}, False, True),
            ("1", "1", "0", {"ok": False, "setup_error": True}, False, False),
            (
                "1",
                "1",
                "0",
                {"ok": False, "state": "failed", "restore_refused": True},
                False,
                True,
            ),
            ("1", "1", "1", {"ok": False, "state": "still running"}, True, False),
            ("1", "1", "0", {"ok": False, "signal": "KILL"}, False, True),
            ("1", "1", "0", {"ok": False, "signal": "TERM"}, False, True),
            ("1", "1", "0", {"ok": True, "signal": "after-admission"}, False, True),
            ("1", "1", "0", {"ok": True, "signal": "before-setup"}, False, False),
            ("1", "1", "0", {"ok": False, "signal": "during-restore"}, False, True),
            ("1", "1", "0", {"ok": False, "signal": "other-kit"}, False, True),
            ("1", "0", "0", {"ok": False}, True, False),
            ("0", "1", "0", {"ok": False}, True, False),
        ):
            with (
                self.subTest(team=team, update=update, receipt=receipt),
                tempfile.TemporaryDirectory() as folder,
            ):
                root = Path(folder).resolve()
                prefix = root / "frostline"
                previous = root / "frostline-kits" / "older"
                active = previous.with_name("incoming")
                run("kits", str(previous.parent), str(ME))
                previous.mkdir(mode=0o755)
                active.mkdir(mode=0o755)
                retained = previous.with_name("retained")
                retained.mkdir(mode=0o755)
                prev_link = previous.with_name("prev")
                prefix.symlink_to(previous)
                prev_link.symlink_to(retained)
                journal = previous.with_name(".update-pending.json")
                legacy_prev = prefix.with_suffix(".prev")
                legacy_prev.mkdir()
                script = (
                    mode
                    + """
set -uo pipefail
TEAM=$1 KEEP_PREV=$2 RECEIPT=$3 WARM_RC=$4 SVC_USER=frostline WRAP=/fixture/frostline
PREFIX=$5 KITS=$PREFIX-kits KIT_ID=incoming STATE=$PREFIX-state
KIT_SWITCH_PY=$6 ROOT_UID=$7 KIT_DIR=$8 RESTORE_REFUSED=$9 NO_SWITCH=${10} INTERRUPT=${11}
CHANGED_ACTIVE=${12} SETUP_ERROR=${13} RECOVER_ONLY=${14} MODE=install
setup_since=100 LOG=$PREFIX.log PKG_PID='' ADMIN_RULE=1 LABVAL=0 TEAM_WARM_TIMEOUT=3600 D='' N=''
FROSTLINE_TEAM_UPDATE_JOB=${PREFIX%/*}
exec {install_lock}>>"$PREFIX.lock"
flock -n "$install_lock" || exit 74
PHASE=apply
if [ "$KIT_DIR" = 0 ]; then FROSTLINE_TEAM_UPDATE=1; KIT_DIR=1; fi
recover_prev='' previous_active='' previous_rollback='-'
setup_ok() {
    [ "$INTERRUPT" != before-setup ] || kill -KILL "$$"
    echo 'setup finished'
    [ "$SETUP_ERROR" = 0 ]
}
doit() {
    if [[ "$1" = 'Active kit:'* ]] && [ "$team_update" = 1 ] && [ -z "$recover_prev" ]; then
        test -f "$KITS/.update-pending.json" || exit 76
    fi
    if [ "$1" = 'Complete the team update journal' ] && [ "$INTERRUPT" = after-admission ]; then
        kill -KILL "$$"
    fi
    shift
    "$@" || exit $?
}
state_parents_ok() { :; }
wait() {
    case "$INTERRUPT" in
      INT|TERM|HUP)
        # The waiter may signal the installer once its PID is available to the trap.
        touch "$PREFIX.installer-waiting" ;;
    esac
    builtin wait "$@"
}
sudo() {
    if [ "$*" = "-n -u frostline -H env -u SUDO_USER FROSTLINE_HOME=$KITS/$KIT_ID FROSTLINE_STATE=$STATE $KITS/$KIT_ID/bin/frostline wait --for cache-ready --timeout 1 --json" ]; then
        test -f "$PREFIX.admitted"
        return $?
    fi
    test "$*" = '-n -u frostline -H env -u SUDO_USER FROSTLINE_WARM_PROGRESS=1 /fixture/frostline _warm-wait --since 100 --timeout 3600 --json' || return 2
    test ! -e "/proc/self/fd/$install_lock" || return 75
    echo 'service warm called' >&2
    if [ "$CHANGED_ACTIVE" = 1 ]; then
        python3 -I -c "$KIT_SWITCH_PY" activate "$PREFIX" "$KITS" retained "$ROOT_UID"
    fi
    case "$INTERRUPT" in
      KILL) kill -KILL "$$" ;;
      after-admission) touch "$PREFIX.admitted" ;;
      other-kit)
        touch "$PREFIX.admitted"
        python3 -I -c "$KIT_SWITCH_PY" activate "$PREFIX" "$KITS" retained "$ROOT_UID"
        kill -KILL "$$" ;;
      INT|TERM|HUP)
        exec python3 -c '
import os, signal, sys, time
from pathlib import Path
pid, prefix, interrupt = sys.argv[1:]
def stop(sig, frame):
    Path(prefix + ".waiter-stopped").touch()
    sys.exit(128 + sig)
signal.signal(signal.SIGTERM, stop)
signal.alarm(20)
while not Path(prefix + ".installer-waiting").exists():
    time.sleep(0.01)
os.kill(int(pid), getattr(signal, "SIG" + interrupt))
while True:
    signal.pause()
' "$$" "$PREFIX" "$INTERRUPT" ;;
    esac
    printf '%s\n' "$RECEIPT"
    return "$WARM_RC"
}
bash() {
    local installer="$KITS/$KIT_ID/install/install.sh"
    test "$*" = "$installer --yes --kit $previous_active --prefix $PREFIX --state $STATE --user frostline --team" || return 2
    [ "$RESTORE_REFUSED" = 0 ] || return 1
    [ "$NO_SWITCH" = 0 ] || return 0
    if [ "$INTERRUPT" = during-restore ] && [ "$RECOVER_ONLY" = 0 ]; then
        touch "$PREFIX.admitted"
        kill -KILL "$$"
    fi
    local recover_prev=$FROSTLINE_INSTALL_RECOVER_PREV RUN_SETUP=1 KEEP_PREV=0 KIT_ID=${previous_active##*/}
    log() { :; }
    write_sudoers() { :; }
"""
                    + recovery_entry
                    + activation
                    + prune
                    + "\n}\n"
                    + restore
                    + warm
                    + decision
                    + recovery_entry
                    + activation
                    + sequence
                    + "\necho 'Frostline is installed'\n"
                )
                arguments = [
                    "bash",
                    "-c",
                    script,
                    "test",
                    team,
                    update,
                    json.dumps(receipt),
                    "0" if receipt.get("ok") else "1",
                    str(prefix),
                    switch_py(),
                    str(ME),
                    kit_dir,
                    "1" if receipt.get("restore_refused") else "0",
                    "1" if receipt.get("no_switch") else "0",
                    str(receipt.get("signal", "")),
                    "1" if receipt.get("changed_active") else "0",
                    "1" if receipt.get("setup_error") else "0",
                    "0",
                ]
                if receipt.get("signal") == "before-setup":
                    prefix.with_suffix(".admitted").touch()
                result = subprocess.run(
                    arguments, capture_output=True, text=True, timeout=30
                )
                signal_at = receipt.get("signal")
                if signal_at in {
                    "KILL",
                    "after-admission",
                    "before-setup",
                    "during-restore",
                    "other-kit",
                }:
                    self.assertEqual(result.returncode, -9, result.stderr)
                    self.assertEqual(
                        prefix.resolve(),
                        retained if signal_at == "other-kit" else active,
                    )
                    row = json.loads(journal.read_text())
                    self.assertEqual(row["previous"], previous.name)
                    recovery = subprocess.run(
                        [*arguments[:-1], "1"],
                        capture_output=True,
                        text=True,
                        timeout=30,
                    )
                    if signal_at == "other-kit":
                        self.assertEqual(recovery.returncode, 1, recovery.stderr)
                        self.assertIn(
                            "active kit changed during warm-up", recovery.stderr
                        )
                        self.assertEqual(prefix.resolve(), retained)
                        self.assertTrue(journal.is_file())
                        continue
                    self.assertEqual(recovery.returncode, 0, recovery.stderr)
                    kept = signal_at == "after-admission"
                    self.assertEqual(prefix.resolve(), active if kept else previous)
                    self.assertEqual(
                        prev_link.resolve(), previous if kept else retained
                    )
                    self.assertTrue(active.is_dir())
                    self.assertFalse(journal.exists())
                    if kept:
                        self.assertIn(
                            "The interrupted update completed. Keeping incoming.",
                            recovery.stderr,
                        )
                        self.assertEqual(
                            recovery.stdout.splitlines(),
                            [
                                'frostline-update-recovery {"state":"kept","kit":"incoming"}'
                            ],
                        )
                    else:
                        self.assertFalse(legacy_prev.exists())
                        self.assertIn(
                            "Recovering a previous interrupted", recovery.stderr
                        )
                    continue
                if signal_at in {"INT", "TERM", "HUP"}:
                    self.assertTrue(prefix.with_suffix(".waiter-stopped").is_file())
                restored = not success and not any(
                    receipt.get(key)
                    for key in ("restore_refused", "no_switch", "changed_active")
                )
                interrupted = {"INT": 130, "TERM": 143, "HUP": 129}.get(
                    str(receipt.get("signal", ""))
                )
                self.assertEqual(
                    result.returncode,
                    interrupted
                    or (
                        0
                        if success
                        else 4
                        if restored and not receipt.get("setup_error")
                        else 1
                    ),
                    result.stderr,
                )
                self.assertIn("setup finished", result.stdout)
                self.assertEqual("Frostline is installed" in result.stdout, success)
                self.assertEqual("service warm called" in result.stderr, calls)
                expected_active = retained if receipt.get("changed_active") else active
                self.assertEqual(
                    prefix.resolve(), previous if restored else expected_active
                )
                self.assertEqual(
                    "update not applied: cache warm failed" in result.stderr,
                    restored and interrupted is None and not receipt.get("setup_error"),
                )
                if restored:
                    self.assertIn("Restored the previous kit", result.stderr)
                    self.assertEqual(prev_link.resolve(), retained)
                    self.assertTrue(active.is_dir())
                    self.assertFalse(journal.exists())
                    self.assertFalse(legacy_prev.exists())
                if success:
                    self.assertFalse(journal.exists())
                if receipt.get("restore_refused") or receipt.get("no_switch"):
                    self.assertIn(
                        "Could not restore the previous kit automatically",
                        result.stderr,
                    )
                if receipt.get("changed_active"):
                    self.assertIn("active kit changed during warm-up", result.stderr)
                if "message" in receipt:
                    self.assertIn(receipt["message"], result.stderr)

    def test_team_warm_override_rejects_invalid_or_unprotected_files(self) -> None:
        start = INSTALL.index("team_warm_override() {")
        end = INSTALL.index("run_detached_team_update() {", start)
        command = (
            "set -u\nROOT_UID=$2\nstate_parents_ok() { :; }\n"
            + INSTALL[start:end]
            + 'team_warm_override "$1"\n'
        )
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "update-warm-seconds"
            path.write_text("3600\n")
            path.chmod(0o644)
            for mode, value, owner in (
                (0o664, "3600", ME),
                (0o644, "7201", ME),
                (0o644, "3600", ME + 1),
                (0o644, "bogus", ME),
            ):
                with self.subTest(mode=mode, value=value, owner=owner):
                    path.write_text(value + "\n")
                    path.chmod(mode)
                    result = subprocess.run(
                        ["bash", "-c", command, "test", path, str(owner)],
                        capture_output=True,
                        text=True,
                        timeout=5,
                    )
                    self.assertEqual(result.returncode, 2, result.stderr)
                    self.assertIn(str(path), result.stderr)
            link = path.with_name("linked")
            link.symlink_to(path)
            path.write_text("3600\n")
            result = subprocess.run(
                ["bash", "-c", command, "test", link, str(ME)],
                capture_output=True,
                text=True,
                timeout=5,
            )
            self.assertEqual(result.returncode, 2, result.stderr)

    def test_team_installer_runs_staged_kit_in_a_detached_service(self) -> None:
        start = INSTALL.index("detach_team_update() {")
        end = INSTALL.index("# ---- preflight result", start)
        mode = INSTALL[INSTALL.index("set +e") :].splitlines()[0]
        script = (
            mode
            + """
set -uo pipefail
ROOT=$1 STATUS=$2 TEAM_WARM_TIMEOUT=$3 EXPECTED=$4 ROOT_UID=$5
KITS=$ROOT/kits KIT_ID=candidate IMAGE=''
INSTALL_ARGS=(--yes --keep-prev --kit "$ROOT/incoming.tar")
[ -z "$TEAM_WARM_TIMEOUT" ] || INSTALL_ARGS+=(--warm-timeout "$TEAM_WARM_TIMEOUT")
state_parents_ok() { :; }
exec {install_lock}>>"$ROOT/install.lock"
flock -n "$install_lock" || exit 90
mktemp() { command mktemp -d "$ROOT/systemd.XXXXXXXX"; }
systemd-run() {
    local job='' stop='' expansion=yes receipt status_fd options=" $* "
    while [[ "$1" != /bin/bash ]]; do
        case "$1" in
            --setenv=FROSTLINE_TEAM_UPDATE_JOB=*) job=${1#--setenv=FROSTLINE_TEAM_UPDATE_JOB=} ;;
            --expand-environment=*) expansion=${1#--expand-environment=} ;;
            --property=ExecStopPost=*) stop=${1#--property=ExecStopPost=} ;;
        esac
        shift
    done
    test -n "$job" || return 90
    for option in '--wait' '--pipe' '--collect' '--property=KillMode=process' '--setenv=FROSTLINE_TEAM_UPDATE=1'; do
        [[ "$options" = *" $option "* ]] || return 92
    done
    if flock -n "$ROOT/install.lock" true; then return 93; fi
    FROSTLINE_TEAM_UPDATE=1 bash -uc "$LOCK_ENTRY" test "$ROOT/install.lock" || return 96
    test "$2" = "$KITS/$KIT_ID/install/install.sh" || return 94
    if [ -z "$EXPECTED" ]; then
        test "${*: -2}" = "--kit $KITS/$KIT_ID" && [[ " $* " != *" --warm-timeout "* ]] || return 95
    else
        [[ " $* " = *" --warm-timeout $EXPECTED "* ]] || return 95
    fi
    echo 'worker progress'
    if [ "$STATUS" != missing ]; then
        exec {status_fd}<"$job/status"
        EXIT_STATUS=$STATUS python3 -c '
import shlex, subprocess, sys
command = shlex.split(sys.argv[1])
if sys.argv[2] != "no":
    command = [word.replace("$$", "$") for word in command]
raise SystemExit(subprocess.call(command))
' "$stop" "$expansion" || return 97
        [ ! -e "$job" ] || return 97
        read -r receipt <&"$status_fd" && [ "$receipt" = "$STATUS" ] || return 98
        exec {status_fd}<&-
        touch "$ROOT/job-cleaned"
    fi
    [ "$STATUS" != 4 ] || return 1
}
"""
            + INSTALL[start:end].replace(
                "/etc/frostline/update-warm-seconds", "$ROOT/update-warm-seconds"
            )
            + "\nrun_detached_team_update\n"
        )
        for status, expected, flag, file_value, warm in (
            ("0", 0, "", None, ""),
            ("4", 4, "", "3600", "3600"),
            ("missing", 1, "1800", "bogus", "1800"),
        ):
            with self.subTest(status=status), tempfile.TemporaryDirectory() as folder:
                if file_value is not None:
                    override = Path(folder) / "update-warm-seconds"
                    override.write_text(file_value + "\n")
                    override.chmod(0o644)
                result = subprocess.run(
                    ["bash", "-c", script, "test", folder, status, flag, warm, str(ME)],
                    env={
                        **os.environ,
                        "LOCK_ENTRY": "MODE=install\n" + install_lock_entry(),
                    },
                    capture_output=True,
                    text=True,
                    timeout=5,
                )
                self.assertEqual(
                    result.returncode, expected, result.stdout + result.stderr
                )
                self.assertIn("worker progress", result.stdout)
                if status == "missing":
                    self.assertIn("did not report its exit status", result.stderr)
                else:
                    self.assertTrue((Path(folder) / "job-cleaned").is_file())
                self.assertEqual(list(Path(folder).glob("systemd.*")), [])

    def test_archive_installer_rejects_a_different_staged_installer(self) -> None:
        start = INSTALL.index("team_update=0\n")
        decision = INSTALL[start : INSTALL.index("echo\nexport DEBIAN_FRONTEND", start)]
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            launcher = root / "install.sh"
            staged = root / "kits/candidate/install/install.sh"
            staged.parent.mkdir(parents=True)
            staged.write_text("different installer")
            launcher.write_text(
                "set -uo pipefail\n"
                "PHASE=apply TEAM=1 KEEP_PREV=1 KIT_DIR=0 KITS=$1 KIT_ID=candidate FROSTLINE_TEAM_UPDATE=0\n"
                "stage_kit() { echo staged; }\n"
                "run_detached_team_update() { echo detached; }\n" + decision
            )
            rejected = subprocess.run(
                ["bash", launcher, root / "kits"],
                capture_output=True,
                text=True,
                timeout=5,
            )
            self.assertNotEqual(rejected.returncode, 0)
            self.assertIn("does not carry this installer", rejected.stderr)
            self.assertNotIn("detached", rejected.stdout)
            staged.write_bytes(launcher.read_bytes())
            accepted = subprocess.run(
                ["bash", launcher, root / "kits"],
                capture_output=True,
                text=True,
                timeout=5,
            )
            self.assertEqual(accepted.returncode, 0, accepted.stderr)
            self.assertEqual(accepted.stdout.splitlines(), ["staged", "detached"])

    def test_old_updater_flags_are_refused_before_team_installation(self) -> None:
        start = INSTALL.index("getent group frostline-users")
        end = INSTALL.index("# The state, wrappers and units are host-wide.", start)
        command = INSTALL[start:end]
        proc = subprocess.run(
            [
                "bash",
                "-c",
                "MODE=install TEAM=0 KEEP_PREV=1 PREWARM=0 RUN_SETUP=1\n"
                "getent() { return 0; }\n" + command + "echo 'would apply'\n",
            ],
            capture_output=True,
            text=True,
            timeout=5,
        )
        self.assertEqual(proc.returncode, 2)
        self.assertIn("without --no-warm", proc.stderr)
        self.assertNotIn("would apply", proc.stdout)

    def test_installer_refuses_a_second_mutating_run(self) -> None:
        command = install_lock_entry()
        with tempfile.TemporaryDirectory() as folder:
            lock = Path(folder) / "installer.lock"
            with lock.open("a") as held:
                fcntl.flock(held, fcntl.LOCK_EX)
                result = subprocess.run(
                    [
                        "bash",
                        "-uc",
                        "MODE=install\n" + command + "echo apply",
                        "test",
                        str(lock),
                    ],
                    capture_output=True,
                    text=True,
                    timeout=5,
                )
                self.assertEqual(result.returncode, 1)
                self.assertIn("another Frostline install or update", result.stderr)
                self.assertIn(f"(pid {os.getpid()}", result.stderr)
                self.assertNotIn("apply", result.stdout)

    def test_detached_installer_requires_the_inherited_lock_file(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            lock = Path(folder) / "installer.lock"
            lock.touch()
            result = subprocess.run(
                [
                    "bash",
                    "-uc",
                    "MODE=install FROSTLINE_TEAM_UPDATE=1\n"
                    + install_lock_entry()
                    + "echo apply",
                    "test",
                    str(lock),
                ],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=5,
            )
            self.assertEqual(result.returncode, 1)
            self.assertIn(
                "detached update did not receive the installer lock", result.stderr
            )
            self.assertNotIn("apply", result.stdout)

    def test_team_warm_budget_default_and_flag_override(self) -> None:
        options_start = INSTALL.index("LABVAL=0; MODE=")
        options_end = INSTALL.index('if [ "${TEAM_ASKED:-0}"', options_start)
        preflight_start = INSTALL.index("getent group frostline-users")
        preflight_end = INSTALL.index(
            "# The state, wrappers and units are host-wide.", preflight_start
        )
        command = (
            INSTALL[options_start:options_end]
            + "getent() { return 0; }\n"
            + INSTALL[preflight_start:preflight_end]
            + 'echo "$TEAM_WARM_TIMEOUT"'
        )
        for args, expected in (
            ([], ""),
            (["--warm-timeout", "3600"], "3600"),
            (["--warm-timeout", "7201"], None),
            (["--warm-timeout", "abc"], None),
            (["--warm-timeout"], None),
        ):
            with self.subTest(args=args):
                proc = subprocess.run(
                    ["bash", "-uc", command, "test", "--yes", "--keep-prev", *args],
                    capture_output=True,
                    text=True,
                    timeout=5,
                )
                if expected is None:
                    self.assertEqual(proc.returncode, 2)
                    self.assertIn("from 1 to 7200", proc.stderr)
                else:
                    self.assertEqual(proc.returncode, 0, proc.stderr)
                    self.assertEqual(proc.stdout.strip(), expected)

    def test_standalone_updater_help_reads_the_installed_defaults(self) -> None:
        start = INSTALL.index("# canon4.34: `frostline update`")
        end = INSTALL.index("# ---- 7. systemd housekeeping", start)
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            prefix = root / "kit"
            tool_dir = prefix / "stack/tools"
            defaults_dir = tool_dir / "frostline_commands"
            defaults_dir.mkdir(parents=True)
            (defaults_dir / "__init__.py").write_text("")
            (defaults_dir / "defaults.py").write_text(
                "TEAM_CACHE_WARM_TIMEOUT_S = 2345\n"
            )
            (tool_dir / "frostline_update.py").write_bytes(
                (TOOLS / "frostline_update.py").read_bytes()
            )
            local = root / "lib/frostline"
            script = INSTALL[start:end].replace("/usr/local/lib/frostline", str(local))
            copied = subprocess.run(
                [
                    "bash",
                    "-euc",
                    'PHASE=apply PREFIX=$1\ndoit() { shift; "$@"; }\n' + script,
                    "test",
                    str(prefix),
                ],
                capture_output=True,
                text=True,
                timeout=5,
            )
            self.assertEqual(copied.returncode, 0, copied.stderr)
            help_result = subprocess.run(
                [sys.executable, "-IB", str(local / "frostline_update.py"), "--help"],
                capture_output=True,
                text=True,
                timeout=5,
            )
            self.assertEqual(help_result.returncode, 0, help_result.stderr)
            self.assertIn("default 2345", " ".join(help_result.stdout.split()))
            # The standalone updater must still start during a partial rollback.
            (local / "frostline_commands/defaults.py").write_text("")
            partial = subprocess.run(
                [sys.executable, "-IB", str(local / "frostline_update.py"), "--help"],
                capture_output=True,
                text=True,
                timeout=5,
            )
            self.assertEqual(partial.returncode, 0, partial.stderr)
            self.assertIn("--warm-timeout SECONDS", partial.stdout)
            self.assertNotIn("default 2345", partial.stdout)


class OwnersForOldKit(unittest.TestCase):
    """REVIEW-1663 B2: a rollback (or a recovery) from a kit that has the Go core's owner store to one that does not exports
    the owners to owner.json first, with the replaced kit's own core, as the service user, before the switch."""

    def run_fn(
        self, old_has_store: bool, new_has_store: bool, core_ok: bool = True
    ) -> tuple[int, str]:
        start = INSTALL.index("owners_for_old_kit(){")
        fn = INSTALL[start : INSTALL.index("\n}\n", start) + 3]
        top = Path(self.enterContext(tempfile.TemporaryDirectory()))
        log = top / "calls"
        for name, has in (("old", old_has_store), ("new", new_has_store)):
            (top / name / "stack/tools").mkdir(parents=True)
            (top / name / "stack/tools/verbs.json").write_text(
                '{"_owner": {}, "up": {}}' if has else '{"up": {}}'
            )
        (top / "old/libexec").mkdir()
        core = top / "old/libexec/frostline-core"
        core.write_text(
            '#!/bin/sh\necho "core $*" >> "$LOG"\n' + ("" if core_ok else "exit 1\n")
        )
        core.chmod(0o755)
        script = (
            'doit(){ shift; "$@"; }\n'
            'sudo(){ echo "sudo $*" >> "$LOG"; shift 2; "$@"; }\n'
            "SVC_USER=svc STATE=/var/lib/x\n" + fn + 'owners_for_old_kit "$1" "$2"\n'
        )
        p = subprocess.run(
            ["bash", "-c", script, "x", str(top / "old"), str(top / "new")],
            capture_output=True,
            text=True,
            env={**os.environ, "LOG": str(log)},
            timeout=30,
        )
        return p.returncode, log.read_text() if log.exists() else ""

    def test_a_kit_with_the_store_hands_its_owners_to_a_kit_without_one(self) -> None:
        rc, calls = self.run_fn(old_has_store=True, new_has_store=False)
        self.assertEqual(rc, 0)
        self.assertIn("sudo -u svc ", calls)
        self.assertIn(
            "/old/libexec/frostline-core owners export --state /var/lib/x", calls
        )

    def test_no_export_for_an_upgrade_or_between_kits_that_both_have_the_store(
        self,
    ) -> None:
        self.assertEqual(self.run_fn(old_has_store=False, new_has_store=True), (0, ""))
        self.assertEqual(self.run_fn(old_has_store=True, new_has_store=True), (0, ""))
        self.assertEqual(self.run_fn(old_has_store=False, new_has_store=False), (0, ""))

    def test_a_failed_export_stops_the_install(self) -> None:
        rc, _ = self.run_fn(old_has_store=True, new_has_store=False, core_ok=False)
        self.assertNotEqual(rc, 0)

    def test_the_export_runs_before_the_kit_is_switched(self) -> None:
        for activate in (
            'doit "Active kit: $PREFIX',
            'doit "Restore the rollback target"',
        ):
            at = INSTALL.index(activate)
            self.assertLess(at - INSTALL.rindex("owners_for_old_kit ", 0, at), 200)


if __name__ == "__main__":
    unittest.main()
