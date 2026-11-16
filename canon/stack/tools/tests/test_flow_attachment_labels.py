"""Inline text attachments (U+FFFC) in tree labels match flows written on iOS."""
import unittest
from test_flow_maestro import F


def node(label, i=1):
    return dict(i=i, id=None, label=label, f=[10, 10, 100, 20], c=[60, 20], vis=True)


class AttachmentLabels(unittest.TestCase):
    def test_trailing_icon_matches_ios_pattern(self):
        nodes = [node('Connect your account ￼')]
        for pattern in (r'Connect your account[  ]?', 'Connect your account', 'connect your account'):
            with self.subTest(pattern=pattern):
                self.assertEqual(F.flow_matches(nodes, {'text': pattern}), nodes)

    def test_inner_icon_and_plain_labels(self):
        self.assertTrue(F._name_matches('Pay $20 now', 'Pay ￼$20 now'))
        self.assertTrue(F._name_matches('Buy', 'Buy'))
        self.assertFalse(F._name_matches('Buy', 'Buy now￼'))

    def test_pattern_naming_the_attachment_still_sees_it(self):
        self.assertTrue(F._name_matches('Buy￼', 'Buy￼'))
        self.assertFalse(F._name_matches('Buy￼', 'Buy'))


class EnabledSelector(unittest.TestCase):
    def test_enabled_uses_disabled_mark_when_present(self):
        off = dict(node('Continue', 1), disabled=True)
        on = node('Continue', 2)
        self.assertEqual(F.flow_matches([off, on], {'text': 'Continue', 'enabled': True}), [on])
        self.assertEqual(F.flow_matches([off], {'text': 'Continue', 'enabled': True}), [])
        # enabled: false is not provable on view-walk nodes: no filtering (both stay candidates)
        self.assertEqual(len(F.flow_matches([off, on], {'text': 'Continue', 'enabled': False})), 2)
        self.assertEqual(F.flow_matches([on], {'text': 'Continue', 'enabled': False}), [on])
        self.assertEqual(len(F.flow_matches([off, on], {'text': 'Continue'})), 2)


if __name__ == '__main__':
    unittest.main()
