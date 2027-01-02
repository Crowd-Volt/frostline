"""Dart files that a generator of the project makes and the repository does not keep: which of them the app needs, and the command that makes them"""
import json
import os
import sys

from support import ROOT, Case, unittest

sys.path.insert(0, str(ROOT / 'swb'))
from flutter import generated  # noqa: E402


class Project(Case):
    def setUp(self):
        super().setUp()
        self.top, self.packages = self.dir / 'repo', []
        (self.top / '.git').mkdir(parents=True)
        self.package('app', '.')

    def write(self, name, text=''):
        return self.file(self.top / name, text)

    def package(self, name, folder, runner=True):
        self.write(folder + '/pubspec.yaml', 'name: %s\ndev_dependencies:\n%s' % (name, '  build_runner: ^2.4.0\n' if runner else '  lints: any\n'))
        self.packages.append({'name': name, 'rootUri': os.path.relpath(self.top / folder, self.top / '.dart_tool'), 'packageUri': 'lib/'})
        self.write('.dart_tool/package_config.json', json.dumps({'configVersion': 2, 'packages': self.packages}))

    def missing(self, entry='lib/main.dart'):
        return {os.path.relpath(root, self.top): [os.path.relpath(one, self.top) for files in steps.values() for one in files] for root, steps in generated.missing(self.top, entry).items()}


