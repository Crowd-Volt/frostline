"""What stands in a COLLADA document (.dae) by itself: numbers and references, shapes, materials, lights and cameras. collada.py puts them on the nodes of a scene and reads the movements.

Matrices are 16 numbers, row by row, for column vectors, as in COLLADA."""
import base64
import math
import os
import re
import struct
import xml.etree.ElementTree as ET


class ColladaError(Exception):
    pass


def _ns(tag):
    return tag.split('}', 1)[1] if '}' in tag else tag


def _strip(root):
    for el in root.iter():
        el.tag = _ns(el.tag)
    return root


def b64f(values):
    return base64.b64encode(struct.pack('<%df' % len(values), *values)).decode()


def b64u32(values):
    return base64.b64encode(struct.pack('<%dI' % len(values), *values)).decode()


def b64u16(values):
    return base64.b64encode(struct.pack('<%dH' % len(values), *values)).decode()


# ---- 4x4 matrices: lists of 16, row-major, column vectors -------------------------------------------------------
I4 = [1.0, 0, 0, 0, 0, 1.0, 0, 0, 0, 0, 1.0, 0, 0, 0, 0, 1.0]


def mmul(a, b):
    return [sum(a[r * 4 + k] * b[k * 4 + c] for k in range(4)) for r in range(4) for c in range(4)]


def transpose(a):
    return [a[c * 4 + r] for r in range(4) for c in range(4)]


def translate(x, y, z):
    return [1.0, 0, 0, x, 0, 1.0, 0, y, 0, 0, 1.0, z, 0, 0, 0, 1.0]


def scale(x, y, z):
    return [x, 0, 0, 0, 0, y, 0, 0, 0, 0, z, 0, 0, 0, 0, 1.0]


def rotate(ax, ay, az, deg):
    n = math.sqrt(ax * ax + ay * ay + az * az) or 1.0
    x, y, z = ax / n, ay / n, az / n
    a = math.radians(deg); c, s, t = math.cos(a), math.sin(a), 1 - math.cos(a)
    return [t * x * x + c, t * x * y - s * z, t * x * z + s * y, 0,
            t * x * y + s * z, t * y * y + c, t * y * z - s * x, 0,
            t * x * z - s * y, t * y * z + s * x, t * z * z + c, 0, 0, 0, 0, 1.0]


def lookat(eye, center, up):
    f = [center[i] - eye[i] for i in range(3)]
    n = math.sqrt(sum(v * v for v in f)) or 1.0; f = [v / n for v in f]
    s = [f[1] * up[2] - f[2] * up[1], f[2] * up[0] - f[0] * up[2], f[0] * up[1] - f[1] * up[0]]
    n = math.sqrt(sum(v * v for v in s)) or 1.0; s = [v / n for v in s]
    u = [s[1] * f[2] - s[2] * f[1], s[2] * f[0] - s[0] * f[2], s[0] * f[1] - s[1] * f[0]]
    return [s[0], u[0], -f[0], eye[0], s[1], u[1], -f[1], eye[1], s[2], u[2], -f[2], eye[2], 0, 0, 0, 1.0]


def rotation_between(a, b):
    """Angle in degrees of the relative rotation between the upper 3x3 parts (normalised columns) of two matrices."""
    def cols(m):
        cs = []
        for c in range(3):
            v = [m[r * 4 + c] for r in range(3)]
            n = math.sqrt(sum(x * x for x in v)) or 1.0
            cs.append([x / n for x in v])
        return cs
    ca, cb = cols(a), cols(b)
    tr = sum(sum(ca[c][r] * cb[c][r] for r in range(3)) for c in range(3))
    return math.degrees(math.acos(max(-1.0, min(1.0, (tr - 1) / 2))))


def matdiff(a, b):
    return max(abs(x - y) for x, y in zip(a, b))


def quat_from_matrix(m):
    """(x, y, z, w) of the rotation in the upper 3x3 (columns normalised) of a row-major, column-vector matrix."""
    cs = []
    for c in range(3):
        v = [m[r * 4 + c] for r in range(3)]
        n = math.sqrt(sum(x * x for x in v)) or 1.0
        cs.append([x / n for x in v])
    R = [[cs[c][r] for c in range(3)] for r in range(3)]
    tr = R[0][0] + R[1][1] + R[2][2]
    if tr > 0:
        s = math.sqrt(tr + 1.0) * 2
        q = [(R[2][1] - R[1][2]) / s, (R[0][2] - R[2][0]) / s, (R[1][0] - R[0][1]) / s, s / 4]
    else:
        i = max(range(3), key=lambda k: R[k][k]); j, k = (i + 1) % 3, (i + 2) % 3
        s = math.sqrt(max(1e-12, 1.0 + R[i][i] - R[j][j] - R[k][k])) * 2
        q = [0.0, 0.0, 0.0, 0.0]
        q[i] = s / 4; q[j] = (R[j][i] + R[i][j]) / s; q[k] = (R[k][i] + R[i][k]) / s; q[3] = (R[k][j] - R[j][k]) / s
    n = math.sqrt(sum(x * x for x in q)) or 1.0
    return [x / n for x in q]


