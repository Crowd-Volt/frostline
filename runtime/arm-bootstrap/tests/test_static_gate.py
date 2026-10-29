#!/usr/bin/env python3
"""Synthetic checks of the static gate's decoders and trackers. No Apple data."""
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import static_gate as g  # noqa: E402


class Words(unittest.TestCase):
    def test_known_encodings(self):
        cases = {
            0xD53BD068: ("sysreg", "mrs TPIDRRO_EL0", 8),
            0xD53BD048: ("sysreg", "mrs TPIDR_EL0", 8),
            0xD53BE040: ("sysreg", "mrs CNTVCT_EL0", 0),
            0xD51BD048: ("sysreg", "msr TPIDR_EL0", 8),
            0xD503415F: ("pstate", "msr DIT", 1),
            0xD50B7420: ("sys", "DC ZVA", 0),
            0xD4001001: ("exception", "svc #0x80", None),
            0xD4200020: ("exception", "brk #0x1", None),
        }
        for w, want in cases.items():
            got = g.classify_word(w)
            self.assertEqual(got[:3], want, hex(w))

    def test_not_system(self):
        for w in (0xD503201F, 0xD65F03C0, 0xD5033BBF, 0xF9400108):  # nop, ret, dmb ish, ldr
            self.assertIsNone(g.classify_word(w), hex(w))

    def test_register_classes(self):
        self.assertEqual(g.sysreg_kind((3, 0, 0, 6, 0)), "id-register")
        self.assertEqual(g.sysreg_kind((3, 4, 15, 2, 0)), "implementation-defined")
        self.assertEqual(g.sysreg_kind((3, 3, 13, 0, 3)), "architected")


class Sites(unittest.TestCase):
    def test_tsd_and_cpu_number(self):
        w = ["1000 mrs x8, TPIDRRO_EL0", "1004 ldr x0, [x8, #0x10]", "1008 ret"]
        self.assertEqual(g.classify_site(w, 0x1000, "TPIDRRO_EL0", 8)[0], "tsd-slot-load")
        w = ["2000 mrs x8, TPIDR_EL0", "2004 and x0, x8, #0xfff", "2008 ret"]
        self.assertEqual(g.classify_site(w, 0x2000, "TPIDR_EL0", 8)[0], "cpu-number-low12")
        w = ["4000 mrs x17, TPIDRRO_EL0", "4004 and x17, x17, #0xfffffffffffffff8", "4008 ldr x17, [x17, x16, lsl #3]"]
        self.assertEqual(g.classify_site(w, 0x4000, "TPIDRRO_EL0", 17)[0], "tsd-masked-indexed-load")
        w = ["3000 .long 0xd53bd068"]
        self.assertEqual(g.classify_site(w, 0x3000, "TPIDRRO_EL0", 8)[0], "disassembles-differently")


class Commpage(unittest.TestCase):
    def test_constant_used_as_base(self):
        t = g.ConstantTracker()
        for i, line in enumerate(["mov x8, #0xfffffc000", "ldrb w9, [x8, #0x10]", "and x10, x11, #0xfffff0000",
                                  "mov x12, #0xc000", "movk x12, #0xffff, lsl #16", "movk x12, #0xf, lsl #32",
                                  "ldr w0, [x12, #0x22]", "mov x13, #0xfffffc000", "add x13, x13, #0x1",
                                  "ldr w1, [x13]"]):
            t.step(0x100 + 4 * i, line, "_f")
        self.assertEqual([h["effective_address"] for h in t.hits], ["0xfffffc010", "0xfffffc022"])


class Helpers(unittest.TestCase):
    def test_slot_loads_calls_and_version(self):
        t = g.HelperTracker([0x5008])
        for i, line in enumerate([
                "adrp x8, 0x5000", "ldr x8, [x8, #0x8]", "ldr x9, [x8]", "cmp x9, #0xb", "b.ls 0x40",
                "ldr x9, [x8, #0x10]", "mov x0, x19", "blr x9",
                "adrp x20, 0x5000", "ldr x20, [x20, #0x8]", "bl 0x100", "ldr x8, [x20, #0x1e8]", "blr x8"]):
            t.step(0x1000 + 4 * i, line)
        r = t.result()
        self.assertEqual(r["table_pointer_loads"], 2)
        self.assertEqual(r["slot_loads"], {0: 1, 2: 1, 61: 1})
        self.assertEqual(r["slot_calls"], {2: 1, 61: 1})
        self.assertEqual([c["imm"] for c in r["version_compares"]], [11])

    def test_slot_address_formed_before_a_join(self):
        t = g.HelperTracker([0x58008])
        t.func = "_getpid"
        for i, line in enumerate(["adrp x8, 0x58000", "add x8, x8, #0x8", "ldr x8, [x8]", "ldr x9, [x8]",
                                  "cmp x9, #0x5", "b.lo 0x18df0", "add x8, x8, #0x128", "b 0x18dfc"]):
            t.step(0x18dd0 + 4 * i, line)
        r = t.result()
        self.assertEqual(r["slot_addresses_formed"], {37: 1})
        self.assertEqual(r["slot_functions"][37], ["_getpid"])

    def test_header_names(self):
        text = """
        struct SyscallHelpers
        {
            uintptr_t version;
            DYLD_SYSCALL_VTABLE_ENTRY(open);
        #if SOMETHING
            bool (*casp)(void* a);
        #else
            DYLD_SYSCALL_VTABLE_ENTRY(casp);
        #endif
            // Added in version 2
            void (*vlog)(const char* format, va_list list);
        };
        """
        with tempfile.NamedTemporaryFile("w", suffix=".h", delete=False) as f:
            f.write(text)
        try:
            names, unparsed = g.helper_slot_names(f.name)
        finally:
            os.unlink(f.name)
        self.assertEqual(names, [("version", 1), ("open", 1), ("casp", 1), ("vlog", 2)])
        self.assertEqual(unparsed, [])


class FakeImage:
    def __init__(self, exports, dylibs):
        self._exports, self.dylibs = exports, dylibs

    def exports(self):
        return self._exports


class Resolution(unittest.TestCase):
    def test_reexport_chain_reaches_host(self):
        host = "/usr/lib/system/libsystem_kernel.dylib"
        images = {
            "/usr/lib/libSystem.B.dylib": FakeImage({}, [
                {"kind": "reexport", "path": "/usr/lib/system/libsystem_c.dylib"},
                {"kind": "reexport", "path": "/usr/lib/system/libsystem_sim_kernel.dylib"}]),
            "/usr/lib/system/libsystem_c.dylib": FakeImage({"_printf": {"flags": 0, "reexport": None}}, []),
            "/usr/lib/system/libsystem_sim_kernel.dylib": FakeImage(
                {"_renamed": {"flags": 8, "reexport": (1, "_open")}}, [{"kind": "reexport", "path": host}]),
        }
        r = g.Resolver(images, [host])
        self.assertEqual(r.search("_printf", "/usr/lib/libSystem.B.dylib"),
                         [("image", "/usr/lib/system/libsystem_c.dylib")])
        self.assertEqual(r.search("_open", "/usr/lib/libSystem.B.dylib"), [("host", host)])
        self.assertEqual(r.search("_renamed", "/usr/lib/system/libsystem_sim_kernel.dylib"), [("host", host)])


if __name__ == "__main__":
    unittest.main()
