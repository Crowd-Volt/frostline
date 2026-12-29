"""Which installs of npm packages need a `pod install` after them (swb/pods/changed.py), and patches of the project's own that an install took away"""
import json
import shutil

from support import Case, load, unittest

changed = load('swb/pods/changed.py', 'buildkit_pods_changed')


class Look(Case):
    """A project with React Native and one package of JavaScript; then something changes"""
    def setUp(self):
        super().setUp()
        self.says = {'name': 'shop', 'scripts': {'start': 'x'}, 'dependencies': {'react-native': '1.0.0', 'words': '^1.0.0'}}
        self.package('react-native', '1.0.0', **{'React-Core.podspec': 'a', 'scripts/react_native_pods.rb': 'b'})
        self.package('words', '1.0.0')
        self.before = self.look()

    def package(self, name, version, says=None, at='App/node_modules', **files):
        self.file('%s/%s/package.json' % (at, name), json.dumps({'name': name, 'version': version, **(says or {})}))
        for path, text in {'index.js': '', **files}.items():
            self.file('%s/%s/%s' % (at, name, path), text)

    def look(self):
        self.file('App/package.json', json.dumps(self.says))
        return json.loads(json.dumps(changed.look([self.dir / 'App'])))      # as it comes back from the file

    def stay(self):
        """Whether the pods can stay as they are"""
        return changed.same_for_pods(self.before, self.look())

    def test_plain_javascript_that_comes_or_goes(self):
        self.assertTrue(self.stay())
        self.says['dependencies']['@shop/colours'] = '2.0.0'
        self.package('@shop/colours', '2.0.0')
        self.package('deep', '1.0.0', at='App/node_modules/words/node_modules')
        self.assertTrue(self.stay())
        shutil.rmtree(self.dir / 'App/node_modules/words')
        del self.says['dependencies']['words']
        self.assertTrue(self.stay())

    def test_the_first_look(self):
        self.assertFalse(changed.same_for_pods(None, self.before))

    def test_what_cocoapods_or_a_search_for_modules_reads(self):
        for files, says in (({'x.podspec': ''}, {}), ({'ios/x.podspec': ''}, {}), ({'x.podspec.json': '{}'}, {}), ({'expo-module.config.json': '{}'}, {}), ({'react-native.config.js': ''}, {}), ({'tools/pods.rb': ''}, {}),
                            ({}, {'codegenConfig': {'name': 'x'}})):
            for place in ('App/node_modules', 'App/node_modules/words/node_modules'):
                with self.subTest(files, says=says, place=place):
                    self.package('camera', '1.0.0', says, place, **files)
                    self.assertFalse(self.stay())
                    shutil.rmtree(self.dir / place / 'camera')
        self.assertTrue(self.stay())

    def test_a_package_that_is_there_with_something_else_in_it(self):
        self.package('words', '1.0.1')
        self.assertFalse(self.stay(), 'React Native makes the pods with packages of JavaScript too')
        self.package('words', '1.0.0')
        self.assertTrue(self.stay())
        self.package('react-native', '1.0.0', **{'React-Core.podspec': 'another'})
        self.assertFalse(self.stay())

    def test_a_folder_without_a_name_of_a_package(self):
        self.file('App/node_modules/odd/x.js')
        self.assertFalse(self.stay())
        shutil.rmtree(self.dir / 'App/node_modules/odd')
        self.file('App/node_modules/.bin/x')
        self.file('App/node_modules/.package-lock.json', '{}')
        self.assertTrue(self.stay())

    def test_what_the_project_says(self):
        self.says['dependencies']['react-native'] = '^1.0.0'
        self.assertFalse(self.stay())
        self.says['dependencies']['react-native'] = '1.0.0'
        self.says['expo'] = {'autolinking': {'exclude': ['camera']}}
        self.assertFalse(self.stay())
        del self.says['expo']
        self.says['devDependencies'] = {'camera': '1.0.0'}                    # it is not there: nobody knows what it is
        self.assertFalse(self.stay())
        self.package('camera', '1.0.0')
        self.assertTrue(self.stay(), 'a first package in a list that was not there')

    def test_a_native_package_that_the_project_names_only_now(self):
        """It came with another package before, and React Native takes only what the project names itself"""
        self.package('camera', '1.0.0', **{'camera.podspec': ''})
        self.before = self.look()
        self.says['dependencies']['camera'] = '1.0.0'
        self.assertFalse(self.stay())

    def test_a_patch_of_the_project(self):
        self.file('App/patches/words+1.0.0.patch', 'a')
        self.assertFalse(self.stay())
        self.before = self.look()
        self.file('App/patches/words+1.0.0.patch', 'b')
        self.assertFalse(self.stay())

    def test_pnpm(self):
        self.package('blue', '1.0.0', at='App/node_modules/.pnpm/blue@1.0.0/node_modules')
        (self.dir / 'App/node_modules/blue').symlink_to('.pnpm/blue@1.0.0/node_modules/blue')
        self.assertTrue(self.stay())
        self.package('camera', '1.0.0', at='App/node_modules/.pnpm/camera@1.0.0/node_modules', **{'camera.podspec': ''})
        self.assertFalse(self.stay())
        self.before = self.look()
        (self.dir / 'App/node_modules/camera').symlink_to('.pnpm/camera@1.0.0/node_modules/camera')
        self.assertFalse(self.stay(), 'it lay there for another package before')

    def test_a_package_of_the_repository_itself(self):
        self.package('ours', '0.0.0', at='packages', **{'ours.podspec': '', 'ios/One.swift': ''})
        (self.dir / 'App/node_modules/ours').symlink_to(self.dir / 'packages/ours')
        self.assertFalse(self.stay())
        self.before = self.look()
        self.file('packages/ours/ios/build/x.o')
        self.file('packages/ours/node_modules/x/index.js')
        self.file('packages/ours/ios/One.swift', 'what is in it is for the compiler')
        self.assertTrue(self.stay())
        self.file('packages/ours/ios/Two.swift')
        self.assertFalse(self.stay(), 'its version stays, and its project needs the new file')


