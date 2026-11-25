"""A rollback to a pinned pre-versioned-rules kit (B10) adds that kit's own reviewed sudo rules to the current ones.

The reader (LEGACY_RULES_PY) runs here on scratch kit trees with this account as the owner; the current draft and the
trap lines are cut from install.sh itself.
"""

import hashlib
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
INSTALL_PATH = HERE.parents[1] / "kit" / "install.sh"
INSTALL = INSTALL_PATH.read_text()
B10_STEP = HERE / "fixtures" / "b10_install_sudoers_step.sh"
B10_BLOCK_SHA = "4c5d12ef924003110869af19b00ba75ff229a7d8ddd8c83b780e66e25816d6c1"
UID = os.getuid()


def quoted(name: str) -> str:
    match = re.search(r"^" + name + r"='\n(.*?)^'\n", INSTALL, re.S | re.M)
    if not match:
        raise AssertionError(f"{name} not found in install.sh")
    return match.group(1)


def pins() -> list[str]:
    body = INSTALL.split("LEGACY_SUDOERS_BLOCKS=(", 1)[1].split("\n)", 1)[0]
    return re.findall(r"^\s*([0-9a-f]{64})\b", body, re.M)


def append_line() -> str:
    match = re.search(r"^if \[ -n \"\$legacy_block\" \]; then .*; fi$", INSTALL, re.M)
    if not match:
        raise AssertionError("the append line is not in install.sh")
    return match.group(0)


def current_draft() -> str:
    return INSTALL.split("# SUDOERS_DRAFT_BEGIN\n", 1)[1].split(
        "# SUDOERS_DRAFT_END", 1
    )[0]


class Fixture(unittest.TestCase):
    def setUp(self) -> None:
        self.t = tempfile.TemporaryDirectory()
        self.addCleanup(self.t.cleanup)
        self.kits = Path(self.t.name) / "frostline-kits"
        self.kits.mkdir(mode=0o755)

    def kit(self, kit_id: str, installer: bytes, mode: int = 0o644) -> Path:
        install_dir = self.kits / kit_id / "install"
        install_dir.mkdir(parents=True, mode=0o755)
        for path in (self.kits / kit_id, install_dir):
            path.chmod(0o755)
        script = install_dir / "install.sh"
        script.write_bytes(installer)
        script.chmod(mode)
        return script

    def read(self, kit_id: str, owner: int = UID) -> subprocess.CompletedProcess[bytes]:
        return subprocess.run(
            [
                sys.executable,
                "-I",
                "-c",
                quoted("LEGACY_RULES_PY"),
                str(self.kits),
                kit_id,
                str(owner),
                *pins(),
            ],
            capture_output=True,
        )

    def rules(self, legacy: bytes, kit_roots: list[str], team: str = "1") -> str:
        out = Path(self.t.name) / "sudoers"
        out.unlink(missing_ok=True)
        env = dict(
            os.environ,
            SVC_USER="frostline",
            PREFIX="/opt/frostline",
            SUDOERS_TMP=str(out),
            ADMIN="root",
            ADMIN_RULE="1",
            TEAM=team,
            KIT_SWITCH_PY=quoted("KIT_SWITCH_PY"),
        )
        roots = " ".join(f'"{r}"' for r in kit_roots)
        script = f"kit_roots=({roots})\n{current_draft()}\nlegacy_block=$1\n{append_line()}\n"
        subprocess.run(
            ["bash", "-eu", "-c", script, "_", legacy.decode()],
            env=env,
            check=True,
            capture_output=True,
        )
        return out.read_text()


