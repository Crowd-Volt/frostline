"""The movements of COLLADA scenes: every pose is checked against what the text says at that time (swb/scenekit/collada.py)."""
import math
import unittest

import test_collada as dae
from test_collada import anim_doc, bezier_channel, channel, collada, f32, group

setUpModule, tearDownModule = dae.setUpModule, dae.tearDownModule


def _segment(ts, t):
    for k in range(len(ts) - 1):
        if ts[k] <= t <= ts[k + 1]:
            return k, (t - ts[k]) / (ts[k + 1] - ts[k]) if ts[k + 1] > ts[k] else 0
    return len(ts) - 1, 0.0


def slerp(a, b, f):
    d = sum(x * y for x, y in zip(a, b)); s = -1 if d < 0 else 1; d *= s
    if d > 0.9995:
        wa, wb = 1 - f, f
    else:
        th = math.acos(d); wa, wb = math.sin((1 - f) * th) / math.sin(th), math.sin(f * th) / math.sin(th)
    q = [wa * x + wb * s * y for x, y in zip(a, b)]
    n = math.sqrt(sum(x * x for x in q)); return [x / n for x in q]


def quat_matrix(q, tr=(0, 0, 0)):
    x, y, z, w = q
    return [1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w), tr[0],
            2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w), tr[1],
            2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y), tr[2], 0, 0, 0, 1]


def at(ch, t):
    """The channel's transform at time t, interpolated between its keyframes as SceneKit does (CAKeyframeAnimation:
    matrices and vectors linearly, quaternions by slerp)."""
    ts = ch['times']; k, f = _segment(ts, t)
    if ch.get('kind', 'transform') == 'transform':
        m = f32(ch['matrices'])
        if k == len(ts) - 1:
            return m[-16:]
        return [a + (b - a) * f for a, b in zip(m[16 * k:16 * k + 16], m[16 * k + 16:16 * k + 32])]
    tr, q = (0.0, 0.0, 0.0), (0.0, 0.0, 0.0, 1.0)
    if 'translations' in ch:
        v = f32(ch['translations']); a = v[3 * k:3 * k + 3]; b = v[3 * k + 3:3 * k + 6] or a
        tr = [x + (y - x) * f for x, y in zip(a, b)]
    if 'quaternions' in ch:
        v = f32(ch['quaternions']); a = v[4 * k:4 * k + 4]; b = v[4 * k + 4:4 * k + 8] or a
        q = slerp(a, b, f)
    return quat_matrix(q, tr)


def qangle(a, b):
    d = abs(sum(x * y for x, y in zip(a, b)))
    return math.degrees(2 * math.acos(min(1.0, d)))


