"""Lab 3 v131 regression set: the shader forms DemoApp's globe, stars, moon shadow and Factory Town venue shaders needed
on the CPU Metal path (flmslc + Iridium 0057-0059). Every source here is our own minimal shader written for the form, not
app code. Each test compiles with flmslc, translates the whole library with Iridium (irtime) and validates the SPIR-V
(spirv-val, Vulkan 1.3); value tests also fold a probe at O2 so the compiled result is checked, not only its shape.

Requires FLMSL_PLUGIN (flmsl-plugin.so built from this tree), FL_METAL_IRTIME (irtime linked against an Iridium with
indium-patches up to 0059) and spirv-val, as the other runtime-compiler tests do.
"""
import importlib.util, os, re, shutil, subprocess, tempfile, unittest
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]
HDR = '#include <metal_stdlib>\nusing namespace metal;\n'
NEEDS = (os.environ.get('FLMSL_PLUGIN') and os.environ.get('FL_METAL_IRTIME') and shutil.which('spirv-val'))


def compiler():
    sp = importlib.util.spec_from_file_location('v131_compiler', ROOT / 'flmslc.py')
    m = importlib.util.module_from_spec(sp); sp.loader.exec_module(m); return m


@unittest.skipUnless(NEEDS, 'requires LLVM 19 plugin, Iridium (irtime) and spirv-val')
class V131ShaderForms(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.m = compiler()

    def translate(self, src, functions=1, options=None):
        """flmslc -> irtime -> spirv-val; returns (work dir, air.ll text). The work dir lives until the test ends."""
        td = tempfile.TemporaryDirectory(); self.addCleanup(td.cleanup); p = Path(td.name)
        data, _, _ = self.m.compile_msl(HDR + src, keep=str(p / 'compile'), options=options); (p / 'lib').write_bytes(data)
        r = subprocess.run([os.environ['FL_METAL_IRTIME'], str(p / 'lib')], env=dict(os.environ, IRTIME_OUT=str(p / 'out.spv')),
                           text=True, capture_output=True)
        self.assertIn('out=ok', r.stdout, r.stdout + r.stderr[-2000:])
        self.assertIn(f'functions={functions}', r.stdout, r.stdout)
        v = subprocess.run(['spirv-val', '--target-env', 'vulkan1.3', str(p / 'out.spv')], capture_output=True, text=True)
        self.assertEqual(v.returncode, 0, v.stdout + v.stderr)
        return p, (p / 'compile/air.ll').read_text()

    def fold(self, p, air, kernel, n):
        """Call KERNEL(out) on an internal i32 array of N, fold at O2, return the N folded values (None if not constant)."""
        ir = re.sub(r'^target triple = .*$', 'target triple = "spir64-unknown-unknown"', air, flags=re.M)
        ir += f'\n@v131_out=internal addrspace(1) global [{n} x i32] zeroinitializer\n'
        for i in range(n):
            ir += (f'define i32 @v131_probe{i}() {{\n call void @{kernel}(ptr addrspace(1) @v131_out)\n'
                   f' %p = getelementptr [{n} x i32], ptr addrspace(1) @v131_out, i32 0, i32 {i}\n'
                   f' %r = load i32, ptr addrspace(1) %p\n ret i32 %r\n}}\n')
        (p / 'probe.ll').write_text(ir)
        r = subprocess.run(['opt-19', '-S', '-passes=default<O2>', str(p / 'probe.ll'), '-o', '-'], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr[-2000:])
        out = []
        for i in range(n):
            mm = re.search(r'define (?:noundef )?i32 @v131_probe%d\(\)[^{]*\{[^}]*?ret i32 (-?\d+)\s*\n\}' % i, r.stdout)
            out.append(int(mm.group(1)) if mm else None)
        return out

    # --- flmslc prelude: ctz / clz / popcount (+ Iridium 0057 for the run-time forms) ---------------------------------
    def test_bit_counts_values(self):
        src = ('kernel void bits(device int* out [[buffer(0)]]) {\n'
               ' out[0] = ctz(8u); out[1] = clz(1u); out[2] = popcount(0xF0F0u); out[3] = ctz(0u); out[4] = clz(0u);\n'
               ' out[5] = (int)ctz((uchar)4); out[6] = (int)clz((uchar)1); out[7] = (int)popcount((uchar)0xFF);\n'
               ' out[8] = (int)ctz(0x100000000ul); out[9] = (int)clz(1ul); out[10] = (int)popcount(0xFFFFFFFFFFul);\n'
               ' uint4 v = ctz(uint4(1u, 2u, 4u, 0u)); out[11] = (int)(v.x + v.y * 10u + v.z * 100u + v.w * 1000u);\n'
               ' int3 c = clz(int3(1, 0x8000, -1)); out[12] = c.x * 10000 + c.y * 100 + c.z;\n'
               ' char2 q = popcount(char2(3, -1)); out[13] = q.x * 100 + q.y;\n}\n')
        p, air = self.translate(src)
        self.assertEqual(self.fold(p, air, 'bits', 14),
                         [3, 31, 8, 32, 32, 2, 7, 8, 32, 63, 40, 32 * 1000 + 2 * 100 + 1 * 10 + 0, 31 * 10000 + 16 * 100 + 0, 2 * 100 + 8])

    def test_bit_counts_runtime_translate(self):
        # run-time arguments keep llvm.cttz / ctlz / ctpop in the AIR: Iridium 0057 translates them
        src = ('kernel void rbits(constant uint4* in [[buffer(0)]], constant ulong* w [[buffer(1)]], device uint4* out [[buffer(2)]]) {\n'
               ' out[0] = ctz(in[0]) + clz(in[0]) + popcount(in[0]); out[1] = uint4((uint)ctz(w[0]), (uint)clz(w[0]), (uint)popcount(w[0]), 0u);\n}\n')
        _, air = self.translate(src)
        self.assertRegex(air, r'llvm\.(cttz|ctlz|ctpop)')

    # --- flmslc prelude: isnan / isinf / isfinite by the bits, scalar and vector ---------------------------------------
    def test_fp_class_values_under_fast_math(self):
        # isnan / isfinite read the bits, so fast math (the default) does not fold them; the float2-4 forms exist.
        # isinf is not checked here: under -cl-fast-relaxed-math LLVM knows a float argument is not infinite and folds
        # every form of the test to false (MSL's fast math also assumes no infinities); safe math is checked below.
        src = ('kernel void fpc(device int* out [[buffer(0)]]) {\n'
               ' float n = as_type<float>(0x7fc00000u), i = as_type<float>(0x7f800000u);\n'
               ' out[0] = isnan(n); out[1] = isfinite(1.5f); out[2] = isnan(1.0f);\n'
               ' bool3 b = isnan(float3(n, 1.0f, n)); out[3] = (b.x ? 100 : 0) + (b.y ? 10 : 0) + (b.z ? 1 : 0);\n'
               ' bool4 f = isfinite(float4(1.0f, 2.0f, 0.0f, n)); out[4] = (f.x ? 1000 : 0) + (f.y ? 100 : 0) + (f.z ? 10 : 0) + (f.w ? 1 : 0);\n'
               ' float3 c = select(float3(n, 2.0f, 3.0f), float3(0.0f), isnan(float3(n, 2.0f, 3.0f))); out[5] = (int)(c.x * 100.0f + c.y * 10.0f);\n}\n'
               'kernel void fpr(constant float4* in [[buffer(0)]], device uint4* out [[buffer(1)]], uint id [[thread_position_in_grid]]) {\n'
               ' bool4 a = isnan(in[id]); bool4 c = isfinite(in[id]); out[id] = uint4(a.x ? 1u : 0u, a.y ? 1u : 0u, c.z ? 1u : 0u, c.w ? 1u : 0u);\n}\n')
        p, air = self.translate(src, functions=2)
        self.assertEqual(self.fold(p, air, 'fpc', 6), [1, 1, 0, 101, 1110, 20])
        body = air[air.index('@fpr('):]; body = body[:body.index('\n}\n')]
        self.assertRegex(body, r'icmp ugt', body)   # isnan stays
        self.assertRegex(body, r'icmp ult', body)   # isfinite stays

    def test_fp_class_isinf_safe_math(self):
        opts = self.m.CompileOptions(math_mode='safe')
        src = ('kernel void fpi(device int* out [[buffer(0)]]) {\n'
               ' float n = as_type<float>(0x7fc00000u), i = as_type<float>(0x7f800000u);\n'
               ' out[0] = isinf(i); out[1] = isinf(-i); out[2] = isinf(n); out[3] = isfinite(i);\n'
               ' bool4 f = isinf(float4(i, -i, 0.0f, n)); out[4] = (f.x ? 1000 : 0) + (f.y ? 100 : 0) + (f.z ? 10 : 0) + (f.w ? 1 : 0);\n}\n')
        p, air = self.translate(src, options=opts)
        self.assertEqual(self.fold(p, air, 'fpi', 5), [1, 1, 0, 0, 1100])

    # --- flmslc: [[point_coord]] fragment input (Iridium 0050) --------------------------------------------------------
    def test_point_coord_fragment_input(self):
        src = ('struct V { float4 position [[position]]; float size [[point_size]]; };\n'
               'vertex V pv(uint vid [[vertex_id]], constant float2* pts [[buffer(0)]]) { V o; o.position = float4(pts[vid], 0, 1); o.size = 8; return o; }\n'
               'fragment float4 pf(float2 pc [[point_coord]]) { float d = length(pc - 0.5f); return float4(1, 1, 1, 1.0f - smoothstep(0.4f, 0.5f, d)); }\n')
        _, air = self.translate(src, functions=2)
        self.assertIn('air.point_coord', air)

    # --- flmslc: wide integer lane reads (i128) become lane shuffles --------------------------------------------------
    # InstCombine's form from DemoApp's stars vertex (lanes 1-2 of a loaded uniform float4 read as one i64 out of an
    # i128); small own shaders do not reproduce it, so the rewrite is checked on the IR shape itself, by value.
    WIDE_IR = """target datalayout = "e-p:64:64:64-i64:64:64-v128:128:128"
@src = internal addrspace(2) constant <4 x float> <float 1.0, float 2.0, float 3.0, float 4.0>
define <2 x float> @lanes12() {
entry:
  %v = load <4 x float>, ptr addrspace(2) @src, align 16
  %w = bitcast <4 x float> %v to i128
  %s = lshr i128 %w, 32
  %t = trunc i128 %s to i64
  %f = bitcast i64 %t to <2 x float>
  ret <2 x float> %f
}
"""

    def test_wide_integer_lane_reads_rewritten(self):
        out = self.m.wide_int_lanes(self.WIDE_IR)
        self.assertNotRegex(out, r'\bi128\b', out)
        td = tempfile.TemporaryDirectory(); self.addCleanup(td.cleanup); p = Path(td.name); (p / 'w.ll').write_text(out)
        r = subprocess.run(['opt-19', '-S', '-passes=default<O2>', str(p / 'w.ll'), '-o', '-'], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertRegex(r.stdout, r'ret <2 x float> <float 2\.0+e\+00, float 3\.0+e\+00>')

    # --- flmsl plugin: byte-array locals read across typed fields become word arrays ----------------------------------
    # SROA's leftover from DemoApp's venue-pack look: a [16 x i8] local written as float, float, i32, float and read as
    # one <4 x float>. Iridium refuses a byte-addressed local ("store reinterprets a local object").
    BYTES_IR = """define <4 x float> @mixed(float %a, float %b, i32 %c, float %d) {
entry:
  %raw = alloca [16 x i8], align 16
  store float %a, ptr %raw, align 16
  %p4 = getelementptr inbounds i8, ptr %raw, i64 4
  store float %b, ptr %p4, align 4
  %p8 = getelementptr inbounds i8, ptr %raw, i64 8
  store i32 %c, ptr %p8, align 8
  %p12 = getelementptr inbounds i8, ptr %raw, i64 12
  store float %d, ptr %p12, align 4
  %v = load <4 x float>, ptr %raw, align 16
  ret <4 x float> %v
}
"""

    def test_byte_array_local_words(self):
        td = tempfile.TemporaryDirectory(); self.addCleanup(td.cleanup); p = Path(td.name); (p / 'b.ll').write_text(self.BYTES_IR)
        r = subprocess.run(['opt-19', '-S', '-load-pass-plugin=' + os.environ['FLMSL_PLUGIN'], '-passes=function(flmsl-word-locals),function(sroa)',
                            str(p / 'b.ll'), '-o', '-'], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotRegex(r.stdout, r'alloca \[\d+ x i8\]', r.stdout)
        self.assertRegex(r.stdout, r'bitcast i32 %c to float', r.stdout)

    # --- flmsl plugin: a record holding a texture and sampler passed by reference is inlined --------------------------
    def test_resource_record_by_reference(self):
        src = ('struct Tex { texture2d<float> color; sampler smp; float scale; };\n'
               '__attribute__((noinline)) float4 shadeTile(const thread Tex& t, float2 uv) { return t.color.sample(t.smp, uv * t.scale); }\n'
               '__attribute__((noinline)) float4 sky(const thread Tex& t, float2 uv, int k) { return k > 2 ? shadeTile(t, uv) : shadeTile(t, uv.yx) * 0.5f; }\n'
               'fragment float4 rf(float4 pos [[position]], texture2d<float> c [[texture(0)]], sampler s [[sampler(0)]], constant int& k [[buffer(0)]]) {\n'
               ' Tex t = { c, s, 2.0f }; return sky(t, pos.xy / 512.0f, k);\n}\n')
        self.translate(src)

    # --- flmsl plugin: a by-value aggregate argument (stage-in struct) is inlined -------------------------------------
    def test_by_value_aggregate_helper(self):
        src = ('struct In { float4 position [[position]]; float3 n; float2 uv; float fog; };\n'
               'struct Look { float3 c; float a; float3 e; };\n'
               '__attribute__((noinline)) Look look(In s, float k) { Look l; l.c = normalize(s.n) * k; l.a = s.uv.x; l.e = float3(s.fog); return l; }\n'
               'fragment float4 bf(In in [[stage_in]], constant float& k [[buffer(0)]]) { Look l = look(in, k); return float4(l.c + l.e, l.a); }\n')
        self.translate(src)

    # --- flmslc: no memset/memcpy formed from loops (device zeroing loop with a run-time length) ----------------------
    def test_device_zeroing_loop_is_no_memset(self):
        src = ('kernel void clearbins(device uint* bins [[buffer(0)]], constant uint* n [[buffer(1)]], uint id [[thread_position_in_grid]]) {\n'
               ' uint c = n[0]; for (uint i = 0; i < c; i++) { bins[i] = 0; } bins[c] = id;\n}\n')
        _, air = self.translate(src)
        self.assertNotIn('llvm.memset', air)

    # --- Iridium 0058: a constant-length copy of a local record into a device buffer ----------------------------------
    def test_local_record_copied_to_device(self):
        src = ('struct Tile { float4 rows[20]; float weights[8]; uint flags; uint pad[7]; };\n'
               'kernel void tiles(device Tile* out [[buffer(0)]], constant float* in [[buffer(1)]], uint id [[thread_position_in_grid]]) {\n'
               ' Tile t; for (int i = 0; i < 20; ++i) t.rows[i] = float4(in[i]); for (int i = 0; i < 8; ++i) t.weights[i] = in[i] * 2.0f;\n'
               ' t.flags = id; for (int i = 0; i < 7; ++i) t.pad[i] = 0u; out[id] = t;\n}\n')
        self.translate(src)

    # --- flmslc + prelude: packed_halfN fields keep Metal's packed size in buffer structs -----------------------------
    def test_packed_half_struct_layout(self):
        src = ('struct Inst { packed_half3 a; packed_half3 b; float4 c; half2 d; packed_half2 e; float f; };\n'
               'kernel void ps(device int* out [[buffer(0)]], constant Inst* inst [[buffer(1)]]) { out[0] = (int)sizeof(Inst); out[1] = (int)alignof(Inst); }\n'
               'vertex float4 pv(uint iid [[instance_id]], constant Inst* inst [[buffer(1)]]) { Inst i = inst[iid]; return i.c + float4(float3(i.a) + float3(i.b), i.f); }\n')
        p, air = self.translate(src, functions=2)
        # Metal: a 6 + b 6 (pad to 16) + c 16 + d 4 + e 4 + f 4 = 44 -> 48 (alignment 16)
        self.assertEqual(self.fold(p, air, 'ps', 2), [48, 16])

    # --- flmslc + prelude: device/constant pointers to ushort/short read 16-bit storage --------------------------------
    def test_ushort_pointer_16bit_storage(self):
        src = ('kernel void grid(device const ushort* g [[buffer(0)]], constant short* s [[buffer(1)]], device uint* out [[buffer(2)]], uint id [[thread_position_in_grid]]) {\n'
               ' out[id] = (uint)g[id * 3] + (uint)(int)s[id];\n}\n')
        _, air = self.translate(src)
        self.assertRegex(air, r'load i16, ptr addrspace\(1\)')
        self.assertRegex(air, r'load i16, ptr addrspace\(2\)')

    # --- Iridium 0059: size queries of a 3D texture ------------------------------------------------------------------
    def test_texture3d_size_queries(self):
        src = ('kernel void t3(texture3d<float> t [[texture(0)]], device uint* out [[buffer(0)]]) {\n'
               ' out[0] = t.get_width(); out[1] = t.get_height(); out[2] = t.get_depth(); out[3] = t.get_width(1);\n}\n')
        _, air = self.translate(src)
        self.assertIn('air.get_depth_texture_3d', air)


if __name__ == '__main__':
    unittest.main()
