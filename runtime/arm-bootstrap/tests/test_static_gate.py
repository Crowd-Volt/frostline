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


FULL = "f" * 64


def sha(path):
    import hashlib
    with open(path, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()


class Binding(unittest.TestCase):
    """closure.json, the receipt beside it and the extraction record, on synthetic files."""

    def setUp(self):
        import json
        self.json = json
        self.tmp = tempfile.mkdtemp(prefix="gate-binding-")
        self.transfer = os.path.join(self.tmp, "subset")
        os.mkdir(self.transfer)
        self.closure = os.path.join(self.transfer, "closure.json")
        with open(self.closure, "w") as f:
            f.write('{"images": [], "problems": []}\n')
        self.tree = os.path.join(self.tmp, "subset-extract", "simruntime")
        os.makedirs(self.tree)
        self.write_receipt()

    def tearDown(self):
        import shutil
        shutil.rmtree(self.tmp)

    def write_receipt(self, **change):
        c = sha(self.closure)
        receipt = {"acquisition_id": "sub-1", "manifest": {"sha256": "m" * 64},
                   "extras": [{"name": "closure.json", "sha256": c}],
                   "scope": {"subset": {"closure": {"name": "closure.json", "sha256": c}}},
                   "subset_of": {"receipt_sha256": FULL, "all_match": True}}
        receipt.update(change)
        with open(os.path.join(self.transfer, "receipt.json"), "w") as f:
            self.json.dump(receipt, f)
        self.ext = {"pass": True, "kind": "simruntime-extraction", "receipt_pinned": True, "tree": self.tree,
                    "acquisition_id": "sub-1", "manifest_sha256": "m" * 64,
                    "receipt_sha256": sha(os.path.join(self.transfer, "receipt.json"))}

    def bound(self, full=FULL):
        return g.bind_closure(self.closure, self.ext, full)

    def test_exact_binding(self):
        r = self.bound()
        self.assertTrue(r["bound"], r["reasons"])
        self.assertTrue(g.check_extraction(self.ext, self.tree)["ok"])

    def test_missing_receipt(self):
        os.unlink(os.path.join(self.transfer, "receipt.json"))
        self.assertIs(self.bound()["bound"], False)

    def test_receipt_is_not_the_extracted_one(self):
        self.ext["receipt_sha256"] = "0" * 64
        self.assertIs(self.bound()["bound"], False)

    def test_missing_or_wrong_closure_extra(self):
        for extras in ([], [{"name": "closure.json", "sha256": "0" * 64}],
                       [{"name": "other.json", "sha256": sha(self.closure)}]):
            with self.subTest(extras=extras):
                self.write_receipt(extras=extras)
                self.assertIs(self.bound()["bound"], False)

    def test_tampered_closure(self):
        with open(self.closure, "a") as f:
            f.write(" ")
        self.assertIs(self.bound()["bound"], False)

    def test_reused_unbound_inputs(self):
        self.write_receipt(acquisition_id="sub-2")  # a receipt from another acquisition, extracted record of sub-1
        self.ext["acquisition_id"] = "sub-1"
        self.assertIs(self.bound()["bound"], False)
        self.write_receipt(subset_of={"receipt_sha256": "e" * 64, "all_match": True})
        self.assertIs(self.bound()["bound"], False)
        self.write_receipt(subset_of={"receipt_sha256": FULL, "all_match": False})
        self.assertIs(self.bound()["bound"], False)
        self.write_receipt()
        self.assertIs(self.bound(full="e" * 64)["bound"], False)
        other = os.path.join(self.tmp, "other", "simruntime")
        os.makedirs(other)
        self.assertFalse(g.check_extraction(self.ext, other)["ok"])

    def test_extraction_record_must_be_complete_pinned_and_passing(self):
        for key, value in (("kind", "simruntime-prefix-extraction"), ("receipt_pinned", False), ("pass", False),
                           ("tree", None)):
            with self.subTest(key=key):
                ext = dict(self.ext, **{key: value})
                self.assertFalse(g.check_extraction(ext, self.tree)["ok"])

    def test_unknown_never_passes(self):
        ok = {"a": True, "b": True}
        self.assertTrue(g.qualify(ok, "qualification")["qualified"])
        q = g.qualify(dict(ok, c=None), "qualification")
        self.assertEqual((q["qualified"], q["pass"], q["not_run"], g.exit_status(q)), (False, False, ["c"], 2))
        q = g.qualify(dict(ok, c=False), "qualification")
        self.assertEqual((q["qualified"], q["failed"], g.exit_status(q)), (False, ["c"], 1))
        q = g.qualify(ok, "analysis-only")
        self.assertEqual((q["qualified"], g.exit_status(q)), (False, 2))

    def run_main(self, *extra):
        import contextlib
        import io
        out = os.path.join(self.tmp, "gate-%d" % len(os.listdir(self.tmp)))
        ext_path = os.path.join(self.tmp, "subset-extract", "extraction.json")
        with open(ext_path, "w") as f:
            self.json.dump(self.ext, f)
        argv = ["static_gate.py", "--tree", self.tree, "--extraction", ext_path, "--objdump", "/nonexistent",
                "--out", out] + list(extra)
        old = sys.argv
        sys.argv = argv
        try:
            with contextlib.redirect_stdout(io.StringIO()):
                rc = g.main()
        finally:
            sys.argv = old
        with open(os.path.join(out, "static-gate.json")) as f:
            return rc, self.json.load(f)

    def test_main_refuses_unbound_inputs_before_analysis(self):
        with open(self.closure, "a") as f:
            f.write(" ")
        rc, rec = self.run_main("--closure", self.closure, "--full-transfer", self.tmp, "--full-receipt-sha256", FULL)
        self.assertEqual(rc, 1)
        self.assertTrue(rec["refused_before_analysis"])
        self.assertEqual(rec["integrity"]["failed"], ["mac_closure_bound_to_receipt"])
        self.assertFalse(rec["integrity"]["pass"])

    def test_main_requires_qualification_inputs(self):
        argv, sys.argv = sys.argv, ["static_gate.py", "--tree", self.tree, "--extraction", "x", "--objdump", "x",
                                    "--out", os.path.join(self.tmp, "never"), "--closure", self.closure]
        try:
            with self.assertRaises(SystemExit):
                g.main()
        finally:
            sys.argv = argv
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "never")))


