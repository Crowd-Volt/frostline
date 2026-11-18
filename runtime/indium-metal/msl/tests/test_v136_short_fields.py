"""Lab 3 v136 regression set: short/ushort vector fields of buffer structs keep Metal's 16-bit layout.

short is computed as int in flmslc (SHORT_IS_INT), so before v136 a `short2 pos_scale[2]` member took 16 bytes instead of 8.
MapLibre 6.31's instanced symbol shader reads a SymbolInstance record (44 bytes in Metal) per label through
`symbolInstances[instance_id]`; flmslc made it 88 bytes, every label read the wrong record and no street or place name drew
(DemoApp's map, lab 5 r12). The sources here are our own minimal shaders written for the form, not app code.

Each test compiles with flmslc; the translation tests also run Iridium (irtime) and spirv-val (Vulkan 1.3); the value test
folds a call of the kernel at O2 over a constant input buffer, so the compiled offsets are checked, not only the shape.
Requires FLMSL_PLUGIN, FL_METAL_IRTIME and spirv-val as the other runtime-compiler tests do.
"""
import importlib.util, os, re, shutil, struct, subprocess, tempfile, unittest
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]
HDR = '#include <metal_stdlib>\nusing namespace metal;\n'
NEEDS = (os.environ.get('FLMSL_PLUGIN') and os.environ.get('FL_METAL_IRTIME') and shutil.which('spirv-val'))

# the MapLibre 6.31 record shape (field names ours)
RECORD = ('struct Rec {\n short2 pos[2];\n short2 tl[2];\n short2 bl[2];\n ushort2 rect[2];\n short2 px[2];\n ushort2 sz;\n};\n')


def compiler():
    sp = importlib.util.spec_from_file_location('v136_compiler', ROOT / 'flmslc.py')
    m = importlib.util.module_from_spec(sp); sp.loader.exec_module(m); return m


def rec_bytes(pos, tl, bl, rect, px, sz):
    out = b''
    for pair in (pos, tl, bl):
        out += b''.join(struct.pack('<hh', *v) for v in pair)
    out += b''.join(struct.pack('<HH', *v) for v in rect)
    out += b''.join(struct.pack('<hh', *v) for v in px)
    return out + struct.pack('<HH', *sz)


