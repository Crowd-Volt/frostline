"""App Intents as the build handles them (swb/appintents), with a stand-in for fl-ibtool: what it is asked, where its answer goes and how what is left out is told.
What the answer has to be is tested with the program itself, in fl-ibtool/tests/intents.py."""
import contextlib
import io
import json
import os

import support

TOOL = support.load('swb/appintents/processor.py', 'appintents_processor')
BREW = {'actions': {'Brew': {'identifier': 'Brew'}}, 'entities': {}, 'enums': [], 'generator': {'name': 'x', 'version': ''}, 'queries': {}, 'version': 1}


class Case(support.Case):
    def tool(self, name, *words, code=0):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), support.unittest.mock.patch.dict(os.environ):
            os.environ.pop('FL_LEFT_OUT', None)
            self.assertEqual(TOOL.main(name, [str(word) for word in words]), code, err.getvalue())
        return out.getvalue(), err.getvalue()


class Records(Case):
    def setUp(self):
        super().setUp()
        self.app, self.values = self.dir / 'App.app', self.file('of the app/Brew.swiftconstvalues', '[]')
        self.app.mkdir()

    def made(self, *words, code=0, does=None, **answer):
        """The files of the description, and what is said, when the compiler gives ANSWER"""
        does = does or 'print(%r)' % json.dumps({'actions': None, 'package': None, 'warnings': [], 'errors': [], **answer})
        compiler = self.stand_in(self.dir / 'bin/fl-ibtool', does)
        listing = self.file('values', str(self.values).replace(' ', '\\ ') + '\n')
        with support.unittest.mock.patch.object(TOOL, 'COMPILER', compiler):
            _, said = self.tool('appintentsmetadataprocessor', '--output', self.app, '--module-name', 'App', '--deployment-target', '17.0', '--swift-const-vals-list', listing, '--swift-const-vals-list', listing,
                                '--compile-time-extraction', '--deployment-aware-processing', *words, code=code)
        self.asked = self.said(compiler)[-1]
        return {one.name: json.loads(one.read_text()) for one in self.app.glob('Metadata.appintents/*')}, said

    def test_the_description_of_an_app(self):
        made, said = self.made(actions=BREW, package={'includes': ['4Teas'], 'version': 1})
        self.assertEqual(said, '')
        self.assertEqual(self.asked, ['appintents', '--deployment-target', '17.0', '--phrases-translated', str(self.values)])
        self.assertEqual(made, {'extract.actionsdata': {**BREW, 'generator': TOOL.MADE_BY}, 'extract.packagedata': {'includes': ['4Teas'], 'version': 1}, 'version.json': {'toolsVersion': 'frostline-0.2', 'version': '3.0'}})
        self.assertTrue(os.stat(self.app / 'Metadata.appintents/extract.actionsdata').st_mode & 0o004)

    def test_the_modules_that_an_app_uses(self):
        library, framework = self.file('Teas.build/extract.actionsdata', '{}'), self.file('Pots.framework/Metadata.appintents/extract.actionsdata', '{}')
        lists = ['--static-metadata-file-list', self.file('static', '%s\n%s\n' % (library, self.dir / 'no intents here')), '--metadata-file-list', self.file('dynamic', '%s\n' % framework)]
        self.made('--no-app-shortcuts-localization', '--app-shortcuts-app-name-override', *lists)
        self.assertEqual(self.asked, ['appintents', '--deployment-target', '17.0', '--app-name-optional', '--library', str(library), '--framework', str(framework), str(self.values)])

    def test_what_is_left_out_is_told_and_the_app_builds(self):
        made, said = self.made(actions=BREW, warnings=["/src/Odd.swift:3: warning: 'App.Odd' is not in the description of App Intents, so the system does not find it: the type App.Pot is not supported"])
        self.assertEqual(said, "warning: App Intents: 'App.Odd' is not in the description of App Intents, so the system does not find it: the type App.Pot is not supported (Odd.swift:3)\n")
        self.assertIn('extract.actionsdata', made)

    def test_what_xcode_refuses_stops_the_build_with_its_place(self):
        self.made(actions=BREW)
        wrong = "/src/Brew.swift:7: error: Duplicate AppIntent identifier 'Brew' already exists in 'App.Brew', add a unique persistentIdentifier to avoid this conflict"
        self.assertEqual(self.made(errors=[wrong], code=1), ({}, wrong + '\n'))

    def test_a_module_without_intents_gets_no_folder_and_old_records_go(self):
        self.made(actions=BREW, package={'includes': [], 'version': 1})
        self.assertEqual(self.made(), ({}, ''))
        self.assertFalse((self.app / 'Metadata.appintents').exists())
        made, _ = self.made('--force-metadata-output')
        self.assertEqual((made['extract.actionsdata']['actions'], sorted(made)), ({}, ['extract.actionsdata', 'version.json']))

    def test_a_module_whose_project_lets_the_compiler_say_nothing(self):
        listed = self.values
        self.values = self.dir / 'of the app/Never.swiftconstvalues'             # SWIFT_EMIT_CONST_VALUE_PROTOCOLS = "": the engine names the files all the same, and nobody writes them
        made, said = self.made()
        self.assertEqual((made, said, self.asked), ({}, '', ['appintents', '--deployment-target', '17.0', '--phrases-translated']))
        self.values = listed
        self.made(actions=BREW)
        self.assertEqual(self.asked[-1], str(listed))

    def test_a_call_that_is_not_understood_stops(self):
        self.assertIn('error: App Intents: values: no JSON', self.made(does='sys.exit("fl-ibtool: values: no JSON")', code=1)[1])
        self.assertIn('error: App Intents: the argument x', self.tool('appintentsmetadataprocessor', 'x', code=1)[1])
        self.assertIn('error: App Intents: the call has no --module-name', self.tool('appintentsmetadataprocessor', '--output', self.dir, code=1)[1])
        self.assertIn('read out of its program', self.tool('appintentsmetadataprocessor', '--output', self.dir, '--module-name', 'App', code=1)[1])