class AnimationMotion(unittest.TestCase):
    def test_full_spin_between_two_keys_turns(self):
        d = collada.read(anim_doc(channel('box/rotY.ANGLE', [0, 1], [0, 360]),
                                  '<node id="box" name="box"><rotate sid="rotY">0 1 0 0</rotate></node>'))
        ch, = d['animations'][0]['channels']
        for t, deg in ((0.25, 90), (0.5, 180), (0.75, 90)):
            self.assertAlmostEqual(collada.rotation_between(collada.I4, at(ch, t)), deg, delta=2.5, msg='t=%g' % t)
        # never more than MAX_STEP_DEG between neighbouring keyframes
        self.assertEqual(ch['kind'], 'components'); self.assertNotIn('translations', ch)
        q = f32(ch['quaternions'])
        for k in range(len(ch['times']) - 1):
            self.assertLessEqual(qangle(q[4 * k:4 * k + 4], q[4 * k + 4:4 * k + 8]), collada.MAX_STEP_DEG + 1e-3)

    def test_step_keys_hold(self):
        d = collada.read(anim_doc(channel('box/t', [0, 1, 2], [0, 0, 0, 10, 0, 0, 20, 0, 0], ['STEP', 'STEP', 'STEP']),
                                  '<node id="box" name="box"><translate sid="t">0 0 0</translate></node>'))
        ch, = d['animations'][0]['channels']
        self.assertEqual(at(ch, 0.5)[3], 0.0)
        self.assertAlmostEqual(at(ch, 0.999)[3], 0.0, places=3)
        self.assertEqual(at(ch, 1.0)[3], 10.0)
        self.assertEqual(at(ch, 1.5)[3], 10.0)

    def test_no_animation_is_made_of_a_clip(self):
        """Xcode 27.3 leaves clips out and keeps each animation whole, so an app looks for the animation's own name."""
        node = '<node id="box" name="box"><translate sid="t">0 0 0</translate></node><node id="b2" name="b2"><translate sid="t">0 0 0</translate></node>'
        clips = '<library_animation_clips><animation_clip id="mid" start="1" end="2"><instance_animation url="#A"/></animation_clip></library_animation_clips>'
        d = collada.read(anim_doc(channel('box/t', [0, 3], [0, 0, 0, 30, 0, 0], sid='a').replace('<animation>', '<animation id="A" name="another name">')
                                  + channel('b2/t', [0, 1], [0, 0, 0, 2, 0, 0], sid='b').replace('<animation>', '<animation id="B">'), node, clips=clips))
        self.assertEqual([(a['id'], a['name'], a['duration']) for a in d['animations']], [('A', 'A', 3.0), ('B', 'B', 1.0)])
        said, = d['warnings']
        self.assertRegex(said, 'no animation is made of the <animation_clip> mid')

    def test_a_movement_inside_of_another_is_called_as_the_first(self):
        """What Xcode 27.3 wrote for the form that Blender exports: not the name of the outer one, by which no app finds it."""
        move, turn = channel('box/t', [0, 1], [0, 0, 0, 5, 0, 0], sid='m'), channel('box/r.ANGLE', [0, 1], [0, 90], sid='n')
        inner = move.replace('<animation>', '<animation id="walk-x">') + turn.replace('<animation>', '<animation id="walk-y">')
        node = '<node id="box" name="box"><translate sid="t">1 2 3</translate><rotate sid="r">0 0 1 0</rotate></node>'
        for text, name in ((inner, 'walk-x'), (inner.replace(' id="walk-x"', '').replace(' id="walk-y"', ''), 'action')):
            a, = collada.read(anim_doc('<animation id="action" name="w">%s</animation>' % text, node))['animations']
            self.assertEqual((a['id'], a['name']), (name, name))

    def test_missing_and_nested_sid_are_refused(self):
        node = '<node id="box" name="box"><translate sid="t">0 0 0</translate></node>'
        for target, msg in (('box/nope', 'no transform with sid "nope"'), ('box/a/b', 'nested sid'), ('ghost/t', 'no such node')):
            with self.subTest(target=target), self.assertRaisesRegex(collada.ColladaError, msg):
                collada.read(anim_doc(channel(target, [0, 1], [0, 0, 0, 1, 1, 1]), node))


EULER_NODE = ('<node id="arm" name="arm"><translate sid="t">1 2 3</translate><rotate sid="rz">0 0 1 0</rotate>'
              '<rotate sid="ry">0 1 0 0</rotate><rotate sid="rx">1 0 0 0</rotate></node>')