def slerp(a, b, f):
    d = sum(x * y for x, y in zip(a, b)); sgn = -1.0 if d < 0 else 1.0; d *= sgn
    if d > 0.9995:
        wa, wb = 1 - f, f
    else:
        th = math.acos(min(1.0, d)); wa, wb = math.sin((1 - f) * th) / math.sin(th), math.sin(f * th) / math.sin(th)
    q = [wa * x + wb * sgn * y for x, y in zip(a, b)]
    n = math.sqrt(sum(x * x for x in q)) or 1.0
    return [x / n for x in q]


def quat_matrix(q, tr=(0.0, 0.0, 0.0)):
    """Row-major, column-vector 4x4 of rotation q (x, y, z, w) then translation tr."""
    x, y, z, w = q
    return [1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w), tr[0],
            2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w), tr[1],
            2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y), tr[2], 0.0, 0.0, 0.0, 1.0]


def det3(m):
    return (m[0] * (m[5] * m[10] - m[6] * m[9]) - m[1] * (m[4] * m[10] - m[6] * m[8]) + m[2] * (m[4] * m[9] - m[5] * m[8]))


def pad_channels(channels, duration):
    """Every channel's keys end at the entry's duration (SceneKit maps key times onto the whole entry): a channel that
    ends earlier gets a hold key repeating its last value."""
    for ch in channels:
        if ch['times'] and ch['times'][-1] < duration - 1e-9:
            ch['times'].append(duration)
            for key, width in (('matrices', 16), ('translations', 3), ('quaternions', 4)):
                if key in ch:
                    raw = base64.b64decode(ch[key])
                    ch[key] = base64.b64encode(raw + raw[-4 * width:]).decode()


# Change of basis to Y up. COLLADA <up_axis>: Y_UP (identity), Z_UP: (x, y, z) -> (x, z, -y), X_UP: (x, y, z) -> (-y, x, z).
BASES = {
    'Y_UP': I4,
    'Z_UP': [1.0, 0, 0, 0, 0, 0, 1.0, 0, 0, -1.0, 0, 0, 0, 0, 0, 1.0],
    'X_UP': [0, -1.0, 0, 0, 1.0, 0, 0, 0, 0, 0, 1.0, 0, 0, 0, 0, 1.0],
}


def describe(el):
    return '<%s%s>' % (el.tag, ' id="%s"' % el.get('id') if el.get('id') else ' sid="%s"' % el.get('sid') if el.get('sid') else '')


