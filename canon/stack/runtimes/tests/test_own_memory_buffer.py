"""runtime/indium-metal/FLIndiumMetal.mm newBufferWithBytesNoCopy: which memory such a buffer stands on, and who tells the caller that it is free.
The method is Objective-C++ against Apple's headers, so its text is read here; what the buffer itself does is tested in Indium (test/caller-memory)."""

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]
LAYER = (ROOT / "runtime/indium-metal/FLIndiumMetal.mm").read_text()
METHOD = LAYER.split("- (id<MTLBuffer>)newBufferWithBytesNoCopy:")[1].split("\n}\n")[0]


class OwnMemoryBuffer(unittest.TestCase):
    def test_only_ios_27_stands_on_the_callers_memory(self) -> None:
        """the switch is thrown in one place, which a runtime whose Metal is a file (iOS 26.5) never reaches"""
        self.assertRegex(LAYER, r"static bool fl_own_memory;")
        self.assertEqual(len(re.findall(r"\bfl_own_memory = ", LAYER)), 1)
        body = LAYER.split("static void fl_metal_entry_install(void) {")[1]
        body = body.split("\n}\n")[0]
        self.assertLess(
            body.index("if (!fl_me_needed("), body.index("fl_own_memory = true;")
        )
        self.assertEqual(LAYER.count("newBufferNoCopy("), 1)
        self.assertIn(
            "if (fl_own_memory) try { FLLOCK; own = fl_idev->newBufferNoCopy(", METHOD
        )

    def test_the_buffer_over_that_memory_is_the_one_the_caller_gets(self) -> None:
        kept = re.search(r"\n    if \(own\) \{(.*)\}\n", METHOD)
        assert kept
        self.assertIn("b->_b = own;", kept[1])
        self.assertTrue(kept[1].rstrip().endswith("return b;"))
        self.assertLess(METHOD.index("if (own)"), METHOD.index("[self fl_buffer:p"))

    def test_the_caller_hears_once_that_the_memory_is_free(self) -> None:
        """Indium tells for a buffer over the memory, the object's own end for a copy: never both"""
        kept, copied = METHOD.split("if (own) {")[1].split("\n", 1)
        self.assertNotIn("_dealloc", kept)
        self.assertNotIn("done", kept)
        self.assertNotIn("done", copied)
        self.assertEqual(METHOD.count("done(p, len);"), 1)
        self.assertEqual(METHOD.count("_dealloc = "), 1)


if __name__ == "__main__":
    unittest.main()
