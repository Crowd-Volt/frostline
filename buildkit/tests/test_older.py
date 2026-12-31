"""Build tools that are older than the Frostline on the machine say so, and no others do"""
import contextlib
import io
import json
import subprocess
import sys
from types import SimpleNamespace
from unittest import mock

from support import ROOT, Case, load, unittest

older = load('swb/older.py')
flb = load('flb')


class Older(Case):
    def said(self, tools, frostline):
        kit, there = self.dir / 'kit', self.dir / 'frostline'
        for path, text in ((kit / 'RELEASE', tools), (there / 'stack/KIT-RELEASE.json', frostline)):
            path.unlink(missing_ok=True)
            if text is not None:
                self.file(path.relative_to(self.dir), text)
        return older.than_frostline(kit, there)

    def test_only_older_tools_are_told(self):
        of = lambda release: json.dumps({'release': release})
        for tools, frostline, told in (('4.40.1\n', of('canon' '4.41.0'), 'from build 4.40.1'), (None, of('canon' '4.41.0'), 'are older'), ('', of('canon' '4.41.0'), 'are older'),
                                       ('4.9.0\n', of('canon' '4.10.0'), 'from build 4.9.0'), ('4.41.0\n', of('canon' '4.41.0'), None), ('4.42.0\n', of('canon' '4.41.0'), None),
                                       (None, None, None), ('4.40.1\n', '{', None), ('4.40.1\n', '[]', None), ('4.40.1\n', of(None), None), ('4.40.1\n', of('my-bootstrap'), None)):
            with self.subTest(tools=tools, frostline=frostline):
                said = self.said(tools, frostline)
                self.assertEqual(said is None, told is None, said)
                self.assertIn(told or '', said or '')

    def test_the_mark_is_the_number_that_the_claim_wrote(self):
        """setup.sh reads it with sed, so the form of the file that holds it is asked here"""
        release = json.loads((ROOT.parent / 'canon/darling/core-changes.json').read_text())['release']
        text = (ROOT / 'toolchain/setup.sh').read_text()
        function = text[text.index('mark_release() {'):]
        function = function[:function.index('\n}\n') + 3]
        for tools, want in ((ROOT, release + '\n'), (self.dir / 'alone', None)):
            (self.dir / 'RELEASE').write_text('1.2.3\n')
            subprocess.run(['bash', '-euo', 'pipefail', '-c', function + 'mark_release'], env={'PATH': '/usr/bin:/bin', 'BUILDKIT': str(tools), 'PREFIX': str(self.dir)}, check=True)
            left = self.dir / 'RELEASE'
            self.assertEqual(left.read_text() if left.exists() else None, want)

    def test_flb_says_it_below_an_error_only(self):
        """The tools of 0.5.1 have no older.py: flb asks its own. Without tools there is nothing to say"""
        self.file('frostline/stack/KIT-RELEASE.json', json.dumps({'release': 'canon' '4.41.0'}))
        here = older.than_frostline

        def said(call, code):
            text = io.StringIO()
            with mock.patch.multiple(flb, KIT=self.dir / 'kit', BKIT=self.dir / 'kit/bin/bkit', command_build=call), contextlib.redirect_stderr(text), \
                    mock.patch.object(sys, 'argv', ['flb', 'build', 'App']), mock.patch.object(flb.older, 'than_frostline', lambda kit: here(kit, self.dir / 'frostline')):
                self.assertEqual(flb.main(), code)
            return text.getvalue().splitlines()
        fails, stops = mock.Mock(side_effect=flb.Fail('the build failed')), mock.Mock(side_effect=KeyboardInterrupt)
        self.assertEqual(said(fails, 1), ['flb: the build failed'])
        self.file('kit/bin/bkit')
        lines = said(fails, 1)
        self.assertEqual((len(lines), lines[0]), (2, 'flb: the build failed'))
        self.assertRegex(lines[1], r'^flb: the build tools in \S+ are older, and Frostline here is build 4\.41\.0\.')
        self.assertEqual(said(lambda options: 3, 3), lines[1:])
        self.assertEqual((said(lambda options: None, 0), said(stops, 130)), ([], []))


if __name__ == '__main__':
    unittest.main()
