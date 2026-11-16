"""Own compiler-IR reduction: failed resource inlining must not be silent."""
from texture_test_support import *
import contextlib,io

DEFERRED_SAMPLERS = {
 'argument_member': '''struct Args { sampler state [[id(0)]]; };
 fragment float4 probe(texture2d<float> image [[texture(0)]],const device Args& args [[buffer(0)]]) {return image.sample(args.state,float2(0.25,0.5));}''',
 'sampler_array': '''struct Args { sampler states[2] [[id(0)]]; };
 fragment float4 probe(texture2d<float> image [[texture(0)]],const device Args& args [[buffer(0)]],bool index [[front_facing]]) {return image.sample(args.states[index&1],float2(0.25,0.5));}''',
 'ternary': '''struct Args { sampler a [[id(0)]]; sampler b [[id(1)]]; };
 fragment float4 probe(texture2d<float> image [[texture(0)]],const device Args& args [[buffer(0)]],bool flag [[front_facing]]) {sampler selected=flag?args.a:args.b;return image.sample(selected,float2(0.25,0.5));}''',
}
DIRECT_SAMPLERS = {
 'array_of_arguments': '''fragment float4 probe(texture2d<float> image [[texture(0)]],sampler a [[sampler(0)]],sampler b [[sampler(1)]],bool index [[front_facing]]) {sampler states[2]={a,b};return image.sample(states[index&1],float2(0.25,0.5));}''',
 'ternary_of_arguments': '''fragment float4 probe(texture2d<float> image [[texture(0)]],sampler a [[sampler(0)]],sampler b [[sampler(1)]],bool flag [[front_facing]]) {sampler selected=flag?a:b;return image.sample(selected,float2(0.25,0.5));}''',
}