class Doc:
    def __init__(self, path, search_root=None):
        self.path = path
        self.search_root = search_root
        self.warnings = []
        try:
            self.root = _strip(ET.parse(path).getroot())
        except ET.ParseError as e:
            raise ColladaError('%s: not a COLLADA document (%s)' % (path, e))
        if self.root.tag != 'COLLADA':
            raise ColladaError('%s: root element is <%s>, not <COLLADA>' % (path, self.root.tag))
        self.ids = {}
        for el in self.root.iter():
            i = el.get('id')
            if i is not None:
                self.ids.setdefault(i, el)
        asset = self.root.find('asset')
        self.up = ((asset.findtext('up_axis') if asset is not None else None) or 'Y_UP').strip()
        if self.up not in BASES:
            self.fail(asset.find('up_axis'), 'unsupported up_axis %s' % self.up)
        u = asset.find('unit') if asset is not None else None
        self.unit = self.number(u, u.get('meter', '1'), 'meter') if u is not None else 1.0
        if self.unit <= 0:
            self.fail(u, 'unit meter must be positive')
        self.B = BASES[self.up]
        self.Bt = transpose(self.B)

    # errors and number parsing, always naming the file and the element
    def fail(self, el, msg):
        raise ColladaError('%s: %s%s' % (self.path, (describe(el) + ': ') if el is not None else '', msg))

    def warn(self, el, msg):
        self.warnings.append('%s%s' % ((describe(el) + ': ') if el is not None else '', msg))

    def number(self, el, text, what='value'):
        try:
            v = float(text)
        except (TypeError, ValueError):
            self.fail(el, '%s %r is not a number' % (what, text))
        if not math.isfinite(v):
            self.fail(el, '%s %r is not finite' % (what, text))
        return v

    def floats(self, el, n=None, text=None):
        text = el.text if text is None else text
        out = []
        for tok in (text or '').split():
            out.append(self.number(el, tok))
        if n is not None and len(out) != n:
            self.fail(el, 'expected %d numbers, found %d' % (n, len(out)))
        return out

    def ints(self, el, text=None):
        out = []
        for tok in ((el.text if text is None else text) or '').split():
            try:
                out.append(int(tok))
            except ValueError:
                self.fail(el, 'expected integers, found %r' % tok)
        return out

    def int_attr(self, el, name, default):
        v = el.get(name)
        if v is None:
            return default
        try:
            return int(v)
        except ValueError:
            self.fail(el, '%s="%s" is not an integer' % (name, v))

    def locate(self, p):
        """An image path as the converted scene should reference it, relative to the .dae. When the file is not where
        the COLLADA document says, it is looked up by name under the search root (the .scnassets folder), as Xcode's
        converter does. Several matches: the one sharing the longest tail of the original path, then the shortest. Not
        found anywhere: warned, the path kept."""
        here = os.path.dirname(os.path.abspath(self.path))
        if p and (os.path.isabs(p) or re.match(r'^[A-Za-z]:[\\/]', p)):
            # an absolute path from the exporting machine (file:///Users/..., C:\...): never used as it is; the file is
            # looked up by name under the search root, or next to the file for a loose .dae
            name = re.split(r'[\\/]', p)[-1]
            roots = [self.search_root] if self.search_root else []
            found = []
            for r0 in roots:
                for root, dirs, files in os.walk(r0):
                    dirs.sort()
                    if name in files:
                        found.append(os.path.join(root, name))
            if not roots and os.path.isfile(os.path.join(here, name)):
                found = [os.path.join(here, name)]
            if not found:
                self.fail(None, 'image path %s is absolute and no file named %s was found under %s' % (p, name, self.search_root or here))
            found.sort(key=lambda f: (len(os.path.relpath(f, here).split(os.sep)), f))
            rel = os.path.relpath(found[0], here).replace(os.sep, '/')
            self.warn(None, 'image path %s is absolute; using %s, found by file name%s' % (
                p, rel, '' if len(found) == 1 else ' (the nearest of %d files with that name)' % len(found)))
            return rel
        if not p or os.path.exists(os.path.join(here, p)):
            return p
        if not self.search_root:
            self.warn(None, 'image %s does not exist next to the file' % p)
            return p
        name = os.path.basename(p)
        found = []
        for root, dirs, files in os.walk(self.search_root):
            dirs.sort()
            if name in files:
                found.append(os.path.join(root, name))
        if not found:
            self.warn(None, 'image %s not found (also not by name under %s)' % (p, self.search_root))
            return p
        want = p.replace('\\', '/').split('/')
        def score(f):
            parts = os.path.relpath(f, self.search_root).split(os.sep)
            n = 0
            while n < min(len(parts), len(want)) and parts[-1 - n] == want[-1 - n]:
                n += 1
            return (-n, len(parts), f)
        return os.path.relpath(sorted(found, key=score)[0], here)

    def ref(self, url, at=None):
        if not url:
            self.fail(at, 'empty reference')
        if url.startswith('#'):
            url = url[1:]
        el = self.ids.get(url)
        if el is None:
            self.fail(at, 'reference #%s not found' % url)
        return el

    # change of basis
    def conj(self, m):
        return m if self.B is I4 else mmul(mmul(self.B, m), self.Bt)

    def vec(self, values, comps):
        """positions/normals: x' = B x (3 components; extra components left as they are)."""
        if self.B is I4 or comps < 3:
            return values
        out = list(values)
        B = self.B
        for i in range(0, len(values) - comps + 1, comps):
            x, y, z = values[i:i + 3]
            out[i] = B[0] * x + B[1] * y + B[2] * z
            out[i + 1] = B[4] * x + B[5] * y + B[6] * z
            out[i + 2] = B[8] * x + B[9] * y + B[10] * z
        return out


# ---- sources ------------------------------------------------------------------------------------------------
def source_values(doc, src_el):
    """(values, stride, count) of a <source>, every count/stride/offset checked against the array."""
    arr = None
    for kind in ('float_array', 'int_array', 'Name_array', 'IDREF_array', 'SIDREF_array', 'bool_array'):
        arr = src_el.find(kind)
        if arr is not None:
            break
    if arr is None:
        doc.fail(src_el, 'source has no array')
    if arr.tag == 'float_array':
        vals = doc.floats(arr)
    elif arr.tag == 'int_array':
        vals = [float(v) for v in doc.ints(arr)]
    else:
        vals = (arr.text or '').split()
    declared = doc.int_attr(arr, 'count', len(vals))
    if declared != len(vals):
        doc.fail(arr, 'count="%d" but %d values' % (declared, len(vals)))
    acc = src_el.find('technique_common/accessor')
    if acc is None:
        return vals, 1, len(vals)
    stride = doc.int_attr(acc, 'stride', 1)
    count = doc.int_attr(acc, 'count', -1)
    offset = doc.int_attr(acc, 'offset', 0)
    if stride < 1:
        doc.fail(acc, 'stride must be at least 1, is %d' % stride)
    if count < 0:
        doc.fail(acc, 'count missing or negative')
    if offset < 0:
        doc.fail(acc, 'offset must not be negative')
    params = len(acc.findall('param'))
    if params > stride:
        doc.fail(acc, '%d params do not fit stride %d' % (params, stride))
    if offset + count * stride > len(vals):
        doc.fail(acc, 'count %d x stride %d + offset %d needs %d values, the array has %d'
                 % (count, stride, offset, offset + count * stride, len(vals)))
    return vals[offset:offset + count * stride], stride, count