class XcodeChannels(unittest.TestCase):
    """The form that Xcode's converter writes: rotation alone and translation alone become translation and quaternion (quaternion alone without a <translate>), both together or a <matrix>
    become a transform, with the keys of the source."""
    def read(self, chans, node, **kw):
        return collada.read(anim_doc(chans, node, **kw))

    def test_rotation_only_gives_translation_and_quaternion_at_the_source_keys(self):
        d = self.read(group(channel('arm/ry.ANGLE', [0, 0.5, 1.2], [0, 40, 80], sid='a'), channel('arm/rx.ANGLE', [0, 1.2], [0, 30], sid='b')),
                      EULER_NODE)
        ch, = d['animations'][0]['channels']
        self.assertEqual(ch['kind'], 'components'); self.assertNotIn('matrices', ch)
        self.assertTrue({0, 0.5, 1.2} <= {round(t, 6) for t in ch['times']}, ch['times'])   # the source keys are kept
        tr = f32(ch['translations']); self.assertEqual([round(x, 5) for x in tr[:3]], [1, 2, 3])
        # at the keys, the COLLADA pose exactly; between them SceneKit's slerp of the key rotations (not the Euler path)
        def rot(axis, deg):
            c, s_ = math.cos(math.radians(deg)), math.sin(math.radians(deg))
            return {'x': [1, 0, 0, 0, 0, c, -s_, 0, 0, s_, c, 0, 0, 0, 0, 1], 'y': [c, 0, s_, 0, 0, 1, 0, 0, -s_, 0, c, 0, 0, 0, 0, 1]}[axis]
        def euler(t):          # the node's stack: rz (0), ry, rx, with the COLLADA channels evaluated linearly
            return collada.mmul(rot('y', 80 * (t / 0.5 * 0.5) if t <= 0.5 else 40 + 40 * (t - 0.5) / 0.7), rot('x', 30 * t / 1.2))
        self.assertLess(collada.rotation_between(euler(0.5), at(ch, 0.5)), 0.01)        # at a key: exact
        # between the sparse keys (0.7 s apart, two Euler axes): SceneKit's slerp of the samples follows the Euler path
        for t in (0.6, 0.75, 0.85, 1.0, 1.1):
            self.assertLess(collada.rotation_between(euler(t), at(ch, t)), collada.SPARSE_ROT_DEG + 0.1, msg='t=%g' % t)

    def test_no_translate_element_gives_quaternion_only(self):
        d = self.read(channel('b/rz.ANGLE', [0, 1], [0, 90]), '<node id="b" name="b"><rotate sid="rz">0 0 1 0</rotate></node>')
        ch, = d['animations'][0]['channels']
        self.assertEqual(ch['kind'], 'components'); self.assertNotIn('translations', ch); self.assertIn('quaternions', ch)

    def test_translation_only_gives_a_turn_only_where_there_is_one(self):
        turned = EULER_NODE.replace('0 1 0 0<', '0 1 0 30<')
        self.assertNotEqual(turned, EULER_NODE)
        ch, = self.read(channel('arm/t', [0, 1], [0, 0, 0, 5, 0, 0]), EULER_NODE)['animations'][0]['channels']
        self.assertEqual(('translations' in ch, 'quaternions' in ch), (True, False))
        ch, = self.read(channel('arm/t', [0, 1], [0, 0, 0, 5, 0, 0]), turned)['animations'][0]['channels']
        self.assertEqual(ch['kind'], 'components'); self.assertIn('translations', ch); self.assertIn('quaternions', ch)
        self.assertAlmostEqual(at(ch, 0.5)[3], 2.5, places=4)

    def test_translation_and_rotation_together_bake_a_transform(self):
        d = self.read(group(channel('arm/t', [0, 1], [0, 0, 0, 5, 0, 0], sid='a'), channel('arm/ry.ANGLE', [0, 1], [0, 90], sid='b')), EULER_NODE)
        ch, = d['animations'][0]['channels']
        self.assertEqual(ch['kind'], 'transform')
        # two matrix keys 90 degrees apart would shrink the node at the midpoint; samples keep it rigid
        m = at(ch, 0.5)
        self.assertAlmostEqual(collada.det3(m), 1.0, delta=0.01)
        self.assertAlmostEqual(m[3], 2.5, delta=0.01)                           # the channel sets the whole translate: x 0 -> 5

    def test_matrix_channel_bakes_a_transform(self):
        m0 = ' '.join(map(str, collada.I4)); m1 = ' '.join(map(str, [1, 0, 0, 4, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1]))
        d = self.read(channel('m/xf', [0, 1], (m0 + ' ' + m1).split()), '<node id="m" name="m"><matrix sid="xf">%s</matrix></node>' % m0)
        ch, = d['animations'][0]['channels']
        self.assertEqual(ch['kind'], 'transform')

    def test_scale_stack_uses_transform(self):
        d = self.read(channel('s/rz.ANGLE', [0, 1], [0, 90]),
                      '<node id="s" name="s"><rotate sid="rz">0 0 1 0</rotate><scale>2 2 2</scale></node>')
        self.assertEqual(d['animations'][0]['channels'][0]['kind'], 'transform')


