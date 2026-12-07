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


class NoBreakSpaces(unittest.TestCase):
    """A flow's text compares U+00A0 as itself, as Maestro does (app-repo Mac run 47902678799 failed this pattern on this
    label; the folded compare passed it). Quotes and case still fold."""
    LABEL = 'Can I cancel my Neon Harbor order and get a\u00a0refund?'

    def test_plain_space_does_not_match_a_no_break_space(self) -> None:
        self.assertFalse(F._name_matches('Can I cancel my Neon Harbor order and get a refund?', self.LABEL))
        self.assertEqual(F.flow_matches([node(self.LABEL)], {'text': 'Can I cancel my Neon Harbor order and get a refund?'}), [])

    def test_patterns_that_name_it_match(self) -> None:
        self.assertTrue(F._name_matches('Can I cancel my Neon Harbor order and get a\u00a0refund?', self.LABEL))
        self.assertTrue(F._name_matches(r'Can I cancel my Neon Harbor order and get a[\u00a0 ]refund\?', self.LABEL))
        self.assertTrue(F._name_matches('can i cancel.*', self.LABEL))

    def test_outer_no_break_spaces_are_kept(self) -> None:
        for label in ('Buy\u00a0', '\u00a0Buy', 'Buy\u202f'):
            with self.subTest(label=label):
                self.assertFalse(F._name_matches('Buy', label))
        self.assertTrue(F._name_matches('Buy', ' Buy\n'))

    def test_exact_match_ranks_by_the_flow_fold(self) -> None:
        exact = dict(i=1, vis=True, c=[50, 50], label='Get a refund?')
        other = dict(i=2, vis=True, c=[50, 100], label='Get a\u00a0refund?', text='Get a refun')
        self.assertEqual(F.flow_matches([exact, other], {'text': 'Get a refund?'}), [exact, other])

    def test_quotes_and_case_still_fold(self) -> None:
        self.assertTrue(F._name_matches("Let's Go!", 'Let\u2019s Go!'))
        self.assertTrue(F._name_matches('LET\u2019S GO!', "Let's Go!"))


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
