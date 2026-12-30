"""install.sh --uninstall stops the account's devices and every one of its user units (first-hour, fresh VM 12-11).

`systemctl --user disable --now A B C` is all or nothing: one unit name the box does not have makes systemd refuse the whole
call, so nothing is stopped or disabled. The old uninstall named frostline-ns.service, which no layout has, in that one call:
on a fresh 4.38.34.1 box the core kept running with its unit file deleted (until its watchdog killed it) and the shared-cache
device kept running after "the core's user units are removed".

The function is cut from install.sh and run against a fake `systemctl --user` with systemd's all-or-nothing `disable`, a
`stop` that takes glob patterns, a core whose stop leaves its workers in its cgroup (KillMode=process: on the VM a readahead
replay and a session supervisor outlived it) until `kill`, and a `list-units` that lists what is still active. `rm` only
records what it would remove.
"""

import fnmatch
import subprocess
import tempfile
import unittest
from collections.abc import Sequence
from pathlib import Path

INSTALL = Path(__file__).resolve().parents[2] / "kit" / "install.sh"

# the account's units on a box installed by this kit, and the transient units of a running app device and its helpers
PRESENT = (
    "frostline-core.socket frostline-core.service frostline-gc.timer frostline-gc.service frostline-readahead.service "
    "frostline-serve.service frostline-mcp-broker.socket frostline-mcp-broker.service frostline-forward-broker.socket "
    "frostline-forward-broker.service"
).split()
DEVICE = [
    "ios-linux-app-h85-I-20261211T134209Z-7293d7.service",
    "frostline-helper-20261211T134209Z-7293d7-run.scope",
]

HOLD = "core-switch.lock"
FAKE_SYSTEMCTL = r"""
user_ctl() {   # a user manager with systemd's rules, its state in $UNITS (present units) and $ACTIVE (active ones)
  local verb=$1; shift
  case "$verb" in
    disable)
      [ "$1" = --now ] && shift
      for u in "$@"; do grep -qxF -- "$u" "$UNITS" || { echo "Failed to disable unit: Unit file $u does not exist." >&2; return 1; }; done
      for u in "$@"; do
        # KillMode=process (the core): the stop ends the main process only; its workers stay in the unit's cgroup
        if [ "$u" = frostline-core.service ] && grep -qxF -- "$u" "$ACTIVE"; then echo "$u" >> "$LEFT"; fi
        grep -vxF -- "$u" "$ACTIVE" > "$ACTIVE.n" || true; mv "$ACTIVE.n" "$ACTIVE"; echo "disable $u" >> "$CALLS"; done ;;
    kill)
      grep -vxF -- "$1" "$LEFT" > "$LEFT.n" || true; mv "$LEFT.n" "$LEFT"; echo "kill $1" >> "$CALLS" ;;
    stop)
      python3 -c 'import fnmatch,sys; a=open(sys.argv[1]).read().split(); keep=[u for u in a if not any(fnmatch.fnmatch(u,p) for p in sys.argv[2:])]; open(sys.argv[1],"w").write("".join(x+"\n" for x in keep))' "$ACTIVE" "$@"
      echo "stop $*" >> "$CALLS" ;;
    list-units)
      local pats=(); for a in "$@"; do case "$a" in -*) ;; *) pats+=("$a");; esac; done
      python3 -c 'import fnmatch,sys; [print(u+" loaded active running") for u in open(sys.argv[1]).read().split() if any(fnmatch.fnmatch(u,p) for p in sys.argv[2:])]' "$ACTIVE" "${pats[@]}" ;;
    daemon-reload) echo "daemon-reload" >> "$CALLS" ;;
    *) echo "fake systemctl: $verb" >&2; return 1 ;;
  esac
}
rm() { echo "rm $*" >> "$CALLS"; }
"""


def function() -> str:
    s = INSTALL.read_text()
    i = s.index("ACCOUNT_UNITS='")
    j = s.index("uninstall_account() {", i)
    return s[i : s.index("\n}\n", j) + 3]


