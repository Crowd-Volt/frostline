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


# Runs a front as if swift-build had interrupted it while its work folder is deleted: another step has failed at the same moment.
INTERRUPTED = '''
import runpy, sys, tempfile
class Folder(tempfile.TemporaryDirectory):
    def __exit__(self, *error):
        super().__exit__(*error)
        raise KeyboardInterrupt
tempfile.TemporaryDirectory = Folder
sys.argv = sys.argv[1:]
runpy.run_path(sys.argv[0], run_name='__main__')
'''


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
        done = self.run_tool(sys.executable, '-c', INTERRUPTED, self.front, '--compile', self.out / 'Cell.nib', source, code=None)
        self.assertIn('KeyboardInterrupt', done.stderr)
        self.assertNotIn('SystemExit', done.stderr, 'the engine takes that word for the name of a file')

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

    def test_the_fonts_of_a_page_are_named_in_info_plist(self):
        """Each once, in the order of the file, also one that nothing uses; and only when the engine asks"""
        def named(name, *words, fonts='<array key="Zeta.ttf"><string>Zeta-Regular</string></array><array key="Fonts/Alpha.otf"/><array key="Zeta.ttf"/>'):
            source, part = self.file(name, STORYBOARD % ('<customFonts key="customFonts">%s</customFonts>' % fonts)), self.dir / 'part.plist'
            self.call(*words, '--output-partial-info-plist', part, '--compilation-directory', self.out, source)
            return plistlib.loads(part.read_bytes())
        for name in ('Main.storyboard', 'Cell.xib'):
            self.assertEqual(named(name, '--auto-activate-custom-fonts'), {'UIAppFonts': ['Zeta.ttf', 'Fonts/Alpha.otf']})
            self.assertEqual((named(name), named(name, '--auto-activate-custom-fonts', fonts='')), ({}, {}))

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
assert sys.argv[sys.argv.index("--module") + 1] == "App" if "--module" in sys.argv else True
os.makedirs(sys.argv[-1])
shutil.copy(os.path.join(sys.argv[-2], "M.xcdatamodel/contents"), os.path.join(sys.argv[-1], "M.mom"))''')
        self.front = tools / 'swb/bin/momc'

    def test_the_compiler_gets_the_module_and_the_model_of_the_person(self):
        text = '<model><entity name="Note" representedClassName=".Note"/></model>'      # a class of the app's own module: the compiler writes its name out
        self.file('M.xcdatamodeld/M.xcdatamodel/contents', text)
        self.run_tool(self.front, '--module', 'App', self.dir / 'M.xcdatamodeld', str(self.dir / 'out') + '/')
        self.assertEqual((self.dir / 'out/M.momd/M.mom').read_text(), text)
        for word, code in (('warning', 0), ('error', 1)):
            self.stand_in(self.compiler, 'import os; print(sys.argv[-2] + "/M.xcdatamodel:Note: %s: no attributes"); os.makedirs(sys.argv[-1]); sys.exit(%d)' % (word, code))
            done = self.run_tool(self.front, '--module', 'App', self.dir / 'M.xcdatamodeld', str(self.dir / 'out') + '/', code=code)
            self.assertEqual(done.stderr, '%s/M.xcdatamodeld/M.xcdatamodel:Note: %s: no attributes\n' % (self.dir, word))

    def test_why_a_model_does_not_compile(self):
        """Each reason in the form FILE: error: REASON, the only one that the engine takes for an error with its own words"""
        self.file('M.xcdatamodeld/M.xcdatamodel/contents', '<model/>')
        model = str(self.dir / 'M.xcdatamodeld/M.xcdatamodel')
        for said, wanted in (("error: momc: %s: the model has odd things, which SweetPad's momc doesn't compile yet" % model, '%s: error: the model has odd things, which these tools do not compile yet' % model),
                             ("error: momc: can't read %s/contents: parse error: expected name" % model, '%s/contents: error: parse error: expected name' % model),
                             ('error: momc: no room', '%s.xcdatamodeld: error: no room' % (self.dir / 'M')),
                             ('%s:A.b: error: A.b must have a defined type [2]' % model, None), ('something else', 'something else\n%s.xcdatamodeld: error: momc could not compile it and did not say why' % (self.dir / 'M'))):
            self.stand_in(self.compiler, 'print(%r); sys.exit(1)' % said)
            done = self.run_tool(self.front, self.dir / 'M.xcdatamodeld', str(self.dir / 'out') + '/', code=1)
            self.assertEqual(done.stderr.strip(), wanted or said)
        done = self.run_tool(sys.executable, '-c', INTERRUPTED, self.front, self.dir / 'M.xcdatamodeld', str(self.dir / 'out') + '/', code=None)
        self.assertIn('KeyboardInterrupt', done.stderr)
        self.assertNotIn('SystemExit', done.stderr)

    def test_a_plan_names_the_output_and_writes_nothing(self):
        (self.dir / 'out').mkdir()
        done = self.run_tool(self.front, '--dry-run', self.dir / 'M.xcdatamodeld', self.dir / 'out')
        self.assertEqual((done.stdout.strip(), list((self.dir / 'out').iterdir())), (str(self.dir / 'out/M.momd'), []))


MODEL = '''<?xml version="1.0"?><model type="com.apple.IDECoreDataModeler.DataModel"%s><entity name="Person" representedClassName="Person" codeGenerationType="class">
<attribute name="age" attributeType="Integer 16" usesScalarValueType="YES"/><attribute name="score" attributeType="Double" optional="YES"/><attribute name="born" attributeType="Date"/>
<attribute name="look" attributeType="Transformable" customClassName="Look"/><relationship name="pets" toMany="YES" ordered="%s" destinationEntity="Pet"/><fetchedProperty name="old"/>
<attribute name="shown" attributeType="String" derived="YES" derivationExpression="uppercase:(name)"/><attribute name="months" attributeType="Integer 32" usesScalarValueType="YES" derived="YES"/>
<attribute name="home" attributeType="Composite" composite="Place"/><attribute name="weight" attributeType="Double" usesScalarValueType="NO"/>
<attribute name="seen" attributeType="Date" usesScalarValueType="YES"/><attribute name="place" attributeType="ObjectID"/><relationship name="thing" destinationEntity="Thing"/></entity><composite name="Place"/>
<entity name="Pet" representedClassName=".Animal" codeGenerationType="category"><relationship name="owner" destinationEntity="Person"/></entity>
<entity name="Child" representedClassName="Child" parentEntity="Person" codeGenerationType="class"><attribute name="slept" attributeType="Date" usesScalarValueType="YES"/></entity><entity name="Plain" representedClassName="Plain"/>
<entity name="Thing"/><entity name="Note" representedClassName=".Note" codeGenerationType="class"/></model>'''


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
        self.assertEqual(sorted(self.files), ['Animal+CoreDataProperties.swift', 'Child+CoreDataClass.swift', 'Child+CoreDataProperties.swift', 'M+CoreDataModel.swift', 'Note+CoreDataClass.swift',
                                              'Note+CoreDataProperties.swift', 'Person+CoreDataClass.swift',
                                              'Person+CoreDataProperties.swift'])
        person = self.files['Person+CoreDataProperties.swift']
        for line in ('var age: Int16\n', 'var score: Double\n', 'var weight: NSNumber?\n', 'var seen: TimeInterval\n', 'var place: NSObject?\n', 'var thing: NSManagedObject?\n', 'var born: Date?\n', 'var look: Look?\n', 'var pets: NSSet?\n', 'var home: [String: Any]?\n', '    @NSManaged nonisolated public var shown: String?\n',
                     '@objc(addPetsObject:) @NSManaged nonisolated public func addToPets(_ value: Animal)', 'NSFetchRequest<Person>(entityName: "Person")', 'extension Person: Identifiable {}'):
            self.assertIn(line, person)
        self.assertNotIn('old', person, 'Xcode writes nothing for a fetched property: an app that declares it would have it twice')
        self.assertIn('@objc(Child)\npublic class Child: Person {}', self.files['Child+CoreDataClass.swift'])
        self.assertIn('\n\npublic class Note: NSManagedObject {}', self.files['Note+CoreDataClass.swift'], 'Xcode gives it no plain name')
        self.assertNotIn('Identifiable', self.files['Child+CoreDataProperties.swift'], 'its parent is it already')
        self.assertIn('    @NSManaged nonisolated public var owner: Person?\n', self.files['Animal+CoreDataProperties.swift'])
        for name, line in (('Child', '\npublic import Foundation\n'), ('Animal', '\nimport Foundation\n')):
            self.assertIn(line, self.files[name + '+CoreDataProperties.swift'], 'a TimeInterval is a type of Foundation; a class of the app is none')
        self.assertIn('NSFetchRequest<Animal>(entityName: "Pet")', self.files['Animal+CoreDataProperties.swift'])

    def test_a_relationship_with_an_order(self):
        self.generate(ordered='YES')
        self.assertIn('var pets: NSOrderedSet?', self.files['Person+CoreDataProperties.swift'])
        self.assertIn('@objc(insertObject:inPetsAtIndex:) @NSManaged nonisolated public func insertIntoPets(_ value: Animal, at idx: Int)', self.files['Person+CoreDataProperties.swift'])

    def test_objective_c(self):
        self.generate(' sourceLanguage="Objective-C"')
        self.assertIn('@property (nonatomic) int16_t age;', self.files['Person+CoreDataProperties.h'])
        self.assertIn('@property (nullable, nonatomic, retain) NSSet<Animal *> *pets;', self.files['Person+CoreDataProperties.h'])
        self.assertIn('@interface Child : Person', self.files['Child+CoreDataClass.h'])
        self.assertIn('#import "Person+CoreDataClass.h"', self.files['Child+CoreDataClass.h'])
        self.assertIn('@dynamic pets;', self.files['Person+CoreDataProperties.m'])
        self.assertNotIn('M+CoreDataModel.swift', self.files)
        person = self.files['Person+CoreDataProperties.h']
        for line in ('@property (nonatomic) double score;', '@property (nonatomic) NSTimeInterval seen;', '@property (nullable, nonatomic, copy) NSNumber *weight;',
                     '@property (nullable, nonatomic, retain) NSObject *place;', '@property (nullable, nonatomic, retain) NSManagedObject *thing;', '@property (nullable, readonly, nonatomic, copy) NSString *shown;', '@property (readonly, nonatomic) int32_t months;',
                     '@property (nullable, nonatomic, copy) NSDictionary <NSString *, id> *home;', '@property (nullable, nonatomic, copy) NSDate *born;', '#import "Person+CoreDataClass.h"\n\nNS_ASSUME',
                     '+ (NSFetchRequest<Person *> *)fetchRequest;'):
            self.assertIn(line, person)
        self.assertNotIn('old', person)
        self.assertIn('+ (NSFetchRequest<Child *> *)fetchRequest NS_SWIFT_NAME(fetchRequest());', self.files['Child+CoreDataProperties.h'], 'for Swift only where no other class inherits it')
        self.assertIn('\n@class Animal, Look, NSObject;\n', self.files['Person+CoreDataClass.h'])
        self.assertNotIn('@class', self.files['Child+CoreDataClass.h'])
        properties, accessors = person.split('@interface Person (CoreDataGeneratedAccessors)')
        self.assertNotIn('addPets', properties, 'the compiler would miss its implementation')
        self.assertIn('- (void)addPetsObject:(Animal *)value;', accessors)

    def test_objective_c_has_one_header_for_the_whole_model(self):
        self.generate(' sourceLanguage="Objective-C"')
        self.assertIn('#import "Person+CoreDataClass.h"\n#import "Animal+CoreDataProperties.h"\n#import "Child+CoreDataClass.h"\n', self.files['M+CoreDataModel.h'])
        self.assertIn('#import "M+CoreDataModel.h"', self.files['M+CoreDataModel.m'])

    def test_an_entity_without_a_class_gets_none(self):
        """Xcode writes no class for it, also when the editor says that it should, and where others lead to it stands the general one"""
        self.file('N.xcdatamodel/contents', '<model><entity name="Note" representedClassName="Note" codeGenerationType="class"><relationship name="tags" toMany="YES" destinationEntity="Tag"/></entity>'
                  '<entity name="Tag" codeGenerationType="class"/><entity name="Mark" representedClassName="" codeGenerationType="class"/></model>')
        self.run_tool(sys.executable, self.kit() / 'swb/bin/momc', '--action', 'generate', self.dir / 'N.xcdatamodel', self.dir / 'made')
        self.assertEqual(sorted(one.name for one in (self.dir / 'made').iterdir()), ['N+CoreDataModel.swift', 'Note+CoreDataClass.swift', 'Note+CoreDataProperties.swift'])
        self.assertIn('func addToTags(_ value: NSManagedObject)', (self.dir / 'made/Note+CoreDataProperties.swift').read_text())
        self.assertIn('public typealias NFoundationFrameworkSet = NSSet\n', (self.dir / 'made/N+CoreDataModel.swift').read_text())

    def test_classes_of_another_module(self):
        self.file('N.xcdatamodel/contents', '<model><entity name="Note" representedClassName="Note" codeGenerationType="category"><attribute name="look" attributeType="Transformable" customClassName="Shapes.Look"/>'
                  '<attribute name="own" attributeType="Transformable" customClassName=".Mark"/><relationship name="tag" destinationEntity="Tag"/></entity><entity name="Tag" representedClassName="Labels.Tag"/></model>')
        self.run_tool(sys.executable, self.kit() / 'swb/bin/momc', '--action', 'generate', self.dir / 'N.xcdatamodel', self.dir / 'made')
        note = (self.dir / 'made/Note+CoreDataProperties.swift').read_text()
        for line in ('\nimport Labels\nimport Shapes\n', 'var look: Look?\n', 'var own: Mark?\n', 'var tag: Tag?\n'):
            self.assertIn(line, note)

    def test_a_class_whose_name_is_none(self):
        for name in ('sub/Made', '2nd', 'App.'):
            with self.subTest(name):
                self.file('N.xcdatamodel/contents', '<model><entity name="Note" representedClassName="%s" codeGenerationType="class"/></model>' % name)
                kit = self.dir / 'kit' if (self.dir / 'kit').exists() else self.kit()
                done = self.run_tool(sys.executable, kit / 'swb/bin/momc', '--action', 'generate', self.dir / 'N.xcdatamodel', self.dir / 'made', code=None)
                self.assertNotIn('Traceback', done.stderr)
                self.assertNotEqual(done.returncode, 0)
                self.assertIn('the class of the entity Note', done.stderr)
                self.assertFalse((self.dir / 'made').exists())

    def test_a_model_that_is_no_xml(self):
        self.file('N.xcdatamodel/contents', '<model')
        done = self.run_tool(sys.executable, self.kit() / 'swb/bin/momc', '--dry-run', '--action', 'generate', self.dir / 'N.xcdatamodel', self.dir / 'made', code=1)
        self.assertRegex(done.stderr, r'^error: the data model \S+N\.xcdatamodel cannot be read: [^\n]*\n$')

    def test_the_names_before_anything_is_written(self):
        named = self.generate('', 'NO', '--dry-run')
        self.assertEqual(self.files, {})
        self.generate()
        self.assertEqual(sorted(one.rpartition('/')[2] for one in named), sorted(self.files))


if __name__ == '__main__':
    unittest.main()
