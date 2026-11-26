"""lab 3 v166 (root ruling): the installed `frostline` command hands every call to the service user through sudo, whose
env_reset drops any variable the sudoers drop-in does not keep. Settings the user docs tell people to set must cross that
hop, or say here why they do not. MEASURED lab 3 v165: FROSTLINE_APP_DATA_PERIOD was dropped, so periodic saves always ran
at the 300 s default from a user account."""
import os
import re
import sys
import unittest
from fnmatch import fnmatchcase
from pathlib import Path

TOOLS = Path(__file__).resolve().parents[1]
STACK = TOOLS.parent
CANON = STACK.parent
REPO = CANON.parent
sys.path.insert(0, str(TOOLS))
sys.path.insert(0, str(Path(__file__).resolve().parent))

INSTALL = (STACK / 'kit/install.sh').read_text()

# The docs a user reads (the kit's own copies and the repository's). Internal audits and verdict notes are not here.
USER_DOCS = ['canon/docs/AGENT-INTERFACE.md', 'canon/docs/ALPHA-QUICKSTART.md', 'canon/docs/ALPHA-KNOWN-ISSUES.md',
             'canon/docs/ALPHA-UPDATE.md', 'canon/docs/EXEC.md', 'canon/docs/QUICKSTART.md', 'canon/docs/TIME-SCALE.md',
             'canon/docs/TESTING.md', 'canon/docs/SETUP.md', 'canon/docs/agent/*.md', 'canon/stack/kit/docs/*.md']

# Documented names that stay out of env_keep, each with its reason. A new user-documented FROSTLINE_ name must be kept or
# listed here.
NOT_KEPT = {
    'FROSTLINE_HOME': 'set by the command itself (the kit prefix)',
    'FROSTLINE_STATE': 'set by the command itself (the state folder)',
    'FROSTLINE_CACHE': 'a path; the machine configuration chooses it',
    'FROSTLINE_FFMPEG': 'a program path: the service user would run it',
    'FROSTLINE_OCR_HOME': 'a program path: the service user would run tesseract from it',
    'FROSTLINE_JOURNAL': 'a path the service user would write; the journal is written by the caller-side client',
    'FROSTLINE_MAX_DEVICES': 'machine policy (the administrator sets it for the service user)',
    'FROSTLINE_RUNS_MAX_GB': 'machine policy (the administrator sets it for the service user; it bounds shared state)',
    'FROSTLINE_RUNS_MAX_AGE_H': 'machine policy (the administrator sets it for the service user; it bounds shared state)',
    'FROSTLINE_GC_AUTO': 'machine policy (the administrator sets it for the service user; it bounds shared state)',
    'FROSTLINE_SETUP_CACHE': 'install and setup only (the administrator runs them)',
    'FROSTLINE_NO_METAL_LIBS': 'read by install.sh only',
    'FROSTLINE_AXSW_CONTEXT_AT_POINT': 'an app-child variable: set FROSTLINE_CHILD_ENV_FROSTLINE_AXSW_CONTEXT_AT_POINT (kept)',
    'FROSTLINE_RB_MIN_SCALE': 'an app-child variable: set FROSTLINE_CHILD_ENV_FROSTLINE_RB_MIN_SCALE (kept)',
    'FROSTLINE_MAP': 'set by frostline exec for the program it runs, not by the user',
    'FROSTLINE_MAP0': 'set by frostline exec for the program it runs, not by the user',
    'FROSTLINE_BIN': 'set by the client extension dispatcher for child extensions, not read by the service user',
    'FROSTLINE_JSON': 'set by the client extension dispatcher for child extensions, not read by the service user',
    'FROSTLINE_DEVICE_PROFILE': 'read on the caller side by frostline up, which turns it into the variant token lean before sudo',
    'FROSTLINE_SESSION': 'read on the caller side by frostline_client_main and mapped to --device before sudo',
    'FROSTLINE_SCOREBOARD': 'a folder name in the docs (FROSTLINE_SCOREBOARD/run.py), not a variable',
    'FROSTLINE_TREE_MODAL': 'removed (the docs say it is gone)',
}

