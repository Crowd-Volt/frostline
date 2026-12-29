"""New Swift files: one may go into the running app when it is certain that the next build takes it."""
import os
import time
import unittest

from live_support import Pretend


class NewFiles(Pretend):
    """A file that came since the app was built. Whoever says that it is in the picture has to know that the next build takes it."""

    MANIFEST = 'let package = Package(name: "App", dependencies: [.package(path: "../Kit")], targets: [.target(name: "App")])'

    def setUp(self):
        super().setUp()
        self.sources = self.project / 'Sources/App'
        self.sources.mkdir(parents=True)
        self.a.unlink()
        self.b.unlink()
        self.a, self.b, self.new_ = (self.sources / n for n in ('A.swift', 'B.swift', 'New.swift'))
        (self.project / 'Package.swift').write_text(self.MANIFEST)
        self.start()

    def start(self, began=None):
        self.new_.unlink(missing_ok=True)
        self.a.write_text('one')
        self.b.write_text('two')
        for f in (self.a, self.b, *self.project.glob('Package*.swift'), *self.project.glob('*/project.pbxproj')):
            os.utime(f, (100, 100))
        log = self.root / 'live.log'
        log.write_text(self.line('App', self.a, self.b))
        return self.engine.base(log, self.project, began)

    def write(self, file, text):
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(text)
        return file

    def test_it_waits_for_who_uses_it_and_goes_along_from_then_on(self):
        self.write(self.new_, 'new_helper')
        self.assertEqual(self.engine.edit([self.new_]), dict(verdict='same'))
        self.a.write_text('helper()')
        self.assertEqual(self.patch(self.a), [['helper()', 'new_helper']])
        self.engine.took(True)
        self.write(self.new_, 'new_helper better')
        self.assertEqual(self.patch(self.new_), [['helper()', 'new_helper better']])
        self.engine.took(True)
        self.b.write_text('b')
        self.assertEqual(self.patch(self.b), [['b']], 'who does not use it goes alone')
        self.b.write_text('b helper')
        self.assertEqual(self.patch(self.b)[0], ['b helper', 'helper()', 'new_helper better'], 'all who use it have the same one')
        self.new_.unlink()
        self.assertEqual(self.engine.edit([self.new_])['reason'], 'New.swift is gone')

    def test_who_uses_it_may_be_saved_first(self):
        self.a.write_text('bad helper')
        self.assertEqual(self.engine.edit([self.a])['verdict'], 'error')
        self.a.write_text('helper')
        self.write(self.new_, 'new_helper')
        self.assertEqual(self.patch(self.a, self.new_), [['helper', 'new_helper']])

    def test_which_files_are_new(self):
        self.assertEqual(set(self.engine.files()), {str(self.a), str(self.b)})
        deep = self.write(self.sources / 'Rows/Big/Row.swift', 'x')
        hidden = [self.write(self.sources / n, 'x') for n in ('.A.swift.swp', '.old/C.swift', 'Media.xcassets/D.swift', 'E.txt', 'F.swift.tmp')]
        self.write(self.new_, 'x')
        self.assertEqual(set(self.engine.files()), {str(f) for f in (self.a, self.b, deep, self.new_)}, hidden)
        later = self.write(self.sources / 'Rows/Later.swift', 'x')
        self.assertIn(str(later), self.engine.files(), 'in a new folder')
        self.assertIs(self.engine._home(str(deep)), self.engine.modules['App'], 'a package takes the folders in its folder too')
        self.start()
        self.assertNotIn(str(deep), self.engine.files(), 'it lay there before, and the app was built without it')

    def test_two_files_in_one_tick_of_the_clock(self):
        self.write(self.new_, 'x')
        self.engine.files()
        stamp = os.stat(self.sources).st_mtime_ns
        other = self.write(self.sources / 'Other.swift', 'x')
        os.utime(self.sources, ns=(stamp, stamp))
        self.assertIn(str(other), self.engine.files())

    def test_it_came_while_the_app_was_being_built(self):
        """The build's own list says that it did not take it."""
        log = self.root / 'live.log'
        time.sleep(0.02)
        began = time.time()
        time.sleep(0.02)
        self.write(self.new_, 'new_helper')
        self.assertEqual(self.engine.base(log, self.project, began)['unknown'], [str(self.new_)])
        self.a.write_text('helper')
        self.assertEqual(self.patch(self.a, self.new_), [['helper', 'new_helper']])

    def test_nobody_guesses_whether_the_project_takes_it(self):
        manifest = self.project / 'Package.swift'
        by_name = 'A.swift /* in Sources */ = {isa = PBXBuildFile}; B.swift; PBXFileSystemSynchronizedRootGroup'
        folders = 'isa = PBXFileSystemSynchronizedRootGroup; path = Sources;'
        project = self.write(self.project / 'App.xcodeproj/project.pbxproj', folders)
        for what, package, listed, other, why in (
            ('a package', self.MANIFEST, None, None, None),
            ('a project that takes folders', None, folders, None, None),
            ('both', self.MANIFEST, folders, None, None),
            (
                'a package that leaves files out',
                self.MANIFEST.replace('name: "App")]', 'name: "App", exclude: ["New.swift"])]'),
                None,
                None,
                'Package.swift picks its files',
            ),
            (
                'a package that lists them',
                self.MANIFEST.replace('name: "App")]', 'name: "App", sources : ["A.swift", "B.swift"])]'),
                None,
                None,
                'Package.swift picks its files',
            ),
            ('a project that says nothing of files', None, 'isa = PBXGroup;', None, 'the project lists each file'),
            ('a project that names each file', None, by_name, None, 'the project lists each file that it takes, and this one not yet'),
            ('one that leaves this one out', None, folders + 'membershipExceptions = (New.swift, );', None, 'the project lists each file'),
            ('one that has another file in two targets', None, folders + 'membershipExceptions = (B.swift, );', None, None),
            ('one that leaves another file out', None, folders + 'membershipExceptions = (Tool.swift, );', 'Tool.swift', None),
            ('nothing', None, None, None, 'nothing around it says what belongs to the app'),
            ('a file beside it that is not the app\'s', self.MANIFEST, None, 'Tool.swift', 'not every file beside it is the app\'s'),
        ):
            with self.subTest(what):
                for file, text in ((manifest, package), (project, listed)):
                    file.unlink(missing_ok=True) if text is None else file.write_text(text)
                (self.sources / 'Tool.swift').unlink(missing_ok=True)
                if other:
                    self.write(self.sources / other, 'x')
                self.start()
                self.write(self.new_, 'new_helper')
                said = self.engine.edit([self.new_])
                self.assertEqual(said['verdict'], 'refused' if why else 'same', said)
                self.assertIn('New.swift is new, and ' + why if why else '', said.get('reason', ''))
        (self.sources / 'Tool.swift').unlink()
        manifest.write_text(self.MANIFEST)
        self.start()
        self.write(self.new_, 'new_helper')
        manifest.write_text(self.MANIFEST + ' ')
        self.assertIn('the project itself changed', self.engine.edit([self.new_])['reason'])

    # as Xcode writes it
    LISTS = '''	objects = {
		01A /* A.swift in Sources */ = {isa = PBXBuildFile; fileRef = 02A /* A.swift */; };
		01B /* B.swift in Sources */ = {isa = PBXBuildFile; fileRef = 02B /* B.swift */; };
		02A /* A.swift */ = {isa = PBXFileReference; fileEncoding = 4; lastKnownFileType = sourcecode.swift; path = A.swift; sourceTree = "<group>"; };
		02B /* B.swift */ = {isa = PBXFileReference; lastKnownFileType = sourcecode.swift; path = B.swift; sourceTree = "<group>"; };
		030 /* App */ = {
			children = (
				02A /* A.swift */,
				02B /* B.swift */,
			);
			path = App;
		};
		031 /* Other */ = {
			children = (
			);
		};
		040 /* Sources */ = {
			files = (
				01A /* A.swift in Sources */,
				01B /* B.swift in Sources */,
			);
		};
		041 /* Sources */ = {
			files = (
			);
		};
	};
'''
    LINES = (
        ('		02A /* A.swift */ = {isa', '		01C /* NewRow.swift in Sources */ = {isa = PBXBuildFile; fileRef = 02C /* NewRow.swift */; };\n'),
        (
            '		030 /* App */',
            '		02C /* NewRow.swift */ = {isa = PBXFileReference; fileEncoding = 4; lastKnownFileType = sourcecode.swift; path = NewRow.swift; sourceTree = "<group>"; };\n',
        ),
        ('				02B /* B.swift */,', '				02C /* NewRow.swift */,\n'),
        ('				01B /* B.swift in', '				01C /* NewRow.swift in Sources */,\n'),
    )

    def listed(self, text, *lines):
        for before, line in lines or self.LINES:
            self.assertEqual(text.count(before), 1, before)
            text = text.replace(before, line + before)
        return text

    def test_a_project_that_lists_its_files_and_now_this_one(self):
        (self.project / 'Package.swift').unlink()
        project = self.write(self.project / 'App.xcodeproj/project.pbxproj', self.LISTS)
        new = self.new_.with_name('NewRow.swift')
        good = self.listed(self.LISTS)

        def ask(text):
            new.unlink(missing_ok=True)
            project.write_text(self.LISTS)
            self.start()
            self.write(new, 'new_helper')
            project.write_text(text)
            return self.engine.edit([new, project])

        self.assertEqual(ask(good), dict(verdict='same'))
        self.assertIn(str(project), self.engine.files())
        self.a.write_text('helper')
        self.assertEqual(self.patch(self.a), [['helper', 'new_helper']])
        self.assertEqual(
            ask(good.replace('fileEncoding = 4; lastKnownFileType = sourcecode.swift; path = NewRow', 'lastKnownFileType = sourcecode.swift; path = NewRow')),
            dict(verdict='same'),
            'as others write it',
        )
        for what, text in (
            ('not yet', self.LISTS),
            ('no target takes it', self.listed(self.LISTS, *self.LINES[:3])),
            ('it is in no group', self.listed(self.LISTS, *self.LINES[:2], self.LINES[3])),
            ('another folder', good.replace('path = NewRow.swift', 'path = Old/NewRow.swift')),
            ('another file', good.replace('path = NewRow.swift', 'path = OldRow.swift')),
            ('another number', good.replace('fileRef = 02C', 'fileRef = 02B')),
            ('the end gone', good[:-4]),
            ('another group', self.listed(self.LISTS, *self.LINES[:2], self.LINES[3], ('			);\n		};\n		040', self.LINES[2][1]))),
            ('another target', self.listed(self.LISTS, *self.LINES[:3], ('			);\n		};\n	};', self.LINES[3][1]))),
            ('two targets', self.listed(good, ('			);\n		};\n	};', self.LINES[3][1]))),
            ('a number twice', good.replace('02C', '02A')),
            ('something else too', good.replace('path = App;', 'path = Apps;')),
            ('a file gone', good.replace('				02B /* B.swift */,\n', '')),
            ('a setting more', good + '\n// x'),
        ):
            with self.subTest(what):
                self.assertEqual(ask(text)['verdict'], 'refused', what)
        ask(good)
        project.write_text(good + ' ')
        self.assertIn('the project itself changed', self.engine.edit([new])['reason'], 'before anybody asks for the project')
        deep = self.write(self.sources / 'Deep/NewRow.swift', 'new_helper')
        new.unlink()
        project.write_text(good)
        self.assertIn('the project lists each file', self.engine.edit([deep])['reason'], 'the list means the file in the folder of the others')
        ask(good)
        project.write_text(self.LISTS)
        self.assertEqual(self.engine.edit([project]), dict(verdict='same'), 'as it was')
        project.write_text(self.LISTS + ' ')
        self.assertEqual(self.engine.edit([project])['reason'], 'the project itself changed')
        new.unlink()
        project.write_text(self.LISTS)
        self.start(50)
        self.assertEqual(self.engine.edit([project])['reason'], 'the project itself changed', 'nobody knows with which text the app was built')


if __name__ == '__main__':
    unittest.main()