class Missing(Project):
    def test_a_part_that_is_not_there(self):
        self.write('lib/main.dart', "// a note; import 'x';\nimport 'package:flutter/material.dart';\nimport 'model.dart';\nvoid main() {}\n")
        self.write('lib/model.dart', "library model;\n\nimport 'package:json_annotation/json_annotation.dart';\n\npart 'model.g.dart';\npart \"model.freezed.dart\";\nclass A {}\n")
        self.assertEqual(self.missing(), {'.': ['lib/model.g.dart', 'lib/model.freezed.dart']})
        self.write('lib/model.g.dart', "part of 'model.dart';\n")
        self.write('lib/model.freezed.dart', "part of 'model.dart';\n")
        self.assertEqual(self.missing(), {})

    def test_a_file_that_the_app_does_not_reach_is_no_reason_to_stop(self):
        self.write('lib/main.dart', 'void main() {}\n')
        self.write('lib/old.dart', "part 'old.g.dart';\n")
        self.assertEqual(self.missing(), {})
        self.assertEqual(self.missing('lib/old.dart'), {'.': ['lib/old.g.dart']})

    def test_words_that_are_no_import(self):
        self.write('lib/main.dart', "/* import 'a.g.dart'; */\nvoid main() { print('''\nimport 'b.g.dart';\n'''); }\nconst x = \"part 'c.g.dart';\";\n")
        self.assertEqual(self.missing(), {})

    def test_another_package_of_the_project(self):
        self.package('core', 'packages/core')
        self.write('lib/main.dart', "import 'package:core/core.dart' as core show A;\n")
        self.write('packages/core/lib/core.dart', "export 'src/a.dart' hide B;\n")
        self.write('packages/core/lib/src/a.dart', "part 'a.g.dart';\n")
        self.assertEqual(self.missing(), {'packages/core': ['packages/core/lib/src/a.g.dart']})

    def test_a_package_from_the_cache_is_not_the_projects(self):
        self.package('theirs', '.pub-cache/hosted/theirs')
        self.write('lib/main.dart', "import 'package:theirs/theirs.dart';\n")
        self.write('.pub-cache/hosted/theirs/lib/theirs.dart', "part 'theirs.g.dart';\n")
        self.assertEqual(self.missing(), {})

    def test_an_import_from_the_top_begins_at_lib(self):
        self.package('core', 'packages/core')
        self.write('lib/main.dart', "import '/api/geocoder.g.dart';\nimport '/pages/map%20view.dart';\nimport 'package:core/core.dart';\n")
        self.write('lib/pages/map view.dart', "import '/api/geocoder.g.dart';\nimport '../../../state.dart';\n")
        self.write('lib/state.dart', "part 'state.freezed.dart';\n")
        self.write('packages/core/lib/core.dart', "import '/src/words.g.dart';\n")
        self.assertEqual(self.missing(), {'.': ['lib/api/geocoder.g.dart', 'lib/state.freezed.dart'], 'packages/core': ['packages/core/lib/src/words.g.dart']})

    def test_outside_lib_an_import_is_a_path(self):
        self.write('bin/tool.dart', "import '/lib/none.g.dart';\nimport '../gen/more%20words.g.dart';\n")
        self.assertEqual(self.missing('bin/tool.dart'), {'.': ['gen/more words.g.dart']})

    def test_an_import_with_a_condition_takes_what_an_ios_app_takes(self):
        self.write('lib/main.dart', "import 'stub.g.dart'\n    if (dart.library.io) 'io.dart'\n    if (dart.library.js_interop) 'web.g.dart';\nimport 'web2.dart' if (dart.library.html) 'web2.g.dart';\n"
                                    "import 'x.g.dart' if (some.thing) 'y.g.dart';\n")
        self.write('lib/io.dart')
        self.write('lib/web2.dart')
        self.assertEqual(self.missing(), {})

    def test_what_no_step_of_the_project_makes(self):
        self.package('plain', 'packages/plain', runner=False)
        self.write('lib/main.dart', "import 'gone.dart';\nimport 'api.pb.dart';\nimport 'l10n/app_localizations.dart';\nimport 'package:plain/a.g.dart';\nimport 'l10n/words.g.dart';\n")
        self.write('l10n.yaml', 'arb-dir: lib/l10n\noutput-localization-file: words.g.dart\n')         # Flutter makes this one in the build
        self.assertEqual(self.missing(), {})

    def test_the_file_of_slang(self):
        self.write('lib/main.dart', "import 'i18n/strings.g.dart';\nimport 'i18n/words.g.dart';\npart 'main.g.dart';\n")
        both = 'dependencies:\n  slang: ^4.7.0\n  slang_flutter: any\ndev_dependencies:\n  build_runner: any\n'

        def steps():
            return {step: [one.name for one in files] for step, files in generated.missing(self.top).get(self.top, {}).items()}
        self.write('pubspec.yaml', both)
        self.assertEqual(steps(), {'slang': ['strings.g.dart'], 'build_runner': ['words.g.dart', 'main.g.dart']})
        for config in ('slang.yaml', 'build.yaml'):
            file = self.write(config, 'input_directory: lib/i18n\n  output_file_name: words.g.dart # x\n')
            self.assertEqual(steps(), {'build_runner': ['strings.g.dart', 'main.g.dart'], 'slang': ['words.g.dart']}, config)
            file.unlink()
        self.write('pubspec.yaml', both + '  slang_build_runner: any\n')
        self.assertEqual(list(steps()), ['build_runner'])
        self.write('pubspec.yaml', 'dependencies:\n  slang: any\n')
        self.assertEqual(steps(), {'slang': ['strings.g.dart']})

    def test_the_file_of_intl_utils(self):
        self.write('lib/main.dart', "import 'generated/l10n.dart';\nimport 'words/l10n.dart';\npart 'main.g.dart';\n")
        dev = 'dev_dependencies:\n  build_runner: any\n  intl_utils: any\n'

        def steps():
            return {step: [one.relative_to(self.top / 'lib').as_posix() for one in files] for step, files in generated.missing(self.top).get(self.top, {}).items()}
        self.write('pubspec.yaml', dev)
        self.assertEqual(steps(), {'build_runner': ['main.g.dart']})
        self.write('pubspec.yaml', dev + 'flutter_intl:\n  enabled: true\n')
        self.assertEqual(steps(), {'intl_utils': ['generated/l10n.dart'], 'build_runner': ['main.g.dart']})
        self.write('pubspec.yaml', dev + 'flutter_intl:\n  enabled: true\n  output_dir: lib/words\n')
        self.assertEqual(steps(), {'intl_utils': ['words/l10n.dart'], 'build_runner': ['main.g.dart']})
        self.assertEqual(generated.command(self.top, self.top, 'intl_utils')[0], 'dart run intl_utils:generate')

    def test_no_app_and_no_list_of_packages(self):
        self.assertEqual(self.missing(), {})
        self.write('lib/main.dart', "part 'main.g.dart';\n")
        (self.top / '.dart_tool/package_config.json').unlink()
        self.assertEqual(self.missing(), {})