# Never kept, whatever the docs say: these choose what the service user runs, reads or writes, or who the caller is.
NEVER = {'FROSTLINE_HOME', 'FROSTLINE_STATE', 'FROSTLINE_CACHE', 'FROSTLINE_FFMPEG', 'FROSTLINE_OCR_HOME', 'FROSTLINE_JOURNAL',
         'FROSTLINE_JOURNAL_VIA', 'FROSTLINE_GATED', 'FROSTLINE_SERVICE_USER', 'FROSTLINE_MAX_DEVICES',
         'FROSTLINE_MIN_FREE_GB', 'FROSTLINE_RUNS_MAX_GB', 'FROSTLINE_RUNS_MAX_AGE_H', 'FROSTLINE_GC_AUTO', 'FROSTLINE_CPUS', 'FROSTLINE_APP_CPUS', 'FROSTLINE_SYSTEM_LINK_ROOT'}


def kept():
    names = []
    draft = INSTALL.split('# SUDOERS_DRAFT_BEGIN', 1)[1].split('# SUDOERS_DRAFT_END', 1)[0]
    for line in draft.splitlines():
        m = re.fullmatch(r'Defaults>\$SVC_USER env_keep \+= "([^"]+)"', line)
        if m:
            names += m.group(1).split()
    return names


def is_kept(name, keep):
    return any(fnmatchcase(name, k) for k in keep)


def documented():
    found = {}
    for pat in USER_DOCS:
        for doc in sorted(REPO.glob(pat)):
            for n in re.findall(r'FROSTLINE_[A-Z0-9_]+', doc.read_text()):
                # a family (FROSTLINE_CHILD_ENV_*) is checked through one member of it
                found.setdefault(n + 'X' if n.endswith('_') else n, doc.relative_to(REPO).as_posix())
    return found


