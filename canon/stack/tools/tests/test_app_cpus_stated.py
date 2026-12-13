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
from _scratch import run_folder_tmp  # noqa: E402

run_folder_tmp()  # fixtures in a device run folder: its guest files are opened beneath it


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



class GuestCpuList(unittest.TestCase):
    """SEC-REV-2519 S4: app_run/result.json is device-written, and its cpu_list reaches _cpu_set inside the member's core
    (with devices/CPUS.lock held): '0-2000000000' built a set of 2e9 ints and the core ran out of memory"""

    def setUp(self) -> None:
        self.td = Path(tempfile.mkdtemp(prefix='app-cpus-guest-'))
        self.app_run = self.td / 'app'
        self.app_run.mkdir()

    def tearDown(self) -> None:
        import shutil
        shutil.rmtree(self.td)

    def plant(self, cpus: object) -> dict:
        (self.app_run / 'result.json').write_text(json.dumps({'cpu_list': {'cpus': cpus}}))
        return {'app_run': str(self.app_run)}

    def test_a_huge_range_never_reaches_the_cpu_set(self) -> None:
        seen = []
        with patch.object(F, '_cpu_set', side_effect=lambda text: seen.append(text) or []):   # never expanded here
            out = F.app_cpus_stated(self.plant('0-2000000000'))
        self.assertNotIn('0-2000000000', seen)
        self.assertIsNone(out['cpus'])

    def test_a_list_that_is_not_text_is_ignored(self) -> None:
        for value in ([0, 1], {'a': 1}, 7, '0-3;rm', '1' * 600):
            out = F.app_cpus_stated(self.plant(value))
            self.assertEqual((out['cpus'], out['count']), (None, None), value)

    def test_the_length_cap_holds_for_a_well_formed_list(self) -> None:
        # SEC-2548 F2: 80 full ranges are a valid shape but 559 characters; without the cap 8 MiB of them stalls the core
        seen = []
        with patch.object(F, '_cpu_set', side_effect=lambda text: seen.append(text) or []):
            out = F.app_cpus_stated(self.plant(','.join(['0-9999'] * 80)))
        self.assertEqual((out['cpus'], seen), (None, []))

    def test_only_four_ascii_digits_per_cpu(self) -> None:
        # SEC-2548 F2: 5 digits and non-ASCII digits are refused
        for value in ('0-99999', '0-999999999', '\u0660-\u0663', '0-9999'):
            out = F.app_cpus_stated(self.plant(value))
            self.assertEqual(out['cpus'], '0-9999' if value == '0-9999' else None, value)

    def test_a_deeply_nested_result_json_is_unreadable(self) -> None:
        # SEC-2548 F1: RecursionError from the decoder broke up
        (self.app_run / 'result.json').write_text('[' * 200000)
        self.assertEqual(F.app_cpus_stated({'app_run': str(self.app_run)})['cpus'], None)

    def test_an_oversized_result_json_is_not_read(self) -> None:
        import frostline_runs as FRU
        with open(self.app_run / 'result.json', 'w') as f:   # valid JSON past the reader's cap
            f.write('{"cpu_list": {"cpus": "4-7"}}')
            f.write(' ' * FRU.GUEST_JSON_MAX)
        self.assertIsNone(F.app_cpus_stated({'app_run': str(self.app_run)})['cpus'])

    def test_a_linked_result_json_is_not_read(self) -> None:
        host = self.td / 'host.json'
        host.write_text(json.dumps({'cpu_list': {'cpus': '4-7'}}))
        os.symlink(host, self.app_run / 'result.json')
        self.assertIsNone(F.app_cpus_stated({'app_run': str(self.app_run)})['cpus'])

    def test_a_count_moves_a_share_device_only_within_the_host(self) -> None:
        share = ('k-d1', {'device': 'd1', 'id': 's-d1', 't_up': 1.0, 'cpus': None, 'app_run': str(self.app_run),
                          'cpu_budget': {'mode': 'share', 'slots': 2}})
        self.plant('0-99')
        moved = []
        with patch.object(F, 'host_cpus', return_value=list(range(8))), \
                patch.object(F, '_sessions_reserving', return_value=[share]), patch.object(F, 'DEVICE', 'new'), \
                patch.object(F, 'repin_device', side_effect=lambda k, x, b, n: moved.append(b) or {'to': b}):
            cpus, _ = F.allocate_cpus('2', 0)
        self.assertEqual(cpus, [6, 7])
        self.assertEqual(moved, [[0, 1, 2, 3, 4, 5]])

if __name__ == '__main__':
    unittest.main()
