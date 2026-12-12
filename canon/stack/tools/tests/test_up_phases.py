"""up reports intervals from this run and leaves missing observations unknown."""
import argparse
import json
import os
import unittest
from pathlib import Path
from unittest import mock

from _scratch import scratch_dir
from test_wait import F


class UpPhases(unittest.TestCase):
    def test_own_run_measures_non_overlapping_phases_and_live_cache_admission(self):
        root = Path(scratch_dir(self.addCleanup, prefix='fl-up-phases-'))
        controller = root / 'controller-runs' / 'app-h85-I-20261210T120000Z-00a1b2'   # its unit's (SEC-2632 F1); root: the state
        controller.mkdir(parents=True, mode=0o700)
        controller.parent.chmod(0o700)   # as launch.py makes them (SEC-2703 N-1)
        self.enterContext(mock.patch.object(F, 'R', root))
        self.enterContext(mock.patch.dict(os.environ, {'FROSTLINE_STATE': str(root)}))   # the controllers' state root
        (controller / 'app.stderr').write_text('frostline-preparation {bad json}\n' + ''.join(
            'frostline-preparation ' + json.dumps(dict(stage=stage, elapsed_s=elapsed)) + '\n'
            for stage, elapsed in [('prefix-created', 0.5), ('app-view-ready', 1.25), ('dyld-cache-admitted', 1.4)]))
        session = dict(t_up=100, run=str(root), ready_at=109, ui=True, unit='ios-linux-app-h85-I-20261210T120000Z-00a1b2', boot=dict(
            launch_start=2.0, app_proc=5.0, milestones={'did-finish-launching': 7.0}, first_frame=7.5))
        self.assertEqual(F.up_phase_times(session, root), {
            'prepare_s': 2.0, 'device_boot_s': 2.25, 'install_s': 0.75, 'launch_s': 2.0, 'first_frame_s': 0.5,
            'settle_s': 1.5, 'cache_admitted': True})

    def test_missing_or_unordered_marks_do_not_invent_seconds(self):
        session = dict(t_up=100, boot=dict(launch_start=0.5, milestones={'did-finish-launching': 7}, first_frame=6))
        result = F.up_phase_times(session, None)
        self.assertEqual(result, dict(F.up_phase_times(), prepare_s=0.5))

    def test_refusal_returns_the_same_fields_with_unknown_values(self):
        from frostline_commands import up_effects

        with mock.patch.object(up_effects, 'launch', side_effect=F.Fail('usage', 'invalid app')):
            with self.assertRaises(F.Fail) as raised:
                up_effects.execute(argparse.Namespace(), F.CommandHost(vars(F)))
        self.assertEqual(raised.exception.extra['phases'], F.up_phase_times())