class Reader(Fixture):
    def test_the_fixture_is_the_b10_block_and_is_pinned(self) -> None:
        self.kit("b10", B10_STEP.read_bytes())
        result = self.read("b10")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(hashlib.sha256(result.stdout).hexdigest(), B10_BLOCK_SHA)
        self.assertIn(B10_BLOCK_SHA, pins())
        self.assertEqual(len(pins()), 2)

    def test_an_unpinned_legacy_looking_block_is_not_used(self) -> None:
        changed = B10_STEP.read_bytes().replace(
            b"killrun.py *", b"killrun.py *, /usr/bin/id *", 1
        )
        self.assertNotEqual(changed, B10_STEP.read_bytes())
        self.kit("changed", changed)
        result = self.read("changed")
        self.assertEqual((result.returncode, result.stdout), (4, b""))

    def test_a_future_kit_with_the_scaffolding_gets_nothing(self) -> None:
        # A kit that renamed the helper or kept it: same markers, a block nobody reviewed.
        future = b"SUDOERS_APPLY_PY='\nx\n'\n{\n  printf '%s\\n' \"$PREFIX/\"\n} > \"$SUDOERS_TMP\"\n# KIT_SWITCH_PY\n"
        self.kit("future", future)
        self.assertEqual(self.read("future").stdout, b"")
        self.kit("current", INSTALL_PATH.read_bytes())
        result = self.read("current")
        self.assertEqual((result.returncode, result.stdout), (3, b""))

    def test_an_unsealed_target_is_refused(self) -> None:
        script = self.kit("gw", B10_STEP.read_bytes(), mode=0o664)
        self.assertEqual(self.read("gw").returncode, 2)
        script.chmod(0o644)
        self.assertEqual(self.read("gw").returncode, 0)
        script.parent.chmod(0o775)
        self.assertEqual(self.read("gw").returncode, 2)
        script.parent.chmod(0o755)
        self.assertEqual(self.read("gw", owner=UID + 1).returncode, 2)

    def test_a_link_anywhere_on_the_way_is_refused(self) -> None:
        self.kit("real", B10_STEP.read_bytes())
        (self.kits / "link").symlink_to(self.kits / "real")
        self.assertEqual(self.read("link").returncode, 2)
        other = self.kit("other", B10_STEP.read_bytes())
        other.unlink()
        other.symlink_to(self.kits / "real" / "install" / "install.sh")
        self.assertEqual(self.read("other").returncode, 2)
        (self.kits / "viainstall").mkdir()
        (self.kits / "viainstall" / "install").symlink_to(
            self.kits / "real" / "install"
        )
        self.assertEqual(self.read("viainstall").returncode, 2)


class Rules(Fixture):
    B10 = "/opt/frostline-kits/canon-4.37.18-b1651739e417"
    NEW = "/opt/frostline-kits/canon-4.37.19-f105932f253b"

    def test_the_pinned_block_renders_what_the_kit_itself_renders(self) -> None:
        # B10's own installer step, run alone with B10's variables, against the block as the current installer evaluates it.
        self.kit("b10", B10_STEP.read_bytes())
        out = Path(self.t.name) / "own"
        env = dict(
            os.environ,
            SVC_USER="frostline",
            PREFIX="/opt/frostline",
            SUDOERS_TMP=str(out),
            ADMIN="root",
            ADMIN_RULE="1",
            TEAM="1",
        )
        step = (
            B10_STEP.read_text().split("{\n", 1)[1].rsplit('} > "$SUDOERS_TMP"', 1)[0]
        )
        subprocess.run(
            ["bash", "-eu", "-c", "{\n" + step + '} > "$SUDOERS_TMP"'],
            env=env,
            check=True,
            capture_output=True,
        )
        via_current = self.rules(self.read("b10").stdout, [self.B10])
        added = [line for line in out.read_text().splitlines() if line]
        for line in added:
            self.assertIn(line, via_current.splitlines())
        self.assertIn(
            "/usr/bin/python3 -B /opt/frostline/stack/tools/killrun.py *",
            out.read_text(),
        )
        self.assertIn(
            "%frostline-users ALL=(frostline) NOPASSWD: /opt/frostline/bin/frostline",
            out.read_text(),
        )

    def test_a_legacy_rollback_adds_to_the_current_rules_for_both_kits(self) -> None:
        self.kit("b10", B10_STEP.read_bytes())
        legacy = self.read("b10").stdout
        rules = self.rules(legacy, [self.B10, self.NEW])
        for kit in (
            self.B10,
            self.NEW,
        ):  # a device still running on the old kit keeps its sudo
            self.assertIn(
                f"/usr/bin/python3 -B {kit}/stack/tools/frostline_nsguard.py *", rules
            )
            self.assertIn(f"/usr/bin/python3 -B {kit}/stack/tools/killrun.py *", rules)
        self.assertIn(
            "/usr/bin/python3 -B /opt/frostline/stack/tools/frostline_nsguard.py *",
            rules,
        )
        self.assertIn(
            "/usr/bin/python3 -B /opt/frostline/stack/tools/killrun.py *", rules
        )
        visudo = shutil.which("visudo")
        if visudo:
            path = Path(self.t.name) / "sudoers"
            path.chmod(0o440)
            subprocess.run(
                [visudo, "-c", "-f", str(path)], check=True, capture_output=True
            )
            path.chmod(0o600)

    def test_a_failed_switch_leaves_the_current_rules_whole(self) -> None:
        # The pre-flip write names the target and the kit still active; nothing of the current rules is dropped.
        self.kit("b10", B10_STEP.read_bytes())
        current = self.rules(b"", [self.B10, self.NEW])
        with_legacy = self.rules(self.read("b10").stdout, [self.B10, self.NEW])
        for line in current.splitlines():
            if line.startswith("#") or not line:
                continue
            self.assertIn(line, with_legacy.splitlines())

    def test_forward_rollback_forward_round_trip(self) -> None:
        self.kit("b10", B10_STEP.read_bytes())
        legacy = self.read("b10").stdout
        forward = self.rules(b"", [self.NEW, self.B10])
        rollback = self.rules(legacy, [self.B10, self.NEW])
        forward_again = self.rules(b"", [self.NEW, self.B10])
        self.assertNotIn("/opt/frostline/stack/tools", forward)
        self.assertIn("/opt/frostline/stack/tools", rollback)
        self.assertNotIn("/opt/frostline/stack/tools", forward_again)
        self.assertEqual(
            sorted(forward.splitlines()), sorted(forward_again.splitlines())
        )

    def test_an_unpinned_target_leaves_exactly_the_current_rules(self) -> None:
        self.kit(
            "changed",
            B10_STEP.read_bytes().replace(
                b"killrun.py *", b"killrun.py *, /usr/bin/id *", 1
            ),
        )
        stdout = self.read("changed").stdout
        self.assertEqual(
            self.rules(stdout, [self.B10, self.NEW]),
            self.rules(b"", [self.B10, self.NEW]),
        )
        self.assertNotIn(
            "/opt/frostline/stack/tools", self.rules(stdout, [self.B10, self.NEW])
        )