class Phrases(Case):
    def checked(self, name, text, *words, code=0, does='print("[]")', metadata=True):
        """The answer of the check for a file, and what it asked the compiler"""
        folder = self.dir / 'Metadata.appintents'
        if metadata:
            self.file(folder / 'extract.actionsdata', '{}')
        compiler = self.stand_in(self.dir / 'bin/fl-ibtool', 'import json, sys; open(%r, "w").write(sys.stdin.read()); %s' % (str(self.dir / 'asked'), does))
        with support.unittest.mock.patch.object(TOOL, 'COMPILER', compiler):
            said, self.wrongly = self.tool('appshortcutstringsprocessor', '--source-file', self.file(name, text), '--input-data-path', folder, *words, code=code)
        self.words = self.said(compiler)[-1] if (self.dir / 'asked').exists() else None
        self.asked = json.loads((self.dir / 'asked').read_text()) if self.words else None
        return json.loads(said) if said else None

    def test_what_is_asked_of_a_strings_file(self):
        text = '/* tea */ "Brew ${applicationName}" = "Kaffee";\n"Say \\"Tea\\"" = "Sag \\U0054ee";\n"Brew ${applicationName}" = "Tee";\n'
        for encoding in ('utf-8', 'utf-16'):
            self.assertEqual(self.checked('AppShortcuts.strings', text.encode(encoding)), [])
            self.assertEqual(self.asked, [['Brew ${applicationName}', [[None, 'Tee']]], ['Say "Tea"', [[None, 'Sag Tee']]]])
        self.assertEqual(self.words, ['appintents', '--phrases-of', str(self.dir / 'Metadata.appintents/extract.actionsdata')])

    def test_what_is_asked_of_a_catalog(self):
        unit = lambda state, text: {'stringUnit': {'state': state, 'value': text}}
        text = json.dumps({'sourceLanguage': 'en', 'strings': {'Brew': {'localizations': {
            'en': unit('translated', 'Brew it'), 'fr': unit('new', 'Brew'), 'de': {'stringSet': {'state': 'translated', 'values': ['Tee', 'Mehr Tee']}}}}, 'Pour': {}}})
        framework = self.file('Pots/extract.actionsdata', '{}')
        self.checked('AppShortcuts.xcstrings', text, '--app-name-override', '--metadata-file-list', self.file('list', '%s\n%s\n' % (framework, self.dir / 'none')))
        self.assertEqual(self.asked, [['Brew', [['de', 'Tee'], ['de', 'Mehr Tee']]], ['Pour', []]])
        self.assertEqual(self.words[3:], ['--app-name-optional', '--framework', str(framework)])

    def test_each_answer_has_its_place(self):
        answers = [{'key': 'Brew', 'message': 'no', 'status': 'error'}, {'key': 'a "b"', 'message': 'unused', 'status': 'warning'}]
        said = self.checked('AppShortcuts.strings', '// Brewing\n"Pour" = "Brew";\n"Brew" = "Tee";\n', code=1, does='print(%r)' % json.dumps(answers))
        self.assertEqual(said, [{'key': 'Brew', 'message': 'no', 'status': 'error', 'path': str(self.dir / 'AppShortcuts.strings'), 'line': 2}])

    def test_files_that_cannot_be_checked(self):
        self.assertEqual([one['status'] for one in self.checked('AppShortcuts.strings', '"a" = "b";', metadata=False)], ['warning'])
        self.assertEqual(self.checked('AssistantIntents.strings', '"a" = "b";'), [])
        self.assertIsNone(self.words)
        self.checked('AppShortcuts.strings', '"a" "b";', code=1)
        self.assertIn('is not "key" = "value";', self.wrongly)
        self.checked('AppShortcuts.xcstrings', '[]', code=1)
        self.assertIn('without its strings', self.wrongly)

    def test_the_language_models_of_an_older_build_go(self):
        app = self.dir / 'App.app'
        for name in ('Metadata.appintents/root.ssu.yaml', 'de.lproj/nlu.appintents/model', 'de.lproj/Localizable.strings'):
            self.file(app / name, 'x')
        self.tool('appintentsnltrainingprocessor', '--product-path', app, '--temp-dir-path', self.dir / 'temp', '--infoplist-path', 'x', '--archive-ssu-assets')
        self.assertEqual(sorted(str(one.relative_to(app)) for one in app.rglob('*') if one.is_file()), ['de.lproj/Localizable.strings'])
        self.assertTrue((self.dir / 'temp/root.ssu.yaml').is_file(), 'the engine waits for this file')


if __name__ == '__main__':
    support.unittest.main()
