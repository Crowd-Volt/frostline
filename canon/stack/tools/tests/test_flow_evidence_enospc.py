"""lab 4 (inbox/tooling/FROM-lab4-flow-errno28-no-path.md): a flow died with "[Errno 28] No space left on device" and no path while saving failure evidence.
Evidence is a courtesy: it must not replace the step's own failure, and an OSError must name the operation, the path and the room left.
Run: python3 -m unittest canon/stack/tools/tests/test_flow_evidence_enospc.py"""
import errno
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

from _scratch import scratch_dir

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))
os.environ.setdefault('FROSTLINE_HOME', str(HERE.parent))
os.environ.setdefault('FROSTLINE_STATE', scratch_dir(prefix='fl-enospc-'))
sys.argv = ['frostline']
sys.dont_write_bytecode = True
import frostline_errors as ERR  # noqa: E402


class OsErrorWhere(unittest.TestCase):
    def setUp(self):
        self.d = Path(scratch_dir(self.addCleanup, prefix='fl-enospc-d-'))

    def test_a_full_disk_names_the_operation_the_file_and_the_room_left(self):
        e = OSError(errno.ENOSPC, 'No space left on device', str(self.d / 'failure.png'))
        msg, extra = ERR.oserror_where(e, 'writing the failure screenshot')
        self.assertIn('while writing the failure screenshot', msg)
        self.assertIn(str(self.d / 'failure.png'), msg)
        self.assertIn('No space left on device', msg)
        self.assertRegex(msg, r'has [0-9.]+ GB free')
        self.assertEqual(extra['operation'], 'writing the failure screenshot')
        self.assertIn('free_gb', extra['mount'])

    def test_a_path_that_does_not_exist_yet_reports_its_parents_mount(self):
        self.assertEqual(ERR.mount_space(self.d / 'a' / 'b' / 'c')['path'], str(self.d))

    def test_another_error_does_not_pretend_the_disk_is_full(self):
        msg, _ = ERR.oserror_where(OSError(errno.EACCES, 'Permission denied', '/x/y'), 'writing report.json')
        self.assertNotIn('GB free', msg)
        self.assertIn('Permission denied', msg)


class FlowFailureEvidence(unittest.TestCase):
    def test_the_evidence_of_a_failed_step_never_hides_the_failure(self):
        import frostline_core as F
        run = Path(scratch_dir(self.addCleanup, prefix='fl-enospc-run-'))
        w = F.Expect.__new__(F.Expect)
        w.s, w.step = {'run': str(run)}, 'step one'
        with mock.patch.object(F, 'frame_bytes', return_value=b'x'), mock.patch.object(F, 'png_bytes', return_value=b'png'), \
                mock.patch.object(Path, 'write_bytes', side_effect=OSError(errno.ENOSPC, 'No space left on device', str(run / 'expect' / 'x.png'))):
            out = w._evidence(None)
        self.assertIn('evidence not saved', out['evidence_error'])
        self.assertIn('No space left on device', out['evidence_error'])
        self.assertIn(str(run / 'expect'), out['evidence_error'])

    def test_the_flow_failure_screenshot_is_evidence_not_the_flow_s_cause_of_death(self):
        import frostline_core as F
        d = Path(scratch_dir(self.addCleanup, prefix='fl-enospc-flow-'))
        failure = {}
        with mock.patch.object(Path, 'write_bytes', side_effect=OSError(errno.ENOSPC, 'No space left on device')):
            self.assertFalse(F.save_evidence(d / 'failure.png', b'png', failure, 'the failure screenshot'))
        self.assertIn('while writing the failure screenshot', failure['evidence_error'])
        self.assertIn(str(d / 'failure.png'), failure['evidence_error'])
        self.assertRegex(failure['evidence_error'], r'GB free')
        self.assertTrue(F.save_evidence(d / 'ok.png', b'png', failure, 'x'))
        self.assertEqual((d / 'ok.png').read_bytes(), b'png')


class WhereTheRoomWent(unittest.TestCase):
    """lab 4 asks 2 and 3: `doctor` says how much room each file system the run wrote to has, and the session sample carries the device prefix tmpfs use"""

    def test_doctor_names_every_file_system_once_with_free_space_and_inodes(self):
        import frostline_core as F
        d = Path(scratch_dir(self.addCleanup, prefix='fl-disk-'))
        (d / 'run').mkdir()
        (d / 'prefix').mkdir()
        with mock.patch.object(F, 'R', d):
            rows = F.doctor_disk(str(d / 'run'), {'prefix': str(d / 'prefix'), 'frames': str(d / 'prefix')})
        self.assertGreaterEqual(len(rows), 1)
        self.assertEqual(len({r['mount'] for r in rows}), len(rows), 'one row per file system')
        for r in rows:
            self.assertIn('free_gb', r)
            self.assertIn('inodes_free_pct', r)
            self.assertIn(r['what'], ('run record', 'device prefix', 'device frames', 'state tmp'))

    def test_the_sampler_writes_the_prefix_free_space(self):
        import subprocess
        script = (HERE / 'sample.sh').read_text()
        self.assertIn('prefix_free_kb', script)
        self.assertIn('prefix_used_pct', script)
        self.assertEqual(subprocess.run(['bash', '-n', str(HERE / 'sample.sh')], capture_output=True).returncode, 0)
        snippet = 'P=/tmp; PF=$(df -Pk "$P" 2>/dev/null | awk \'NR==2{gsub("%","",$5); print $4","$5}\'); echo "${PF%%,*} ${PF##*,}"'
        free, used = subprocess.run(['bash', '-c', snippet], capture_output=True, text=True).stdout.split()
        self.assertTrue(free.isdigit() and used.isdigit())


if __name__ == '__main__':
    unittest.main()