class FakeImage:
    def __init__(self, exports, dylibs, imports=()):
        self._exports, self.dylibs, self._imports = exports, dylibs, list(imports)

    def exports(self):
        return self._exports

    def imports(self):
        return self._imports


def defined():
    return {"flags": 0, "reexport": None}


def renamed(ordinal, name):
    return {"flags": 8, "reexport": (ordinal, name)}


def rx(path):
    return {"kind": "reexport", "path": path}


SYS = "/usr/lib/system/"
KERNEL, PLATFORM, PTHREAD = SYS + "libsystem_kernel.dylib", SYS + "libsystem_platform.dylib", SYS + "libsystem_pthread.dylib"
HOSTS = [KERNEL, PLATFORM, PTHREAD]


def simulator_libsystem(importer_imports=()):
    """The 26.5 shape: libSystem re-exports libsystem_c before the libsystem_sim_* shims, libsystem_c
    re-exports _memcpy as __platform_memmove from libsystem_sim_platform, and each shim re-exports a
    *_host image that re-exports the host library."""
    images = {
        "/usr/lib/libSystem.B.dylib": FakeImage({}, [rx(SYS + "libcache.dylib"), rx(SYS + "libsystem_c.dylib"),
                                                     rx(SYS + "libsystem_sim_kernel.dylib"),
                                                     rx(SYS + "libsystem_sim_platform.dylib"),
                                                     rx(SYS + "libsystem_sim_pthread.dylib")]),
        SYS + "libcache.dylib": FakeImage({"_cache_create": defined()}, []),
        SYS + "libsystem_c.dylib": FakeImage(
            {"_printf": defined(), "_memcpy": renamed(2, "__platform_memmove"),
             "_memmove": renamed(2, "__platform_memmove")},
            [{"kind": "load", "path": SYS + "libsystem_sim_kernel.dylib"},
             {"kind": "load", "path": SYS + "libsystem_sim_platform.dylib"}]),
        "/usr/lib/importer.dylib": FakeImage({}, [{"kind": "load", "path": "/usr/lib/libSystem.B.dylib"}],
                                             importer_imports),
    }
    for short, host in (("kernel", KERNEL), ("platform", PLATFORM), ("pthread", PTHREAD)):
        images[SYS + "libsystem_sim_%s.dylib" % short] = FakeImage({}, [rx(SYS + "libsystem_sim_%s_host.dylib" % short)])
        images[SYS + "libsystem_sim_%s_host.dylib" % short] = FakeImage({}, [rx(host)])
    return images


