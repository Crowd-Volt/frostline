"""Several accounts on one machine, each with its own Frostline and no team, share the kit, the store and the unit files. So an install by
one of them asks for the devices of all, brings every core to the new kit, and an uninstall leaves the others what they use.
12-23, release 0.2.0: a second account's install stopped the first one's phones. The installer's own lines run here, on made-up
accounts and folders."""

import fcntl
import os
import re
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

    def addresses(self, listing: str) -> None:
        """what `ip -o addr show` says of this machine"""
        tools = self.t / "bin"
        tools.mkdir(exist_ok=True)
        (tools / "ip").write_text(f"#!/bin/sh\necho {shlex.quote(listing)}\n")
        (tools / "ip").chmod(0o755)
        self.path = f"{tools}:/usr/bin:/bin"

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
            self.counted("bo"),
            [f"bo\t1002\t{bo}", f"ana\t1001\t{ana}", f"cy\t1003\t{cy}"],
        )
        self.assertEqual(self.counted("ana"), [f"ana\t1001\t{ana}", f"cy\t1003\t{cy}"])

    def test_an_account_that_uninstalled_or_is_gone_is_not_counted(self) -> None:
        bo = self.account("bo", 1002)
        self.account("uninstalled", 1004, installed=False)
        (self.views / "1001.name").write_text("deleted\n")
        self.account("other-uid", 1005)
        self.users["other-uid"] = (1006, self.users["other-uid"][1])
        (self.views / ".lock").write_text("")
        cy = self.account("cy", 1007)  # the ones before it do not hide it
        self.assertEqual(self.counted("bo"), [f"bo\t1002\t{bo}", f"cy\t1007\t{cy}"])

    def test_alone_on_the_machine_nothing_changes(self) -> None:
        bo = self.account("bo", 1002)
        self.assertEqual(self.counted("bo"), [f"bo\t1002\t{bo}"])
        for left in self.views.iterdir():
            left.rmdir() if left.is_dir() else left.unlink()
        self.views.rmdir()  # a first install
        self.assertEqual(self.counted("bo"), [f"bo\t1002\t{bo}"])

    def test_a_home_that_root_may_not_look_into_counts(self) -> None:
        """a home on a server that takes root for nobody: its account may well have phones up, and is asked as itself"""
        bo, ana = self.account("bo", 1002), self.account("ana", 1001)
        home = Path(self.users["ana"][1])
        home.rename(self.t / "elsewhere")
        self.assertEqual(self.counted("bo"), [f"bo\t1002\t{bo}"])  # it has no home
        home.symlink_to(home)  # a look that fails for root too
        self.assertEqual(self.counted("bo"), [f"bo\t1002\t{bo}", f"ana\t1001\t{ana}"])

    ODD = ("first.last", "Ana", "ana@corp.example", "DOM\\\\ana k")

    def test_any_name_an_account_has_goes_through_the_whole_install(self) -> None:
        self.account("bo", 1002)
        for uid, name in enumerate(self.ODD, 2001):
            self.account(name, uid)
        reads = re.findall(r"while (.*read -r acct uid st)( <&4)?; do", INSTALL)
        self.assertEqual((len(reads), len({r[0] for r in reads})), (4, 1), reads)
        rc, out, _ = self.run_lines(
            f"RUN_ACCOUNT='x y' RUN_UID=1002 RUN_STATE='{self.t}/x y'",
            f'guard_accounts | while {reads[0][0]}; do echo "$acct|$uid|$st"; done',
        )
        want = [("x y", 1002, f"{self.t}/x y")]
        want += [(n, u, f"{h}/{STATE}") for n, (u, h) in self.users.items() if u > 2000]
        self.assertEqual(
            (rc, out.splitlines()), (0, ["|".join(map(str, w)) for w in want])
        )
        self.assertEqual(
            self.end_of_install("bo", team_sync="printf '<%s>' \"$@\"; echo")[-1],
            "".join(f"<{n}>" for n in self.ODD),
        )

    def test_a_stopped_first_setup_is_found_by_any_name(self) -> None:
        record = self.t / "stopped"
        lines = part("first_setup_stopped() {", "# first_setup_synced SYNC_ANSWER")
        synced = part("first_setup_synced() {", "team_sync() {")
        answer = '{"restarted": ["DOM ana"], "deferred": []}'
        rc, out, err = self.run_lines(
            f"FIRST_SETUP_STOPPED={record} PREFIX={self.t}",
            lines,
            synced,
            "id() { echo 7; }",
            'as_user() { case "$*" in *systemd-run*) echo "again $1" ;; esac; }',
            "systemd_out() { :; }",
            "first_setup_stopped 'DOM ana' 7; first_setup_stopped 'x y' 7",
            f"first_setup_synced '{answer}'",
            f"cat {record}",
            "exec 3>&1",
            'as_user() { case "$*" in *systemd-run*) echo "again $1" >&3 ;; esac; }',
            "first_setup_again",
        )
        self.assertEqual((rc, out, err), (0, "x y 7\nagain x y\n", ""))

    def test_with_a_team_the_members_are_counted(self) -> None:
        bo = self.account("bo", 1002)
        self.account("ana", 1001)
        self.team.write_text('{"members": {"bo": {}}}')
        self.assertEqual(self.counted("bo"), [f"bo\t1002\t{bo}"])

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
        self,
        me: str,
        selftest_failed: int = 0,
        phase: str = "apply",
        team_sync: str = 'echo "team_sync $*"',
    ) -> list[str]:
        """what the end of ME's install does for the others"""
        steps = part(
            "MEMBERS_MOVE=1", "# A team box: the installing account is its first"
        )
        rc, out, err = self.run_lines(
            f"ACCOUNT_UID={self.users[me][0]} PHASE={phase} SELFTEST_FAILED={selftest_failed} TEAM=0 WORK={self.t}",
            'warn() { echo "WARN $1: $2"; }',
            'doit() { echo "STEP $1"; shift; "$@"; }',
            f"team_sync() {{ {team_sync}; }}",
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

    def test_one_the_kit_before_cannot_move_and_whose_systemd_is_silent_is_named(
        self,
    ) -> None:
        self.account("bo", 1002)
        self.account("ana", 1001)
        (self.t / "asleep").write_text("ana\ncy\n")
        self.assertEqual(
            self.end_of_install("bo")[-1],
            "WARN other accounts: the systemd of ana,cy did not answer: a reboot moves their service to this kit",
        )

    def test_a_kit_before_that_knows_no_names_leaves_them_to_the_installer(
        self,
    ) -> None:
        """`frostline update --rollback` to 0.3.0 or older: its sync answers for nobody without a team"""
        kit = self.t / "kit"
        (kit / "stack/tools").mkdir(parents=True)
        tool = kit / "stack/tools/frostline_launch.py"
        none = {"restarted": [], "skipped": [], "deferred": [], "processes": ""}
        for answer, by_hand in (
            (none, ["ana", "DOM cy"]),
            (none | {"restarted": ["ana"], "silent": ["DOM cy"]}, []),
            (none | {"deferred": ["DOM cy"]}, ["ana"]),
            (none | {"skipped": ["ana"]}, ["DOM cy"]),
        ):
            with self.subTest(answer=answer):
                tool.write_text(f"import json\nprint(json.dumps({answer!r}))\n")
                rc, out, err = self.run_lines(
                    f"PREFIX={kit} WORK={self.t}",
                    part("team_sync() {", "on_exit() {"),
                    "first_setup_synced() { :; }; id() { echo 7; }",
                    'as_user() { echo "$1:${*: -2}" | tee -a "$WORK/asked" >/dev/null; [ "$1" != "DOM cy" ] || return 1; }',
                    "team_sync ana 'DOM cy'",
                )
                self.assertEqual((rc, err), (0, ""))
                asked = self.t / "asked"
                said = asked.read_text().splitlines() if asked.exists() else []
                restart = (
                    "ana:frostline-mcp-broker.service frostline-forward-broker.service"
                )
                want = ["ana:--user daemon-reload", restart] * ("ana" in by_hand)
                want += ["DOM cy:--user daemon-reload"] * ("DOM cy" in by_hand)
                self.assertEqual(said, want)
                asleep = self.t / "asleep"
                self.assertEqual(
                    asleep.read_text() if asleep.exists() else "",
                    "DOM cy\n" * ("DOM cy" in by_hand),
                )
                asked.unlink(missing_ok=True)
                asleep.unlink(missing_ok=True)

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

    def test_an_uninstall_waits_for_nobody_and_disturbs_no_install(self) -> None:
        locks = self.t / "lock"
        locks.mkdir(mode=0o700)
        block = part('if [ "$MODE" = uninstall ]; then', "  uninstall_account\n")
        with open(locks / "lock", "w") as held:
            for busy in (True, False):
                fcntl.flock(held, fcntl.LOCK_EX if busy else fcntl.LOCK_UN)
                rc, out, err = self.run_lines(
                    f"MODE=uninstall INSTALL_LOCK_DIR={locks}",
                    'id() { echo 0; }; install_lock_holder() { echo "pid 7"; }',
                    part("open_install_lock() {", "install_lock_holder() {"),
                    block + "  echo uninstalls; fi",
                )
                said = "a Frostline install or update is running (pid 7): uninstall when it has ended"
                want = (
                    (1, "", f"install.sh: {said}\n")
                    if busy
                    else (0, "uninstalls\n", "")
                )
                self.assertEqual((rc, out, err), want)

    def outside_the_team(self, me: str, mode: str = "install") -> tuple[int, str]:
        refusal = part("# team_add_command ACCOUNT", "# The state, wrappers")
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
        self.addresses("3: tailscale0    inet 100.101.102.103/32 scope global")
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

    def test_the_command_it_names_works_on_this_machine(self) -> None:
        """`team add` without --host ends with 2 where the members' services listen on 127.0.0.1 alone"""
        self.account("bo", 1002, installed=False)
        self.team.write_text('{"members": {"ana": {}}}')
        lan = "2: eth0    inet 192.0.2.3/24 brd 192.0.2.255 scope global eth0"
        plain, over_ssh = "team add bo", "team add bo --host 127.0.0.1"
        for addresses, listen, wanted in (
            (lan, None, over_ssh),
            (lan + "\n3: tailscale0    inet6 fe80::1/64 scope link", None, over_ssh),
            (lan + "\n3: tailscale0    inet 100.101.102.103/32", None, plain),
            (lan + "\n3: tailscale0    inet6 fd7a:115c:a1e0::53/128", None, plain),
            (lan, "192.0.2.3", plain),
            (lan + "\n3: tailscale0    inet 100.101.102.103/32", "127.0.0.1", over_ssh),
        ):
            with self.subTest(addresses=addresses, listen=listen):
                self.addresses(addresses)
                (self.t / "serve-listen").unlink(missing_ok=True)
                if listen:
                    (self.t / "serve-listen").write_text(listen + "\n")
                said = self.outside_the_team("bo")[1].splitlines()[1]
                self.assertEqual(
                    said, f"    Next: sudo frostline {wanted}   (docs/team.md)"
                )

    def test_one_that_had_frostline_before_the_team_updates(self) -> None:
        self.account("bo", 1002)
        self.team.write_text('{"members": {"ana": {}}}')
        self.assertEqual(self.outside_the_team("bo"), (0, "went-on\n"))

    def test_that_refusal_comes_before_the_lock_the_log_and_every_change(self) -> None:
        at = INSTALL.index("# On a team machine an account outside the team")
        for later in (
            'if [ "$MODE" = install ]; then\n  open_install_lock || exit 1',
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