class SudoEnvKeep(unittest.TestCase):
    def test_every_user_documented_setting_is_kept_or_says_why_not(self):
        if not (REPO / 'canon/docs/AGENT-INTERFACE.md').exists():
            self.skipTest('kit layout: the repository docs are not here')
        keep = kept()
        missing = {n: d for n, d in documented().items() if not is_kept(n, keep) and n not in NOT_KEPT}
        self.assertEqual(missing, {}, 'documented settings that sudo drops: keep them in install.sh or add a reason')

    def test_kept_and_not_kept_do_not_overlap(self):
        keep = kept()
        self.assertEqual(sorted(n for n in NOT_KEPT if is_kept(n, keep)), [])

    def test_the_bootstrap_evidence_switch_crosses_sudo_by_its_plain_name(self):
        """active density r2 review of #1179: FROSTLINE_BOOTSTRAP_EVIDENCE_DIR=0 (the flat evidence names) was dropped by sudo from a
        regular account. It is a switch (run.py reads only `0`), so keeping it does not let a caller choose a path."""
        self.assertTrue(is_kept('FROSTLINE_BOOTSTRAP_EVIDENCE_DIR', kept()))
        self.assertNotIn('FROSTLINE_BOOTSTRAP_EVIDENCE_DIR', NEVER)

    def test_the_control_socket_switch_crosses_sudo_and_the_front_filter(self) -> None:
        """root decision 11-25: a member's `up` may opt in to the resident control socket (FROSTLINE_CTRL_SOCKET=1). It is a
        switch, not a path, and stays off unless the caller sets it. The sudo drop-in and the front's own filter must agree, or
        the opt-in dies at whichever hop forgets it."""
        import json
        self.assertTrue(is_kept('FROSTLINE_CTRL_SOCKET', kept()))
        self.assertNotIn('FROSTLINE_CTRL_SOCKET', NEVER)
        self.assertIn('FROSTLINE_CTRL_SOCKET', json.loads((TOOLS / 'verbs/env_keep.json').read_text()))

    def test_the_two_allowlists_match(self) -> None:
        """A setting reaches the command only if both hops keep it: the sudo drop-in and the list the front and the core filter
        by. A name in one list only is dropped at the other, silently. The locale is the one difference: sudo keeps it by its
        own defaults, so the drop-in does not name it."""
        import json
        front = json.loads((TOOLS / 'verbs/env_keep.json').read_text())
        self.assertEqual(sorted(set(front) - {'LANG', 'LC_ALL', 'LC_CTYPE'}), sorted(kept()))
        self.assertEqual(len(front), len(set(front)))
        self.assertEqual(len(kept()), len(set(kept())))

    def test_nothing_that_chooses_a_path_a_program_or_the_caller_is_kept(self):
        keep = kept()
        self.assertEqual(sorted(n for n in NEVER if is_kept(n, keep)), [])
        self.assertNotIn('FROSTLINE_*', keep)

    def test_setup_layout_overrides_are_not_kept(self) -> None:
        keep = kept()
        self.assertFalse(any(name.startswith('FROSTLINE_APFS_') for name in keep))
        for name in ('FROSTLINE_APFS_LAYOUT', 'FROSTLINE_APFS_LAYOUT_SHA256'):
            with self.subTest(name=name):
                self.assertFalse(is_kept(name, keep))

    def test_each_kept_name_is_read_by_the_kit(self):
        if not (REPO / 'runtime').is_dir():
            self.skipTest('kit layout: runtime sources are not here')
        src = []
        for root in (STACK, REPO / 'runtime'):
            for p in root.rglob('*'):
                if p.suffix in ('.py', '.c', '.m', '.sh') and '/tests/' not in p.as_posix() and p.is_file():
                    src.append(p.read_text(errors='replace'))
        text = '\n'.join(src)
        unread = [n for n in kept() if '*' not in n and n not in ('NO_COLOR', 'COLUMNS')
                  and not re.search(r'%s\b' % re.escape(n), text.replace(INSTALL, ''))]
        self.assertEqual(unread, [])

    def test_every_ui_test_switch_the_runner_reads_crosses_sudo(self):
        """w3-fixes r6 (MEASURED lab-m1): FROSTLINE_UITARGET_SHARE_SHEET=0 set for `frostline test` did not reach run.py because
        sudoers kept FROSTLINE_UITEST_* but not FROSTLINE_UITARGET_*. Every FROSTLINE_UITEST_/_UITARGET_ switch run.py reads
        through fl_switch must be kept."""
        run = REPO / 'runtime/demoapp-launch/run.py'
        if not run.exists():
            self.skipTest('kit layout: runtime sources are not here')
        names = sorted(set(re.findall(r"fl_switch\('(FROSTLINE_UI(?:TEST|TARGET)_[A-Z0-9_]+)'", run.read_text(errors='replace'))))
        self.assertIn('FROSTLINE_UITARGET_SHARE_SHEET', names)   # the scan itself still sees the switch this test was written for
        keep = kept()
        self.assertEqual([n for n in names if not is_kept(n, keep)], [])

    def test_runner_off_switches_cross_sudo_by_their_plain_name(self):
        """active density r2 review: the plain FROSTLINE_SW_RASTER_WAIT=spin rollback was dropped by sudo from a regular
        account (only the FROSTLINE_CHILD_ENV_ spelling crossed). Each runner off switch the PRs advertise by its plain
        name must be in the generated sudoers env_keep."""
        keep = kept()
        for name in ('FROSTLINE_SW_RASTER_WAIT',):
            self.assertTrue(is_kept(name, keep), '%s is advertised as a plain switch but sudo would drop it' % name)

    def test_the_period_the_supervisor_reads(self):
        from _scratch import scratch_dir
        os.environ.setdefault('FROSTLINE_HOME', str(STACK.parent))
        os.environ.setdefault('FROSTLINE_STATE', scratch_dir(prefix='fl-envkeep-'))
        sys.argv = ['frostline']
        import frostline_core as F
        self.assertEqual(F._app_data_period(None), 300.0)
        self.assertEqual(F._app_data_period(''), 0.0)
        self.assertEqual(F._app_data_period('0'), 0.0)
        self.assertEqual(F._app_data_period('20'), 20.0)
        self.assertEqual(F._app_data_period('0.01'), 10.0)
        self.assertEqual(F._app_data_period('soon'), 300.0)
        self.assertEqual(F._app_data_period('nan'), 300.0)
        self.assertEqual(F._app_data_period('-5'), 0.0)


if __name__ == '__main__':
    unittest.main()