@unittest.skipUnless(os.environ.get('FLMSL_PLUGIN') and shutil.which('opt-19'),'requires LLVM 19 plugin and opt-19')
class ResourceWarnings(unittest.TestCase):
 def compiler(self):
  spec=importlib.util.spec_from_file_location('warnings_compiler',ROOT/'flmslc.py');m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m);return m
 def test_indirect_resource_helper_names_entry_and_air_call_without_refusing(self):
  with tempfile.TemporaryDirectory() as td:
   p=Path(td);(p/'linked.ll').write_text((ROOT/'tests/fixtures/resource-indirect.ll').read_text());messages=io.StringIO()
   with contextlib.redirect_stderr(messages):self.compiler()._finish_module(td,[dict(stage='fragment',name='indirect_entry')])
   ir=(p/'air.ll').read_text();self.assertIn('load volatile ptr',ir);self.assertIn('inttoptr',ir)
   self.assertTrue((p/'out.metallib').read_bytes().startswith(b'MTLB'))
   self.assertIn("warning: entry 'indirect_entry'",messages.getvalue())
   self.assertIn('air.sample_texture_2d.v4f32',messages.getvalue())
   self.assertIn('sampler',messages.getvalue());self.assertIn('indirect',messages.getvalue())
 def test_deferred_sampler_shapes_keep_their_legacy_fallback_and_warn(self):
  m=self.compiler()
  for name,body in DEFERRED_SAMPLERS.items():
   with self.subTest(shape=name),tempfile.TemporaryDirectory() as td:
    messages=io.StringIO()
    with contextlib.redirect_stderr(messages):data,_,entries=m.compile_msl('#include <metal_stdlib>\nusing namespace metal;\n'+body,keep=td,options=m.CompileOptions(warnings=('-Werror',)))
    ir=(Path(td)/'air.ll').read_text();self.assertTrue(data.startswith(b'MTLB'));self.assertEqual(entries,[('fragment','probe')])
    self.assertRegex(ir,r'inttoptr i64 %[^ ]+ to ptr addrspace\(2\)')
    self.assertRegex(ir,r'icmp eq ptr addrspace\(2\) %[^,]+, null')
    self.assertRegex(ir,r'select i1 [^\n]+ptr addrspace\(2\)')
    self.assertIn("warning: entry 'probe'",messages.getvalue());self.assertIn('air.sample_texture_2d.v4f32',messages.getvalue())
    self.assertIn('null-sampler fallback',messages.getvalue())
 def test_ternary_and_array_of_nonnull_arguments_need_no_fallback(self):
  for name,body in DIRECT_SAMPLERS.items():
   with self.subTest(shape=name),tempfile.TemporaryDirectory() as td:
    messages=io.StringIO()
    with contextlib.redirect_stderr(messages):self.compiler().compile_msl('#include <metal_stdlib>\nusing namespace metal;\n'+body,keep=td)
    ir=(Path(td)/'air.ll').read_text();self.assertNotIn('inttoptr',ir);self.assertNotIn('icmp eq ptr addrspace(2)',ir);self.assertNotIn('flmslc: warning:',messages.getvalue())
 def test_literal_constexpr_sampler_does_not_warn(self):
  from test_resource_handles import SOURCES
  for name in ('constant','constant_helper'):
   with self.subTest(shape=name),tempfile.TemporaryDirectory() as td:
    messages=io.StringIO()
    with contextlib.redirect_stderr(messages):self.compiler().compile_msl('#include <metal_stdlib>\nusing namespace metal;\n'+SOURCES[name],keep=td)
    ir=(Path(td)/'air.ll').read_text();self.assertIn('inttoptr (i64 34901797600496201 to ptr addrspace(2))',ir);self.assertNotIn('flmslc: warning:',messages.getvalue())
 def test_null_fallback_with_literal_state_is_not_constexpr_provenance(self):
  source=(ROOT/'tests/fixtures/resource-indirect.ll').read_text().replace('inttoptr i64 %bits','inttoptr i64 34901797600496201')
  phi=source.replace('align 8 %pair) noinline {','align 8 %pair) noinline {\nentry:')
  phi=phi.replace('  %actual = select i1 %missing, ptr addrspace(2) %fallback, ptr addrspace(2) %state','  br i1 %missing, label %use_fallback, label %merge\nuse_fallback:\n  br label %merge\nmerge:\n  %actual = phi ptr addrspace(2) [ %fallback, %use_fallback ], [ %state, %entry ]')
  for name,text in [('select',source),('phi',phi)]:
   with self.subTest(form=name),tempfile.TemporaryDirectory() as td:
    p=Path(td)/'input.ll';p.write_text(text)
    result=subprocess.run(['opt-19','-load-pass-plugin='+os.environ['FLMSL_PLUGIN'],'-passes=flmsl-resource-audit','-disable-output',str(p)],capture_output=True,text=True,timeout=20)
    self.assertEqual(result.returncode,0,result.stderr);self.assertIn("warning: entry 'indirect_entry'",result.stderr);self.assertIn('null-sampler fallback',result.stderr)
 def test_audit_is_read_only_and_terminates_on_a_recursive_call_graph(self):
  original=(ROOT/'tests/fixtures/resource-indirect.ll').read_text()
  recursive=original.replace('  %image = load ptr addrspace(1), ptr %pair','  %again = call <4 x float> @sample_helper(ptr byval(%struct.Pair) align 8 %pair)\n  %image = load ptr addrspace(1), ptr %pair')
  with tempfile.TemporaryDirectory() as td:
   p=Path(td);(p/'input.ll').write_text(recursive)
   for label,passes in [('before','no-op-module'),('after','flmsl-resource-audit')]:
    result=subprocess.run(['opt-19','-load-pass-plugin='+os.environ['FLMSL_PLUGIN'],'-passes='+passes,'-S',str(p/'input.ll'),'-o',str(p/(label+'.ll'))],capture_output=True,text=True,timeout=20)
    self.assertEqual(result.returncode,0,result.stderr)
    if label=='after':self.assertIn("warning: entry 'indirect_entry'",result.stderr)
   self.assertEqual((p/'before.ll').read_text(),(p/'after.ll').read_text())

if __name__=='__main__':unittest.main()
