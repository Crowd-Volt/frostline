"""swb/bin/exutil: the extension points of ExtensionKit that an app names in its code, against what Xcode's tool wrote for the same code"""
import json
import plistlib

from support import ROOT, Case, unittest

CASES = json.loads((ROOT / 'tests/extension-points.json').read_text())
COMMANDS = {'extension': 'generate-appextension-plist', 'app': 'extract-extension-points'}


class ExtensionPoints(Case):
    def exutil(self, command, types, code=0):
        values = self.file('App.swiftconstvalues', json.dumps(types))
        out = self.dir / 'sub/out.plist'
        out.unlink(missing_ok=True)
        done = self.run_tool(ROOT / 'swb/bin/exutil', command, '--module-name', 'App', '--sdk-root', '/', '--platform-family', 'iOS', '--deployment-target', '27.0',
                             '--bundle-identifier', 'com.example.app', '--output', out, values, code=code)
        return plistlib.loads(out.read_bytes()) if out.exists() else None, done.stderr

    def test_what_is_written(self):
        for name, case in CASES.items():
            if 'messages' not in case:
                for key, command in COMMANDS.items():
                    with self.subTest(name, command=command):
                        self.assertEqual(self.exutil(command, case['values'])[0], case.get(key))

    def test_a_mistake_in_the_code_stops_the_build_with_its_place(self):
        for name, key in ('BoundErrors', 'extension'), ('DefinedErrors', 'app'):
            # As they were recorded: each type alone, because the tool stops at the first mistake
            said = [self.exutil(COMMANDS[key], [one], code=1)[1].strip() for one in CASES[name]['values']]
            self.assertEqual(said, CASES[name]['messages'])

    def test_what_it_does_not_know(self):
        self.assertIn('are known on Linux', self.exutil('validate', [], code=1)[1])


if __name__ == '__main__':
    unittest.main()