@unittest.skipUnless(shutil.which('patch'), 'needs patch')
class TakenAway(Case):
    PATCH = '''diff --git a/node_modules/words/index.js b/node_modules/words/index.js
index 1111111..2222222 100644
--- a/node_modules/words/index.js
+++ b/node_modules/words/index.js
@@ -1,2 +1,2 @@
 one
-two
+three
'''

    def test_a_patch_that_is_not_in_its_package(self):
        self.file('App/patches/words+1.0.0.patch', self.PATCH)
        for text, gone in (('one\nthree\n', False), ('one\ntwo\n', True), ('something else\n', False)):
            with self.subTest(text):
                file = self.file('App/node_modules/words/index.js', text)
                self.assertEqual(changed.taken_away([self.dir / 'App']), ['words+1.0.0.patch'] * gone)
                self.assertEqual((file.read_text(), sorted(one.name for one in file.parent.iterdir())), (text, ['index.js']), 'nothing is written')

    def test_a_patch_that_makes_a_file(self):
        self.file('App/patches/words+1.0.0.patch', self.PATCH.replace('--- a/node_modules/words/index.js', '--- /dev/null').replace('@@ -1,2 +1,2 @@\n one\n-two\n', '@@ -0,0 +1 @@\n'))
        self.assertEqual(changed.taken_away([self.dir / 'App']), ['words+1.0.0.patch'])
        self.file('App/node_modules/words/index.js', 'three\n')
        self.assertEqual(changed.taken_away([self.dir / 'App']), [])

    def test_no_patches(self):
        self.assertEqual(changed.taken_away([self.dir]), [])


if __name__ == '__main__':
    unittest.main()
