"""Core ML models: what a model takes and gives, the classes for it, and the compiler on a phone (swb/coreml, swb/onphone.py)."""
import json
import plistlib

import phone
import support

MODEL, GENERATE = support.load('swb/coreml/model.py', 'model'), support.load('swb/coreml/generate.py', 'generate')
EXAMPLE = support.load('examples/tiles/make-files.py', 'tiles_files')
FLOAT32, DOUBLE, INT32, FLOAT16 = 65568, 65600, 131104, 65552          # ArrayFeatureType.ArrayDataType
GRAY, BGR = 10, 30                                                     # ImageFeatureType.ColorSpace
field = EXAMPLE.field


def shape(*sizes):
    return b''.join(EXAMPLE.varint(size) for size in sizes)


def feature(name, kind, text=b'', optional=False):
    return field(1, name.encode()) + (field(2, text) if text else b'') + field(3, kind + (field(1000, 1) if optional else b''))


WHOLE, NUMBER, TEXT = field(1, b''), field(2, b''), field(3, b'')
IMAGE = field(4, field(1, 16) + field(2, 12) + field(3, BGR))
TENSOR, HALF = field(5, field(1, shape(1, 2, 3)) + field(2, FLOAT32)), field(5, field(1, shape(2, 2)) + field(2, FLOAT16))
SCORES, WORDS = field(6, field(1, b'')), field(7, field(3, b'') + field(101, field(1, 1) + field(2, 16)))


def model(version, inputs, outputs):
    return field(1, version) + field(2, b''.join(field(1, one) for one in inputs) + b''.join(field(10, one) for one in outputs)) + field(555, field(10, b'Mine'))


def every():
    return model(4, [feature('age', WHOLE, b'In years'), feature('class', NUMBER), feature('note', TEXT), feature('photo', IMAGE), feature('tensor', TENSOR), feature('scores', SCORES), feature('words', WORDS)],
                 [feature('label', TEXT), feature('chances', field(6, field(2, b''))), feature('picture', field(4, field(1, 8) + field(2, 8) + field(3, GRAY)))])


# Core ML's compiler, which says here what it was given
COMPILER = '''
import sys
from pathlib import Path
source, out, platform, target = Path(sys.argv[1]), Path(sys.argv[2]), *sys.argv[3:]
if b'refuse' in source.name.encode():
    print('error the model has no layers'); sys.exit(1)
made = out / (source.stem + '.mlmodelc'); made.mkdir()
(made / 'coremldata.bin').write_text('%s %s %d' % (platform, target, len(source.read_bytes()) if source.is_file() else -1))
print('warning an old model')
'''


