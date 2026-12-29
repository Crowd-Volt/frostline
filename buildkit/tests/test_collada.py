"""COLLADA scenes: what is read, against hand-written files and the poses that their text asks for (swb/scenekit/collada.py)."""
import base64
import os
import shutil
import struct
import tempfile
import time
import unittest
from pathlib import Path

import support

collada = support.load('swb/scenekit/collada.py', 'collada')
HEAD = '<?xml version="1.0"?><COLLADA xmlns="http://www.collada.org/2005/11/COLLADASchema" version="1.4.1">'


FOLDER = None


def setUpModule():
    global FOLDER
    FOLDER = tempfile.mkdtemp(prefix='collada-test-')


def tearDownModule():
    shutil.rmtree(FOLDER)


def f32(s):
    raw = base64.b64decode(s)
    return list(struct.unpack('<%df' % (len(raw) // 4), raw))


def u32(s):
    raw = base64.b64decode(s)
    return list(struct.unpack('<%dI' % (len(raw) // 4), raw))


def doc(body, up='Z_UP', unit='0.0254', name='thing.dae'):
    d = tempfile.mkdtemp(dir=FOLDER)
    p = os.path.join(d, name)
    with open(p, 'w') as fh:
        fh.write(HEAD + '<asset><unit meter="%s"/><up_axis>%s</up_axis></asset>%s</COLLADA>' % (unit, up, body))
    return p


TRI = '''<library_geometries><geometry id="g" name="tri"><mesh>
<source id="p"><float_array id="pa" count="9">0 0 0 1 0 0 0 1 2</float_array><technique_common><accessor source="#pa" count="3" stride="3"/></technique_common></source>
<source id="n"><float_array id="na" count="3">0 0 1</float_array><technique_common><accessor source="#na" count="1" stride="3"/></technique_common></source>
<source id="t"><float_array id="ta" count="4">0 0 1 0.25</float_array><technique_common><accessor source="#ta" count="2" stride="2"/></technique_common></source>
<vertices id="v"><input semantic="POSITION" source="#p"/></vertices>
<polylist count="1" material="m"><input semantic="VERTEX" source="#v" offset="0"/><input semantic="NORMAL" source="#n" offset="1"/>
<input semantic="TEXCOORD" source="#t" offset="2" set="1"/><vcount>3</vcount><p>0 0 0 1 0 1 2 0 1</p></polylist>
</mesh></geometry></library_geometries>
<library_images><image id="img"><init_from>images/a.png</init_from></image></library_images>
<library_effects><effect id="fx"><profile_COMMON>
<newparam sid="s"><surface type="2D"><init_from>img</init_from></surface></newparam>
<newparam sid="smp"><sampler2D><source>s</source><wrap_s>CLAMP</wrap_s><mipfilter>LINEAR</mipfilter></sampler2D></newparam>
<technique sid="c"><lambert><diffuse><texture texture="smp" texcoord="UV1"/></diffuse></lambert></technique></profile_COMMON>
<extra><technique profile="SceneKit"><litPerPixel>1</litPerPixel></technique></extra></effect></library_effects>
<library_materials><material id="mat" name="Mat"><instance_effect url="#fx"/></material></library_materials>'''


def scene(nodes):
    return '<library_visual_scenes><visual_scene id="vs">%s</visual_scene></library_visual_scenes><scene><instance_visual_scene url="#vs"/></scene>' % nodes


def anim_doc(channels_xml, nodes, up='Y_UP', name='a.dae', clips=''):
    return doc('<library_animations>%s</library_animations>%s' % (channels_xml, clips) + scene(nodes), up=up, name=name)


def channel(target, times, values, interp=None, sid='c'):
    n = len(times); stride = len(values) // n
    s = ('<source id="%s-i"><float_array id="%s-ia" count="%d">%s</float_array><technique_common><accessor source="#%s-ia" count="%d"/></technique_common></source>'
         '<source id="%s-o"><float_array id="%s-oa" count="%d">%s</float_array><technique_common><accessor source="#%s-oa" count="%d" stride="%d"/></technique_common></source>'
         % (sid, sid, n, ' '.join(map(str, times)), sid, n, sid, sid, len(values), ' '.join(map(str, values)), sid, n, stride))
    samp = '<sampler id="%s-s"><input semantic="INPUT" source="#%s-i"/><input semantic="OUTPUT" source="#%s-o"/>' % (sid, sid, sid)
    if interp:
        s += '<source id="%s-n"><Name_array id="%s-na" count="%d">%s</Name_array><technique_common><accessor source="#%s-na" count="%d"/></technique_common></source>' % (sid, sid, n, ' '.join(interp), sid, n)
        samp += '<input semantic="INTERPOLATION" source="#%s-n"/>' % sid
    return '<animation>%s%s</sampler><channel source="#%s-s" target="%s"/></animation>' % (s, samp, sid, target)


def group(*channels):
    """One <animation> holding several channels (one animation entry), as many exporters write."""
    return '<animation>%s</animation>' % ''.join(channels)


def bezier_channel(target, times, values, outs, ins, sid='bz', interp='BEZIER'):
    """A 1D BEZIER channel; outs/ins are (time, value) control points per key."""
    n = len(times)
    def src(name, arr, stride, params):
        return ('<source id="%s-%s"><float_array id="%s-%sa" count="%d">%s</float_array><technique_common><accessor source="#%s-%sa" '
                'count="%d" stride="%d">%s</accessor></technique_common></source>'
                % (sid, name, sid, name, len(arr), ' '.join(map(str, arr)), sid, name, len(arr) // stride, stride, params))
    xy = '<param name="X" type="float"/><param name="Y" type="float"/>'
    body = (src('i', times, 1, '') + src('o', values, 1, '') + src('ot', [x for p in outs for x in p], 2, xy)
            + src('it', [x for p in ins for x in p], 2, xy)
            + '<source id="%s-n"><Name_array id="%s-na" count="%d">%s</Name_array><technique_common><accessor source="#%s-na" count="%d"/>'
              '</technique_common></source>' % (sid, sid, n, ' '.join([interp] * n), sid, n))
    samp = ('<sampler id="%s-s"><input semantic="INPUT" source="#%s-i"/><input semantic="OUTPUT" source="#%s-o"/>'
            '<input semantic="INTERPOLATION" source="#%s-n"/><input semantic="IN_TANGENT" source="#%s-it"/>'
            '<input semantic="OUT_TANGENT" source="#%s-ot"/></sampler>' % ((sid,) * 6))
    return '<animation>%s%s<channel source="#%s-s" target="%s"/></animation>' % (body, samp, sid, target)


class Geometry(unittest.TestCase):
    def test_polylist_deindexing_basis_and_texcoords(self):
        d = collada.read(doc(TRI + scene('<node id="node-a" name="a"><translate>1 2 3</translate><instance_geometry url="#g">'
            '<bind_material><technique_common><instance_material symbol="m" target="#mat"><bind_vertex_input semantic="UV1" input_semantic="TEXCOORD" input_set="1"/>'
            '</instance_material></technique_common></bind_material></instance_geometry></node>')))
        g = d['geometries']['g']
        src = {s['semantic']: s for s in g['sources']}
        self.assertEqual(src['vertex']['count'], 3)
        # Z up -> Y up: (x, y, z) -> (x, z, -y)
        self.assertEqual(f32(src['vertex']['data']), [0, 0, 0, 1, 0, 0, 0, 2, -1])
        self.assertEqual(f32(src['normal']['data'])[:3], [0, 1, 0])
        # COLLADA t runs up, SceneKit's down
        self.assertEqual(f32(src['texcoord']['data']), [0, 1, 1, 0.75, 1, 0.75])
        self.assertEqual(u32(g['elements'][0]['indices']), [0, 1, 2])
        n = d['nodes'][0]
        self.assertEqual((n['id'], n['name']), ('node-a', 'a'))
        self.assertEqual([n['matrix'][3], n['matrix'][7], n['matrix'][11]], [1, 3, -2])
        self.assertEqual(n['materials'], [{'material': 'mat', 'channels': {'UV1': 0}}])
        m = d['materials']['mat']
        self.assertEqual(m['model'], 'lambert')
        self.assertEqual(m['props']['diffuse']['image'], 'images/a.png')
        self.assertEqual((m['props']['diffuse']['wrapS'], m['props']['diffuse']['wrapT']), ('clamp', 'repeat'))
        self.assertTrue(m['litPerPixel'])
        self.assertEqual(d['unit'], 0.0254)

    def test_y_up_is_unchanged(self):
        d = collada.read(doc(TRI + scene('<node id="a"><instance_geometry url="#g"/></node>'), up='Y_UP'))
        src = {s['semantic']: s for s in d['geometries']['g']['sources']}
        self.assertEqual(f32(src['vertex']['data']), [0, 0, 0, 1, 0, 0, 0, 1, 2])


class Nodes(unittest.TestCase):
    LIGHTS = '''<library_lights><light id="sun"><technique_common><directional><color>1 1 1</color></directional></technique_common></light>
<light id="lamp"><technique_common><point><color>1 0 0</color></point></technique_common></light></library_lights>
<library_cameras><camera id="cam"><optics><technique_common><perspective><xfov>35</xfov><znear>1</znear><zfar>100</zfar></perspective></technique_common></optics></camera></library_cameras>'''

    def test_cameras_and_directional_lights_get_the_extra_rotation(self):
        # Xcode makes R_x(-5 degrees) of a camera's R_x(85 degrees) and leaves a point light alone.
        d = collada.read(doc(self.LIGHTS + scene(
            '<node id="c"><rotate>1 0 0 85</rotate><instance_camera url="#cam"/></node>'
            '<node id="s"><instance_light url="#sun"/></node><node id="l"><instance_light url="#lamp"/></node>')))
        cam, sun, lamp = d['nodes']
        rx = collada.rotate(1, 0, 0, -5)
        for got, want in zip(cam['matrix'], rx):
            self.assertAlmostEqual(got, want, places=5)
        self.assertEqual([round(v, 6) for v in sun['matrix']], [1, 0, 0, 0, 0, 0, 1, 0, 0, -1, 0, 0, 0, 0, 0, 1])
        self.assertEqual(lamp['matrix'], collada.I4)
        self.assertEqual(d['cameras']['cam']['xfov'], 35.0)
        self.assertEqual(d['lights']['lamp']['type'], 'omni')


ANIM = '''<library_animations><animation>
<source id="in"><float_array id="ina" count="2">0 2</float_array><technique_common><accessor source="#ina" count="2"/></technique_common></source>
<source id="out"><float_array id="outa" count="2">0 10</float_array><technique_common><accessor source="#outa" count="2"/></technique_common></source>
<sampler id="smp"><input semantic="INPUT" source="#in"/><input semantic="OUTPUT" source="#out"/></sampler>
<channel source="#smp" target="node-j/tx.X"/></animation></library_animations>'''


class Animations(unittest.TestCase):
    def test_anonymous_animation_is_named_after_the_file(self):
        # as Xcode names it, and an app looks it up by that name
        d = collada.read(doc(ANIM + scene('<node id="node-j" name="j" sid="J"><translate sid="tx">0 0 0</translate></node>'), name='idle.dae'))
        a, = d['animations']
        self.assertEqual(a['id'], 'idle-1')
        self.assertEqual(a['duration'], 2.0)
        ch, = a['channels']
        self.assertEqual(ch['node'], 'j')
        self.assertEqual((ch['times'][0], ch['times'][-1]), (0.0, 2.0))
        self.assertEqual(len(ch['times']), 2)
        self.assertEqual(ch['kind'], 'components'); self.assertEqual(f32(ch['translations'])[-3], 10.0)

    def test_named_animation_keeps_its_id(self):
        d = collada.read(doc(ANIM.replace('<animation>', '<animation id="torch-1">') + scene(
            '<node id="node-j" name="j"><translate sid="tx">0 0 0</translate></node>')))
        self.assertEqual(d['animations'][0]['id'], 'torch-1')


SKIN = TRI.replace('<library_images>', '''<library_controllers><controller id="sk"><skin source="#g"><bind_shape_matrix>1 0 0 0 0 1 0 0 0 0 1 0 0 0 0 1</bind_shape_matrix>
<source id="jn"><Name_array id="jna" count="2">A B</Name_array><technique_common><accessor source="#jna" count="2"/></technique_common></source>
<source id="ib"><float_array id="iba" count="32">1 0 0 0 0 1 0 0 0 0 1 0 0 0 0 1 1 0 0 0 0 1 0 0 0 0 1 0 0 0 0 1</float_array><technique_common><accessor source="#iba" count="2" stride="16"/></technique_common></source>
<source id="w"><float_array id="wa" count="3">1 0.5 0.25</float_array><technique_common><accessor source="#wa" count="3"/></technique_common></source>
<joints><input semantic="JOINT" source="#jn"/><input semantic="INV_BIND_MATRIX" source="#ib"/></joints>
<vertex_weights count="3"><input semantic="JOINT" source="#jn" offset="0"/><input semantic="WEIGHT" source="#w" offset="1"/>
<vcount>1 2 1</vcount><v>0 0 0 1 1 1 1 0</v></vertex_weights></skin></controller></library_controllers><library_images>''')


class Skins(unittest.TestCase):
    def test_skin_joints_and_weights(self):
        d = collada.read(doc(SKIN + scene(
            '<node id="root"><node id="ja" sid="A" name="A" type="JOINT"><node id="jb" sid="B" name="B" type="JOINT"/></node></node>'
            '<node id="mesh"><instance_controller url="#sk"><skeleton>#ja</skeleton></instance_controller></node>')))
        s, = d['skins'].values()
        self.assertEqual(s['bones'], ['ja', 'jb'])
        self.assertEqual(s['influences'], 2)
        w = f32(s['boneWeights'])
        self.assertEqual(w[0:2], [1.0, 0.0])
        self.assertAlmostEqual(w[2] + w[3], 1.0)       # 0.5 and 0.5 renormalised to sum 1
        self.assertEqual(d['nodes'][1]['skin'], list(d['skins'])[0])


class Images(unittest.TestCase):
    def test_missing_image_is_found_by_name_under_the_folder(self):
        root = tempfile.mkdtemp(dir=FOLDER)
        os.makedirs(os.path.join(root, 'level', 'images')); os.makedirs(os.path.join(root, 'chars', 'm'))
        open(os.path.join(root, 'level', 'images', 'a.png'), 'wb').close()
        p = os.path.join(root, 'chars', 'm', 'x.dae')
        body = TRI.replace('<init_from>images/a.png</init_from>', '<init_from>../../old_dir/images/a.png</init_from>')
        with open(p, 'w') as fh:
            fh.write(HEAD + '<asset><up_axis>Y_UP</up_axis></asset>' + body + scene('<node id="a"><instance_geometry url="#g"><bind_material>'
                     '<technique_common><instance_material symbol="m" target="#mat"/></technique_common></bind_material></instance_geometry></node>') + '</COLLADA>')
        self.assertEqual(collada.read(p, root)['materials']['mat']['props']['diffuse']['image'], '../../level/images/a.png')
        d = collada.read(p)       # no search root: kept as written, with no lookup
        self.assertEqual(d['materials']['mat']['props']['diffuse']['image'], '../../old_dir/images/a.png')


class Errors(unittest.TestCase):
    def test_broken_reference_is_named(self):
        with self.assertRaisesRegex(collada.ColladaError, 'reference #nope not found'):
            collada.read(doc(scene('<node id="a"><instance_geometry url="#nope"/></node>')))

    def test_not_collada(self):
        d = tempfile.mkdtemp(dir=FOLDER); p = os.path.join(d, 'x.dae')
        with open(p, 'w') as fh:
            fh.write('<?xml version="1.0"?><svg/>')
        with self.assertRaisesRegex(collada.ColladaError, 'not <COLLADA>'):
            collada.read(p)

    def test_morph_is_refused(self):
        body = TRI + '<library_controllers><controller id="mo"><morph source="#g"/></controller></library_controllers>'
        with self.assertRaisesRegex(collada.ColladaError, 'morph targets are not supported'):
            collada.read(doc(body + scene('<node id="a"><instance_controller url="#mo"/></node>')))


class MaterialsSkinsLights(unittest.TestCase):
    MAT_NODE = ('<node id="a"><instance_geometry url="#g"><bind_material><technique_common>'
                '<instance_material symbol="m" target="#mat"/></technique_common></bind_material></instance_geometry></node>')

    def test_unweighted_vertices_follow_joint_0_with_one_warning(self):
        body = SKIN.replace('<vertex_weights count="3">', '<vertex_weights count="3">').replace('<vcount>1 2 1</vcount><v>0 0 0 1 1 1 1 0</v>',
                                                                                                  '<vcount>1 0 1</vcount><v>0 0 1 0</v>')
        d = collada.read(doc(body + scene(
            '<node id="root"><node id="ja" sid="A" name="A" type="JOINT"><node id="jb" sid="B" name="B" type="JOINT"/></node></node>'
            '<node id="mesh"><instance_controller url="#sk"><skeleton>#ja</skeleton></instance_controller></node>')))
        s, = d['skins'].values()
        ix, w = struct.unpack('<%dH' % (len(base64.b64decode(s['boneIndices'])) // 2), base64.b64decode(s['boneIndices'])), f32(s['boneWeights'])
        self.assertEqual((ix[1], w[1]), (0, 1.0))                                # position 1: joint 0, weight 1
        self.assertEqual(sum('have no joint weight' in x for x in d['warnings']), 1)

    def bump_doc(self, extra):
        body = TRI.replace('</lambert></technique>', '</lambert><extra>%s</extra></technique>' % extra)
        return collada.read(doc(body + scene(self.MAT_NODE)))

    def test_exporter_bump_maps_are_read_and_others_warned(self):
        for prof in ('FCOLLADA', 'OpenCOLLADA3dsMax', 'OpenCOLLADAMaya', 'MAYA'):
            with self.subTest(prof=prof):
                d = self.bump_doc('<technique profile="%s"><bump bumptype="NORMALMAP"><texture texture="smp" texcoord="UV1"/></bump>'
                                  '<spec_level><float>1</float></spec_level></technique>' % prof)
                self.assertEqual(d['materials']['mat']['props']['normal']['image'], 'images/a.png')
                self.assertTrue(any('%s technique: spec_level not converted' % prof in w for w in d['warnings']), d['warnings'])
        d = self.bump_doc('<technique profile="blender"><bump><texture texture="smp" texcoord="UV1"/></bump></technique>')
        self.assertNotIn('normal', d['materials']['mat']['props'])
        self.assertTrue(any('profile "blender" (bump) is not converted' in w for w in d['warnings']), d['warnings'])
        d = self.bump_doc('<technique profile="FCOLLADA"><bump bumptype="HEIGHTFIELD"><texture texture="smp" texcoord="UV1"/></bump></technique>')
        self.assertTrue(any('height field' in w for w in d['warnings']), d['warnings'])

    def test_materials_are_what_xcode_makes_of_them(self):
        def made(shading, more=''):
            body = TRI.replace('<lambert><diffuse><texture texture="smp" texcoord="UV1"/></diffuse></lambert></technique>', shading + '</technique>' + more)
            self.assertNotEqual(body, TRI); d = collada.read(doc(body + scene(self.MAT_NODE)))
            return d['materials']['mat'], '\n'.join(d['warnings'])
        # every number here is one that Xcode 27.3 wrote for the same text
        m, said = made('<constant><emission><color>.9 .8 .1 1</color></emission></constant>')
        self.assertEqual((m['props']['diffuse']['color'][:3], said.count('constant')), ([0, 0, 0], 0))
        m, said = made('<blinn><shininess><float>20</float></shininess><reflective><color>.1 .2 .3 1</color></reflective><reflectivity><float>.25</float></reflectivity></blinn>')
        self.assertAlmostEqual(m['shininess'], 0.2)
        self.assertFalse('reflective' in m['props'] or 'reflectivity' in m); self.assertIn('a reflective colour is not kept', said)
        m, said = made('<phong><transparent opaque="RGB_ZERO"><color>.25 .25 .25 1</color></transparent></phong>')
        self.assertAlmostEqual(m['props']['transparent']['color'][0], 0.53709876, 5); self.assertEqual(m['props']['transparent']['color'][3], 1)
        self.assertEqual(made('<phong><transparent opaque="A_ONE"><color>.25 .25 .25 1</color></transparent></phong>')[0]['props']['transparent']['color'][0], .25)
        m, said = made('<phong><shininess><float>.4</float></shininess></phong>', '<extra><technique profile="FCOLLADA"><double_sided>1</double_sided>'
                       '<bump bumptype="NORMALMAP"><texture texture="smp" texcoord="UV1"/></bump></technique></extra>')
        self.assertEqual((m['shininess'], m['doubleSided'], 'normal' in m['props']), (.4, True, False)); self.assertIn('<bump> outside of the <technique>', said)

    def test_second_common_technique_is_warned(self):
        body = TRI.replace('</technique></profile_COMMON>', '</technique><technique sid="other"><lambert/></technique></profile_COMMON>')
        d = collada.read(doc(body + scene(self.MAT_NODE)))
        self.assertTrue(any('second <technique sid="other">' in w for w in d['warnings']), d['warnings'])

    def test_lights_are_what_xcode_makes_of_them(self):
        """The numbers are those that Xcode 27.3 writes for the same lights."""
        fade = '<constant_attenuation>%s</constant_attenuation><linear_attenuation>%s</linear_attenuation><quadratic_attenuation>%s</quadratic_attenuation>'
        lights = [('point', fade % (1, 0, 0.0011), (2.0, None, None)), ('point', fade % (0, 0.1, 0), (1.0, None, None)), ('point', '', (2.0, None, None)), ('spot', '', (2.0, 45.0, 1.0)),
                  ('spot', fade % (1, 0, 0) + '<falloff_angle>40</falloff_angle><falloff_exponent>.15</falloff_exponent>', (0.0, 40.0, 0.15))]
        texts = ''.join('<light id="l%d"><technique_common><%s><color>1 1 1</color>%s</%s></technique_common></light>' % (i, kind, inside, kind) for i, (kind, inside, _) in enumerate(lights))
        d = collada.read(doc('<library_lights>%s</library_lights>' % texts + scene(''.join('<node id="n%d"><instance_light url="#l%d"/></node>' % (i, i) for i in range(len(lights)))), up='Y_UP'))
        self.assertEqual([tuple(d['lights']['l%d' % i].get(key) for key in ('attenuationFalloffExponent', 'spotOuterAngle', 'spotFalloffExponent')) for i in range(len(lights))], [wanted for _, _, wanted in lights])
        self.assertEqual(([one for one in d['lights'].values() if 'attenuationEnd' in one], d['warnings']), ([], []))

    def test_missing_channel_warning_says_what_is_written(self):
        body = TRI.replace('</polylist>', '</polylist><triangles count="1"><input semantic="VERTEX" source="#v" offset="0"/><p>0 1 2</p></triangles>')
        d = collada.read(doc(body + scene('<node id="a"><instance_geometry url="#g"/></node>')))
        self.assertTrue(any('(0, 1) in SceneKit' in w for w in d['warnings']), d['warnings'])

    def test_geometry_without_vertices_is_warned_and_not_attached(self):
        body = TRI.replace('<vcount>3</vcount><p>0 0 0 1 0 1 2 0 1</p>', '<vcount></vcount><p></p>').replace('<polylist count="1"', '<polylist count="0"')
        d = collada.read(doc(body + scene('<node id="a"><instance_geometry url="#g"/></node>')))
        self.assertIsNone(d['nodes'][0].get('geometry'))
        self.assertTrue(any('has no vertices' in w for w in d['warnings']), d['warnings'])

    def test_a_mesh_without_any_primitives_is_warned_and_not_attached(self):
        body = TRI[:TRI.index('<polylist')] + TRI[TRI.index('</mesh>'):]
        d = collada.read(doc(body + scene('<node id="a"><instance_geometry url="#g"/></node><node id="b"><instance_geometry url="#g"/></node>')))
        self.assertEqual([n.get('geometry') for n in d['nodes']], [None, None])
        self.assertEqual(sum('has no vertices' in w for w in d['warnings']), 1, d['warnings'])

    def test_absolute_image_path_is_found_by_name_in_the_folder(self):
        root = tempfile.mkdtemp(dir=FOLDER); os.makedirs(os.path.join(root, 'textures'))
        Path(os.path.join(root, 'textures', 'a.png')).write_bytes(b'png')
        body = TRI.replace('<init_from>images/a.png</init_from>', '<init_from>file:///Volumes/Work/Desktop/a.png</init_from>')
        p = os.path.join(root, 'models', 'm.dae'); os.makedirs(os.path.dirname(p))
        Path(p).write_text(Path(doc(body + scene(self.MAT_NODE))).read_text())
        d = collada.read(p, root)
        self.assertEqual(d['materials']['mat']['props']['diffuse']['image'], '../textures/a.png')
        self.assertTrue(any('is absolute; using ../textures/a.png' in w for w in d['warnings']), d['warnings'])
        body = body.replace('a.png</init_from>', 'zz.png</init_from>')
        Path(p).write_text(Path(doc(body + scene(self.MAT_NODE))).read_text())
        with self.assertRaisesRegex(collada.ColladaError, 'is absolute and no file named zz.png'):
            collada.read(p, root)


class Validation(unittest.TestCase):
    def bad(self, old, new, msg, body=None):
        base = body or TRI
        self.assertIn(old, base)
        body = base.replace(old, new, 1)
        with self.assertRaisesRegex(collada.ColladaError, msg):
            collada.read(doc(body + scene('<node id="a"><instance_geometry url="#g"/></node>')))

    def test_indices_and_accessors(self):
        cases = [
            ('<p>0 0 0 1 0 1 2 0 1</p>', '<p>0 0 0 1 0 1 7 0 1</p>', 'index 7 of POSITION is outside'),
            ('<p>0 0 0 1 0 1 2 0 1</p>', '<p>0 0 0 1 0 1 -1 0 1</p>', 'index -1 of POSITION is outside'),
            ('<p>0 0 0 1 0 1 2 0 1</p>', '<p>0 0 0 1 0 1 2 0</p>', 'not a multiple'),
            ('<vcount>3</vcount>', '<vcount>2</vcount>', 'fewer than 3 vertices'),
            ('<accessor source="#pa" count="3" stride="3"/>', '<accessor source="#pa" count="3" stride="0"/>', 'stride must be at least 1'),
            ('<accessor source="#pa" count="3" stride="3"/>', '<accessor source="#pa" count="2" stride="3"/>', 'index 2 of POSITION is outside'),
            ('<accessor source="#pa" count="3" stride="3"/>', '<accessor source="#pa" count="3" stride="3" offset="-1"/>', 'offset must not be negative'),
            ('<accessor source="#pa" count="3" stride="3"/>', '<accessor source="#pa" count="4" stride="3"/>', 'needs 12 values'),
            ('<float_array id="pa" count="9">0 0 0', '<float_array id="pa" count="9">nan 0 0', 'not finite'),
            ('<float_array id="pa" count="9">0 0 0', '<float_array id="pa" count="9">inf 0 0', 'not finite'),
            ('<float_array id="pa" count="9">', '<float_array id="pa" count="8">', 'count="8" but 9 values'),
            ('<p>0 0 0 1 0 1 2 0 1</p>', '<p>0 0 x 1 0 1 2 0 1</p>', "expected integers, found 'x'"),
        ]
        for old, new, msg in cases:
            with self.subTest(new=new):
                self.bad(old, new, msg)

    def test_transforms_units_cycles_fanout(self):
        for node, msg in (('<node id="a"><matrix>1 0 0</matrix></node>', 'expected 16 numbers, found 3'),
                          ('<node id="a"><rotate>1 0</rotate></node>', 'expected 4 numbers, found 2'),
                          ('<node id="a"><instance_node url="#a"/></node>', 'instance_node cycle')):
            with self.subTest(node=node), self.assertRaisesRegex(collada.ColladaError, msg):
                collada.read(doc(scene(node)))
        with self.assertRaisesRegex(collada.ColladaError, 'meter .* is not a number'):
            collada.read(doc(scene('<node id="a"/>'), unit='abc'))
        lib = ''.join('<node id="n%d">%s</node>' % (i, ''.join('<instance_node url="#n%d"/>' % (i + 1) for _ in range(4)) if i < 12 else '')
                      for i in range(13))
        t0 = time.time()
        with self.assertRaisesRegex(collada.ColladaError, 'more than .* nodes'):
            collada.read(doc('<library_nodes>%s</library_nodes>' % lib + scene('<node id="top"><instance_node url="#n0"/></node>')))
        self.assertLess(time.time() - t0, 10)

    def test_missing_inverse_bind_matrix(self):
        body = SKIN.replace('<input semantic="INV_BIND_MATRIX" source="#ib"/>', '')
        with self.assertRaisesRegex(collada.ColladaError, 'no INV_BIND_MATRIX input'):
            collada.read(doc(body + scene('<node id="ja" sid="A" type="JOINT"><node id="jb" sid="B" type="JOINT"/></node>'
                                          '<node id="mesh"><instance_controller url="#sk"><skeleton>#ja</skeleton></instance_controller></node>')))


class Groups(unittest.TestCase):
    def test_each_group_reads_its_own_sources(self):
        body = TRI.replace('</polylist>', '</polylist><triangles count="1" material="m"><input semantic="VERTEX" source="#v" offset="0"/>'
                           '<input semantic="NORMAL" source="#n" offset="1"/><input semantic="TEXCOORD" source="#t2" offset="2" set="1"/>'
                           '<p>0 0 0 1 0 0 2 0 0</p></triangles>')
        body = body.replace('<vertices', '<source id="t2"><float_array id="t2a" count="2">0.5 0.5</float_array><technique_common>'
                            '<accessor source="#t2a" count="1" stride="2"/></technique_common></source><vertices')
        d = collada.read(doc(body + scene('<node id="a"><instance_geometry url="#g"/></node>'), up='Y_UP'))
        g = d['geometries']['g']
        tc = f32({s['semantic']: s for s in g['sources']}['texcoord']['data'])
        idx = u32(g['elements'][1]['indices'])
        self.assertEqual([tc[2 * i:2 * i + 2] for i in idx], [[0.5, 0.5]] * 3)


class Drops(unittest.TestCase):
    def test_lines_are_converted(self):
        body = TRI.replace('</polylist>', '</polylist><lines count="1"><input semantic="VERTEX" source="#v" offset="0"/><p>0 1</p></lines>')
        g = collada.read(doc(body + scene('<node id="a"><instance_geometry url="#g"/></node>')))['geometries']['g']
        self.assertEqual([e['primitive'] for e in g['elements']], ['triangles', 'lines'])

    def test_effects_lights_cameras(self):
        fx = '''<library_effects><effect id="glsl"><profile_GLSL/></effect>
<effect id="fx2"><profile_COMMON><newparam sid="red"><float4>1 0 0 1</float4></newparam><technique sid="c"><phong>
<diffuse><param ref="red"/></diffuse><transparent opaque="A_ZERO"><color>1 1 1 1</color></transparent>
<reflectivity><float>0.25</float></reflectivity><index_of_refraction><float>1.5</float></index_of_refraction></phong></technique></profile_COMMON></effect></library_effects>
<library_materials><material id="m1"><instance_effect url="#glsl"/></material><material id="m2"><instance_effect url="#fx2"/></material></library_materials>'''
        lights = '''<library_lights><light id="pt"><technique_common><point><color>1 1 1</color><quadratic_attenuation>0.1</quadratic_attenuation></point></technique_common></light>
<light id="sp"><technique_common><spot><color>1 1 1</color><falloff_angle>40</falloff_angle><falloff_exponent>3</falloff_exponent></spot></technique_common></light></library_lights>
<library_cameras><camera id="oc"><optics><technique_common><orthographic><xmag>5</xmag><aspect_ratio>2</aspect_ratio><znear>1</znear><zfar>9</zfar></orthographic></technique_common></optics></camera></library_cameras>'''
        r = collada.Reader(doc(fx + lights + scene('<node id="a"><instance_light url="#pt"/><instance_light url="#sp"/><instance_camera url="#oc"/></node>'), up='Y_UP'))
        for mid in ('m1', 'm2'):
            r.mat(mid, None)
        d = r.read()
        w = '\n'.join(d['warnings'])
        self.assertIn('no profile_COMMON (profile_GLSL)', w)
        self.assertIn('opaque="A_ZERO"', w); self.assertIn('index_of_refraction 1.5', w)
        self.assertEqual(d['lights']['sp']['spotFalloffExponent'], 3.0)
        self.assertEqual(d['cameras']['oc']['aspect_ratio'], 2.0)
        m2 = d['materials']['m2']
        self.assertNotIn('diffuse', m2['props']); self.assertIn('the value of param "red" is not read by Xcode', w)        # Xcode 27.3 draws it white
        self.assertEqual(d['lights']['pt']['attenuationFalloffExponent'], 2.0)
        n = d['nodes'][0]
        self.assertEqual(n['light'], 'pt')
        self.assertEqual(n['camera'], 'oc')
        self.assertEqual([c.get('light') for c in n['children']], ['sp'])   # the second light: a child node
        self.assertEqual(d['cameras']['oc']['scale'], 5.0)

    def test_a_camera_without_perspective_sees_as_much_as_xcodes(self):
        for given, scale in (('<xmag>5</xmag><ymag>3</ymag>', 15), ('<xmag>4</xmag><ymag>3</ymag>', 12), ('<xmag>5</xmag>', 5), ('<ymag>3</ymag><aspect_ratio>2</aspect_ratio>', 3)):
            with self.subTest(given):
                lens = '<library_cameras><camera id="c"><optics><technique_common><orthographic>%s<znear>1</znear><zfar>9</zfar></orthographic></technique_common></optics></camera></library_cameras>'
                one = collada.read(doc(lens % given + scene('<node id="a"><instance_camera url="#c"/></node>')))['cameras']['c']
                self.assertEqual((one['scale'], 'xmag' in one), (scale, False))          # the xMag that Xcode 27.3 wrote for the same lines

    def test_init_from_ref_with_whitespace(self):
        body = TRI.replace('<init_from>images/a.png</init_from>', '<init_from>\n   <ref>  images/b.png \n</ref>\n</init_from>')
        d = collada.read(doc(body + scene('<node id="a"><instance_geometry url="#g"><bind_material><technique_common>'
                                          '<instance_material symbol="m" target="#mat"/></technique_common></bind_material></instance_geometry></node>')))
        self.assertEqual(d['materials']['mat']['props']['diffuse']['image'], 'images/b.png')


class Names(unittest.TestCase):
    def test_duplicate_animated_names_are_made_unique(self):
        d = collada.read(anim_doc(channel('b2/t', [0, 1], [0, 0, 0, 1, 0, 0]),
                                  '<node id="b1" name="Bone"><translate sid="t">0 0 0</translate></node>'
                                  '<node id="b2" name="Bone"><translate sid="t">0 0 0</translate></node>'))
        ch, = d['animations'][0]['channels']
        self.assertNotEqual(ch['node'], 'Bone')
        self.assertEqual(d['nodes'][1]['name'], ch['node'])
        self.assertEqual(d['nodes'][0]['name'], 'Bone')
        self.assertTrue(any('ambiguous name "Bone"' in w for w in d['warnings']))

    def test_instanced_node_ids_are_unique_and_animating_one_is_refused(self):
        lib = '<library_nodes><node id="leaf" name="leaf"><translate sid="t">0 0 0</translate></node></library_nodes>'
        d = collada.read(doc(lib + scene('<node id="a"><instance_node url="#leaf"/></node><node id="b"><instance_node url="#leaf"/></node>')))
        self.assertEqual([d['nodes'][0]['children'][0]['id'], d['nodes'][1]['children'][0]['id']], ['leaf', 'leaf-instance2'])
        with self.assertRaisesRegex(collada.ColladaError, 'placed 2 times'):
            collada.read(doc('<library_animations>%s</library_animations>' % channel('leaf/t', [0, 1], [0, 0, 0, 1, 0, 0]) + lib +
                             scene('<node id="a"><instance_node url="#leaf"/></node><node id="b"><instance_node url="#leaf"/></node>')))


class SkinIndices(unittest.TestCase):
    def run_v(self, v):
        body = SKIN.replace('<v>0 0 0 1 1 1 1 0</v>', '<v>%s</v>' % v)
        return collada.read(doc(body + scene('<node id="ja" sid="A" type="JOINT"><node id="jb" sid="B" type="JOINT"/></node>'
                                             '<node id="mesh"><instance_controller url="#sk"><skeleton>#ja</skeleton></instance_controller></node>')))

    def test_joint_indices(self):
        with self.assertRaisesRegex(collada.ColladaError, 'joint index -1 .* weight 1'):
            self.run_v('-1 0 0 1 1 1 1 0')
        with self.assertRaisesRegex(collada.ColladaError, 'joint index 5 outside the 2 joints'):
            self.run_v('5 0 0 1 1 1 1 0')
        body = SKIN.replace('<float_array id="wa" count="3">1 0.5 0.25</float_array>', '<float_array id="wa" count="4">1 0.5 0.25 0</float_array>')
        body = body.replace('<accessor source="#wa" count="3"/>', '<accessor source="#wa" count="4"/>').replace('<v>0 0 0 1 1 1 1 0</v>', '<v>0 0 -1 3 0 1 1 1 1 0</v>').replace('<vcount>1 2 1</vcount>', '<vcount>1 3 1</vcount>')
        collada.read(doc(body + scene('<node id="ja" sid="A" type="JOINT"><node id="jb" sid="B" type="JOINT"/></node>'
                                      '<node id="mesh"><instance_controller url="#sk"><skeleton>#ja</skeleton></instance_controller></node>')))   # -1 with weight 0: dropped


if __name__ == '__main__':
    unittest.main()
