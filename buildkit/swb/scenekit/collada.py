"""Read a COLLADA document (.dae) into the description of a scene from which flscnbuild.m makes a SceneKit file on a phone.

iOS' own SceneKit has no reader for COLLADA (it returns nil for every .dae text, also for one written by hand): Xcode's tool converts such a file on the Mac. So the text is read here, and
the phone's SceneKit only builds the objects of this description and writes them.

What cannot be converted is refused with the file and the element (ColladaError), or converted as well as it goes and said (`warnings`). Nothing goes silently.

What Xcode's converter does, seen in what it made of a sample project of Apple's (17 animated files, 301 animated nodes):
- the scene becomes Y up by a change of basis B on every node (M' = B M B^-1), on positions, normals and the matrices of a skin; lengths are kept, the unit is only written down
- a node with a camera, or with a directional or spot light, gets M' = B M B^-1 B, and its children the opposite
- nodes are identified by their COLLADA id and named by their COLLADA name
- an animation without an id is "<name of the file>-<n>", n from 1
- an animation is bound to a node's name, with the keys of the source. A <matrix>, or translation and rotation together, become `transform`; rotation alone or translation alone become
  `translation` (when the node has a <translate>) and `quaternion` (when it has a <rotate>)
Every source there has thirty keys a second. Of files of our own with two or three keys and a turn of 120 to 270 degrees between them, Xcode takes thirty poses a second and then as few of
them as keep the motion. Here keys are added in between until SceneKit moves the node as COLLADA's text says: the same motion, with other keys.

read(path, search_root) -> dict. Matrices are 16 numbers, row by row, for column vectors, as in COLLADA."""
import os
import re

from document import (I4, ColladaError, Doc, b64f, b64u16, camera, det3, light, lookat, matdiff, material, mesh_geometry, mmul, pad_channels, quat_from_matrix, quat_matrix,
                      rotate, rotation_between, scale, slerp, source_values, translate)

SAMPLE_HZ = 30.0
MAX_STEP_DEG = 20.0        # most rotation allowed between neighbouring samples
# A segment between two keys is split until SceneKit's way through it (slerp for quaternions, linear for translations and
# matrices) stays within these bounds of COLLADA's.
SPARSE_ROT_DEG = 0.5       # keys further apart than one 30 Hz frame (see above): rotation error bound
SPARSE_REL = 1e-3          # ... and matrix element / translation error, relative to 1 + the largest magnitude
# Keys at most one frame of 30 Hz apart (an exporter wrote every frame) are kept as they are, as Xcode keeps them: SceneKit
# takes the short way between them, up to 5.6 degrees from COLLADA's text, which there has angles that wrap within one
# frame (179 to -179 degrees: by the letter a nearly full turn in 1/30 s; the short way is what the author meant).
# Sparse segments are also split while neighbours are more than 90 degrees apart (the slerp direction must be unambiguous).
MIN_SEGMENT = 1.0 / 1920   # never split finer than this
MAX_NODES = 50000          # instance_node fan-out bound
MAX_SAMPLES = 200000       # per animation entry


# ---- nodes ----------------------------------------------------------------------------------------------------
TRANSFORM_SIZES = {'matrix': 16, 'translate': 3, 'rotate': 4, 'scale': 3, 'lookat': 9}


def node_matrix(doc, node, override=None):
    """Product of the node's transform stack; override maps element sid -> replacement values."""
    m = I4
    for t in node:
        if t.tag == 'skew':
            doc.fail(t, '<skew> transforms are not supported')
        if t.tag not in TRANSFORM_SIZES:
            continue
        vals = override.get(t.get('sid')) if override and t.get('sid') in override else doc.floats(t, TRANSFORM_SIZES[t.tag])
        if t.tag == 'matrix':
            m = mmul(m, vals)
        elif t.tag == 'translate':
            m = mmul(m, translate(*vals))
        elif t.tag == 'rotate':
            m = mmul(m, rotate(*vals))
        elif t.tag == 'scale':
            m = mmul(m, scale(*vals))
        elif t.tag == 'lookat':
            m = mmul(m, lookat(vals[0:3], vals[3:6], vals[6:9]))
    return m