class Uninstall(unittest.TestCase):
    def run_uninstall(
        self,
        active: Sequence[str],
        present: Sequence[str] = PRESENT,
        others: str = "true",
        hold: bool = False,
    ) -> tuple[str, list[str], list[str]]:
        """OTHERS: what others_here runs, the other accounts that have Frostline on this machine. HOLD: an install did not finish"""
        t = Path(self.enterContext(tempfile.TemporaryDirectory()))
        units, act, calls, left = t / "units", t / "active", t / "calls", t / "left"
        units.write_text("".join(u + "\n" for u in list(present) + DEVICE))
        act.write_text("".join(u + "\n" for u in active))
        calls.write_text("")
        left.write_text("")
        if hold:
            (t / HOLD).write_text("")
        script = (
            "set -euo pipefail\n"
            f"UNITS={units} ACTIVE={act} CALLS={calls} LEFT={left}\n"
            "ACCOUNT=alice ACCOUNT_UID=1001 PREFIX=/opt/frostline STATE=/home/alice/.local/state/frostline\n"
            + FAKE_SYSTEMCTL
            + f"others_here() {{ {others}; }}\n"
            + function().replace("/etc/frostline/core-switch.lock", str(t / HOLD))
            + "uninstall_account\n"
        )
        r = subprocess.run(
            ["bash", "-c", script], capture_output=True, text=True, timeout=60
        )
        self.assertEqual(r.returncode, 0, r.stderr)
        return (
            r.stdout,
            act.read_text().split() + left.read_text().split(),
            calls.read_text().splitlines(),
        )

    def test_every_unit_and_device_stops(self) -> None:
        out, still, calls = self.run_uninstall(PRESENT[:2] + PRESENT[2:3] + DEVICE)
        self.assertEqual(still, [], "nothing of the account's may keep running")
        for u in PRESENT:
            self.assertIn("disable " + u, calls)
            self.assertIn("rm -f /etc/systemd/user/" + u, calls)
        self.assertNotIn("still running", out)

    def test_the_unit_files_stay_while_another_account_has_frostline(self) -> None:
        """/etc/systemd/user is the machine's: without its files the other account's core never starts again"""
        two = r"printf 'ana\t1002\t/home/ana/s\ncy\t1003\t/home/cy/s\n'"
        for others, named in ((two, "ana, cy"), ("return 1", "could not be read")):
            out, still, calls = self.run_uninstall(PRESENT[:2] + DEVICE, others=others)
            self.assertEqual(still, [])
            for u in PRESENT:
                self.assertIn("disable " + u, calls)
            self.assertEqual(
                [c for c in calls if c.startswith("rm ")],
                [],  # nor the hold of an install that did not finish: it keeps the others' cores off a half-switched kit
            )
            self.assertRegex(out, f"the unit files stay for .*{named}")
            self.assertNotIn("did not finish", out)  # no hold is there
            self.assertRegex(out, f"stays on this machine for .*{named}.*: leave the")
            self.assertNotIn("frostline-extract", out)  # nothing of theirs is offered
            for own in ("frostline-store@1001,", "/home/alice/.local/state/frostline"):
                self.assertIn(own, out)

    def test_the_page_has_the_section_that_the_words_name(self) -> None:
        """what a person who leaves is sent to: the lines take away their own parts and name none that the others use"""
        guide = (INSTALL.parents[3] / "docs/install.md").read_text()
        name = "While another account keeps Frostline"
        self.assertIn(f'docs/install.md \\"{name}\\"', function())
        lines = guide.split(f"### {name}\n", 1)[1].split("```sh\n", 1)[1]
        lines = lines.split("```", 1)[0]
        # MEASURED 12-30: the service has not run since the install (it is for the next boot), so its stop unmounts nothing
        view = lines.index('frostline_store.py detach --uid "$(id -u)"')
        unit = lines.index('disable --now "frostline-store@$(id -u).service"')
        self.assertLess(view, unit)
        self.assertIn("rm -rf ~/.local/state/frostline ", lines)
        for shared in ("/opt/frostline-", "/var/lib/", "/etc/frostline", "nsd", "@*"):
            self.assertNotIn(shared, lines)

    def test_the_hold_of_an_unfinished_install_stays_for_the_others(self) -> None:
        one = r"printf 'ana\t1002\t/home/ana/s\n'"
        for others, stays in ((one, True), ("true", False)):
            out, _, calls = self.run_uninstall(PRESENT[:2], others=others, hold=True)
            hold = [c for c in calls if "core-switch.lock" in c]
            self.assertEqual(hold == [], stays, calls)
            said = "nobody's phones start until one does: ana can run it again"
            self.assertEqual(said in out, stays, out)

    def test_a_box_without_some_units_still_stops_the_rest(self) -> None:
        """a box installed before readahead, serve or the brokers existed has no such unit files: one call naming all of
        them would be refused whole and stop nothing (the reviewer's mutant: the single call over ACCOUNT_UNITS)"""
        absent = {
            "frostline-readahead.service",
            "frostline-serve.service",
            "frostline-mcp-broker.socket",
            "frostline-mcp-broker.service",
            "frostline-forward-broker.socket",
            "frostline-forward-broker.service",
        }
        present = [u for u in PRESENT if u not in absent]
        _, still, calls = self.run_uninstall(present[:3] + DEVICE, present=present)
        self.assertEqual(still, [])
        for u in present:
            self.assertIn("disable " + u, calls)

    def test_the_devices_stop_before_the_core(self) -> None:
        _, _, calls = self.run_uninstall(PRESENT[:2] + DEVICE)
        first_stop = next(i for i, c in enumerate(calls) if c.startswith("stop "))
        self.assertLess(first_stop, calls.index("disable frostline-core.service"))
        self.assertTrue(fnmatch.fnmatch(DEVICE[0], calls[first_stop].split()[1]))

    def test_a_unit_still_running_is_named_and_what_stays_is_listed(self) -> None:
        stuck = "frostline-other.service"  # an active unit the uninstall does not know: it is reported, not hidden
        out, still, _ = self.run_uninstall(PRESENT[:2] + [stuck])
        self.assertEqual(still, [stuck])
        self.assertIn("still running for alice: " + stuck, out)
        for word in (
            "frostline-nsd",
            "frostline-store@1001",
            "/etc/frostline",
            "/opt/frostline-kits",
            "/var/lib/frostline-store",
            "/home/alice/.local/state/frostline",
            "remove it with sudo",
            "/usr/local/bin/frostline",
            "frostline-extract",
            'docs/install.md "Uninstall"',
        ):
            self.assertIn(word, out)


if __name__ == "__main__":
    unittest.main()