class Compile(phone.OnPhone):
    PROGRAMS = {'flcoreml': COMPILER}

    def test_a_model_is_compiled_on_one_phone_and_only_once(self):
        source = self.file('A.mlmodel', EXAMPLE.line(3, 1))
        for time in 1, 2:
            out = self.dir / ('out%d' % time)
            done = self.tool('coremlc', 'compile', source, out, '--platform', 'ios', '--deployment-target', '17.0', '--output-partial-info-plist', out / 'info.plist')
            self.assertEqual((out / 'A.mlmodelc/coremldata.bin').read_text(), 'ios 17.0 %d' % source.stat().st_size)
            self.assertIn('A.mlmodel: warning: an old model', done.stderr, 'a warning is said in every build')
            self.assertEqual(done.stdout, '%s\n' % (out / 'A.mlmodelc/coremldata.bin'))
            self.assertEqual(plistlib.loads((out / 'info.plist').read_bytes()), {'LSBundleContainsCoreMLmlmodelc': True})
        self.assertEqual(self.asked(), ['up', 'run'])
        source.write_bytes(EXAMPLE.line(4, 1))
        self.tool('coremlc', 'compile', source, self.dir / 'out1')
        self.assertEqual(self.asked(), ['up', 'run', 'run'], 'another model, and the phone is still up')
        self.file(self.tools / 'on-phone/flcoreml', COMPILER + '# another version\n')
        self.tool('coremlc', 'compile', source, self.dir / 'out1')
        self.assertEqual(len(self.asked()), 4, 'what an older program made is not taken')

    def test_a_package_is_read_with_everything_in_it(self):
        EXAMPLE.package(self.dir / 'P.mlpackage', EXAMPLE.line(3, 1, version=6))
        self.tool('coremlc', 'compile', self.dir / 'P.mlpackage', self.dir / 'out')
        (self.dir / 'P.mlpackage/Data/com.apple.CoreML/weights.bin').write_bytes(b'new')
        self.tool('coremlc', 'compile', self.dir / 'P.mlpackage', self.dir / 'out')
        self.assertEqual(self.asked(), ['up', 'run', 'run'])

    def test_what_goes_wrong_is_said_with_the_file_and_not_kept(self):
        source = self.file('refuse.mlmodel', EXAMPLE.line(3, 1))
        for _ in 1, 2:
            self.assertIn("refuse.mlmodel: error: Core ML's compiler: the model has no layers", self.tool('coremlc', 'compile', source, self.dir / 'out', code=1).stderr)
        self.assertEqual(self.asked(), ['up', 'run', 'run'])
        self.assertIn('needs a key of Apple', self.tool('coremlc', 'compile', source, self.dir / 'out', '--encrypt', 'k', code=1).stderr)
        self.assertIn('no .mlmodel file', self.tool('coremlc', 'compile', self.file('x.txt'), self.dir / 'out', code=1).stderr)
        self.assertFalse((self.dir / 'out/refuse.mlmodelc').exists())

    def test_without_a_phone_the_build_says_what_to_do(self):
        source = self.file('A.mlmodel', EXAMPLE.line(3, 1))
        self.file('frostline.log.broken')
        said = self.tool('coremlc', 'compile', source, self.dir / 'out', code=1).stderr
        self.assertIn("A.mlmodel: error: a Core ML model is compiled by iOS itself, on a phone of Frostline's", said)
        self.assertIn('no runtime is installed. frostline setup', said)
        self.env['FROSTLINE'] = str(self.dir / 'nothing')
        self.assertIn('Frostline is not installed here', self.tool('coremlc', 'compile', source, self.dir / 'out', code=1).stderr)
        self.env['FROSTLINE'] = str(self.dir / 'bin/frostline')
        (self.tools / 'on-phone/flcoreml').unlink()
        self.assertIn('run buildkit/toolchain/setup.sh again', self.tool('coremlc', 'compile', source, self.dir / 'out', code=1).stderr)

    def test_the_classes_need_no_phone(self):
        source = self.file('A.mlmodel', EXAMPLE.line(3, 1))
        for words, names in ((['--language', 'Swift', '--swift-version', '5'], ['A.swift']), (['--language', 'Objective-C'], ['A.h', 'A.m'])):
            told = self.tool('coremlc', 'generate', source, self.dir / 'out', *words, '--dry-run', 'yes')
            self.assertEqual(told.stdout.split(), [str(self.dir / 'out' / name) for name in names], 'the engine asks for the names before it plans the build')
            self.assertFalse((self.dir / 'out').exists())
            self.tool('coremlc', 'generate', source, self.dir / 'out', *words)
            self.assertEqual(sorted(one.name for one in (self.dir / 'out').iterdir()), names)
            support.shutil.rmtree(self.dir / 'out')
        self.assertEqual(self.asked(), [])

    def test_the_engine_finds_a_version_in_the_file(self):
        self.assertRegex((support.ROOT / 'swb/coreml/coremlc.py').read_text(), r'(?m)^# @\(#\)PROGRAM:coremlc  PROJECT:coremlc-[0-9.]+$')


