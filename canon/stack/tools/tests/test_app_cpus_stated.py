"""lab 3 v131: `up` states the app's CPU budget (app_cpus) and `--cpus N` is a count of dedicated CPUs."""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from _scratch import scratch_dir

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ['FROSTLINE_HOME'] = str(Path(__file__).resolve().parents[2])
os.environ.setdefault('FROSTLINE_STATE', scratch_dir(prefix='app-cpus-'))
sys.argv = ['frostline']
import frostline_core as F


class AppCpusStated(unittest.TestCase):
    def test_runner_record_wins_and_is_written(self):
        with tempfile.TemporaryDirectory() as td:
            app_run = Path(td) / 'app'; app_run.mkdir()
            (app_run / 'result.json').write_text(json.dumps({'cpu_list': {'cpus': '4-7'}}))
            with patch.dict(os.environ, {'FROSTLINE_RESERVE_ON_8': '1'}):
                out = F.app_cpus_stated({'app_run': str(app_run)}, td)
            self.assertEqual((out['cpus'], out['count'], out['mode'], out['stable']), ('4-7', 4, 'runner-default', False))
            self.assertEqual(out['env'], {'FROSTLINE_RESERVE_ON_8': '1'})
            self.assertEqual(json.loads((Path(td) / 'cpu-budget.json').read_text())['cpus'], '4-7')

    def test_count_budget_is_stable(self):
        out = F.app_cpus_stated({'cpu_budget': {'mode': 'count', 'cpus': '2,5-6'}})
        self.assertEqual((out['count'], out['stable']), (3, True))

    def test_count_larger_than_host_is_refused(self):
        with patch.object(F, 'host_cpus', return_value=[0, 1, 2, 3]):
            with self.assertRaises(F.Fail):
                F.allocate_cpus('9', None)

    def test_count_takes_the_highest_free_cpus(self):
        with patch.object(F, 'host_cpus', return_value=list(range(8))), patch.object(F, '_sessions_reserving', return_value=[]):
            cpus, rec = F.allocate_cpus('3', None)
        self.assertEqual((cpus, rec['mode'], rec['cpus']), ([5, 6, 7], 'count', '5-7'))


if __name__ == '__main__':
    unittest.main()
