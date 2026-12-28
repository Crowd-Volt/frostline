"""swb/bin/ibtool and swb/bin/momc, with a stand-in for fl-ibtool, and the classes of a Core Data model (swb/momc_codegen.py)."""
import plistlib
import sys
import unittest

import support


NIB = '''
words = sys.argv[1:]
source = words[-1]
if "REFUSE" in open(source).read():
    print("%s: error: <vibrancyEffect> is not something it compiles yet" % source)
    sys.exit(1)
import os
name = os.path.splitext(os.path.basename(source))[0]
if "--compile" in words:
    out = words[words.index("--compile") + 1]
elif source.endswith(".storyboard"):
    os.umask(0o077)
    folder = os.path.join(words[words.index("--compilation-directory") + 1], name + ".storyboardc")
    os.makedirs(folder)
    out = os.path.join(folder, "View.nib")
else:
    out = os.path.join(words[words.index("--compilation-directory") + 1], name + ".nib")
open(out, "w").write("nib")
print("%s: warning: something small" % source)
'''
STORYBOARD = '<document toolsVersion="24506" type="com.apple.InterfaceBuilder3.CocoaTouch.Storyboard.XIB" targetRuntime="iOS.CocoaTouch"><scenes/>%s</document>'


class Interfaces(support.Case):
    def setUp(self):
        super().setUp()
        tools = self.kit()
        self.compiler, self.front, self.out = self.stand_in(tools / 'bin/fl-ibtool', NIB), tools / 'swb/bin/ibtool', self.dir / 'out'

    def call(self, *words, code=0):
        return self.run_tool(self.front, *words, code=code).stderr

    def test_a_storyboard_comes_out_whole_and_open_to_others(self):
        source = self.file('Base.lproj/Main.storyboard', STORYBOARD % '')
        said = self.call('--module', 'App', '--minimum-deployment-target', '15.0', '--target-device', 'iphone', '--target-device', 'ipad', '--output-format', 'human-readable-text',
                         '--compilation-directory', self.out, source)
        self.assertIn('Main.storyboard: warning: something small', said)
        nib = self.out / 'Main.storyboardc/View.nib'
        self.assertEqual((nib.read_text(), nib.stat().st_mode & 0o444, nib.parent.stat().st_mode & 0o555), ('nib', 0o444, 0o555))
        self.assertEqual([one.name for one in self.out.iterdir()], ['Main.storyboardc'])
        words, = self.said(self.compiler)
        self.assertEqual([words[number + 1] for number, word in enumerate(words) if word == '--target-device'], ['iphone', 'ipad'])
        self.assertNotIn(str(self.out), words)

    def test_what_the_compiler_refuses_stops_the_build(self):
        source = self.file('Cell.xib', STORYBOARD % '<!-- REFUSE -->')
        self.assertIn('ibtool: error: %s: <vibrancyEffect>' % source, self.call('--compile', self.out / 'Cell.nib', source, code=1))
        self.assertEqual(list(self.out.iterdir()), [])

    def test_constraints_for_something_that_is_not_in_the_file(self):
        rule = '<constraint firstItem="%s" firstAttribute="top" secondItem="page" secondAttribute="top" id="%s"/>'
        page = STORYBOARD.replace('<scenes/>', '<view id="page"/>') % (rule % ('logo', 'up') + rule % ('safe', 'own') + '<guide id="safe"/>')
        source = self.file('Base.lproj/Start.storyboard', page)
        self.stand_in(self.compiler, NIB.replace('open(out, "w").write("nib")', 'open(out, "w").write(source + "\\n" + open(source).read())'))
        said = self.call('--compilation-directory', self.out, source)
        self.assertIn('left out 1 constraints for logo, which is not in the file', said)
        read, _, text = (self.out / 'Start.storyboardc/View.nib').read_text().partition('\n')
        self.assertTrue(read.endswith('/Base.lproj/Start.storyboard'), read)
        self.assertEqual(text, page.replace(rule % ('logo', 'up'), ''))
        self.assertEqual((source.read_text(), [one.name for one in self.out.iterdir()]), (page, ['Start.storyboardc']))
        # what something else in the file names, or an item that is there in a kind nobody knows, is for the compiler to refuse
        for more in ('<outlet destination="up" id="o"/>', '<somethingNew id="logo"/>'):
            self.file('Base.lproj/Start.storyboard', page.replace('</document>', more + '</document>'))
            self.assertNotIn('left out', self.call('--compilation-directory', self.out, source))

    def test_a_document_for_another_system_or_of_an_old_xcode_is_named(self):
        for text, said in ((STORYBOARD.replace('iOS.CocoaTouch', 'MacOSX.Cocoa') % '', 'not for iOS'), (STORYBOARD.replace('iOS.CocoaTouch', 'watchKit') % '', 'not for iOS'), ('<archive/>', 'older'), ('<document', 'Cell.xib')):
            self.assertIn(said, self.call('--compile', self.out / 'Cell.nib', self.file('Cell.xib', text), code=1))
        self.assertEqual(self.said(self.compiler), [])

    def test_the_strings_of_other_languages(self):
        source, strings = self.file('Base.lproj/Main.storyboard', STORYBOARD % ''), self.file('de.lproj/Main.strings', '"a" = "b";')
        words = ['--compilation-directory', self.out, '--companion-strings-file', 'de:%s' % strings, source]
        self.assertIn('nobody said where', self.call(*words, code=1))
        product = self.dir / 'App.app'
        self.call('--fl-companion-strings-directory', product, '--fl-companion-strings-output', product / 'de.lproj/Main.strings', *words)
        self.assertEqual((product / 'de.lproj/Main.strings').read_text(), '"a" = "b";')
        self.call('--fl-companion-strings-directory', self.dir / 'Other', '--fl-companion-strings-output', self.dir / 'Other/fr.lproj/Main.strings', *words)
        self.assertFalse((self.dir / 'Other').exists())

    def test_linking_lays_each_language_into_its_folder(self):
        for region in ('Base.lproj', 'plain'):
            self.file('made/%s/Main.storyboardc/View.nib' % region, region)
        self.call('--link', self.out, self.dir / 'made/Base.lproj/Main.storyboardc', self.dir / 'made/plain/Main.storyboardc')
        self.assertEqual([(self.out / name).read_text() for name in ('Base.lproj/Main.storyboardc/View.nib', 'Main.storyboardc/View.nib')], ['Base.lproj', 'plain'])


