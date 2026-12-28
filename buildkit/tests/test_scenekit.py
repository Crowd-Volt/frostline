"""SceneKit's files: which are converted and which are copied, and what is done with a file that a phone wrote (swb/scenekit/scnassets.py). SceneKit itself is a stand-in here."""
import os
import plistlib

import phone
import test_collada as dae

SPIN = '<node id="%s" name="%s"><translate sid="t">1 2 3</translate><rotate sid="r">0 1 0 0</rotate></node>'
LENS = '<library_cameras><camera id="lens"><optics><technique_common><perspective><yfov>45</yfov><aspect_ratio>1.5</aspect_ratio><znear>1</znear><zfar>9</zfar></perspective></technique_common></optics></camera></library_cameras>'

# flscnbuild.m as far as its files go: a scene as SceneKit writes it, in which an animation has lost its name and its repetition.
WRITER = r'''
import base64, json, plistlib, struct, sys
from pathlib import Path
source, out = Path(sys.argv[1]), Path(sys.argv[2])
status = 0
big = lambda text, kind='f': (lambda raw: struct.pack('>%d%s' % (len(raw) // 4, kind), *struct.unpack('<%d%s' % (len(raw) // 4, kind), raw)))(base64.b64decode(text))
for item in json.loads((source / 'job.json').read_text())['items']:
    if item['kind'] != 'collada':
        if b'broken' in (source / item['input']).read_bytes():
            print('error %s: SceneKit does not read it' % item['output']); status = 65; continue
        text = (source / item['input']).read_text()
        made = {'was': item['input'], 'prefix': item['prefix']}
        if text.startswith('image '):
            made = {'$objects': ['$null', {'NS.keys': [plistlib.UID(2)], 'NS.objects': [plistlib.UID(3)]}, 'URL', {'NS.base': plistlib.UID(0), 'NS.relative': plistlib.UID(4)}, text[6:]]}
        (out / item['output']).write_bytes(plistlib.dumps(made, fmt=plistlib.FMT_BINARY)); continue
    told = json.loads((source / item['description']).read_text())
    animations = {}
    for number, one in enumerate(reversed(told['animations'])):
        channels = []
        for each in one['channels']:
            for key, path in (('translations', 'translation'), ('quaternions', 'quaternion')):
                if key in each:
                    channels.append({'targetPath': ['/' + each['node'], path], 'animation': {'fillModeMask': 0, 'keyframeController': {
                        'keytimes-data': struct.pack('>%dd' % len(each['times']), *(struct.unpack('f', struct.pack('f', t / one['duration']))[0] * one['duration'] for t in each['times'])), 'values-data': big(each[key])}}})
        animations[str(number)] = {'duration': one['duration'] * (2 if b'slow' in (source / item['folder']).name.encode() else 1), 'repeatCount': 1.0, 'attributes': {'kNameKey': 'unnamed animation #%d' % number}, 'channels': channels}
    images = {one['image'] for each in told['materials'].values() for one in each['props'].values() if 'image' in one}
    (out / item['output']).write_bytes(plistlib.dumps({'scene': {}, 'library': {'libraryStorage': {
        'animation': animations, 'camera': {'1': {'id': key, 'aspectRatio': 1.0} for key in told['cameras']},
        'image': {str(i): {'imageRelativePath': ('/x/fl-on-phone-1/' if 'lost' in one else '') + one} for i, one in enumerate(sorted(images))}}}}))
    print('ok ' + item['output'])
sys.exit(status)
'''


