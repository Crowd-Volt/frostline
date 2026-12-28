"""`flb xcodebuild test` gives the words of its line to `flb test` (swb/commands/test.py): the folder, the settings and the number of jobs. None may get lost on the way."""
import os
import unittest.mock
from pathlib import Path

from support import Case, unittest
from test_flb import flb
import xcodeline


class Words(Case):
    def test_they_reach_the_build(self):
        (self.dir / 'App.xcodeproj/xcshareddata/xcschemes').mkdir(parents=True)
        self.file('App.xcodeproj/xcshareddata/xcschemes/App.xcscheme', '<Scheme version="1.7"><BuildAction/><TestAction buildConfiguration="Beta"/></Scheme>')
        call, tests, project = flb.ours('commands.xcodebuild').Call, flb.ours('commands.test'), {'name': 'AppTests', 'app': 'App', 'product': 'AppTests.xctest', 'kind': 'hosted', 'sources': []}
        line = xcodeline.Line(['test', '-project', str(self.dir / 'App.xcodeproj'), '-scheme', 'App', '-sdk', 'iphonesimulator', '-derivedDataPath', str(self.dir / 'out'), '-jobs', '2', '-only-testing:AppTests/A', 'WORD=b c'])
        one = call(line)
        one.path, seen = self.dir / 'App.xcodeproj', []

        def instead(options):
            seen.append(options)
            given = tests.Tests(options.path, options)
            with unittest.mock.patch.object(given, 'test_files'), unittest.mock.patch.object(tests, 'run') as run, self.assertRaisesRegex(flb.Fail, 'its bundle AppTests.xctest is not there'):
                given.targets(Path(options.path), [project])
            self.words = [str(word) for word in run.call_args.args[0][1:]]
            return 1
        with unittest.mock.patch.object(tests, 'test', instead), unittest.mock.patch.object(flb.ours('schemes'), 'has_configuration'), unittest.mock.patch.dict(os.environ, {'FLB_CACHE': str(self.dir / 'cache')}):
            flb.the_words.cache_clear() if hasattr(flb.the_words, 'cache_clear') else None
            self.assertEqual(one.test(), 65)
        self.assertEqual((seen[0].scheme, seen[0].only, seen[0].config), ('App', ['AppTests/A'], 'Beta'))
        self.assertEqual(self.words[:5], ['swb', '--data', str(self.dir / 'out'), '--jobs', '2'])
        self.assertEqual(self.words[-2:], ['Beta', 'WORD=b c'])


if __name__ == '__main__':
    unittest.main()