class Resolution(unittest.TestCase):
    def test_defined_in_closure(self):
        r = g.Resolver(simulator_libsystem(), HOSTS)
        self.assertEqual(r.search("_printf", "/usr/lib/libSystem.B.dylib"),
                         ([("image", SYS + "libsystem_c.dylib", "_printf")], True))

    def test_rename_into_a_host(self):
        images = {"/a.dylib": FakeImage({"_memcpy": renamed(1, "__platform_memmove")}, [rx(PLATFORM)])}
        steps, decisive = g.Resolver(images, HOSTS).search("_memcpy", "/a.dylib")
        self.assertTrue(decisive)
        self.assertEqual(steps, [("reexport", "/a.dylib", "_memcpy"), ("host", PLATFORM, "__platform_memmove")])

    def test_chained_rename(self):
        images = {"/a.dylib": FakeImage({"_a": renamed(1, "_b")}, [rx("/b.dylib")]),
                  "/b.dylib": FakeImage({"_b": renamed(1, "_c")}, [rx(KERNEL)])}
        steps, decisive = g.Resolver(images, HOSTS).search("_a", "/a.dylib")
        self.assertTrue(decisive)
        self.assertEqual(steps, [("reexport", "/a.dylib", "_a"), ("reexport", "/b.dylib", "_b"), ("host", KERNEL, "_c")])
        images["/b.dylib"] = FakeImage({"_b": renamed(1, "_c")}, [rx("/c.dylib")])
        images["/c.dylib"] = FakeImage({"_c": defined()}, [])
        self.assertEqual(g.Resolver(images, HOSTS).search("_a", "/a.dylib")[0][-1], ("image", "/c.dylib", "_c"))

    def test_real_memcpy_chain_stops_at_the_trie_entry(self):
        r = g.Resolver(simulator_libsystem(), HOSTS)
        steps, decisive = r.search("_memcpy", "/usr/lib/libSystem.B.dylib")
        self.assertTrue(decisive)
        self.assertEqual(steps, [("reexport", SYS + "libsystem_c.dylib", "_memcpy"),
                                 ("host", PLATFORM, "__platform_memmove")])
        steps, decisive = r.search("_open", "/usr/lib/libSystem.B.dylib")
        self.assertFalse(decisive)
        self.assertEqual(steps, [("host", KERNEL, "_open"), ("host", PLATFORM, "_open"), ("host", PTHREAD, "_open")])

    def test_real_memcpy_coverage_uses_the_resolved_name(self):
        imports = [{"name": n, "ordinal": 1, "weak": False} for n in ("_memcpy", "_memmove", "_open", "_printf")]
        images = simulator_libsystem(imports)
        surface, unresolved, _, _ = g.host_surface(["/usr/lib/importer.dylib"], images, g.Resolver(images, HOSTS))
        self.assertEqual(unresolved, [])
        self.assertEqual(sorted(surface), [KERNEL + " | " + PLATFORM + " | " + PTHREAD, PLATFORM])
        req = surface[PLATFORM]["required"]
        self.assertEqual(sorted(req), ["_memcpy -> __platform_memmove", "_memmove -> __platform_memmove"])
        self.assertEqual(req["_memcpy -> __platform_memmove"]["imported_as"], "_memcpy")
        self.assertEqual(req["_memcpy -> __platform_memmove"]["candidates"], [[PLATFORM, "__platform_memmove"]])
        self.assertEqual(req["_memcpy -> __platform_memmove"]["chain"][0], ("reexport", SYS + "libsystem_c.dylib",
                                                                            "_memcpy"))
        # a Darling-like platform exports __platform_memmove but not _memcpy; the kernel lacks _open
        builds = {KERNEL: {"exports": {"_close": defined()}}, PLATFORM: {"exports": {"__platform_memmove": defined()}},
                  PTHREAD: {"exports": {}}}
        cov = g.coverage_from_builds(surface, builds)
        self.assertEqual(cov[PLATFORM]["missing"], [])
        self.assertEqual(cov[PLATFORM]["satisfied_by"]["_memcpy -> __platform_memmove"],
                         [[PLATFORM, "__platform_memmove"]])
        self.assertEqual(cov[KERNEL + " | " + PLATFORM + " | " + PTHREAD]["missing_non_weak"], ["_open"])
        totals = g.coverage_totals(surface, cov)
        self.assertEqual(totals["missing_non_weak"], ["_open"])
        self.assertEqual(totals["required_imported_names"], 3)


if __name__ == "__main__":
    unittest.main()