class SparseAndSplitAnimations(unittest.TestCase):
    """What exporters write: one <animation> for a channel, few keys, stacks with a pivot, several axes, animations outside of clips. Each pose is checked against the text."""
    def test_sibling_animations_on_one_node_are_merged(self):
        node = '<node id="n" name="n"><translate sid="location">0 0 0</translate><rotate sid="rotationZ">0 0 1 0</rotate></node>'
        d = collada.read(anim_doc(channel('n/rotationZ.ANGLE', [0, 1], [0, 170], sid='r').replace('<animation>', '<animation id="rot">')
                                  + channel('n/location.X', [0, 1], [0, 10], sid='l').replace('<animation>', '<animation id="loc">'), node))
        a, = d['animations']                       # one entry, not two that undo each other
        self.assertEqual(a['id'], 'rot')
        ch, = a['channels']
        m = at(ch, 0.5)
        self.assertAlmostEqual(m[3], 5.0, delta=0.01)
        self.assertAlmostEqual(math.degrees(math.atan2(m[4], m[0])), 85, delta=0.6)
        self.assertTrue(any('merged into one entry "rot"' in w for w in d['warnings']), d['warnings'])

    def test_sparse_transform_keeps_scale_at_the_midpoint(self):
        # translation and rotation together (0 -> 170 degrees): matrix keys
        node = '<node id="n" name="n"><translate sid="t">0 0 0</translate><rotate sid="r">0 0 1 0</rotate></node>'
        d = collada.read(anim_doc(group(channel('n/t', [0, 1], [0, 0, 0, 10, 0, 0], sid='a'), channel('n/r.ANGLE', [0, 1], [0, 170], sid='b')), node))
        ch, = d['animations'][0]['channels']
        self.assertEqual(ch['kind'], 'transform')
        for t in (0.25, 0.5, 0.75):
            m = at(ch, t)
            self.assertAlmostEqual(collada.det3(m), 1.0, delta=0.005, msg='t=%g' % t)
            self.assertAlmostEqual(math.degrees(math.atan2(m[4], m[0])), 170 * t, delta=0.6)
        # a pivot stack (translate, rotate, translate back) turning 90 degrees
        node = ('<node id="p" name="p"><translate>2 0 0</translate><rotate sid="r">0 0 1 0</rotate><translate>-2 0 0</translate></node>')
        d = collada.read(anim_doc(channel('p/r.ANGLE', [0, 1], [0, 90]), node))
        ch, = d['animations'][0]['channels']
        self.assertEqual(ch['kind'], 'transform')
        m = at(ch, 0.5)
        self.assertAlmostEqual(collada.det3(m), 1.0, delta=0.005)
        c, s_ = math.cos(math.radians(45)), math.sin(math.radians(45))
        self.assertAlmostEqual(m[3], 2 - 2 * c, delta=0.01); self.assertAlmostEqual(m[7], -2 * s_, delta=0.01)

    def test_two_euler_axes_follow_the_composed_path(self):
        node = '<node id="e" name="e"><rotate sid="rz">0 0 1 0</rotate><rotate sid="rx">1 0 0 0</rotate></node>'
        d = collada.read(anim_doc(group(channel('e/rz.ANGLE', [0, 1], [0, 150], sid='a'), channel('e/rx.ANGLE', [0, 1], [0, 150], sid='b')), node))
        ch, = d['animations'][0]['channels']
        def truth(t):
            a, b = math.radians(150 * t), math.radians(150 * t)
            rz = [math.cos(a), -math.sin(a), 0, 0, math.sin(a), math.cos(a), 0, 0, 0, 0, 1, 0, 0, 0, 0, 1]
            rx = [1, 0, 0, 0, 0, math.cos(b), -math.sin(b), 0, 0, math.sin(b), math.cos(b), 0, 0, 0, 0, 1]
            return collada.mmul(rz, rx)
        for t in (0.1, 0.3, 0.5, 0.7, 0.9):
            self.assertLess(collada.rotation_between(truth(t), at(ch, t)), collada.SPARSE_ROT_DEG + 0.1, msg='t=%g' % t)

    def test_dense_keys_keep_xcodes_form(self):
        # keys every 1/30 s (an exporter wrote every frame): the source's keys only, as Xcode writes them
        ts = [i / 30.0 for i in range(31)]
        node = '<node id="e" name="e"><rotate sid="rz">0 0 1 0</rotate><rotate sid="rx">1 0 0 0</rotate></node>'
        d = collada.read(anim_doc(group(channel('e/rz.ANGLE', ts, [3 * i for i in range(31)], sid='a'),
                                        channel('e/rx.ANGLE', ts, [2 * i for i in range(31)], sid='b')), node))
        ch, = d['animations'][0]['channels']
        self.assertEqual(len(ch['times']), 31)

    def test_channel_keys_end_at_the_entry_duration(self):
        node = '<node id="a" name="a"><translate sid="t">0 0 0</translate></node><node id="b" name="b"><translate sid="t">0 0 0</translate></node>'
        d = collada.read(anim_doc(group(channel('a/t', [0, 1], [0, 0, 0, 1, 0, 0], sid='x'), channel('b/t', [0, 2], [0, 0, 0, 2, 0, 0], sid='y')), node))
        a, = d['animations']
        self.assertEqual(a['duration'], 2)
        for ch in a['channels']:
            self.assertEqual(ch['times'][-1], 2)
        cha = next(c for c in a['channels'] if c['node'] == 'a')
        self.assertAlmostEqual(at(cha, 1.5)[3], 1.0, places=5)                  # held after its last key