class Models(support.Case):
    def setUp(self):
        super().setUp()
        tools = self.kit()
        self.compiler = self.stand_in(tools / 'bin/fl-ibtool', '''
import os, shutil
os.makedirs(sys.argv[-1])
shutil.copy(os.path.join(sys.argv[-2], "M.xcdatamodel/contents"), os.path.join(sys.argv[-1], "M.mom"))''')
        self.front = tools / 'swb/bin/momc'

    def test_a_class_of_the_apps_own_module_gets_its_name(self):
        text = '<model><entity name="Note" representedClassName=".Note"/></model>'
        self.file('M.xcdatamodeld/M.xcdatamodel/contents', text)
        self.run_tool(self.front, '--module', 'App', self.dir / 'M.xcdatamodeld', str(self.dir / 'out') + '/')
        self.assertIn('representedClassName="App.Note"', (self.dir / 'out/M.momd/M.mom').read_text())
        self.assertEqual((self.dir / 'M.xcdatamodeld/M.xcdatamodel/contents').read_text(), text)

    def test_a_plan_names_the_output_and_writes_nothing(self):
        (self.dir / 'out').mkdir()
        done = self.run_tool(self.front, '--dry-run', self.dir / 'M.xcdatamodeld', self.dir / 'out')
        self.assertEqual((done.stdout.strip(), list((self.dir / 'out').iterdir())), (str(self.dir / 'out/M.momd'), []))


MODEL = '''<?xml version="1.0"?><model type="com.apple.IDECoreDataModeler.DataModel"%s><entity name="Person" representedClassName="Person" codeGenerationType="class">
<attribute name="age" attributeType="Integer 16" usesScalarValueType="YES"/><attribute name="score" attributeType="Double" optional="YES"/><attribute name="born" attributeType="Date"/>
<attribute name="look" attributeType="Transformable" customClassName="Look"/><relationship name="pets" toMany="YES" ordered="%s" destinationEntity="Pet"/><fetchedProperty name="old"/></entity>
<entity name="Pet" representedClassName=".Animal" codeGenerationType="category"><relationship name="owner" destinationEntity="Person"/></entity>
<entity name="Child" representedClassName="Child" parentEntity="Person" codeGenerationType="class"/><entity name="Plain" representedClassName="Plain"/></model>'''