class Said(Project):
    def setUp(self):
        super().setUp()
        self.write('lib/main.dart', "part 'main.g.dart';\npart 'main.freezed.dart';\n")

    def refusal(self):
        return generated.refusal(generated.missing(self.top), self.top, self.dir / 'flutter bin')

    def ways(self):
        return [line.strip().removeprefix('cd %s' % self.top) for line in self.refusal().splitlines() if line.startswith('  cd ')]

    def test_what_a_person_reads(self):
        self.assertEqual(self.refusal(), "lib/main.g.dart and 1 more file that the app imports are not in the project. A generator of the project makes them, on a Mac too. Run it first, then build again:\n"
                         "  cd %s && dart run build_runner build --delete-conflicting-outputs\nWithout a Flutter of your own, put the one that flb fetched on your PATH before that: export PATH='%s/flutter bin':$PATH" % (self.top, self.dir))
        self.write('lib/main.dart', "part 'main.g.dart';\n")
        self.assertIn('lib/main.g.dart that the app imports is not in the project. A generator of the project makes it,', self.refusal())

    def test_the_way_of_the_project(self):
        self.write('.fvmrc', '{}')
        self.assertEqual(self.ways(), [' && fvm dart run build_runner build --delete-conflicting-outputs'])         # without a terminal it would stop at a question
        melos = self.write('melos.yaml', 'name: x\nscripts:\n  analyze: melos exec dart analyze\n  # generate: build_runner\n  gen:code:\n    run: |\n      melos exec -- dart run build_runner build\n    description: files\n')
        self.assertEqual(self.ways(), [' && melos run gen:code'])
        melos.unlink()
        self.write('Makefile', 'X := 1\nall: gen\n\ttrue\n\ngen:\n\tflutter pub run build_runner build -d\n')
        self.assertEqual(self.ways(), [' && make gen'])
        self.write('Makefile', 'gen:\n\t# build_runner is run by hand\n\ttrue\n')
        self.assertEqual(self.ways(), [' && fvm dart run build_runner build --delete-conflicting-outputs'])

    def test_a_script_that_waits_for_the_next_save_is_not_named(self):
        runs = ' && dart run build_runner build --delete-conflicting-outputs'
        self.write('Makefile', 'gen:\n\tflutter pub run build_runner watch -d -v\n')
        self.assertEqual(self.ways(), [runs], 'it makes the files and never ends')
        self.write('Makefile', 'gen:\n\tdart run build_runner build\n\tdart run build_runner -v watch\n')
        self.assertEqual(self.ways(), [runs])
        self.write('Makefile', 'watch:\n\tdart run build_runner watch\n\ngen:\n\tdart run build_runner build -o watch\n')
        self.assertEqual(self.ways(), [' && make gen'])
        self.write('melos.yaml', 'name: x\nscripts:\n  serve: dart run build_runner serve\n  once: dart run build_runner build\n')
        self.assertEqual(self.ways(), [' && melos run once'])

    def test_two_steps(self):
        self.write('pubspec.yaml', 'dependencies:\n  slang: any\ndev_dependencies:\n  build_runner: any\n')
        self.write('Makefile', 'gen:\n\tdart run build_runner build\n')
        self.write('lib/main.dart', "import 'strings.g.dart';\npart 'main.g.dart';\n")
        self.assertEqual(self.ways(), [' && make gen', ' && dart run slang'])

    def test_another_folder(self):
        self.package('core', 'packages/core')
        self.write('lib/main.dart', "import 'package:core/a.g.dart';\n")
        self.assertEqual(self.ways(), ['/packages/core && dart run build_runner build --delete-conflicting-outputs'])


if __name__ == '__main__':
    unittest.main()
