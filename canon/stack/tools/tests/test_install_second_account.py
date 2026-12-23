"""Several accounts on one machine, each with its own Frostline and no team, share the kit, the store and the unit files. So an install by
one of them asks for the devices of all, brings every core to the new kit, and an uninstall leaves the others what they use.
12-23, release 0.2.0: a second account's install stopped the first one's phones. The installer's own lines run here, on made-up
accounts and folders."""

import os
import shlex
import subprocess
import tempfile
import unittest
from pathlib import Path

INSTALL = (Path(__file__).resolve().parents[2] / "kit" / "install.sh").read_text()
WANTED = ".config/systemd/user/sockets.target.wants/frostline-core.socket"
STATE = ".local/state/frostline"
# who is here is asked of pwd, whose answers come from this machine: the test's own accounts take their place
ACCOUNTS = """
import types
def _getpwnam(name, users=%r):
    uid, home = users[name]
    return types.SimpleNamespace(pw_name=name, pw_uid=uid, pw_dir=home)
pwd.getpwnam = _getpwnam
"""


def part(first: str, last: str) -> str:
    start = INSTALL.index(first)
    return INSTALL[start : INSTALL.index(last, start)]


class SeveralAccounts(unittest.TestCase):
    def setUp(self) -> None:
        self.t = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.views = self.t / "store.a"
        self.views.mkdir()
        self.team = self.t / "team.json"
        self.users: dict[str, tuple[int, str]] = {}
        self.path = "/usr/bin:/bin"

    def account(self, name: str, uid: int, installed: bool = True) -> str:
        """NAME with a view of the store, and the link its install made; an uninstall takes only the link -> its state folder"""
        home = self.t / "home" / name
        home.mkdir(parents=True)
        if installed:
            (home / WANTED).parent.mkdir(parents=True)
            (home / WANTED).symlink_to("/nowhere")  # that it is there is what counts
        (self.views / f"{uid}.name").write_text(f"{name}\n")
        (self.views / str(uid)).mkdir()
        self.users[name] = (uid, str(home))
        return f"{home}/{STATE}"

    def run_lines(self, *lines: str) -> tuple[int, str, str]:
        listing = part(
            "TEAM_MEMBERS_PY='", "# The runner's state folder is STATE/launch"
        )
        imports = "import os, pwd, sys\n"
        self.assertEqual(listing.count(imports), 1)
        listing = listing.replace(
            imports, imports + (ACCOUNTS % self.users).replace("'", '"')
        )
        script = (
            "set -euo pipefail\nR= B= N= D= BADM=x\n"
            f"TEAM_JSON={shlex.quote(str(self.team))} STORE_VIEWS={shlex.quote(str(self.views))}\n"
            + listing
            + "\n".join(lines)
            + "\n"
        )
        done = subprocess.run(
            ["bash", "--norc", "--noprofile", "-c", script],
            env={"PATH": self.path},
            capture_output=True,
            text=True,
            timeout=20,
        )
        return done.returncode, done.stdout, done.stderr

    def counted(self, me: str) -> list[str]:
        """the accounts whose devices an install for ME counts, as the installer reads them"""
        uid, home = self.users[me]
        rc, out, err = self.run_lines(
            f"RUN_ACCOUNT={me} RUN_UID={uid} RUN_STATE={home}/{STATE}", "guard_accounts"
        )
        self.assertEqual((rc, err), (0, ""))
        return out.splitlines()

    def test_an_install_counts_the_devices_of_every_account_that_has_frostline(
        self,
    ) -> None:
        bo = self.account("bo", 1002, installed=False)
        ana, cy = self.account("ana", 1001), self.account("cy", 1003)
        self.assertEqual(
            self.counted("bo"), [f"bo 1002 {bo}", f"ana 1001 {ana}", f"cy 1003 {cy}"]
        )
        self.assertEqual(self.counted("ana"), [f"ana 1001 {ana}", f"cy 1003 {cy}"])

    def test_an_account_that_uninstalled_or_is_gone_is_not_counted(self) -> None:
        bo = self.account("bo", 1002)
        self.account("uninstalled", 1004, installed=False)
        (self.views / "1001.name").write_text("deleted\n")
        self.account("other-uid", 1005)
        self.users["other-uid"] = (1006, self.users["other-uid"][1])
        (self.views / ".lock").write_text("")
        cy = self.account("cy", 1007)  # the ones before it do not hide it
        self.assertEqual(self.counted("bo"), [f"bo 1002 {bo}", f"cy 1007 {cy}"])

    def test_alone_on_the_machine_nothing_changes(self) -> None:
        bo = self.account("bo", 1002)
        self.assertEqual(self.counted("bo"), [f"bo 1002 {bo}"])
        for left in self.views.iterdir():
            left.rmdir() if left.is_dir() else left.unlink()
        self.views.rmdir()  # a first install
        self.assertEqual(self.counted("bo"), [f"bo 1002 {bo}"])

    def test_with_a_team_the_members_are_counted(self) -> None:
        bo = self.account("bo", 1002)
        self.account("ana", 1001)
        self.team.write_text('{"members": {"bo": {}}}')
        self.assertEqual(self.counted("bo"), [f"bo 1002 {bo}"])

    def test_accounts_that_cannot_be_read_stop_the_install(self) -> None:
        # a home on a server that does not answer: `timeout` ends the question, and devices that were not counted are not taken for none
        self.account("ana", 1001)
        shim = self.t / "bin"
        shim.mkdir()
        (shim / "python3").write_text("#!/bin/sh\nexec sleep 60\n")
        (shim / "timeout").write_text(
            '#!/bin/sh\nshift 3; exec /usr/bin/timeout 0.2 "$@"\n'
        )
        for f in shim.iterdir():
            f.chmod(0o755)
        self.path = f"{shim}:/usr/bin:/bin"
        rc, _, _ = self.run_lines(
            "RUN_ACCOUNT=bo RUN_UID=1002 RUN_STATE=/bo", "guard_accounts"
        )
        self.assertEqual(rc, 1)

    def end_of_install(
        self, me: str, selftest_failed: int = 0, phase: str = "apply"
    ) -> list[str]:
        """what the end of ME's install does for the others"""
        steps = part(
            "MEMBERS_MOVE=1", "# A team box: the installing account is its first"
        )
        rc, out, err = self.run_lines(
            f"ACCOUNT_UID={self.users[me][0]} PHASE={phase} SELFTEST_FAILED={selftest_failed} TEAM=0 WORK={self.t}",
            'warn() { echo "WARN $1: $2"; }',
            'doit() { echo "STEP $1"; shift; "$@"; }',
            'team_sync() { echo "team_sync $*"; }',
            steps.replace("/etc/frostline/team.json", str(self.team)),
        )
        self.assertEqual((rc, err), (0, ""))
        return out.splitlines()

    def test_the_others_cores_go_to_the_new_kit(self) -> None:
        self.account("bo", 1002)
        self.assertEqual(self.end_of_install("bo"), [])  # alone: nothing to do
        self.account("ana", 1001)
        self.account("cy", 1003)
        self.assertEqual(
            self.end_of_install("bo"),
            ["STEP The cores of ana, cy", "team_sync ana cy"],
        )
        self.assertEqual(self.end_of_install("bo", phase="check"), [])

    def test_one_whose_systemd_did_not_answer_is_named(self) -> None:
        self.account("bo", 1002)
        self.account("ana", 1001)
        (self.t / "silent").write_text("ana")
        self.assertIn(
            "the systemd of ana did not answer: Frostline tries again for 30 minutes",
            self.end_of_install("bo")[-1],
        )

    def test_a_failed_self_test_moves_nobody_and_says_so(self) -> None:
        self.account("bo", 1002)
        self.account("ana", 1001)
        self.assertEqual(
            self.end_of_install("bo", selftest_failed=1),
            [
                "WARN other accounts: the running cores of ana are not restarted on this kit (the self-test failed); a reboot or a core restart moves them"
            ],
        )

    def test_with_a_team_the_members_are_synced(self) -> None:
        self.account("bo", 1002)
        self.account("ana", 1001)
        self.team.write_text('{"members": {"bo": {}}}')
        self.assertEqual(
            self.end_of_install("bo"),
            ["STEP The members' cores and serves", "team_sync "],
        )

    def test_the_names_reach_the_arbiter(self) -> None:
        kit = self.t / "kit"
        (kit / "stack/tools").mkdir(parents=True)
        (kit / "stack/tools/frostline_launch.py").write_text(
            "import sys\nprint(sys.argv[1:])\n"
        )
        rc, out, _ = self.run_lines(
            f"PREFIX={kit}",
            part("team_sync() {", "on_exit() {"),
            "first_setup_synced() { :; }",
            "team_sync ana cy",
        )
        self.assertEqual((rc, out), (0, "['sync', 'ana', 'cy']\n"))

    def outside_the_team(self, me: str, mode: str = "install") -> tuple[int, str]:
        refusal = part(
            "# On a team machine an account outside the team", "# The state, wrappers"
        )
        rc, out, err = self.run_lines(
            f"MODE={mode} ACCOUNT={me} ACCOUNT_HOME={self.users[me][1]}",
            refusal,
            "echo went-on",
        )
        self.assertEqual(err, "")
        return rc, out

    def test_on_a_team_machine_a_new_account_is_sent_to_team_add(self) -> None:
        self.account("ana", 1001)
        self.account("bo", 1002, installed=False)
        self.assertEqual(self.outside_the_team("bo"), (0, "went-on\n"))  # no team
        self.team.write_text('{"members": {"ana": {}}}')
        self.assertEqual(
            self.outside_the_team("bo"),
            (
                1,
                "  x bo is not on this machine's team. Nothing was changed.\n"
                "    Next: sudo frostline team add bo   (docs/team.md)\n",
            ),
        )
        self.assertEqual(self.outside_the_team("ana"), (0, "went-on\n"))
        self.assertEqual(self.outside_the_team("bo", "check"), (0, "went-on\n"))
        self.team.write_text('{"members": {"ana": {}, "bo": {}}}')
        self.assertEqual(self.outside_the_team("bo"), (0, "went-on\n"))

    def test_one_that_had_frostline_before_the_team_updates(self) -> None:
        self.account("bo", 1002)
        self.team.write_text('{"members": {"ana": {}}}')
        self.assertEqual(self.outside_the_team("bo"), (0, "went-on\n"))

    def test_that_refusal_comes_before_the_lock_the_log_and_every_change(self) -> None:
        at = INSTALL.index("# On a team machine an account outside the team")
        for later in (
            "  open_install_lock || exit 1",
            'if ! open_log "$LOG" LOGFD',
            "WORK=$(mktemp -d /run/",
            "KIT_COPY_DIR=$(mktemp",
            '[ "$MODE" = install ] && PHASE=apply',
        ):
            self.assertLess(at, INSTALL.index(later), later)

    def test_the_state_folder_is_the_one_the_installer_gives_an_account(self) -> None:
        self.assertIn(f"STATE=$ACCOUNT_HOME/{STATE}", INSTALL.replace('"', ""))
        self.assertTrue(os.path.basename(WANTED).startswith("frostline-core"))


if __name__ == "__main__":
    unittest.main()
