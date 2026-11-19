"""canon4.37.6.1: a fast-lane point release (four parts) is named in full by the CLI and by the updater."""
from _scratch import scratch_dir
import json, os, sys, tempfile, unittest
from pathlib import Path
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
import frostline_config as FC
import frostline_update as FU


class ReleasePoint(unittest.TestCase):
    def kit(self, release):
        d = Path(scratch_dir()); (d / 'stack').mkdir()
        (d / 'stack' / 'KIT-FILES.json').write_text(json.dumps({'release': release}))
        return d

    def test_four_parts(self):
        d = self.kit('canon4.37.6.1')
        self.assertEqual(FC.kit_release(d), 'canon 4.37.6.1')
        self.assertEqual(FU.kit_release(d), 'canon 4.37.6.1')

    def test_two_and_three_parts_as_before(self):
        for rel, want in (('canon4.37.6', 'canon 4.37.6'), ('canon4.35', 'canon 4.35')):
            d = self.kit(rel)
            self.assertEqual(FC.kit_release(d), want)
            self.assertEqual(FU.kit_release(d), want)


if __name__ == '__main__':
    unittest.main()