class Scenes(phone.OnPhone):
    PROGRAMS = {'flscnbuild': WRITER}

    def scene(self, path, body, **more):
        return self.file(path, dae.HEAD + '<asset><unit meter="%s"/><up_axis>Y_UP</up_axis></asset>%s</COLLADA>' % (more.get('unit', 1), body))

    def copied(self, code=0, name='art.scnassets'):
        return self.tool('copySceneKitAssets', self.dir / name, '-o', self.dir / 'out' / name, '--target-platform=iphonesimulator', '--target-version=17.0', code=code)

    def made(self, inside, name='art.scnassets'):
        with open(self.dir / 'out' / name / inside, 'rb') as file:
            return plistlib.load(file)

    def setUp(self):
        super().setUp()
        (self.dir / 'out').mkdir()

    def test_scenes_are_converted_and_everything_else_is_copied(self):
        self.scene('art.scnassets/more/a.dae', dae.scene(SPIN % ('a', 'a')))
        for name, text in (('b.scn', 'scene'), ('fire.scnp', 'particles'), ('c.obj', 'v 1 2 3'), ('c.usda', '#usda 1.0'), ('grass.png', 'png'), ('.DS_Store', 'no'), ('._b.scn', 'no')):
            self.file('art.scnassets/' + name, text)
        self.copied()
        out = self.dir / 'out/art.scnassets'
        self.assertEqual(sorted(str(one.relative_to(out)) for one in out.rglob('*') if one.is_file()), ['b.scn', 'c.obj', 'c.usda', 'fire.scnp', 'grass.png', 'more/a.dae'])
        self.assertEqual([(out / one).read_text() for one in ('c.obj', 'c.usda')], ['v 1 2 3', '#usda 1.0'])
        self.assertEqual((self.made('b.scn')['was'], self.made('fire.scnp')['prefix'], self.made('more/a.dae')['scene']), ('files/b.scn', 'art.scnassets', {'unit': 1.0}))
        self.assertTrue((out / 'more/a.dae').stat().st_mode & 0o004)

    def test_one_phone_makes_all_that_is_new(self):
        self.scene('art.scnassets/a.dae', dae.scene(SPIN % ('a', 'a')))
        self.file('art.scnassets/b.scn', 'scene')
        for _ in 1, 2:
            self.copied()
        self.assertEqual(self.asked(), ['up', 'run'])
        self.file('art.scnassets/b.scn', 'another')
        self.copied()
        self.assertEqual(self.asked(), ['up', 'run', 'run'])

    def test_a_folder_with_more_scenes_than_are_kept(self):
        kept, program = self.dir / 'kept', self.tools / 'swb/onphone.py'
        program.write_text(program.read_text().replace('KEPT, FRESH = 400', 'KEPT, FRESH = 2'))
        for name in 'abcd':
            self.file('art.scnassets/%s.scn' % name, name)
        self.copied()
        self.assertEqual(sum(one.is_dir() for one in kept.iterdir()), 4)
        for one in kept.iterdir():
            os.utime(one, (1, 1))
        self.file('art.scnassets/e.scn', 'e')                   # all names in the folder count for each scene, so all are made again
        self.file('art.scnassets/a.scn', 'another')
        self.copied()
        self.assertLessEqual({'a.scn', 'e.scn'}, {one.name for one in (self.dir / 'out/art.scnassets').iterdir()})
        self.assertEqual(sum(one.stat().st_mtime == 1 for one in kept.iterdir() if one.is_dir()), 0, 'what nobody used goes')

    def test_an_image_of_a_scene_is_named_from_its_folder_on(self):
        for name in ('grass.png', 'more/a b.png', 'one/twice.png', 'two/twice.png'):
            self.file('art.scnassets/' + name, name)
        named = [('a.scn', 'file:/Users/you/far/grass.png', 'grass.png'), ('more/b.scn', 'grass.png', '../grass.png'), ('more/c.scn', 'a%20b.png', 'a b.png'), ('one/d.scn', 'twice.png', 'twice.png')]
        left = [('e.scn', 'file:/Users/you/twice.png', 'several are called so'), ('f.scn', 'file:/Users/you/gone.png', 'there is none of this name'), ('g.scn', 'https://example.org/grass.png', None)]
        for name, text, _ in named + left:
            self.file('art.scnassets/' + name, 'image ' + text)
        for _ in 1, 2:
            said = self.copied().stderr
            self.assertEqual(sorted(line.split('art.scnassets/')[1].split(':')[0] for line in said.splitlines()), ['e.scn', 'f.scn'])
            for name, text, why in left[:2]:
                self.assertRegex(said, '%s: warning: it names the image .*%s, and %s in its' % (name, text.rsplit('/')[-1], why))
        for name, text, wanted in named + left:
            objects = self.made(name)['$objects']
            image = [objects[objects[1][key][0].data] for key in ('NS.keys', 'NS.objects')]
            self.assertEqual(image, ['path', wanted] if (name, text, wanted) in named else ['URL', {'NS.base': plistlib.UID(0), 'NS.relative': plistlib.UID(4)}], name)

    def test_an_animation_keeps_its_name_and_runs_for_ever(self):
        """SceneKit's writer numbers them. An app asks for an animation by its name, and Xcode's files repeat it and keep the pose around it."""
        run, turn = dae.channel('a/t', [0, 1, 2], [0, 0, 0, 5, 0, 0, 0, 0, 0], sid='c1'), dae.channel('b/r.ANGLE', [0, 2], [0, 90], sid='c2')
        self.scene('art.scnassets/hero.dae', '<library_animations>%s%s</library_animations>' % (run.replace('<animation>', '<animation id="run" name="Run!">', 1), turn) + dae.scene(SPIN % ('a', 'a') + SPIN % ('b', 'b')))
        self.copied()
        found = {one['id']: one for one in self.made('hero.dae')['library']['libraryStorage']['animation'].values()}
        self.assertEqual({key: (one['name'], one['attributes'], one['repeatCount'], one['fillModeMask'], {each['animation']['fillModeMask'] for each in one['channels']}) for key, one in found.items()},
                         {'run': ('run', {'kIDKey': 'run', 'kNameKey': 'run'}, float('inf'), 3, {3}), 'hero-2': ('c2-s', {'kIDKey': 'hero-2', 'kNameKey': 'c2-s'}, float('inf'), 3, {3})})
        self.assertEqual({one['channels'][0]['targetPath'][0] for one in (found['run'],)}, {'/a'}, 'found by its keys, never by its place')

    def test_a_movement_that_jumps(self):
        """Two of its keys lie a ten thousandth of a second apart, and SceneKit rounds each time."""
        self.scene('art.scnassets/a.dae', '<library_animations>%s</library_animations>' % dae.channel('a/t', [0, 1, 1.7], [0, 0, 0, 1000, 0, 0, 20, 0, 0], ['STEP'] * 3, sid='c1') + dae.scene(SPIN % ('a', 'a')))
        self.copied()
        self.assertEqual([one['name'] for one in self.made('a.dae')['library']['libraryStorage']['animation'].values()], ['c1-s'])

    def test_what_scenekit_does_not_know_is_written_into_its_file(self):
        self.scene('art.scnassets/eye.dae', LENS + dae.scene('<node id="eye"><instance_camera url="#lens"/></node>'), unit='0.01')
        self.copied()
        made = self.made('eye.dae')
        self.assertEqual((made['scene']['unit'], made['library']['libraryStorage']['camera']['1']['aspectRatio']), (0.01, 1.5))

    def test_a_file_that_goes_wrong_is_named_and_nothing_is_kept_of_it(self):
        self.scene('slow/art.scnassets/slow/a.dae', '<library_animations>%s</library_animations>' % dae.channel('a/t', [0, 1], [0, 0, 0, 5, 0, 0], sid='c1') + dae.scene(SPIN % ('a', 'a')))
        self.file('slow/art.scnassets/b.scn', 'broken')
        self.file('slow/art.scnassets/c.scn', 'good')
        for asked in (['up', 'run'], ['up', 'run', 'run']):
            said = self.tool('copySceneKitAssets', self.dir / 'slow/art.scnassets', '-o', self.dir / 'out/art.scnassets', code=1).stderr
            self.assertRegex(said, r'slow/a\.dae: error: SceneKit wrote an animation of 2 seconds \(a\) that fits to none of the file')
            self.assertIn('b.scn: error: SceneKit does not read it', said)
            self.assertNotIn('c.scn', said)
            self.assertFalse((self.dir / 'out/art.scnassets').exists())
            self.assertEqual(self.asked(), asked, 'what went wrong is tried again')
        self.scene('art.scnassets/lost.dae', dae.TRI.replace('images/a.png', 'images/lost.png') + dae.scene(
            '<node id="n"><instance_geometry url="#g"><bind_material><technique_common><instance_material symbol="m" target="#mat"/></technique_common></bind_material></instance_geometry></node>'))
        self.file('art.scnassets/images/lost.png', 'png')
        self.copied()
        self.assertEqual(self.made('lost.dae')['library']['libraryStorage']['image']['0']['imageRelativePath'], 'images/lost.png', "a path of the phone's becomes the file's own")

    def test_a_link_is_refused(self):
        self.file('art.scnassets/a.obj', 'x')
        (self.dir / 'art.scnassets/b.obj').symlink_to('/etc/passwd')
        self.assertIn('b.obj: error: a link', self.copied(code=1).stderr)
        self.assertEqual(self.asked(), [])

    def test_a_file_that_cannot_be_read_needs_no_phone(self):
        self.file('art.scnassets/a.dae', 'no xml')
        self.assertIn('a.dae: error: ', self.copied(code=1).stderr)
        self.assertNotIn('run', self.asked())

    def test_warnings_are_said_in_every_build(self):
        self.scene('art.scnassets/a.dae', '<library_animations>%s</library_animations><library_animation_clips><animation_clip id="first"/></library_animation_clips>' % dae.channel('a/t', [0, 1], [0, 0, 0, 5, 0, 0], sid='c1') + dae.scene(SPIN % ('a', 'a')))
        for _ in 1, 2:
            self.assertRegex(self.copied().stderr, 'a.dae: warning: .*animation_clip> first')

    def test_one_scene_outside_of_such_a_folder(self):
        source = self.scene('one/a.dae', dae.TRI + dae.scene('<node id="n"><instance_geometry url="#g"><bind_material><technique_common><instance_material symbol="m" target="#mat"/></technique_common></bind_material></instance_geometry></node>'))
        self.file('one/images/a.png', 'png')
        self.tool('scntool', '--compress', source, '-o', self.dir / 'out/a.dae', '--target-platform=iphonesimulator')
        with open(self.dir / 'out/a.dae', 'rb') as file:
            self.assertEqual(plistlib.load(file)['library']['libraryStorage']['image']['0']['imageRelativePath'], 'images/a.png')
        self.assertIn('cannot be read by iOS', self.tool('scntool', '--decompress', source, '-o', self.dir / 'out/a.dae', code=1).stderr)
        self.assertIn('for iOS only, not for macosx', self.tool('scntool', '--compress', source, '-o', self.dir / 'out/a.dae', '--target-platform=macosx', code=1).stderr)

    def test_without_a_phone_the_build_says_what_to_do(self):
        self.scene('art.scnassets/a.dae', dae.scene(SPIN % ('a', 'a')))
        self.file('frostline.log.broken')
        said = self.copied(code=1).stderr
        self.assertIn("error: a scene is converted by SceneKit itself, on a phone of Frostline's", said)
        self.assertIn('no runtime is installed. frostline setup', said)


if __name__ == '__main__':
    phone.support.unittest.main()