class Interface(support.Case):
    def load(self, data):
        return MODEL.load(self.file('M.mlmodel', data))

    def test_what_a_model_takes_and_gives(self):
        found = self.load(every())
        self.assertEqual([(one['name'], one['kind']) for one in found['inputs']], [('age', 'int64'), ('class', 'double'), ('note', 'string'), ('photo', 'image'), ('tensor', 'array'), ('scores', 'dictionary'), ('words', 'sequence')])
        self.assertEqual([one['kind'] for one in found['outputs']], ['string', 'dictionary', 'image'])

    def test_a_broken_model_is_refused_in_words(self):
        number = feature('x', NUMBER)
        for data, words in ((every()[:40], 'truncated'), (field(1, 1), 'expected one Core ML model description'), (model(1, [number, number], [number]), 'duplicate feature name: x'),
                            (model(1, [], []), 'no input or output'), (model(8, [number], [feature('s', field(8, b''))]), 'stateful'), (model(1, [feature('', NUMBER)], [number]), 'unsupported feature name'),
                            (model(1, [feature('y', field(9, b''))], [number]), 'no single known type'), (b'\xff' * 12, 'protobuf')):
            with self.subTest(words), self.assertRaisesRegex(ValueError, words):
                self.load(data)

    def test_a_package_stays_in_its_folder(self):
        package = self.dir / 'P.mlpackage'
        EXAMPLE.package(package, EXAMPLE.line(3, 1))
        self.assertEqual(MODEL.load(package)['inputs'][0]['name'], 'x')
        (package / 'Data/link').symlink_to('/etc/passwd')
        with self.assertRaisesRegex(ValueError, 'symbolic link: Data/link'):
            MODEL.load(package)
        (package / 'Data/link').unlink()
        manifest = json.loads((package / 'Manifest.json').read_text())
        self.file('outside', EXAMPLE.line(3, 1))
        next(iter(manifest['itemInfoEntries'].values()))['path'] = '../../outside'
        (package / 'Manifest.json').write_text(json.dumps(manifest))
        with self.assertRaisesRegex(ValueError, 'not a file inside its Data folder'):
            MODEL.load(package)


class Classes(support.Case):
    def swift(self, data, **options):
        return GENERATE.swift('Mine', MODEL.load(self.file('M.mlmodel', data)), **options)

    def test_every_type_has_its_form(self):
        code = self.swift(every())
        for text in ('var age: Int64', 'var class_: Double', 'var note: String', 'var photo: CVPixelBuffer', 'var tensor: MLMultiArray', 'var scores: [Int64 : Double]', 'var words: [String]', '/// In years', 'var chances: [String : Double]'):
            self.assertTrue(text in code, text)
        header, body = GENERATE.objc('Mine', MODEL.load(self.dir / 'M.mlmodel'))
        for text in ('int64_t age', 'double class_', 'NSString * note', 'CVPixelBufferRef photo', 'MLMultiArray * tensor', 'NSArray<NSString *> * words'):
            self.assertTrue(text in header, text)

    def test_a_class_can_be_public_and_an_optional_input_may_be_left_out(self):
        self.assertIn('public class Mine', self.swift(every(), public=True))
        self.assertIn('\n@unsafe @preconcurrency import CoreML\n', self.swift(every(), swift6=True), 'as Xcode writes it for Swift 6')
        self.assertIn('\nimport CoreML\n', self.swift(every()))
        code = self.swift(model(7, [feature('half', HALF), feature('note', TEXT, optional=True)], [feature('y', NUMBER)]))
        self.assertTrue('note: String?' in code and 'MLShapedArray<Float16>' in code)

    def test_the_text_of_a_model_stays_text(self):
        words = 'ends here */ #warning "x"\nfunc bad() {} \u2028 ??/'
        code = self.swift(model(1, [feature('x', NUMBER, words.encode())], [feature('y', NUMBER)]))
        self.assertFalse([line for line in code.splitlines() if ('bad' in line or '#warning' in line) and not line.strip().startswith('///')])
        header, body = GENERATE.objc('Mine', MODEL.load(self.dir / 'M.mlmodel'))
        self.assertFalse([line for line in (header + body).splitlines() if ('bad' in line or '#warning' in line) and not line.strip().startswith('///')])
        self.assertNotIn('??/', header + body, 'an older C reads it as a backslash')

    def test_two_names_that_become_one_are_refused(self):
        with self.assertRaisesRegex(ValueError, 'clashing member names'):
            self.swift(model(1, [feature('my value', NUMBER), feature('my_value', NUMBER)], [feature('y', NUMBER)]))


if __name__ == '__main__':
    support.unittest.main()
