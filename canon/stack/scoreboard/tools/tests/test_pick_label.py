"""lab 4 L4-0148: run.py's exact tap_label and tap_any pick the node tap-label would (buttons, topmost), casefold."""
import importlib.util, pathlib, unittest

RUN = pathlib.Path(__file__).resolve().parents[2] / 'run.py'
spec = importlib.util.spec_from_file_location('sb_run', RUN)
R = importlib.util.module_from_spec(spec)
spec.loader.exec_module(R)


def node(i, label, button=False, c=(1, 1)):
    return {'i': i, 'label': label, 'button': button, 'c': list(c)}


class PickLabel(unittest.TestCase):
    def test_sheet_action_over_nav_bar(self):   # Kodi: nav bar Play first in order, the action sheet's Play last
        nodes = [node(87, 'Play', True, (376, 84)), node(88, 'play', True, (376, 84)), node(106, 'Play', True, (201, 746)),
                 node(107, 'Play', True, (201, 746)), node(108, 'Play', False, (201, 746))]
        self.assertEqual(R.pick_label(nodes, 'Play')['i'], 107)
        self.assertEqual(R.find_label(nodes, 'Play', False)['i'], 87)   # the old pick

    def test_button_over_host(self):   # ScriptWidget: the bar host (not a button) spans both items
        nodes = [node(76, 'Run Preview', False, (343, 84)), node(77, 'Run Preview', True, (320, 84)), node(78, 'Create Widget', True)]
        self.assertEqual(R.pick_label(nodes, 'Run Preview')['i'], 77)

    def test_casefold_exact_before_contains(self):
        nodes = [node(5, 'Drag'), node(6, 'Drag', True), node(9, 'Dragon', True)]
        self.assertEqual(R.pick_label(nodes, 'drag')['i'], 6)
        self.assertIsNone(R.pick_label([node(1, 'Dragon')], 'drag'))
        self.assertEqual(R.pick_label([node(1, 'Dragon')], 'drag', contains=True)['i'], 1)

    def test_needs_a_tap_point(self):
        self.assertIsNone(R.pick_label([{'i': 1, 'label': 'Start', 'button': True}], 'Start'))


if __name__ == '__main__':
    unittest.main()