@unittest.skipUnless(NEEDS, 'requires LLVM 19 plugin, Iridium (irtime) and spirv-val')
class V136ShortFields(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.m = compiler()

    def compile(self, src, macros=None):
        td = tempfile.TemporaryDirectory(); self.addCleanup(td.cleanup); p = Path(td.name)
        data, _, _ = self.m.compile_msl(HDR + src, macros, keep=str(p / 'compile')); (p / 'lib').write_bytes(data)
        return p, (p / 'compile/air.ll').read_text()

    def translate(self, p, functions):
        r = subprocess.run([os.environ['FL_METAL_IRTIME'], str(p / 'lib')], env=dict(os.environ, IRTIME_OUT=str(p / 'out.spv')),
                           text=True, capture_output=True)
        self.assertIn('out=ok', r.stdout, r.stdout + r.stderr[-2000:])
        self.assertIn(f'functions={functions}', r.stdout, r.stdout)
        v = subprocess.run(['spirv-val', '--target-env', 'vulkan1.3', str(p / 'out.spv')], capture_output=True, text=True)
        self.assertEqual(v.returncode, 0, v.stdout + v.stderr)

    def test_sizes(self):
        src = RECORD + ('struct Mix { short3 a; ushort b; ushort4 c; array<ushort2, 2> d; short e; };   // Metal: 0, 8, 16, 24, 32; size 40\n'
                        'kernel void sizes(device int* out [[buffer(0)]]) {\n'
                        ' out[0] = sizeof(Rec); out[1] = alignof(Rec); out[2] = sizeof(Mix); out[3] = alignof(Mix);\n}\n')
        p, air = self.compile(src)
        self.assertEqual(self.fold(p, air, 'sizes', None, 4), [44, 4, 40, 8])

    def test_record_values(self):
        # record 1 of a two-record buffer: dynamic lane index, select between two array elements, unsigned 16-bit values
        src = RECORD + ('kernel void rd(device const Rec* s [[buffer(0)]], device int* out [[buffer(1)]]) {\n'
                        ' device const Rec& r = s[1];\n'
                        ' int2 a = int2(r.pos[0]); out[0] = a.x; out[1] = a.y;\n'
                        ' out[2] = select(r.tl[1], r.bl[1], true).y;\n'
                        ' float2 t = float2(r.rect[0]) + float2(r.rect[1]); out[3] = int(t.x); out[4] = int(t.y);\n'
                        ' out[5] = int(r.sz.y); out[6] = int(float2(r.px[1] - r.px[0]).x);\n'
                        ' out[7] = int(float2(r.sz)[0]);\n}\n')
        p, air = self.compile(src)
        r0 = rec_bytes([(9, 9)] * 2, [(9, 9)] * 2, [(9, 9)] * 2, [(9, 9)] * 2, [(9, 9)] * 2, (9, 9))
        r1 = rec_bytes([(-3, 7), (1, 2)], [(0, 0), (5, -6)], [(0, 0), (9, -10)], [(1, 2), (40000, 300)], [(1, 1), (11, 1)], (24, 65535))
        self.assertEqual(len(r0), 44)
        self.assertEqual(self.fold(p, air, 'rd', r0 + r1, 8), [-3, 7, -10, 40001, 302, 65535, 10, 24])

    def test_instanced_symbol_shape_translates(self):
        # the MapLibre form: instance_id indexes the record buffer, a stage-in lane picks an array element; the stage-in
        # struct itself keeps its own types (attributes are fetched by the vertex descriptor, not read as storage)
        src = RECORD + ('struct VIn { float2 pos [[attribute(0)]]; ushort idx [[attribute(1)]]; };\n'
                        'struct VOut { float4 position [[position]]; half2 tex; };\n'
                        'vertex VOut vmain(VIn v [[stage_in]], uint iid [[instance_id]], device const Rec* recs [[buffer(8)]]) {\n'
                        ' device const Rec& r = recs[iid + uint(v.idx)];\n'
                        ' float2 o = float2(select(r.tl[uint(v.pos.x)], r.bl[uint(v.pos.x)], uint(v.pos.y)));\n'
                        ' float2 t = float2(r.rect[0]) + v.pos * float2(r.rect[1]);\n'
                        ' return { float4(float2(r.pos[0]) + o, 0.0, 1.0), half2(t / float2(r.sz)) };\n}\n'
                        'fragment half4 fmain(VOut in [[stage_in]], texture2d<float> atlas [[texture(0)]], sampler s [[sampler(0)]]) {\n'
                        ' return half4(atlas.sample(s, float2(in.tex)).a);\n}\n')
        p, air = self.compile(src)
        self.assertRegex(air, r'"air.arg_type_size", i32 44, !"air.arg_type_align_size", i32 4, [^\n]*"Rec"')
        self.assertNotRegex(air, r'load <2 x i32>, ptr addrspace\(1\)')
        self.translate(p, 2)

    def fold(self, p, air, kernel, data, n):
        """Call KERNEL([in,] out) on internal globals (IN holds DATA), fold at O2, return the N folded i32 values."""
        ir = re.sub(r'^target triple = .*$', 'target triple = "spir64-unknown-unknown"', air, flags=re.M)
        ir += f'\n@v136_out=internal addrspace(1) global [{n} x i32] zeroinitializer\n'
        args = 'ptr addrspace(1) @v136_out'
        if data is not None:
            ir += '@v136_in=internal addrspace(1) constant [%d x i8] c"%s", align 4\n' % (len(data), ''.join('\\%02X' % b for b in data))
            args = 'ptr addrspace(1) @v136_in, ' + args
        for i in range(n):
            ir += (f'define i32 @v136_probe{i}() {{\n call void @{kernel}({args})\n'
                   f' %p = getelementptr [{n} x i32], ptr addrspace(1) @v136_out, i32 0, i32 {i}\n'
                   f' %r = load i32, ptr addrspace(1) %p\n ret i32 %r\n}}\n')
        (p / 'probe.ll').write_text(ir)
        r = subprocess.run(['opt-19', '-S', '-passes=default<O2>', str(p / 'probe.ll'), '-o', '-'], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr[-2000:])
        out = []
        for i in range(n):
            mm = re.search(r'define (?:noundef )?i32 @v136_probe%d\(\)[^{]*\{[^}]*?ret i32 (-?\d+)\s*\n\}' % i, r.stdout)
            out.append(int(mm.group(1)) if mm else None)
        return out


if __name__ == '__main__':
    unittest.main()
