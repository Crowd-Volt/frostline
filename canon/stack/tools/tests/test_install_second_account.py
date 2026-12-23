"""A second account's own install on a machine where another account has Frostline is refused by install.sh before anything is written.
12-23, release 0.2.0: it replaced the shared store's machine.json under the first account's running core, whose launches were then all
refused, also when that install itself ended with an error after 12 s. The installer's own lines run here, from the decision to the
refusal, on made-up accounts and folders."""

import shlex
import subprocess
import tempfile
import unittest
from pathlib import Path

INSTALL = (Path(__file__).resolve().parents[2] / "kit" / "install.sh").read_text()
RAN = ".local/state/frostline/control-socket/tap-state.sqlite"
WANTED = ".config/systemd/user/sockets.target.wants/frostline-core.socket"
# the decision asks pwd, whose answers come from this machine: the test's own accounts take their place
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


class SecondAccount(unittest.TestCase):
    def setUp(self) -> None:
        self.t = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.views = self.t / "store.a"
        self.views.mkdir()
        self.team = self.t / "team.json"
        self.users: dict[str, tuple[int, str]] = {}

    def account(self, name: str, uid: int, *has: str, view: bool = True) -> None:
        """NAME with what an install (WANTED), and a core that ran (RAN), leave in its home, and its view of the store"""
        home = self.t / "home" / name
        home.mkdir(parents=True)
        for rel in has:
            (home / rel).parent.mkdir(parents=True, exist_ok=True)
            (home / rel).symlink_to("/nowhere")  # that it is there is what counts
        if view:
            (self.views / f"{uid}.name").write_text(f"{name}\n")
            (self.views / str(uid)).mkdir()
        self.users[name] = (uid, str(home))

    def install(
        self, me: str, mode: str = "install", path: str = "/usr/bin:/bin"
    ) -> tuple[int, str]:
        decision = part("FIRST_ACCOUNT_PY='", "# The state, wrappers and units are")
        imports = "import os, pwd, sys\n"
        self.assertEqual(decision.count(imports), 1)
        patched = decision.replace(
            imports, imports + (ACCOUNTS % self.users).replace("'", '"')
        ).replace("/var/lib/frostline-store.a", str(self.views))
        # what follows the refusal stands for the install's changes
        script = (
            "set -euo pipefail\nR= B= N= D= BADM=x\n"
            f"MODE={mode} FORCE=1 ACCOUNT={me} PREFIX=/opt/frostline TEAM_JSON={shlex.quote(str(self.team))}\n"
            + part("TEAM_MEMBERS_PY='", "guard_accounts() {")
            + patched
            + 'bad() { echo "FAIL $1: $2"; }\n'
            + part('\n[ -z "$FIRST" ] || bad', 'KIT_SHA="";')
            + "echo went-on\n"
        )
        done = subprocess.run(
            ["bash", "--norc", "--noprofile", "-c", script],
            env={"PATH": path},
            capture_output=True,
            text=True,
            timeout=20,
        )
        self.assertEqual(done.stderr, "")
        return done.returncode, done.stdout

    def goes_on(self, me: str) -> None:
        self.assertEqual(self.install(me), (0, "went-on\n"))

    def test_it_is_refused_with_the_first_account_and_the_way_named(self) -> None:
        self.account("ana", 1001, RAN, WANTED)
        self.account("bo", 1002, view=False)
        self.assertEqual(
            self.install("bo"),
            (
                1,
                "  x ana has Frostline on this machine, and an install for bo as well would stop ana's phones. Nothing was changed.\n"
                "    Next: make it a machine for several people. ana runs, once:  curl -fsSL https://frostline.sh | bash -s -- --team\n"
                "          then, for each person:  sudo frostline team add bo   (docs/team.md)\n"
                "    Or, if ana is done with Frostline:  sudo bash /opt/frostline/install/install.sh --uninstall --user ana   (then this installer again)\n",
            ),
        )

    def test_so_is_its_second_try_after_an_install_that_failed(self) -> None:
        self.account("ana", 1001, RAN, WANTED)
        self.account("bo", 1002, WANTED)  # 0.2.0 ended before bo's core ran
        self.assertEqual(self.install("bo")[0], 1)

    def test_one_that_uninstalled_is_a_second_account_when_it_comes_back(self) -> None:
        self.account("ana", 1001, RAN)  # its state stays after an uninstall
        self.account("bo", 1002, RAN, WANTED)
        code, said = self.install("ana")
        self.assertEqual(code, 1)
        self.assertIn("bo has Frostline", said)

    def test_a_home_that_does_not_answer_does_not_hang_the_install(self) -> None:
        # `timeout` ends the question, and an install without an answer goes on as before
        self.account("ana", 1001, RAN, WANTED)
        self.account("bo", 1002, view=False)
        shim = self.t / "bin"
        shim.mkdir()
        (shim / "python3").write_text("#!/bin/sh\nexec sleep 60\n")
        (shim / "timeout").write_text(
            '#!/bin/sh\nshift 3; exec /usr/bin/timeout 0.2 "$@"\n'
        )
        for f in shim.iterdir():
            f.chmod(0o755)
        self.assertEqual(
            self.install("bo", path=f"{shim}:/usr/bin:/bin"), (0, "went-on\n")
        )

    def test_a_deleted_account_does_not_hide_the_one_after_it(self) -> None:
        (self.views / "1001.name").write_text("deleted\n")
        self.account("ana", 1002, RAN, WANTED)
        self.account("bo", 1003, view=False)
        code, said = self.install("bo")
        self.assertEqual(code, 1)
        self.assertIn("ana has Frostline", said)

    def test_on_a_team_machine_the_way_is_team_add(self) -> None:
        self.account("ana", 1001, RAN, WANTED)
        self.account("bo", 1002, view=False)
        self.team.write_text('{"members": {"ana": {}}}')
        code, said = self.install("bo")
        self.assertEqual(code, 1)
        self.assertIn("this machine has a team: sudo frostline team add bo\n", said)
        self.assertNotIn("--team", said)

    def test_a_member_that_team_add_made_goes_on(self) -> None:
        self.account("ana", 1001, RAN, WANTED)
        self.account("bo", 1002, WANTED)
        self.team.write_text('{"members": {"ana": {}, "bo": {}}}')
        self.goes_on("bo")

    def test_the_first_accounts_update_and_its_team_line_go_on(self) -> None:
        # whoever types it: sudo, or root with --user, set ACCOUNT alone
        self.account("ana", 1001, RAN, WANTED)
        self.goes_on("ana")
        self.account("bo", 1002, RAN, WANTED)  # two that both have it, from 0.2.0
        self.goes_on("ana")
        self.goes_on("bo")

    def test_a_first_install_goes_on(self) -> None:
        self.account("bo", 1002, view=False)
        self.goes_on("bo")
        self.views.rmdir()
        self.goes_on("bo")

    def test_a_first_account_that_is_gone_or_left_stops_nobody(self) -> None:
        self.account("bo", 1002, view=False)
        (self.views / "1001.name").write_text("deleted\n")
        self.goes_on("bo")
        self.account("never-ran", 1003, WANTED)
        self.account("uninstalled", 1004, RAN)
        self.account("other-uid", 1005, RAN, WANTED)
        self.users["other-uid"] = (1006, self.users["other-uid"][1])
        (self.views / ".lock").write_text("")
        self.goes_on("bo")

    def test_a_check_says_it_among_its_lines(self) -> None:
        self.account("ana", 1001, RAN, WANTED)
        self.account("bo", 1002, view=False)
        self.assertEqual(
            self.install("bo", mode="check"),
            (
                0,
                "FAIL another account: ana has Frostline on this machine: an install for bo is refused\nwent-on\n",
            ),
        )

    def test_it_comes_before_the_lock_the_log_and_every_change(self) -> None:
        at = INSTALL.index("FIRST=$(first_account ")
        for later in (
            "  open_install_lock || exit 1",
            'if ! open_log "$LOG" LOGFD',
            "WORK=$(mktemp -d /run/",
            "KIT_COPY_DIR=$(mktemp",
            '[ -e "$PREFIX" ]; then prune_shared_caches "$KIT"; fi',
            '[ "$MODE" = install ] && PHASE=apply',
        ):
            self.assertLess(at, INSTALL.index(later), later)


if __name__ == "__main__":
    unittest.main()