class Wiring(unittest.TestCase):
    def body(self) -> str:
        return INSTALL.split("\nwrite_sudoers() {", 1)[1].split("\n}\n", 1)[0]

    def test_the_block_is_read_once_hashed_and_added_after_the_current_draft(
        self,
    ) -> None:
        body = self.body()
        self.assertEqual(body.count("LEGACY_RULES_PY"), 1)
        self.assertLess(
            body.index("LEGACY_RULES_PY"), body.index("# SUDOERS_DRAFT_BEGIN")
        )
        end = body.index("# SUDOERS_DRAFT_END")
        self.assertLess(end, body.index('( eval "$legacy_block" ) >> "$SUDOERS_TMP"'))
        self.assertNotIn("legacy_sudoers_draft", INSTALL)
        self.assertNotIn("\nelse\n# SUDOERS_DRAFT_BEGIN", body)

    def test_an_existing_exit_trap_is_chained_and_restored(self) -> None:
        body = self.body()
        start = body.index("exit_trap=$(trap -p EXIT)")
        chain_end = body.index("\n", body.index("trap 'rc=$?; rm -f"))
        chain = body[start:chain_end]
        restore = 'if [ -n "$saved_exit" ]; then trap -- "$saved_exit" EXIT; else trap - EXIT; fi'
        self.assertIn(restore, body)
        # Exiting while the chained trap is set: ours runs first, and the abort still sees the exit status.
        during = subprocess.run(
            [
                "bash",
                "-c",
                f"SUDOERS_TMP=/nonexistent\ntrap 'echo \"abort-ran $?\"' EXIT\nf() {{\n{chain}\nexit 7\n}}\nf\n",
            ],
            capture_output=True,
            text=True,
        )
        self.assertEqual(during.stdout.strip(), "abort-ran 7")
        self.assertEqual(during.returncode, 7)
        # Returning normally: the previous trap is back, and it runs on a later exit with that status.
        after = subprocess.run(
            [
                "bash",
                "-c",
                f"SUDOERS_TMP=/nonexistent\ntrap 'echo \"abort-ran $?\"' EXIT\nf() {{\n{chain}\n{restore}\n}}\nf\nexit 5\n",
            ],
            capture_output=True,
            text=True,
        )
        self.assertEqual(after.stdout.strip(), "abort-ran 5")
        self.assertEqual(after.returncode, 5)
        # With no trap set before, nothing is left behind.
        none = subprocess.run(
            [
                "bash",
                "-c",
                f"SUDOERS_TMP=/nonexistent\nf() {{\n{chain}\n{restore}\n}}\nf\ntrap -p EXIT\n",
            ],
            capture_output=True,
            text=True,
        )
        self.assertEqual(none.stdout.strip(), "")

    def test_the_reader_status_2_warns_when_applying(self) -> None:
        self.assertIn(
            '[ "$legacy_rc" = 2 ] && [ "$PHASE" = apply ] && warn "sudo rules"',
            self.body(),
        )

    def test_the_block_variables_exist_in_the_installer(self) -> None:
        # The pinned block renders from these five; a rename in install.sh would change its output silently.
        for name in ("PREFIX", "SVC_USER", "TEAM", "ADMIN", "ADMIN_RULE"):
            self.assertIsNotNone(re.search(rf"(?m)(?:^|[;\s]){name}=", INSTALL), name)


if __name__ == "__main__":
    unittest.main()