# ---- geometry -----------------------------------------------------------------------------------------------
SEMANTIC = {'POSITION': 'vertex', 'VERTEX': 'vertex', 'NORMAL': 'normal', 'TEXCOORD': 'texcoord', 'COLOR': 'color',
            'TEXTANGENT': 'tangent', 'TANGENT': 'tangent', 'TEXBINORMAL': 'binormal', 'BINORMAL': 'binormal'}
PRIMS = ('triangles', 'polylist', 'polygons', 'trifans', 'tristrips', 'lines', 'linestrips')


def mesh_geometry(doc, geom):
    mesh = geom.find('mesh')
    if mesh is None:
        kinds = [c.tag for c in geom if c.tag not in ('asset', 'extra')]
        doc.fail(geom, 'geometry is not a <mesh> (%s)' % ','.join(kinds))
    verts = mesh.find('vertices')
    vinputs = [(i.get('semantic'), i.get('source')) for i in verts.findall('input')] if verts is not None else []
    for prim in mesh:
        if prim.tag in ('splines', 'convex_mesh', 'brep'):
            doc.fail(prim, 'not supported')
    sources = {}          # source id -> (values, stride, count)
    def src(url, at):
        sid = (url or '').lstrip('#')
        if sid not in sources:
            el = doc.ref(url, at)
            if el.tag != 'source':
                doc.fail(at, 'input source #%s is a <%s>, not a <source>' % (sid, el.tag))
            sources[sid] = source_values(doc, el)
        return sid
    groups = []
    for prim in mesh:
        if prim.tag not in PRIMS:
            continue
        inputs = []
        for inp in prim.findall('input'):
            sem = inp.get('semantic')
            off = doc.int_attr(inp, 'offset', 0)
            st = doc.int_attr(inp, 'set', 0)
            if off < 0:
                doc.fail(inp, 'negative offset')
            if sem == 'VERTEX':
                if verts is None or inp.get('source', '').lstrip('#') != verts.get('id'):
                    doc.fail(inp, 'VERTEX input must name the mesh <vertices>')
                for vsem, vsrc in vinputs:
                    if vsem not in SEMANTIC:
                        doc.warn(verts, 'vertex input %s ignored' % vsem); continue
                    inputs.append((vsem, 0 if vsem == 'POSITION' else st, off, src(vsrc, verts)))
            elif sem in SEMANTIC:
                inputs.append((sem, st, off, src(inp.get('source'), inp)))
            else:
                doc.warn(inp, 'input semantic %s ignored' % sem)
        if not any(i[0] == 'POSITION' for i in inputs):
            doc.fail(prim, 'no POSITION input')
        stride = 1 + max(doc.int_attr(i, 'offset', 0) for i in prim.findall('input'))
        def chunk(p_el, p):
            if len(p) % stride:
                doc.fail(p_el, '%d indices are not a multiple of the %d inputs per vertex' % (len(p), stride))
            out = []
            for k in range(len(p) // stride):
                v = []
                for sem, st, off, sid in inputs:
                    i = p[k * stride + off]
                    count = sources[sid][2]
                    if not 0 <= i < count:
                        doc.fail(p_el, 'index %d of %s is outside source #%s (%d items)' % (i, sem, sid, count))
                    v.append((sid, i))
                out.append(tuple(v))
            return out
        count = doc.int_attr(prim, 'count', -1)
        tris, lines = [], []
        if prim.tag == 'triangles':
            p_el = prim.find('p')
            vs = chunk(p_el, doc.ints(p_el)) if p_el is not None else []
            if count >= 0 and len(vs) != count * 3:
                doc.fail(prim, 'count="%d" needs %d vertices, <p> has %d' % (count, count * 3, len(vs)))
            if len(vs) % 3:
                doc.fail(prim, '%d vertices are not whole triangles' % len(vs))
            tris = [tuple(vs[k:k + 3]) for k in range(0, len(vs), 3)]
        elif prim.tag == 'polylist':
            p_el, vc_el = prim.find('p'), prim.find('vcount')
            vs = chunk(p_el, doc.ints(p_el)) if p_el is not None else []
            vcount = doc.ints(vc_el) if vc_el is not None else []
            if count >= 0 and len(vcount) != count:
                doc.fail(prim, 'count="%d" but <vcount> has %d entries' % (count, len(vcount)))
            if any(n < 3 for n in vcount):
                doc.fail(vc_el, 'a polygon has fewer than 3 vertices')
            if sum(vcount) != len(vs):
                doc.fail(prim, '<vcount> sums to %d vertices, <p> has %d' % (sum(vcount), len(vs)))
            pos = 0
            for n in vcount:
                poly = vs[pos:pos + n]; pos += n
                tris += [(poly[0], poly[k], poly[k + 1]) for k in range(1, n - 1)]
        elif prim.tag in ('polygons', 'trifans', 'tristrips'):
            if prim.find('ph') is not None:
                doc.fail(prim.find('ph'), 'polygons with holes are not supported')
            ps = prim.findall('p')
            if count >= 0 and len(ps) != count:
                doc.fail(prim, 'count="%d" but %d <p>' % (count, len(ps)))
            for p_el in ps:
                vs = chunk(p_el, doc.ints(p_el))
                if len(vs) < 3:
                    doc.fail(p_el, 'fewer than 3 vertices')
                if prim.tag == 'tristrips':
                    tris += [(vs[k], vs[k + 1], vs[k + 2]) if k % 2 == 0 else (vs[k + 1], vs[k], vs[k + 2]) for k in range(len(vs) - 2)]
                else:
                    tris += [(vs[0], vs[k], vs[k + 1]) for k in range(1, len(vs) - 1)]
        elif prim.tag == 'lines':
            p_el = prim.find('p')
            vs = chunk(p_el, doc.ints(p_el)) if p_el is not None else []
            if len(vs) % 2 or (count >= 0 and len(vs) != count * 2):
                doc.fail(prim, '%d vertices are not %s whole lines' % (len(vs), count if count >= 0 else ''))
            lines = [tuple(vs[k:k + 2]) for k in range(0, len(vs), 2)]
        elif prim.tag == 'linestrips':
            ps = prim.findall('p')
            if count >= 0 and len(ps) != count:
                doc.fail(prim, 'count="%d" but %d <p>' % (count, len(ps)))
            for p_el in ps:
                vs = chunk(p_el, doc.ints(p_el))
                if len(vs) < 2:
                    doc.fail(p_el, 'a line strip needs 2 vertices')
                lines += [(vs[k], vs[k + 1]) for k in range(len(vs) - 1)]
        groups.append({'material': prim.get('material'), 'inputs': inputs, 'tris': tris, 'lines': lines, 'el': prim})
    if not groups:
        return None
    # one vertex buffer for the geometry, channels keyed by (semantic, set); each vertex keeps the source it came
    # from per channel, so primitive groups that name different sources for the same channel stay correct
    keys = []
    for g in groups:
        for sem, st, off, sid in g['inputs']:
            if (sem, st) not in keys:
                keys.append((sem, st))
    vindex, vtuple, elements = {}, [], []
    for g in groups:
        pos = {(sem, st): i for i, (sem, st, off, sid) in enumerate(g['inputs'])}
        def vid(v):
            key = tuple(v[pos[k]] if k in pos else None for k in keys)
            n = vindex.get(key)
            if n is None:
                n = vindex[key] = len(vtuple); vtuple.append(key)
            return n
        if g['tris']:
            elements.append({'material': g['material'], 'primitive': 'triangles', 'indices': [vid(v) for t in g['tris'] for v in t]})
        if g['lines']:
            elements.append({'material': g['material'], 'primitive': 'lines', 'indices': [vid(v) for l in g['lines'] for v in l]})
        missing = [k for k in keys if k not in pos]
        if missing:
            doc.warn(g['el'], 'has no %s input; its vertices get the value 0 there (a TEXCOORD 0 is (0, 0) in COLLADA, written as '
                              '(0, 1) in SceneKit\'s flipped t; a NORMAL 0 has no direction)' % ', '.join('%s set %d' % m for m in missing))
    pos_key = keys.index(('POSITION', 0))
    out_sources = []
    texsets = sorted({st for sem, st in keys if sem == 'TEXCOORD'})
    for k, (sem, st) in enumerate(keys):
        comps = {'TEXCOORD': 2, 'COLOR': 4}.get(sem, 3)
        out = []
        for t in vtuple:
            if t[k] is None:
                out += [0.0] * comps; continue
            sid, i = t[k]
            vals, stride, count = sources[sid]
            row = [float(x) for x in vals[i * stride:i * stride + comps]]
            if sem == 'COLOR' and len(row) == 3:
                row.append(1.0)
            if len(row) < comps:
                if sem == 'TEXCOORD' and len(row) == 1:
                    row.append(0.0)
                else:
                    doc.fail(geom, '%s source #%s has %d components, %d needed' % (sem, sid, len(row), comps))
            out += row[:comps]
        if sem == 'TEXCOORD':
            out = [v if j % 2 == 0 else 1.0 - v for j, v in enumerate(out)]      # COLLADA t up, SceneKit t down
        if sem in ('POSITION', 'NORMAL', 'TEXTANGENT', 'TANGENT', 'TEXBINORMAL', 'BINORMAL'):
            out = doc.vec(out, comps)
        out_sources.append({'semantic': SEMANTIC[sem], 'set': st, 'channel': texsets.index(st) if sem == 'TEXCOORD' else 0,
                            'components': comps, 'count': len(vtuple), 'data': b64f(out)})
    pos_index = [t[pos_key][1] for t in vtuple]
    out_elements = [{'material': e['material'], 'primitive': e['primitive'],
                     'count': len(e['indices']) // (3 if e['primitive'] == 'triangles' else 2),
                     'indices': b64u32(e['indices'])} for e in elements]
    return {'id': geom.get('id'), 'name': geom.get('name') or geom.get('id'), 'sources': out_sources,
            'elements': out_elements, 'texcoord_sets': texsets, 'vertex_count': len(vtuple), '_pos_index': pos_index}


# ---- effects and materials ----------------------------------------------------------------------------------
WRAP = {'WRAP': 'repeat', 'REPEAT': 'repeat', 'CLAMP': 'clamp', 'CLAMP_TO_EDGE': 'clamp', 'MIRROR': 'mirror',
        'MIRRORED_REPEAT': 'mirror', 'BORDER': 'clampToBorder', 'NONE': 'clampToBorder'}
FILTER = {'NONE': 'none', 'NEAREST': 'nearest', 'LINEAR': 'linear', 'NEAREST_MIPMAP_NEAREST': 'nearest',
          'LINEAR_MIPMAP_NEAREST': 'linear', 'NEAREST_MIPMAP_LINEAR': 'nearest', 'LINEAR_MIPMAP_LINEAR': 'linear'}


def image_path(doc, image_id, at):
    img = doc.ids.get(image_id)
    if img is None or img.tag != 'image':
        return None
    init = img.find('init_from')
    if init is None:
        doc.fail(img, 'image has no <init_from> (embedded images are not supported)')
    ref = init.find('ref')                       # COLLADA 1.5: <init_from><ref>path</ref></init_from>
    p = (ref.text if ref is not None else init.text) or ''
    p = p.strip()
    if not p:
        doc.fail(img, 'empty image path')
    if p.startswith('file://'):
        p = p[7:]
    return doc.locate(p.replace('%20', ' '))


def color_or_texture(doc, el, params):
    if el is None:
        return None
    c = el.find('color')
    if c is not None:
        v = doc.floats(c)
        if len(v) not in (3, 4):
            doc.fail(c, 'a colour needs 3 or 4 numbers, found %d' % len(v))
        return {'color': (v + [1.0])[:4]}
    f = el.find('float')
    if f is not None:
        return {'float': doc.floats(f, 1)[0]}
    pr = el.find('param')
    if pr is not None:
        np = params.get(pr.get('ref'))
        if np is None or np.tag not in ('float', 'float3', 'float4'):
            doc.fail(pr, 'param ref="%s" names no float/float3/float4 newparam' % pr.get('ref'))
        doc.floats(np)
        doc.warn(pr, 'the value of param "%s" is not read by Xcode, which takes the default of <%s>: so it is here' % (pr.get('ref'), el.tag))
        return None
    t = el.find('texture')
    if t is not None:
        samp = params.get(t.get('texture'))
        out = {'texcoord': t.get('texcoord'), 'wrapS': 'repeat', 'wrapT': 'repeat', 'minFilter': 'linear',
               'magFilter': 'linear', 'mipFilter': 'linear'}
        image = None
        if samp is not None and samp.tag == 'sampler2D':
            surf_sid = (samp.findtext('source') or '').strip()
            surf = params.get(surf_sid)
            if surf is not None:
                image = (surf.findtext('init_from') or '').strip()
            elif samp.find('instance_image') is not None:
                image = samp.find('instance_image').get('url', '').lstrip('#')
            for k, key in (('wrap_s', 'wrapS'), ('wrap_t', 'wrapT')):
                v = samp.findtext(k)
                if v:
                    if v.strip() not in WRAP:
                        doc.fail(samp, '%s %s is not a COLLADA wrap mode' % (k, v.strip()))
                    out[key] = WRAP[v.strip()]
            for k, key in (('minfilter', 'minFilter'), ('magfilter', 'magFilter'), ('mipfilter', 'mipFilter')):
                v = samp.findtext(k)
                if v:
                    out[key] = FILTER.get(v.strip(), 'linear')
        else:
            image = (t.get('texture') or '').strip()     # COLLADA 1.4 shortcut: texture names an image directly
        path = image_path(doc, image, t)
        if path is None:
            doc.fail(t, 'texture "%s" names no image' % t.get('texture'))
        out['image'] = path
        return out
    doc.fail(el, 'expects <color>, <float>, <param> or <texture>')


# <extra><technique profile=...> sets from common exporters whose bump/normal map is read (others are warned by name):
# FCOLLADA (Blender, FBX converter), OpenCOLLADA3dsMax, OpenCOLLADAMaya, MAYA
EXPORTER_PROFILES = ('FCOLLADA', 'OpenCOLLADA3dsMax', 'OpenCOLLADAMaya', 'MAYA')


def effect(doc, eff):
    prof = eff.find('profile_COMMON')
    if prof is None:
        others = [c.tag for c in eff if c.tag.startswith('profile_')]
        doc.warn(eff, 'no profile_COMMON (%s); a default blinn material is used' % (','.join(others) or 'no profile'))
        return {'model': 'blinn', 'props': {}}
    params = {}
    for scope in (prof, prof.find('technique')):
        if scope is None:
            continue
        for np in scope.findall('newparam'):
            for child in np:
                if child.tag in ('surface', 'sampler2D', 'float', 'float3', 'float4'):
                    params[np.get('sid')] = child
    tech = prof.find('technique')
    shading = None
    for model in ('blinn', 'phong', 'lambert', 'constant'):
        shading = tech.find(model) if tech is not None else None
        if shading is not None:
            break
    if shading is None:
        doc.fail(eff, 'profile_COMMON has no blinn/phong/lambert/constant technique')
    out = {'model': model, 'props': {}}
    for name in ('emission', 'ambient', 'diffuse', 'specular', 'reflective', 'transparent'):
        v = color_or_texture(doc, shading.find(name), params)
        if v is not None:
            if 'float' in v:
                doc.fail(shading.find(name), 'expects a colour or texture')
            if name == 'reflective' and 'color' in v:
                if any(v['color'][:3]):
                    doc.warn(shading.find(name), 'a reflective colour is not kept by Xcode: it is left out here too')
                continue
            out['props'][name] = v
    if model == 'constant':              # such a material has no diffuse colour of its own, and SceneKit's default would be white
        out['props'].setdefault('diffuse', {'color': [0.0, 0.0, 0.0, 1.0]})
    tr = shading.find('transparent')
    if tr is not None:
        mode = tr.get('opaque', 'A_ONE')
        if mode not in ('A_ONE', 'RGB_ZERO', 'A_ZERO', 'RGB_ONE'):
            doc.fail(tr, 'opaque="%s" is not a COLLADA mode' % mode)
        if mode in ('A_ZERO', 'RGB_ONE'):
            doc.warn(tr, 'opaque="%s" has no SceneKit equivalent; converted as %s' % (mode, 'A_ONE' if mode == 'A_ZERO' else 'RGB_ZERO'))
            mode = 'A_ONE' if mode == 'A_ZERO' else 'RGB_ZERO'
        out['opaque'] = mode
        seen = out['props'].get('transparent', {})
        if mode == 'RGB_ZERO' and 'color' in seen:              # Xcode keeps how much is seen through as a colour of the screen, .25 as .537
            seen['color'] = [min(1.0, x * 12.92 if x <= 0.0031308 else 1.055 * x ** (1 / 2.4) - 0.055) for x in seen['color'][:3]] + seen['color'][3:]
    for name in ('shininess', 'transparency', 'reflectivity', 'index_of_refraction'):
        v = color_or_texture(doc, shading.find(name), params)
        if v is not None:
            if 'float' not in v:
                doc.fail(shading.find(name), 'expects a float')
            out[name] = v['float']
    if out.get('shininess', 0) > 1:      # an exponent of 0 to 100 in the file, 0 to 1 in SceneKit
        out['shininess'] /= 100
    if 'reflective' not in out['props']:
        out.pop('reflectivity', None)
    if out.get('index_of_refraction', 1.0) != 1.0:
        doc.warn(shading.find('index_of_refraction'), 'index_of_refraction %g has no SceneKit material property; not converted'
                 % out['index_of_refraction'])
    extra_techs = [t for t in prof.findall('technique')[1:]]
    for t in extra_techs:
        doc.warn(t, 'second <technique sid="%s"> in profile_COMMON is not converted (only the first is)' % t.get('sid'))
    own = list(tech.findall('extra/technique'))
    for tech_el in list(prof.findall('extra/technique')) + list(eff.findall('extra/technique')) + own:
        prof_name = tech_el.get('profile') or ''
        if prof_name in EXPORTER_PROFILES:
            used = {'double_sided'}
            for name in ('bump', 'normal', 'normalmap'):
                b_el = tech_el.find(name)
                if b_el is None:
                    continue
                used.add(name)
                if tech_el not in own:
                    doc.warn(b_el, '<%s> outside of the <technique> that has the %s is not read by Xcode: it is left out here too' % (name, model)); continue
                kind = (b_el.get('bumptype') or '').upper()
                tex = color_or_texture(doc, b_el, params) if b_el.find('texture') is not None else None
                if tex is None or 'image' not in tex:
                    doc.warn(b_el, '<%s> in the %s technique has no texture; not converted' % (name, prof_name)); continue
                if kind == 'HEIGHTFIELD':
                    doc.warn(b_el, 'the %s bump map is a height field; SceneKit\'s normal property expects a normal map, so it is '
                                   'converted as one (the shading will differ)' % prof_name)
                out['props'].setdefault('normal', tex)
            rest = sorted({c.tag for c in tech_el} - used)
            if rest:
                doc.warn(tech_el, '%s technique: %s not converted' % (prof_name, ', '.join(rest)))
            if tech_el.findtext('double_sided'):
                out.setdefault('doubleSided', tech_el.findtext('double_sided').strip() == '1')
            continue
        if prof_name != 'SceneKit':
            names = sorted({c.tag for c in tech_el} - {'double_sided'})
            if names:
                doc.warn(tech_el, 'extra technique profile "%s" (%s) is not converted' % (prof_name, ', '.join(names)))
        if prof_name == 'SceneKit':
            for name, key in (('multiply', 'multiply'), ('bump', 'normal'), ('normal', 'normal'),
                              ('selfIllumination', 'selfIllumination'), ('metalness', 'metalness'),
                              ('roughness', 'roughness'), ('ambientOcclusion', 'ambientOcclusion'),
                              ('constant_ambient', 'ambient'), ('constant_diffuse', 'diffuse')):
                v = color_or_texture(doc, tech_el.find(name), params)
                if v is not None:
                    out['props'][key] = v
            for name, key in (('litPerPixel', 'litPerPixel'), ('ambient_diffuse_lock', 'locksAmbientWithDiffuse'),
                              ('double_sided', 'doubleSided')):
                if tech_el.findtext(name):
                    out[key] = tech_el.findtext(name).strip() == '1'
        elif tech_el.findtext('double_sided'):
            out.setdefault('doubleSided', tech_el.findtext('double_sided').strip() == '1')
    return out


def material(doc, mat):
    ie = mat.find('instance_effect')
    if ie is None:
        doc.fail(mat, 'material has no <instance_effect>')
    out = effect(doc, doc.ref(ie.get('url'), ie))
    out['id'] = mat.get('id'); out['name'] = mat.get('name') or mat.get('id')
    return out


# ---- lights and cameras ---------------------------------------------------------------------------------------
def light(doc, el):
    tc = el.find('technique_common')
    kind = next((c for c in tc if c.tag in ('ambient', 'directional', 'point', 'spot')), None) if tc is not None else None
    if kind is None:
        doc.fail(el, 'light has no ambient/directional/point/spot')
    col = kind.find('color')
    out = {'id': el.get('id'), 'name': el.get('name'), 'type': {'point': 'omni'}.get(kind.tag, kind.tag),
           'color': (doc.floats(col, 3) + [1.0]) if col is not None else [1.0, 1.0, 1.0, 1.0]}
    if kind.tag in ('point', 'spot'):
        # COLLADA: 1 / (c + l d + q d^2). As Xcode has it: the exponent says which of them counts, 2 when the file has none, and the light
        # gets no end, without which SceneKit does not fade it. An app that wants it to fade says so itself.
        given = [doc.floats(e, 1)[0] if e is not None else None for e in map(kind.find, ('constant_attenuation', 'linear_attenuation', 'quadratic_attenuation'))]
        c, l, q = (x or 0.0 for x in given)
        if min(c, l, q) < 0:
            doc.fail(el, 'attenuation c=%g l=%g q=%g is not a valid COLLADA attenuation' % (c, l, q))
        out['attenuationFalloffExponent'] = 2.0 if q > 0 or given == [None] * 3 else 1.0 if l > 0 else 0.0
    if kind.tag == 'spot':
        fa, fe = kind.find('falloff_angle'), kind.find('falloff_exponent')
        out['spotOuterAngle'] = doc.floats(fa, 1)[0] if fa is not None else 45.0
        out['spotFalloffExponent'] = doc.floats(fe, 1)[0] if fe is not None else 1.0
    for tech in el.findall('extra/technique'):
        if tech.get('profile') == 'SceneKit':
            for name in ('attenuationStart', 'attenuationEnd', 'attenuationFalloffExponent', 'spotInnerAngle', 'spotOuterAngle', 'intensity'):
                e = tech.find(name)
                if e is not None:
                    out[name] = doc.floats(e, 1)[0]
            sh = tech.find('shadow')
            if sh is not None:
                out['castsShadow'] = (sh.findtext('enable') or '0').strip() == '1'
                if sh.find('color') is not None:
                    out['shadowColor'] = (doc.floats(sh.find('color')) + [1.0] * 4)[:4]
                for name in ('shadowRadius', 'zNear', 'zFar', 'orthographicScale', 'shadowSampleCount'):
                    e = sh.find(name)
                    if e is not None:
                        out[name] = doc.floats(e, 1)[0]
    return out


def camera(doc, el):
    p = el.find('optics/technique_common/perspective')
    o = el.find('optics/technique_common/orthographic')
    out = {'id': el.get('id'), 'name': el.get('name')}
    q = p if p is not None else o
    if q is None:
        doc.fail(el, 'camera has no perspective or orthographic projection')
    out['ortho'] = p is None
    for name in ('xfov', 'yfov', 'aspect_ratio', 'znear', 'zfar', 'xmag', 'ymag'):
        e = q.find(name)
        if e is not None:
            out[name] = doc.floats(e, 1)[0]
    if 'xmag' in out or 'ymag' in out:           # Xcode's one number for both, and it is the height of what is seen, also when the file gives the width only
        out['scale'] = out.pop('xmag', 1.0) * out.pop('ymag', 1.0)
    return out
