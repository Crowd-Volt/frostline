import importlib.util, os, shutil, subprocess, sys, tempfile, unittest
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("flmslc_math", ROOT / "flmslc.py")
m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)

class Decomposition(unittest.TestCase):
 def translate(self, name):
  checker = os.environ.get("FL_METAL_IRTIME")
  if not checker or not shutil.which(checker): self.skipTest("translation needs an installed FL_METAL_IRTIME checker")
  for tool in (m.CLANG, m.LLVM_LINK, m.OPT, m.LLVM_AS, "spirv-val"):
   if not shutil.which(tool): self.skipTest("translation needs " + tool)
  if not Path(m.PLUGIN).is_file(): self.skipTest("translation needs the built flmsl plugin: " + m.PLUGIN)
  with tempfile.TemporaryDirectory() as td:
   path = Path(td); source = (ROOT / "tests" / ("math-" + name + ".metal")).read_text()
   library, _, _ = m.compile_msl(source, keep=str(path / "compile"))
   lib = path / "out.metallib"; lib.write_bytes(library); spv = path / "out.spv"
   check = subprocess.run([os.environ["FL_METAL_IRTIME"], str(lib)], env=dict(os.environ, IRTIME_OUT=str(spv)), capture_output=True, text=True, timeout=30)
   self.assertEqual(check.returncode, 0, check.stderr)
   self.assertRegex(check.stdout, r"\bfunctions=1\b", check.stderr)
   self.assertTrue(spv.is_file() and spv.stat().st_size > 0, check.stdout)
   val = subprocess.run(["spirv-val", "--target-env", "vulkan1.3", str(spv)], capture_output=True, text=True, timeout=30)
   self.assertEqual(val.returncode, 0, val.stderr)
 def test_ldexp_translates(self): self.translate("ldexp")
 def test_frexp_translates(self): self.translate("frexp")
 def test_modf_translates(self): self.translate("modf")
 def test_fract_existing_translation(self): self.translate("fract")
 def test_skia_like_translation(self): self.translate("skia-like")
 def test_generated_prelude_matches_value_implementation(self):
  generated = subprocess.check_output([sys.executable, str(ROOT / "gen_prelude.py")])
  self.assertEqual(generated, (ROOT / "metal_prelude.h").read_bytes())
 def test_decomposition_values(self):
  if not shutil.which("clang++-19"): self.skipTest("value comparisons need clang++-19")
  with tempfile.TemporaryDirectory() as td:
   binary = Path(td) / "values"
   result = subprocess.run(["clang++-19", "-std=c++20", "-O2", str(ROOT / "tests/math-values.cpp"), "-o", str(binary)], capture_output=True, text=True, timeout=30)
   self.assertEqual(result.returncode, 0, result.stderr)
   result = subprocess.run([str(binary)], capture_output=True, text=True, timeout=30)
   self.assertEqual(result.returncode, 0, result.stderr)
if __name__ == "__main__": unittest.main()