class Reader:
    def __init__(self, path, search_root=None):
        self.doc = Doc(path, search_root)
        self.path = path
        self.geometries, self.materials, self.lights, self.cameras, self.skins = {}, {}, {}, {}, {}
        self.instances = {}           # COLLADA node id -> [output node dicts] (instance_node can place a node twice)
        self.adjusted = set()         # id() of output nodes that carry the camera/light basis correction
        self.under_adjusted = set()   # id() of output nodes whose parent carries it
        self.warnings = self.doc.warnings
        self.uid = 0
        self.node_total = 0

    def name_for(self, el):
        return el.get('name') or el.get('id') or el.get('sid')

    def geometry(self, gid, at):
        if gid not in self.geometries:
            g = self.doc.ref(gid, at)
            if g.tag != 'geometry':
                self.doc.fail(at, '#%s is a <%s>, not a <geometry>' % (gid, g.tag))
            self.geometries[gid] = mesh_geometry(self.doc, g) or {'vertex_count': 0}     # a mesh may have no primitives at all
            if self.geometries[gid]['vertex_count'] == 0:
                self.doc.warn(g, 'geometry %s has no vertices; it is not attached' % gid)
        g = self.geometries[gid]
        return g if g['vertex_count'] else None

    def mat(self, mid, at):
        if mid not in self.materials:
            m = self.doc.ref(mid, at)
            if m.tag != 'material':
                self.doc.fail(at, '#%s is a <%s>, not a <material>' % (mid, m.tag))
            self.materials[mid] = material(self.doc, m)
        return mid

    def bindings(self, inst):
        """symbol -> (material id, {texcoord semantic name -> set})"""
        out = {}
        for im in inst.findall('bind_material/technique_common/instance_material'):
            binds = {b.get('semantic'): self.doc.int_attr(b, 'input_set', 0) for b in im.findall('bind_vertex_input')}
            out[im.get('symbol')] = (self.mat((im.get('target') or '').lstrip('#'), im), binds)
        return out

    def material_refs(self, geom, inst):
        b = self.bindings(inst)
        refs = []
        for e in geom['elements']:
            m = b.get(e['material'])
            if m is None:
                if e['material']:
                    self.doc.warn(inst, 'material symbol %s is not bound; a default material is used' % e['material'])
                refs.append(None); continue
            mid, binds = m
            channels = {}
            for sem, st in binds.items():
                if st not in geom['texcoord_sets']:
                    self.doc.warn(inst, 'bind_vertex_input %s names TEXCOORD set %d, which the geometry lacks' % (sem, st))
                else:
                    channels[sem] = geom['texcoord_sets'].index(st)
            refs.append({'material': mid, 'channels': channels})
        return refs

    def skin(self, ctrl_id, inst):
        doc = self.doc
        ctrl = doc.ref(ctrl_id, inst)
        sk = ctrl.find('skin')
        if sk is None:
            doc.fail(ctrl, 'not a skin (morph targets are not supported)')
        src = (sk.get('source') or '').lstrip('#')
        base = doc.ids.get(src)
        if base is not None and base.tag == 'controller':
            doc.fail(ctrl, 'nested controllers are not supported')
        geom = self.geometry(src, sk)
        if geom is None:
            doc.fail(ctrl, 'the skin\'s geometry %s has no vertices' % src)
        bsm_el = sk.find('bind_shape_matrix')
        bsm = doc.floats(bsm_el, 16) if bsm_el is not None else I4
        joints_in = {i.get('semantic'): i.get('source') for i in sk.findall('joints/input')}
        for need in ('JOINT', 'INV_BIND_MATRIX'):
            if need not in joints_in:
                doc.fail(sk.find('joints') if sk.find('joints') is not None else sk, 'skin joints have no %s input' % need)
        jsrc = doc.ref(joints_in['JOINT'], sk)
        names, _, njoints = source_values(doc, jsrc)
        inv, istride, icount = source_values(doc, doc.ref(joints_in['INV_BIND_MATRIX'], sk))
        if istride != 16 or icount != njoints:
            doc.fail(sk, 'INV_BIND_MATRIX has %d matrices of %d values, %d joints need %d of 16' % (icount, istride, njoints, njoints))
        vw = sk.find('vertex_weights')
        if vw is None:
            doc.fail(sk, 'skin has no <vertex_weights>')
        wi = {i.get('semantic'): (doc.int_attr(i, 'offset', 0), i.get('source')) for i in vw.findall('input')}
        for need in ('JOINT', 'WEIGHT'):
            if need not in wi:
                doc.fail(vw, 'vertex_weights has no %s input' % need)
        weights, _, nweights = source_values(doc, doc.ref(wi['WEIGHT'][1], vw))
        stride = 1 + max(o for o, s in wi.values())
        vc_el, v_el = vw.find('vcount'), vw.find('v')
        vcount = doc.ints(vc_el) if vc_el is not None else []
        v = doc.ints(v_el) if v_el is not None else []
        npos = doc.int_attr(vw, 'count', len(vcount))
        if len(vcount) != npos:
            doc.fail(vw, 'count="%d" but <vcount> has %d entries' % (npos, len(vcount)))
        if sum(vcount) * stride != len(v):
            doc.fail(v_el, '<vcount> needs %d values, <v> has %d' % (sum(vcount) * stride, len(v)))
        per_pos, k = [], 0
        for n in vcount:
            infl = []
            for j in range(n):
                rec = v[(k + j) * stride:(k + j + 1) * stride]
                ji, wix = rec[wi['JOINT'][0]], rec[wi['WEIGHT'][0]]
                if not 0 <= wix < nweights:
                    doc.fail(v_el, 'weight index %d outside the %d weights' % (wix, nweights))
                w = float(weights[wix])
                if ji == -1:
                    # COLLADA: -1 binds to the bind shape (the mesh itself). SceneKit has no such bone; refuse unless
                    # it carries no weight.
                    if w != 0.0:
                        doc.fail(v_el, 'joint index -1 (bind shape) with weight %g is not supported' % w)
                    continue
                if not 0 <= ji < njoints:
                    doc.fail(v_el, 'joint index %d outside the %d joints' % (ji, njoints))
                if w < 0:
                    doc.fail(v_el, 'negative weight %g' % w)
                infl.append((ji, w))
            k += n
            per_pos.append(infl)
        maxi = min(max((len(x) for x in per_pos), default=1) or 1, 4)
        if any(len(x) > 4 for x in per_pos):
            doc.warn(ctrl, 'some vertices have more than 4 joint influences; the 4 largest are kept')
        idx, wts = [], []
        unweighted = set()
        for p in geom['_pos_index']:
            if p >= len(per_pos):
                doc.fail(vw, 'position %d has no weights (count %d)' % (p, len(per_pos)))
            infl = sorted(per_pos[p], key=lambda x: -x[1])[:maxi]
            s = sum(w for j, w in infl)
            if not infl or s <= 0:
                # an unweighted vertex (vcount 0, as Blender writes for a partly skinned mesh): Blender keeps it in the
                # bind pose; SceneKit needs a bone, so it follows joint 0 with weight 1 (still in the bind pose)
                unweighted.add(p)
                infl, s = [(0, 1.0)], 1.0
            infl = [(j, w / s) for j, w in infl] + [(0, 0.0)] * (maxi - len(infl))
            idx += [j for j, w in infl]; wts += [w for j, w in infl]
        if unweighted:
            doc.warn(vw, '%d vertices of %s have no joint weight; they follow joint %s with weight 1 (they stay in the bind '
                     'pose until that joint moves)' % (len(unweighted), src, names[0] if names else 0))
        invm = [doc.conj([float(x) for x in inv[i * 16:(i + 1) * 16]]) for i in range(njoints)]
        skeletons = [s.text.strip().lstrip('#') for s in inst.findall('skeleton') if s.text and s.text.strip()]
        return {'controller': ctrl_id, 'geometry': src, 'bindShape': doc.conj(bsm), 'joints': names,
                'joint_kind': 'idref' if jsrc.find('IDREF_array') is not None else 'sid',
                'inverseBind': invm, 'influences': maxi, 'boneIndices': b64u16(idx), 'boneWeights': b64f(wts),
                'skeletons': skeletons}

    def node(self, el, parent_adjusted=False, stack=()):
        if id(el) in stack:
            self.doc.fail(el, 'instance_node cycle')
        self.node_total += 1
        if self.node_total > MAX_NODES:
            self.doc.fail(el, 'more than %d nodes after instance_node expansion' % MAX_NODES)
        self.uid += 1
        m = node_matrix(self.doc, el)
        out = {'id': el.get('id'), 'name': self.name_for(el), 'sid': el.get('sid'),
               'joint': el.get('type') == 'JOINT', 'children': []}
        adjust = False
        attached = []          # geometries, extra lights and cameras become child nodes after the first
        for inst in el:
            if inst.tag == 'instance_geometry':
                g = self.geometry((inst.get('url') or '').lstrip('#'), inst)
                if g is not None:
                    attached.append({'geometry': g['id'], 'materials': self.material_refs(g, inst)})
            elif inst.tag == 'instance_controller':
                cid = (inst.get('url') or '').lstrip('#')
                s = self.skin(cid, inst)
                key = '%s#%d' % (cid, self.uid)
                self.skins[key] = s
                g = self.geometries[s['geometry']]
                attached.append({'geometry': g['id'], 'materials': self.material_refs(g, inst), 'skin': key})
            elif inst.tag in ('instance_light', 'instance_camera'):
                lid = (inst.get('url') or '').lstrip('#')
                if inst.tag == 'instance_light':
                    if lid not in self.lights:
                        l = self.doc.ref(lid, inst)
                        if l.tag != 'light':
                            self.doc.fail(inst, '#%s is not a <light>' % lid)
                        self.lights[lid] = light(self.doc, l)
                    kind, rotated = 'light', self.lights[lid]['type'] in ('directional', 'spot')
                else:
                    if lid not in self.cameras:
                        c = self.doc.ref(lid, inst)
                        if c.tag != 'camera':
                            self.doc.fail(inst, '#%s is not a <camera>' % lid)
                        self.cameras[lid] = camera(self.doc, c)
                    kind, rotated = 'camera', True
                if kind not in out and not any(kind in a for a in attached):
                    out[kind] = lid
                    adjust = adjust or rotated
                else:
                    # a second light/camera on the node: a child node carries it (SceneKit holds one per node)
                    extra = {kind: lid}
                    if rotated and self.doc.B is not I4:
                        extra['_rotated'] = True
                    attached.append(extra)
        mm = self.doc.conj(m)
        if adjust and self.doc.B is not I4:
            mm = mmul(mm, self.doc.B)
            self.adjusted.add(id(out))
        if parent_adjusted and self.doc.B is not I4:
            mm = mmul(self.doc.Bt, mm)
            self.under_adjusted.add(id(out))
        out['matrix'] = mm
        geo_attached = [a for a in attached if 'geometry' in a]
        if geo_attached:
            out.update(geo_attached[0])
        for extra in [a for a in attached if a is not (geo_attached[0] if geo_attached else None)]:
            child = dict(extra, id=None, name=None, children=[])
            mx = I4
            if adjust and self.doc.B is not I4:
                mx = self.doc.Bt                               # undo the parent's camera/light rotation
            if child.pop('_rotated', False):
                mx = mmul(mx, self.doc.B)
            child['matrix'] = mx
            out['children'].append(child)
        if el.get('id'):
            self.instances.setdefault(el.get('id'), []).append(out)
        for child in el:
            if child.tag == 'node':
                out['children'].append(self.node(child, adjust, stack + (id(el),)))
            elif child.tag == 'instance_node':
                ref = self.doc.ref(child.get('url'), child)
                if ref.tag != 'node':
                    self.doc.fail(child, '#%s is not a <node>' % child.get('url'))
                out['children'].append(self.node(ref, adjust, stack + (id(el),)))
        return out

    # ---- animations ----
    def samplers(self, anim):
        """[(channel element, target, times, values, stride, interpolations, BEZIER tangents or None)] for every channel
        of anim (nested <animation> children too)."""
        doc, out = self.doc, []
        for ch in anim.iter('channel'):
            samp = doc.ref(ch.get('source'), ch)
            if samp.tag != 'sampler':
                doc.fail(ch, 'source is not a <sampler>')
            ins = {i.get('semantic'): i.get('source') for i in samp.findall('input')}
            for need in ('INPUT', 'OUTPUT'):
                if need not in ins:
                    doc.fail(samp, 'sampler has no %s input' % need)
            times, ts, tn = source_values(doc, doc.ref(ins['INPUT'], samp))
            vals, stride, vn = source_values(doc, doc.ref(ins['OUTPUT'], samp))
            if ts != 1 or vn != tn or tn == 0:
                doc.fail(samp, '%d key times (stride %d) and %d key values do not match' % (tn, ts, vn))
            if any(b < a for a, b in zip(times, times[1:])):
                doc.fail(samp, 'key times are not increasing')
            interp = ['LINEAR'] * tn
            if 'INTERPOLATION' in ins:
                interp, _, ni = source_values(doc, doc.ref(ins['INTERPOLATION'], samp))
                if ni != tn:
                    doc.fail(samp, '%d interpolations for %d keys' % (ni, tn))
            bad = sorted(set(i for i in interp if i not in ('LINEAR', 'STEP', 'BEZIER')))
            if bad:
                # HERMITE: the form of its tangents differs between exporters
                doc.fail(samp, 'interpolation %s is not supported (LINEAR, STEP and BEZIER are)' % ','.join(bad))
            tang = None
            if 'BEZIER' in interp:
                # COLLADA 1.4.1: per key, IN_TANGENT and OUT_TANGENT are 2D control points (time, value) for each output
                # component (stride 2 x the output's). The curve is evaluated, not approximated by a line.
                tang = {}
                for sem in ('IN_TANGENT', 'OUT_TANGENT'):
                    if sem not in ins:
                        doc.fail(samp, 'BEZIER keys need an %s input' % sem)
                    tv, tstride, tn2 = source_values(doc, doc.ref(ins[sem], samp))
                    if tn2 != tn or tstride != 2 * stride:
                        doc.fail(samp, '%s has %d values of stride %d; %d keys of %d (time, value) pairs are needed'
                                 % (sem, tn2, tstride, tn, stride))
                    tang[sem] = [float(v) for v in tv]
            out.append((ch, ch.get('target') or '', [float(t) for t in times], [float(v) for v in vals], stride, interp, tang))
        return out

    def animation_entry(self, ident, channels):
        doc = self.doc
        per_node = {}
        for ch, target, times, vals, stride, interp, tang in channels:
            nid, slash, rest = target.partition('/')
            node_el = doc.ids.get(nid)
            if not slash or node_el is None or node_el.tag != 'node':
                doc.fail(ch, 'target "%s": no such node' % target)
            if '/' in rest:
                doc.fail(ch, 'target "%s": nested sid paths are not supported' % target)
            if '(' in rest:
                doc.fail(ch, 'target "%s": array-indexed targets are not supported' % target)
            sid, member = rest, None
            if '.' in rest:
                sid, member = rest.split('.', 1)
            el = next((t for t in node_el if t.get('sid') == sid), None)
            if el is None:
                doc.fail(ch, 'target "%s": node %s has no transform with sid "%s"' % (target, nid, sid))
            if el.tag not in TRANSFORM_SIZES:
                doc.fail(ch, 'target "%s": animating <%s> is not supported' % (target, el.tag))
            size = TRANSFORM_SIZES[el.tag]
            if member is None:
                if stride != size:
                    doc.fail(ch, 'target "%s" needs %d values per key, the sampler has %d' % (target, size, stride))
                slot = None
            else:
                slot = {'X': 0, 'Y': 1, 'Z': 2, 'W': 3, 'ANGLE': 3}.get(member.upper())
                if slot is None or slot >= size or (el.tag != 'rotate' and member.upper() in ('W', 'ANGLE')) or stride != 1:
                    doc.fail(ch, 'target "%s": member .%s of <%s> (stride %d) is not supported' % (target, member, el.tag, stride))
            insts = self.instances.get(nid, [])
            if len(insts) != 1:
                doc.fail(ch, 'target "%s": node %s is placed %d times (instance_node); the animation would be ambiguous'
                         % (target, nid, len(insts)))
            per_node.setdefault(nid, []).append((sid, slot, el, times, vals, stride, interp, tang))
        out_channels = []
        lo = 0.0
        duration = 0.0
        for nid, chs in per_node.items():
            node_el = doc.ids[nid]
            outn = self.instances[nid][0]
            keys = sorted({t for c in chs for t in c[3]})
            hi = keys[-1]
            def pose(t):
                override = {}
                for sid, slot, el, ktimes, vals, stride, interp, tang in chs:
                    cur = override.get(sid) or doc.floats(el, TRANSFORM_SIZES[el.tag])
                    v = sample(ktimes, vals, stride, interp, t, tang)
                    if slot is None:
                        cur = list(v)
                    else:
                        cur = list(cur); cur[slot] = v[0]
                    override[sid] = cur
                m = doc.conj(node_matrix(doc, node_el, override))
                if id(outn) in self.adjusted:
                    m = mmul(m, doc.B)
                if id(outn) in self.under_adjusted:
                    m = mmul(doc.Bt, m)
                return m
            # key times and STEP hold points inside [lo, hi]
            ts = {lo, hi}
            jumps = set()
            for sid, slot, el, ktimes, vals, stride, interp, tang in chs:
                for k, t in enumerate(ktimes):
                    if lo <= t <= hi:
                        ts.add(t)
                    if interp[k] == 'STEP' and k + 1 < len(ktimes):
                        hold = ktimes[k + 1] - min(1e-4, (ktimes[k + 1] - t) / 1000)
                        if lo <= hold <= hi and hold > t:
                            ts.add(hold); jumps.add((hold, ktimes[k + 1]))
            duration = max(duration, hi - lo)
            # the source keys, in the channel form Xcode writes; segments split where SceneKit's interpolation
            # would leave the COLLADA motion (bounds above)
            stack = [t.tag for t in node_el if t.tag in TRANSFORM_SIZES or t.tag == 'skew']
            animated = {c[2].tag for c in chs}
            simple = (set(stack) <= {'translate', 'rotate'} and stack == sorted(stack, key=lambda x: x != 'translate')
                      and len(animated) == 1)
            ts = sorted(ts)
            mats = [pose(t) for t in ts]
            def angle_span(t0, t1):
                # the largest change of an animated rotate angle (raw COLLADA degrees) over [t0, t1]: a whole turn
                # (360, 720 ...) returns to the same pose, so poses alone cannot see it
                span = 0.0
                for sid, slot, el, ktimes, vals, stride, interp, tang in chs:
                    if el.tag == 'rotate' and slot in (None, 3):
                        k = 3 if slot is None else 0
                        span = max(span, abs(sample(ktimes, vals, stride, interp, t1, tang)[k]
                                             - sample(ktimes, vals, stride, interp, t0, tang)[k]))
                return span
            def curved(t0, t1):
                for sid, slot, el, ktimes, vals, stride, interp, tang in chs:
                    for k in range(len(ktimes) - 1):
                        if interp[k] == 'BEZIER' and ktimes[k] < t1 and ktimes[k + 1] > t0:
                            return True
                return False
            ts, mats = self.refine(node_el, pose, ts, mats, jumps, simple, angle_span, curved)
            ch = {'node': outn['name'], 'node_id': nid, 'times': [t - lo for t in ts]}
            if not simple:
                ch.update(kind='transform', matrices=b64f([x for m in mats for x in m]))
            else:
                ch['kind'] = 'components'
                if 'translate' in stack:
                    ch['translations'] = b64f([x for m in mats for x in (m[3], m[7], m[11])])
                if 'rotate' in animated or any(rotation_between(I4, m) > 1e-4 for m in mats[:1]):    # as Xcode: none for a node that only moves and is not turned
                    qs, prev = [], None
                    for m in mats:
                        q = quat_from_matrix(m)
                        if prev is not None and sum(x * y for x, y in zip(prev, q)) < 0:
                            q = [-x for x in q]          # keep neighbours in one hemisphere
                        qs += q; prev = q
                    ch['quaternions'] = b64f(qs)
            out_channels.append(ch)
        pad_channels(out_channels, duration)
        return {'id': ident, 'duration': duration, 'channels': out_channels}

    def refine(self, node_el, pose, ts, mats, jumps, components, angle_span=lambda a, b: 0.0, curved=lambda a, b: False):
        """Split segments (midpoint insertion) until SceneKit's interpolation between neighbours is within the bounds
        of the COLLADA pose: components -> slerp of rotations + linear translation; transform -> linear matrix.
        A sparse segment is also split while any animated rotate angle changes by more than MAX_STEP_DEG over it."""
        doc = self.doc
        i = 0
        # dense source segments (keys at most one frame apart, linear): kept as Xcode keeps them. Only segments between
        # the source's own keys qualify; pieces made by splitting a sparse segment are always checked.
        dense = {(a, b) for a, b in zip(ts, ts[1:]) if b - a <= 1.0 / SAMPLE_HZ + 1e-6 and not curved(a, b)}
        while i < len(ts) - 1:
            t0, t1 = ts[i], ts[i + 1]
            if (t0, t1) in jumps or (t0, t1) in dense or t1 - t0 <= MIN_SEGMENT:
                i += 1; continue
            rot_tol, rel_tol = SPARSE_ROT_DEG, SPARSE_REL
            a, b = mats[i], mats[i + 1]
            tm = (t0 + t1) / 2
            truth = pose(tm)
            mag = 1 + max(max(map(abs, a)), max(map(abs, b)))
            if components:
                qa, qb = quat_from_matrix(a), quat_from_matrix(b)
                if sum(x * y for x, y in zip(qa, qb)) < 0:
                    qb = [-x for x in qb]
            rot_err = rel_err = 0.0
            # checked at a quarter, half and three quarters: a symmetric curve (an ease-in-out BEZIER) can meet the
            # straight line at the midpoint alone
            for f in (0.25, 0.5, 0.75):
                tf = t0 + (t1 - t0) * f
                tr = truth if f == 0.5 else pose(tf)
                if components:
                    guess = quat_matrix(slerp(qa, qb, f), [a[k] + (b[k] - a[k]) * f for k in (3, 7, 11)])
                else:
                    guess = [x + (y - x) * f for x, y in zip(a, b)]
                rot_err = max(rot_err, rotation_between(tr, guess))
                rel_err = max(rel_err, matdiff(tr, guess) / mag,
                              abs(det3(guess) - det3(tr)) / max(abs(det3(tr)), 1e-9) * (1 if not components else 0))
            # neighbours more than 90 degrees apart would make the slerp direction ambiguous (180: undefined)
            if rot_err > rot_tol or rel_err > rel_tol or rotation_between(a, b) > 90 or angle_span(t0, t1) > MAX_STEP_DEG:
                ts.insert(i + 1, tm); mats.insert(i + 1, truth)
                if len(ts) > MAX_SAMPLES:
                    doc.fail(node_el, 'animation needs more than %d samples' % MAX_SAMPLES)
                continue
            i += 1
        return ts, mats

    def animations(self):
        """One entry for each top-level <animation>, named by its id or "<file stem>-<n>"; those that share a target node are merged, because an entry writes the whole pose of its
        nodes, and two on one node would undo each other. Merges are warned, and so is every <animation_clip>, of which Xcode makes nothing."""
        doc = self.doc
        lib = doc.root.find('library_animations')
        stem = os.path.splitext(os.path.basename(self.path))[0]
        entries = []
        if lib is None:
            return entries
        clips = [clip.get('id') or clip.get('name') or '(unnamed)' for clip in doc.root.iter('animation_clip')]
        if clips:
            doc.warn(None, 'no animation is made of the <animation_clip> %s, as in Xcode: each <animation> is there whole, under its own name' % ', '.join(clips[:10]))
        named = [(n + 1, a, self.samplers(a)) for n, a in enumerate(lib.findall('animation'))]
        # group the animations that share a target node (union-find over their node sets)
        groups = []
        for item in named:
            nodes = {c[1].partition('/')[0] for c in item[2]}
            hit = [g for g in groups if g['nodes'] & nodes]
            merged = {'items': [item], 'nodes': set(nodes)}
            for g in hit:
                merged['items'] = g['items'] + merged['items']; merged['nodes'] |= g['nodes']; groups.remove(g)
            groups.append(merged)
        groups.sort(key=lambda g: min(i[0] for i in g['items']))
        for g in groups:
            items = sorted(g['items'], key=lambda i: i[0])
            first_n, first, _ = items[0]
            # one that only holds others (Blender writes such) is called as the first of them, not by its own id: so does Xcode
            inner = first if first.find('channel') is not None else next((a for a in first.iter('animation') if a.find('channel') is not None), first)
            given = inner.get('id') or first.get('id')
            ident = given or '%s-%d' % (stem, first_n)
            if len(items) > 1:
                shared = sorted(set.intersection(*[{c[1].partition('/')[0] for c in i[2]} for i in items[:2]]))
                doc.warn(None, 'animations %s animate the same node(s) %s; merged into one entry "%s"'
                         % (', '.join(i[1].get('id') or '%s-%d' % (stem, i[0]) for i in items),
                                                                  ', '.join(shared[:5]), ident))
            # As Xcode does: the id is the name too, and one without an id is named after its first sampler and gets the file's name and a number as its id
            name = given or next((s.get('id') for s in first.iter('sampler') if s.get('id')), ident)
            entries.append({**self.animation_entry(ident, [c for i in items for c in i[2]]), 'name': name})
        return [e for e in entries if e['channels']]

    def unique_names(self, roots):
        """Channels bind by node name ("/name.transform", as Xcode's output does). A name that is empty, shared by two
        nodes, or contains '.' or '/' cannot bind unambiguously: such an animated node gets a generated unique name
        (warned); its COLLADA id stays its identifier."""
        seen = {}
        def walk(n):
            if n.get('name'):
                seen[n['name']] = seen.get(n['name'], 0) + 1
            for c in n['children']:
                walk(c)
        for r in roots:
            walk(r)
        done = set()
        for a in self.anims:
            for ch in a['channels']:
                n = self.instances[ch['node_id']][0]
                if ch['node_id'] not in done:
                    done.add(ch['node_id'])
                    name = n.get('name') or ''
                    if not name or seen.get(name, 0) > 1 or re.search(r'[./]', name):
                        new = 'fl_%s' % re.sub(r'[^A-Za-z0-9_]', '_', ch['node_id'])
                        while new in seen:
                            new += '_'
                        seen[new] = 1
                        self.doc.warn(None, 'animated node %s has the ambiguous name "%s"; renamed "%s" so its animation '
                                      'binds to it' % (ch['node_id'], name, new))
                        n['name'] = new
                ch['node'] = n['name']

    def read(self):
        scene_el = self.doc.root.find('scene/instance_visual_scene')
        if scene_el is None:
            self.doc.fail(None, 'no <scene><instance_visual_scene>')
        vs = self.doc.ref(scene_el.get('url'), scene_el)
        nodes = [self.node(n) for n in vs.findall('node')]
        self.anims = self.animations()
        self.unique_names(nodes)
        self.resolve_joints(nodes)
        # node ids must be unique in the output: later placements of an instanced node get a suffix
        used = {}
        def ids(n):
            if n.get('id'):
                k = used.get(n['id'], 0)
                used[n['id']] = k + 1
                if k:
                    n['id'] = '%s-instance%d' % (n['id'], k + 1)
            for c in n['children']:
                ids(c)
        for n in nodes:
            ids(n)
        for g in self.geometries.values():
            if g is not None:
                g.pop('_pos_index', None)
        return {'format': 'flscn-3', 'source': os.path.basename(self.path), 'upAxis': self.doc.up,
                'unit': self.doc.unit, 'nodes': nodes, 'geometries': {k: v for k, v in self.geometries.items() if v},
                'materials': self.materials, 'lights': self.lights, 'cameras': self.cameras, 'skins': self.skins,
                'animations': self.anims, 'warnings': self.warnings}

    def resolve_joints(self, roots):
        """Each skin's joint names -> output node ids. Joints are sids (Name_array) looked up under the skeleton
        roots of the instance_controller, or ids (IDREF_array)."""
        by_sid = {}
        def walk(n, under):
            if n.get('sid'):
                for r in under:
                    by_sid.setdefault((r, n['sid']), []).append(n)
                by_sid.setdefault((None, n['sid']), []).append(n)
            if n.get('name'):
                by_sid.setdefault((None, 'name:' + n['name']), []).append(n)
            for c in n['children']:
                walk(c, under + ((n.get('id'),) if n.get('id') else ()))
        for r in roots:
            walk(r, ())
        for key, s in self.skins.items():
            bones = []
            for j in s['joints']:
                cands = []
                if s['joint_kind'] == 'idref':
                    cands = self.instances.get(j, [])
                else:
                    for sk in s['skeletons']:
                        cands = by_sid.get((sk, j), [])
                        if cands:
                            break
                    if not cands:
                        cands = by_sid.get((None, j), []) or by_sid.get((None, 'name:' + j), [])
                if not cands:
                    self.doc.fail(None, 'skin %s: joint %s not found' % (s['controller'], j))
                if len(cands) > 1:
                    self.doc.fail(None, 'skin %s: joint %s matches %d nodes' % (s['controller'], j, len(cands)))
                n = cands[0]
                if not n.get('id'):
                    self.doc.fail(None, 'skin %s: joint %s has no id' % (s['controller'], j))
                bones.append(n['id'])
            if len(set(bones)) != len(bones):
                self.doc.fail(None, 'skin %s: two joints resolve to the same node' % s['controller'])
            s['bones'] = bones