class Classes(support.Case):
    def generate(self, language='', ordered='NO', *words):
        self.file('M.xcdatamodeld/B.xcdatamodel/contents', MODEL % (language, ordered))
        self.file('M.xcdatamodeld/A.xcdatamodel/contents', '<model/>')
        self.file('M.xcdatamodeld/.xccurrentversion', plistlib.dumps({'_XCCurrentVersionName': 'B.xcdatamodel'}))
        kit = self.dir / 'kit' if (self.dir / 'kit').exists() else self.kit()
        done = self.run_tool(sys.executable, kit / 'swb/bin/momc', '--action', 'generate', '--swift-version', '6', '--module', 'App', *words, self.dir / 'M.xcdatamodeld', self.dir / 'made', code=None)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.files = {one.name: one.read_text() for one in (self.dir / 'made').glob('*')}
        return done.stdout.split()

    def test_swift(self):
        self.generate()
        self.assertEqual(sorted(self.files), ['Animal+CoreDataProperties.swift', 'Child+CoreDataClass.swift', 'Child+CoreDataProperties.swift', 'M+CoreDataModel.swift', 'Person+CoreDataClass.swift',
                                              'Person+CoreDataProperties.swift'])
        person = self.files['Person+CoreDataProperties.swift']
        for line in ('var age: Int16\n', 'var score: NSNumber?\n', 'var born: Date?\n', 'var look: Look?\n', 'var pets: NSSet?\n', 'var old: [NSFetchRequestResult]\n',
                     '@objc(addPetsObject:) @NSManaged public func addToPets(_ value: Animal)', 'NSFetchRequest<Person>(entityName: "Person")', 'extension Person: Identifiable {}'):
            self.assertIn(line, person)
        self.assertIn('public class Child: Person {}', self.files['Child+CoreDataClass.swift'])
        self.assertNotIn('Identifiable', self.files['Child+CoreDataProperties.swift'], 'its parent is it already')
        self.assertIn('var owner: Person?', self.files['Animal+CoreDataProperties.swift'])
        self.assertIn('NSFetchRequest<Animal>(entityName: "Pet")', self.files['Animal+CoreDataProperties.swift'])

    def test_a_relationship_with_an_order(self):
        self.generate(ordered='YES')
        self.assertIn('var pets: NSOrderedSet?', self.files['Person+CoreDataProperties.swift'])
        self.assertIn('@objc(insertObject:inPetsAtIndex:) @NSManaged public func insertIntoPets(_ value: Animal, at idx: Int)', self.files['Person+CoreDataProperties.swift'])

    def test_objective_c(self):
        self.generate(' sourceLanguage="Objective-C"')
        self.assertIn('@property (nonatomic) int16_t age;', self.files['Person+CoreDataProperties.h'])
        self.assertIn('@property (nullable, nonatomic, retain) NSSet<Animal *> *pets;', self.files['Person+CoreDataProperties.h'])
        self.assertIn('@interface Child : Person', self.files['Child+CoreDataClass.h'])
        self.assertIn('#import "Person+CoreDataClass.h"', self.files['Child+CoreDataClass.h'])
        self.assertIn('@dynamic pets;', self.files['Person+CoreDataProperties.m'])
        self.assertNotIn('M+CoreDataModel.swift', self.files)

    def test_a_class_whose_name_is_none(self):
        for name in ('sub/Made', '2nd', 'App.'):
            with self.subTest(name):
                self.file('N.xcdatamodel/contents', '<model><entity name="Note" representedClassName="%s" codeGenerationType="class"/></model>' % name)
                kit = self.dir / 'kit' if (self.dir / 'kit').exists() else self.kit()
                done = self.run_tool(sys.executable, kit / 'swb/bin/momc', '--action', 'generate', self.dir / 'N.xcdatamodel', self.dir / 'made', code=None)
                self.assertNotEqual(done.returncode, 0)
                self.assertIn('the class of the entity Note', done.stderr)
                self.assertFalse((self.dir / 'made').exists())

    def test_the_names_before_anything_is_written(self):
        named = self.generate('', 'NO', '--dry-run')
        self.assertEqual(self.files, {})
        self.generate()
        self.assertEqual(sorted(one.rpartition('/')[2] for one in named), sorted(self.files))


if __name__ == '__main__':
    unittest.main()
