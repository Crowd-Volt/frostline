"""The list of what Xcode wrote for the pages in fl-ibtool/tests/pages, without a compiler: that it can be read, and that a value that is lost is seen. smoke.sh of fl-ibtool compiles them."""
import sys

from support import ROOT, unittest

sys.path.insert(0, str(ROOT / 'fl-ibtool/tests'))
import compare  # noqa: E402
import pages  # noqa: E402
import values  # noqa: E402


class Pages(unittest.TestCase):
    def test_every_source_has_its_values_and_every_line_of_gaps_its_source(self):
        sources = {one.name for one in pages.PAGES.iterdir() if one.suffix in ('.storyboard', '.xib')}
        self.assertGreater(len(sources), 70)
        self.assertEqual({source for _, _, _, source in pages.cases()}, sources)
        made = {(target, (folder + '/' if folder else '') + source) for target, folder, _, source in pages.cases()}
        self.assertLessEqual({tuple(line.split('\t')[:2]) for line in (pages.PAGES / 'gaps.tsv').read_text().splitlines()}, made)

    def test_the_words_can_be_read_again(self):
        """Every page is read, and is no other than itself."""
        for source in ('Menus.storyboard', 'Cell.xib', 'Variations.storyboard'):
            for files in pages.wanted(source).values():
                for name, words in files.items():
                    if name.endswith('.nib'):
                        with self.subTest(source=source, file=name):
                            self.assertEqual(compare.compare(values.Page(words), values.Page(words)), [])

    def test_a_value_that_is_lost_or_another_is_seen(self):
        words = pages.wanted('Cell.xib')[('17.0', '-')]['Cell.nib']
        whole = values.Page(words)
        for before, after, kind in ((' UIOpaque=T', '', 'missing'), (' UIOpaque=T', ' UIOpaque=F', 'value'), (' UIOpaque=T', ' UIOpaque=T UIAlpha=0.5f', 'extra')):
            self.assertIn(before, words)
            with self.subTest(kind=kind):
                self.assertEqual({one[0] for one in compare.compare(values.Page(words.replace(before, after, 1)), whole)}, {kind})


if __name__ == '__main__':
    unittest.main()
