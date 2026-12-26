"""review/preview: what the page says in words of a changed screen has to be true. No device."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'preview'))
import diff as D  # noqa: E402
import states as S  # noqa: E402

LONG = 'Your data stays on this phone. We never sell it, and we keep it for '


def row(label: str, y: int, x: int = 200, **more: object) -> dict:
    return {'role': 'text', 'label': label, 'c': [x, y], 'f': [x - 50, y - 10, 100, 20], **more}


def said(before: list, after: list) -> str:
    sides = [S.StateSet('bundle', Path(), [S.State(key, 'a', 'A', 0, S.norm_rows(rows))], None, None) for key, rows in (('k1', before), ('k2', after))]
    return D.in_words(D.diff(*sides)['entries'][0], 9)


class WordsAreTrue(unittest.TestCase):
    def test_a_change_after_the_first_forty_letters(self) -> None:
        self.assertEqual(said([row(LONG + '30 days.', 300)], [row(LONG + '90 days.', 300)]), '“…keep it for 30 days.” is now “…keep it for 90 days.”')
        # it also moved: this was "the same text, laid out differently"
        self.assertEqual(said([row(LONG + '30 days.', 300)], [row(LONG + '90 days.', 320)]), '“…keep it for 30 days.” is now “…keep it for 90 days.”')

    def test_of_three_on_a_line_the_nearest_two_go_together(self) -> None:
        self.assertEqual(said([row('One', 300, 60), row('Two', 300, 200), row('Three', 300, 340)], [row('Zwei', 300, 200), row('Drei', 300, 340)]),
                         '“Two” is now “Zwei”, “Three” is now “Drei”; gone: “One”')

    def test_a_value_that_is_a_label_now_has_not_gone(self) -> None:
        # “2.0” was the zoom's value and is a line of its own now
        before, after = [row('Search', 100), row('Zoom', 200, value='2.0')], [row('2.0', 100), row('Zoom', 300)]
        self.assertEqual(said(before, after), '“Search” is now “2.0”')
        self.assertEqual(said(after, before), '“2.0” is now “Search”')

    def test_a_text_that_is_there_as_often_as_before_is_neither_gone_nor_new(self) -> None:
        self.assertEqual(said([row('A', 100), row('B', 200)], [row('B', 100), row('A', 240)]), 'the same text, laid out differently (4 lines)')
        words = said([row('Search', 100), row('2.0', 200)], [row('2.0', 100), row('Search', 300, role='button')])
        self.assertNotIn('gone', words)
        self.assertNotIn('new:', words)


if __name__ == '__main__':
    unittest.main()
