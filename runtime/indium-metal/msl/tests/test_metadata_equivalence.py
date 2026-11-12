import importlib.util,unittest
from pathlib import Path
spec=importlib.util.spec_from_file_location('compare',Path(__file__).with_name('metadata_equivalence.py'));m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m)
class MetadataEquivalence(unittest.TestCase):
 def test_member_addition_with_renumbering_preserves_every_other_node(self):
  before='define void @f() { ret void }\n!air.kernel = !{!0}\n!0 = !{ptr @f, !1, !2}\n!1 = !{}\n!2 = !{!3}\n!3 = !{i32 0, !"air.buffer", !"air.arg_name", !"p"}\n'
  after='define void @f() { ret void }\n!air.kernel = !{!8}\n!8 = !{ptr @f, !9, !12}\n!9 = !{}\n!12 = !{!13}\n!13 = !{i32 0, !"air.buffer", !"air.struct_type_info", !14, !"air.arg_name", !"p"}\n!14 = !{i32 0, i32 4, i32 0, !"float", !"threshold"}\n'
  self.assertEqual(m.canonical_ir(before),m.canonical_ir(after))
  self.assertNotEqual(m.canonical_ir(before),m.canonical_ir(after.replace('!"p"','!"other"')))
  self.assertNotEqual(m.canonical_ir(before),m.canonical_ir(after.replace('ret void','unreachable')))