class TurnsAndCurves(unittest.TestCase):
    def test_whole_turns_between_two_sparse_keys_turn(self):
        node = '<node id="w" name="w"><rotate sid="r">0 0 1 0</rotate></node>'
        for deg in (700, 720, 1440):
            with self.subTest(deg=deg):
                d = collada.read(anim_doc(channel('w/r.ANGLE', [0, 1], [0, deg]), node, up='Y_UP'))
                ch, = d['animations'][0]['channels']
                for t in (0.05, 0.125, 0.25, 0.4, 0.5, 0.75, 0.9):
                    self.assertLess(collada.rotation_between(collada.rotate(0, 0, 1, deg * t), at(ch, t)), 0.6, 't=%g' % t)
                q = f32(ch['quaternions'])
                for k in range(len(ch['times']) - 1):
                    self.assertLessEqual(qangle(q[4 * k:4 * k + 4], q[4 * k + 4:4 * k + 8]), collada.MAX_STEP_DEG + 1e-3)

    def test_two_axes_turning_whole_turns_at_once(self):
        node = '<node id="e" name="e"><rotate sid="rz">0 0 1 0</rotate><rotate sid="rx">1 0 0 0</rotate></node>'
        d = collada.read(anim_doc(group(channel('e/rz.ANGLE', [0, 1], [0, 720], sid='a'), channel('e/rx.ANGLE', [0, 1], [0, 720], sid='b')),
                                  node, up='Y_UP'))
        ch, = d['animations'][0]['channels']
        for t in [i / 40 for i in range(41)]:
            truth = collada.mmul(collada.rotate(0, 0, 1, 720 * t), collada.rotate(1, 0, 0, 720 * t))
            self.assertLess(collada.rotation_between(truth, at(ch, t)), 0.6, 't=%g' % t)

    def test_bezier_keys_follow_the_curve(self):
        # x eases in and out from 0 to 10 over 2 s: control points at 1/3 and 2/3 of the time, flat at both ends
        node = '<node id="n" name="n"><translate sid="t">0 0 0</translate></node>'
        d = collada.read(anim_doc(bezier_channel('n/t.X', [0, 2], [0, 10], outs=[(2 / 3, 0), (2, 10)], ins=[(0, 0), (4 / 3, 10)]), node, up='Y_UP'))
        ch, = d['animations'][0]['channels']
        def truth(t):            # this Bezier's time is linear in s (controls at thirds): s = t / 2
            s_ = t / 2; return 10 * (3 * s_ * s_ - 2 * s_ ** 3)
        for t in (0.25, 0.5, 1.0, 1.5, 1.75):
            self.assertAlmostEqual(at(ch, t)[3], truth(t), delta=0.011, msg='t=%g' % t)
        self.assertFalse(any('linearly' in w for w in d['warnings']), d['warnings'])

    def test_bezier_without_tangents_and_hermite_are_refused(self):
        node = '<node id="n" name="n"><translate sid="t">0 0 0</translate></node>'
        with self.assertRaisesRegex(collada.ColladaError, 'BEZIER keys need an IN_TANGENT input'):
            collada.read(anim_doc(channel('n/t.X', [0, 1], [0, 1], ['BEZIER', 'BEZIER']), node))
        with self.assertRaisesRegex(collada.ColladaError, 'interpolation HERMITE is not supported'):
            collada.read(anim_doc(channel('n/t.X', [0, 1], [0, 1], ['HERMITE', 'HERMITE']), node))
