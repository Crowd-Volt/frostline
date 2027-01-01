"""examples/faults: every app has its twin, and table.py says "caught" only when it saw it. The phone is a stand-in."""
import json
import os
import re
import sys
import unittest

from support import ROOT, Case

FAULTS = ROOT / 'examples/faults'
# what the phone answers: an app that works, one that says what was refused, one that ends, one that cannot start, one whose answer stands only in the log, one that never works
PHONE = '''
import os
from pathlib import Path
at = Path(sys.argv[0] + '.app')
word, rest = sys.argv[3], sys.argv[4:]
if word == 'up':
    if 'UnknownRight' in rest[0] and not at.with_suffix('.late').exists():
        at.with_suffix('.late').touch()
        sys.exit(print(json.dumps({'ok': False, 'error': 'timeout', 'message': 'the real phone: its Home Screen did not come in 120 s'})) or 4)
    at.write_text(rest[0])
    if 'TooNew' in rest[0] and 'Release' in rest[0]:
        sys.exit(print(json.dumps({'ok': False, 'error': {'code': 'app', 'message': 'needs a "newer" iOS'}})) or 5)
app = at.read_text()
kind, name = app.split('/')[-2], app.split('/')[-1].split('.')[0]
bad = kind == 'Release' and name != 'UnknownRight'
if word == 'look':
    if name == 'Push' or name == 'Camera' and bad:
        sys.exit(print(json.dumps({'ok': False, 'error': {'message': 'the app has ended'}})) or 7)
    print(json.dumps({'labels': ['Try', 'Result: not tried' if name == 'Camera' else 'Result: refused: no "folder"' if bad else 'Result: works']}))
if word == 'logs' and name == 'Camera' and not bad:
    print('12:00 fault: works')
'''


class Faults(Case):
    def test_every_app_has_both_configurations_and_says_its_fault(self):
        apps = sorted(one.name for one in (FAULTS / 'Apps').iterdir())
        self.assertGreaterEqual(len(apps), 12)
        project = (FAULTS / 'Faults.xcodeproj/project.pbxproj').read_text()
        for name in apps:
            with self.subTest(name):
                config = (FAULTS / 'Config' / (name + '.xcconfig')).read_text()
                self.assertRegex(config, r'^// The fault: \w')
                code = (FAULTS / 'Apps' / name / 'Fault.swift').read_text()
                self.assertTrue('MENDED' in code or '[config=Mended]' in config or '[config=Release]' in config, 'the two configurations are the same')
                self.assertRegex(project, r'productReference = \w+; productType = "com.apple.product-type.application"')
                self.assertIn('name = %s; productName' % name, project)

    def test_the_table(self):
        self.stand_in(self.dir / 'bin/frostline', PHONE)
        names = 'Camera', 'Push', 'SharedFolder', 'TooNew', 'UnknownRight'
        source = (FAULTS / 'table.py').read_text()
        self.assertEqual(source.count('result(phone, 40)'), 1)
        quick = self.file('faults/table.py', source.replace('result(phone, 40)', 'result(phone, 0)'))
        for part in ('Apps', 'Config'):
            (quick.parent / part).symlink_to(FAULTS / part)

        def call(*words):
            return self.run_tool(sys.executable, quick, *words, env={'PATH': '%s:%s' % (self.dir / 'bin', os.environ['PATH'])}).stdout
        call('run', self.make('out'), '--phone', 'simulated', '--runs', '2', *(word for name in names for word in ('--app', name)))
        rows = [json.loads(line) for line in (self.dir / 'out/runs.jsonl').read_text().splitlines()]
        self.assertEqual(len(rows), 2 * 2 * len(names))
        self.assertEqual([row['app'] for row in rows if row['started_again']], ['UnknownRight'], 'a phone that did not come itself says nothing about the app')
        said = call('show', self.dir / 'out')
        cells = {cell[0]: cell[2] for cell in (re.split(r' *\| *', line.strip('| ')) for line in said.splitlines() if line.startswith('| '))}
        self.assertEqual({name: cells[name] for name in names}, {'Camera': 'yes', 'Push': 'no answer: the mended app does not work there either', 'SharedFolder': 'yes', 'TooNew': 'yes', 'UnknownRight': 'no'})
        self.assertEqual(cells['Health'], 'not run')
        for line in ('- TooNew, simulated phone: no start: needs a "newer" iOS', '- SharedFolder, simulated phone: refused: refused: no "folder"', '- Camera, simulated phone: ended: the app has ended'):
            self.assertIn(line, said)
        words = self.said(self.dir / 'bin/frostline')
        self.assertEqual(words[0][:3], ['--device', 'faults-1', 'up'])
        self.assertTrue(words[0][3].endswith('out/simulator/Release/Camera.app'), words[0][3])
        # one bad run of the twin, and the fault counts as caught no more
        with open(self.dir / 'out/runs.jsonl', 'a') as record:
            record.write(json.dumps(dict(next(row for row in rows if row['app'] == 'SharedFolder' and row['kind'] == 'Mended'), came='ended', words='x')) + '\n')
        self.assertIn('no answer: the mended app works in 1 of 2 runs', call('show', self.dir / 'out'))

    def make(self, name):
        (self.dir / name).mkdir()
        return self.dir / name

    def test_an_app_that_is_not_there(self):
        self.assertIn('no such app: Nothing', self.run_tool(sys.executable, FAULTS / 'table.py', 'run', self.dir, '--app', 'Nothing', code=1).stderr)


if __name__ == '__main__':
    unittest.main()