def bezier_at(t, p0, c0, c1, p1):
    """Value at time t of the cubic Bezier through 2D points p0 (start key), c0 (its OUT_TANGENT), c1 (the next key's
    IN_TANGENT), p1 (next key). The control times are clamped into the segment so time is monotonic in s."""
    t0, t3 = p0[0], p1[0]
    x1, x2 = min(max(c0[0], t0), t3), min(max(c1[0], t0), t3)
    def bx(s):
        u = 1 - s
        return u * u * u * t0 + 3 * u * u * s * x1 + 3 * u * s * s * x2 + s * s * s * t3
    lo, hi = 0.0, 1.0
    for _ in range(60):
        mid = (lo + hi) / 2
        if bx(mid) < t:
            lo = mid
        else:
            hi = mid
    s = (lo + hi) / 2; u = 1 - s
    return u * u * u * p0[1] + 3 * u * u * s * c0[1] + 3 * u * s * s * c1[1] + s * s * s * p1[1]


def sample(times, vals, stride, interp, t, tang=None):
    if t <= times[0]:
        return vals[0:stride]
    if t >= times[-1]:
        return vals[(len(times) - 1) * stride:len(times) * stride]
    for k in range(len(times) - 1):
        if times[k] <= t < times[k + 1]:
            a, b = vals[k * stride:(k + 1) * stride], vals[(k + 1) * stride:(k + 2) * stride]
            if interp[k] == 'STEP':
                return a
            if interp[k] == 'BEZIER' and tang:
                out_t, in_t = tang['OUT_TANGENT'], tang['IN_TANGENT']
                res = []
                for c in range(stride):
                    o = out_t[k * 2 * stride + 2 * c:k * 2 * stride + 2 * c + 2]
                    i_ = in_t[(k + 1) * 2 * stride + 2 * c:(k + 1) * 2 * stride + 2 * c + 2]
                    res.append(bezier_at(t, (times[k], a[c]), o, i_, (times[k + 1], b[c])))
                return res
            f = (t - times[k]) / (times[k + 1] - times[k])
            return [x + (y - x) * f for x, y in zip(a, b)]
    return vals[-stride:]


def read(path, search_root=None):
    """search_root: where missing images are looked up by name (the .scnassets folder); None = no lookup. Every failure is a ColladaError that names the file."""
    reader = None
    try:
        reader = Reader(path, search_root)
        return reader.read()
    except ColladaError as e:
        err = e
    except RecursionError:
        err = ColladaError('%s: the node tree is too deep' % path)
    except Exception as e:     # never a traceback for a malformed file
        err = ColladaError('%s: internal error reading the file (%s: %s)' % (path, type(e).__name__, e))
    err.warnings = list(reader.warnings) if reader is not None else []      # printed with the failure too
    raise err

