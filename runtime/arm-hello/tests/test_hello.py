#!/usr/bin/env python3
"""hello.py's checks on synthetic data: markers, maps, image binding, refusals. Nothing executes."""
import json
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import hello  # noqa: E402


def macho_bytes(uuid, platform=7, filetype=2, pad=0):
    cmds = struct.pack("<II16s", 0x1B, 24, bytes.fromhex(uuid)) + struct.pack("<IIIIII", 0x32, 24, platform, 0x120000, 0x1a0500, 0)
    header = struct.pack("<IIIIIIII", 0xFEEDFACF, 0x0100000C, 0, filetype, 2, len(cmds), 0, 0)
    return header + cmds + b"\0" * pad


class Marker(unittest.TestCase):
    LINE = "arm-hello nonce=abc worker=42 other_thread=1 main_tid=7 worker_tid=9 osrelease=23.0.0"

    def test_accepts_its_own_nonce(self):
        m = hello.parse_marker(["x", self.LINE], "abc")
        self.assertTrue(m["ok"])
        self.assertEqual((m["worker"], m["other_thread"], m["main_tid"], m["worker_tid"], m["osrelease"]),
                         (42, True, 7, 9, "23.0.0"))

    def test_marker_without_osrelease_rejected(self):
        old = "arm-hello nonce=abc worker=42 other_thread=1 main_tid=7 worker_tid=9"
        self.assertFalse(hello.parse_marker([old], "abc")["ok"])

    def test_rejects_another_runs_nonce(self):
        m = hello.parse_marker([self.LINE], "def")
        self.assertFalse(m["ok"])
        self.assertIn("nonce", m["why"])

    def test_rejects_missing_or_repeated_markers(self):
        self.assertFalse(hello.parse_marker([], "abc")["ok"])
        self.assertFalse(hello.parse_marker([self.LINE, self.LINE], "abc")["ok"])
        self.assertFalse(hello.parse_marker([self.LINE + " extra"], "abc")["ok"])


class Mutation(unittest.TestCase):
    BASE = ["(__TEXT,__text) section", "_main:", "100003c00:\tcmp\tw8, #0xa", "100003c04:\tcmp\tx0, #0x2a",
            "_worker:", "100003d78:\tmov\tw19, #0x2a", "100003da4:\tmov\tw19, #0x2a"]

    def mutate(self, **lines):
        out = list(self.BASE)
        for index, text in lines.items():
            out[int(index[1:])] = text
        return out

    def test_worker_result_changed_on_every_path(self):
        mutant = self.mutate(i5="100003d78:\tmov\tw19, #0x2b", i6="100003da4:\tmov\tw19, #0x2b")
        self.assertTrue(hello.mutation_only_in_worker_result(self.BASE, mutant))
        self.assertEqual(len(hello.code_difference(self.BASE, mutant)), 2)

    def test_change_in_main_rejected(self):
        mutant = self.mutate(i3="100003c04:\tcmp\tx0, #0x2b", i5="100003d78:\tmov\tw19, #0x2b")
        self.assertFalse(hello.mutation_only_in_worker_result(self.BASE, mutant))

    def test_no_change_moved_or_other_instruction_rejected(self):
        self.assertFalse(hello.mutation_only_in_worker_result(self.BASE, list(self.BASE)))
        self.assertFalse(hello.mutation_only_in_worker_result(self.BASE, self.mutate(i5="100003d7c:\tmov\tw19, #0x2b")))
        self.assertFalse(hello.mutation_only_in_worker_result(self.BASE, self.mutate(i5="100003d78:\tmov\tw20, #0x2b")))
        self.assertFalse(hello.mutation_only_in_worker_result(self.BASE, self.BASE[:6]))
        self.assertIsNone(hello.code_difference(self.BASE, self.BASE[:6]))


class Paths(unittest.TestCase):
    def test_system_root_leads_to_linux(self):
        self.assertEqual(hello.darwin_to_linux("/Volumes/SystemRoot/home/x/lib.dylib", "/p"), "/home/x/lib.dylib")
        self.assertEqual(hello.darwin_to_linux("/Volumes/SystemRootX/a", "/p"), "/p/Volumes/SystemRootX/a")

    def test_other_paths_are_inside_the_prefix(self):
        self.assertEqual(hello.darwin_to_linux("/usr/lib/system/libsystem_kernel.dylib", "/run/p"),
                         "/run/p/usr/lib/system/libsystem_kernel.dylib")
        self.assertEqual(hello.darwin_to_linux("/../../etc/passwd", "/run/p"), "/run/p/etc/passwd")


class Prefix(unittest.TestCase):
    def test_a_program_is_copied_only_for_a_caller_that_starts_it_there(self):
        with tempfile.TemporaryDirectory(dir='/tmp') as t:
            artifacts = {}
            for artifact in hello.HOST_FILES.values():
                path = os.path.join(t, artifact.replace('/', '_'))
                with open(path, 'w') as f:
                    f.write(artifact)
                artifacts[artifact] = {'path': path, 'sha256': hello.sha256_file(path)}
            build = {'artifacts': artifacts, 'label': 't'}
            for name, program in (('with', path), ('without', None)):
                prefix, files = hello.make_prefix(os.path.join(t, name), build, program)
                self.assertEqual(os.listdir(os.path.join(prefix, 'bin')), ['hello'] if program else [])
                self.assertEqual(set(files), {*hello.HOST_FILES, *(['bin/hello'] if program else [])})


class Preflight(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="hello-test-")

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def write(self, name, data):
        path = os.path.join(self.tmp, name)
        with open(path, "wb") as f:
            f.write(data)
        return path

    def test_simulator_executable_accepted(self):
        info = hello.describe_fixture(self.write("ok", macho_bytes("11" * 16)))
        self.assertEqual(hello.require_runnable(info)["uuid"], "11" * 16)

    def test_relabelled_platform_refused(self):
        src = self.write("ok", macho_bytes("11" * 16))
        dst = os.path.join(self.tmp, "macos")
        hello.relabel_platform(src, dst, 1)
        with self.assertRaises(hello.Refused):
            hello.require_runnable(hello.describe_fixture(dst))
        with self.assertRaises(FileExistsError):
            hello.relabel_platform(src, dst, 1)

    def test_dylib_refused(self):
        with self.assertRaises(hello.Refused):
            hello.require_runnable(hello.describe_fixture(self.write("lib", macho_bytes("11" * 16, filetype=6))))

    def test_run_directory_never_reused(self):
        d = hello.new_dir(os.path.join(self.tmp, "exec", "r1"))
        with self.assertRaises(FileExistsError):
            hello.new_dir(d)


class Binding(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="hello-bind-")
        self.tree = os.path.join(self.tmp, "extract", "simruntime")
        self.prefix = os.path.join(self.tmp, "x", "p")
        os.makedirs(os.path.join(self.tree, "R", "usr", "lib"))
        os.makedirs(os.path.join(self.prefix, "usr", "lib", "system"))
        self.lib = os.path.join(self.tree, "R", "usr", "lib", "libSystem.B.dylib")
        self.host = os.path.join(self.prefix, "usr", "lib", "system", "libsystem_kernel.dylib")
        for path, uuid in ((self.lib, "aa" * 16), (self.host, "bb" * 16)):
            with open(path, "wb") as f:
                f.write(macho_bytes(uuid, filetype=6, pad=64))
        self.runtime = {"tree": self.tree, "manifest": {"R/usr/lib/libSystem.B.dylib": {"sha256": hello.sha256_file(self.lib)}}}
        self.prefix_files = {"usr/lib/system/libsystem_kernel.dylib": hello.sha256_file(self.host)}
        self.maps = "\n".join([
            "100000-104000 r-xp 00000000 08:01 11 %s" % self.lib,
            "200000-204000 r-xp 00000000 08:01 12 %s" % self.host,
            "300000-301000 rw-p 00000000 00:00 0 [heap]"])
        self.images = [
            {"index": 0, "uuid": "aa" * 16, "header": 0x100000, "slide": 0,
             "path": "/Volumes/SystemRoot" + self.lib},
            {"index": 1, "uuid": "bb" * 16, "header": 0x200000, "slide": 0, "path": "/usr/lib/system/libsystem_kernel.dylib"}]

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def test_everything_binds(self):
        b = hello.bind(self.maps, self.images, self.prefix, self.runtime, self.prefix_files, {})
        self.assertEqual(b["problems"], [])
        self.assertEqual((b["runtime_files_bound"], b["prefix_files_bound"], b["images_bound"]), (1, 1, 2))

    def test_changed_runtime_file_fails(self):
        with open(self.lib, "ab") as f:
            f.write(b"x")
        b = hello.bind(self.maps, self.images, self.prefix, self.runtime, self.prefix_files, {})
        self.assertTrue(any("does not match its pin" in p for p in b["problems"]))

    def test_unlisted_runtime_file_fails(self):
        self.runtime["manifest"] = {}
        b = hello.bind(self.maps, self.images, self.prefix, self.runtime, self.prefix_files, {})
        self.assertEqual(b["runtime_files_bound"], 0)
        self.assertTrue(b["problems"])

    def test_reported_uuid_must_match_the_file(self):
        self.images[0]["uuid"] = "cc" * 16
        b = hello.bind(self.maps, self.images, self.prefix, self.runtime, self.prefix_files, {})
        self.assertFalse(b["images"][0]["ok"])

    def test_header_must_be_mapped_from_that_file(self):
        self.images[1]["header"] = 0x100000  # inside the runtime library's mapping, not the host library's
        b = hello.bind(self.maps, self.images, self.prefix, self.runtime, self.prefix_files, {})
        self.assertFalse(b["images"][1]["header_mapped_ok"])
        self.assertTrue(b["problems"])

    def test_missing_image_file_fails(self):
        self.images.append({"index": 2, "uuid": "dd" * 16, "header": 0x300000, "slide": 0, "path": "/usr/lib/nope.dylib"})
        b = hello.bind(self.maps, self.images, self.prefix, self.runtime, self.prefix_files, {})
        self.assertFalse(b["images"][2]["ok"])

    def test_parse_images_and_count(self):
        lines = ["arm-hello-image 0 %s 0x100000 0x0 /a b/c" % ("aa" * 16), "noise", "arm-hello-images 1"]
        images, count = hello.parse_images(lines)
        self.assertEqual((len(images), images[0]["path"], count), (1, "/a b/c", 1))


class BuildRecords(unittest.TestCase):
    """verify_build refuses builds that are not this lock's, or whose artifacts changed."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="hello-build-")
        self.label = "t1"
        runs = os.path.join(self.tmp, "runs", self.label)
        build = os.path.join(self.tmp, "build", self.label)
        os.makedirs(runs)
        artifacts = []
        for rel in hello.CORE["core_artifacts"]:
            path = os.path.join(build, rel)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "wb") as f:
                f.write(rel.encode())
            artifacts.append({"path": path, "sha256": hello.sha256_file(path)})
        self.records = {
            "source.json": {"commit": hello.CORE["darling"]["commit"], "tree": hello.CORE["darling"]["tree"],
                            "source_tree": os.path.join(self.tmp, "src", "darling-" + self.label),
                            "patches_applied": [{"file": p["file"], "sha256": p["sha256"]} for p in hello.CORE["patches"]]},
            "hello-patches.json": {"applied_after_core_build_source": [
                {"file": p["file"], "sha256": p["sha256"], "repo": p["repo"]} for p in hello.LOCK["patches"]]},
            "configure.json": {"result": {"exit": 0}},
            "build.json": {"targets": [{"target": t, "exit": 0} for t in hello.CORE["core_targets"]]},
            "inspect-2026-10-29T000000Z.json": {"artifacts": artifacts}}
        self.write_records()

    def write_records(self):
        for name, data in self.records.items():
            with open(os.path.join(self.tmp, "runs", self.label, name), "w") as f:
                json.dump(data, f)

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def test_complete_build_accepted(self):
        b = hello.verify_build(self.tmp, self.label)
        self.assertEqual(set(b["artifacts"]), set(hello.CORE["core_artifacts"]))

    def test_other_patch_set_refused(self):
        self.records["hello-patches.json"]["applied_after_core_build_source"].pop()
        self.write_records()
        with self.assertRaises(hello.Refused):
            hello.verify_build(self.tmp, self.label)

    def test_failed_target_refused(self):
        self.records["build.json"]["targets"][-1]["exit"] = -9
        self.write_records()
        with self.assertRaises(hello.Refused):
            hello.verify_build(self.tmp, self.label)

    def test_changed_artifact_refused(self):
        rel = hello.CORE["core_artifacts"][0]
        with open(os.path.join(self.tmp, "build", self.label, rel), "ab") as f:
            f.write(b"!")
        with self.assertRaises(hello.Refused):
            hello.verify_build(self.tmp, self.label)

    def test_other_fork_refused(self):
        self.records["source.json"]["tree"] = "0" * 40
        self.write_records()
        with self.assertRaises(hello.Refused):
            hello.verify_build(self.tmp, self.label)

    def test_patches_recorded_with_hashes(self):
        b = hello.verify_build(self.tmp, self.label)
        self.assertEqual([p["sha256"] for p in b["patches"][-len(hello.LOCK["patches"]):]],
                         [p["sha256"] for p in hello.LOCK["patches"]])

    def test_default_release_read_from_the_build_source(self):
        b = hello.verify_build(self.tmp, self.label)
        cmake = os.path.join(b["source_dir"], "src/external/xnu/darling/src/libsystem_kernel/emulation/CMakeLists.txt")
        os.makedirs(os.path.dirname(cmake))
        with open(cmake, "w") as f:
            f.write('add_definitions(-DEMULATED_RELEASE="20.6.0"\n\t-DEMULATED_VERSION="Darwin Kernel Version 20.6.0")\n')
        self.assertEqual(hello.default_release(b)["kern_osrelease"], "20.6.0")
        with open(cmake, "w") as f:
            f.write('add_definitions(-DEMULATED_RELEASE="23.0.0")\n')
        with self.assertRaises(hello.Refused):
            hello.default_release(b)


class HostProfile(unittest.TestCase):
    """The profile switch, the default profile's trap location and fail-closed export detection."""

    GDB = "\n".join([
        "Program received signal SIGTRAP, Trace/breakpoint trap.",
        "0x000000051d000a5c in ?? ()",
        "pc             0x51d000a5c         0x51d000a5c",
        "x0             0x14                20",
        "process 1234",
        "Mapped address spaces:",
        "",
        "          Start Addr           End Addr       Size     Offset  Perms  objfile",
        "         0x51d000000        0x51d004000     0x4000        0x0  r-xp   %(lib)s",
        "         0x51d004000        0x51d010000     0xc000     0x4000  rw-p   %(lib)s",
        "         0x600000000        0x600004000     0x4000        0x0  rw-p   "])

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="hello-profile-")
        self.rel = "R/usr/lib/system/libsystem_sim_kernel.dylib"
        self.lib = os.path.join(self.tmp, self.rel)
        os.makedirs(os.path.dirname(self.lib))
        with open(self.lib, "wb") as f:
            f.write(b"\0" * 0xa5c + bytes.fromhex("200020d4") + b"\0" * 16)
        sha = hello.sha256_file(self.lib)
        self.runtime = {"tree": self.tmp, "manifest": {self.rel: {"sha256": sha}}}
        self.saved_gate = hello.LOCK["host_profiles"]["gate"]
        hello.LOCK["host_profiles"]["gate"] = dict(self.saved_gate, manifest_path=self.rel, sha256=sha)

    def tearDown(self):
        hello.LOCK["host_profiles"]["gate"] = self.saved_gate
        shutil.rmtree(self.tmp)

    def stop(self, **change):
        text = self.GDB % {"lib": self.lib}
        for old, new in change.items():
            text = text.replace(old, new)
        return hello.parse_gdb_stop(text)

    def test_profile_selection(self):
        self.assertEqual(hello.profile_env("default"), {})
        self.assertEqual(hello.profile_env("experimental-darwin23"), {"__mldr_host_profile": "experimental-darwin23"})

    def test_gdb_stop_parsed(self):
        s = self.stop()
        self.assertEqual((s["signal"], s["pc"], s["x0"], len(s["mappings"])), ("SIGTRAP", 0x51d000a5c, 20, 2))

    def test_the_measured_trap_is_recognised(self):
        rec, checks = hello.judge_trap(self.stop(), self.runtime)
        self.assertEqual(checks, {k: True for k in checks})
        self.assertEqual((rec["file_offset"], rec["instruction"]), (0xa5c, "d4200020"))

    def test_other_majors_offsets_signals_and_files_are_not(self):
        self.assertFalse(hello.judge_trap(self.stop(**{"0x14  ": "0x17  "}), self.runtime)[1]["gate_parsed_default_major"])
        moved = hello.judge_trap(self.stop(**{"0x51d000a5c": "0x51d000a60"}), self.runtime)[1]
        self.assertFalse(moved["at_gate_offset"] or moved["gate_instruction"])
        self.assertFalse(hello.judge_trap(self.stop(**{"SIGTRAP,": "SIGSEGV,"}), self.runtime)[1]["sigtrap"])
        with open(self.lib, "ab") as f:
            f.write(b"!")
        self.assertFalse(hello.judge_trap(self.stop(), self.runtime)[1]["in_pinned_gate_image"])

    def test_no_stop_is_no_trap(self):
        rec, checks = hello.judge_trap(hello.parse_gdb_stop("[Inferior 1 (process 9) exited normally]"), self.runtime)
        self.assertFalse(any(checks.values()))

    def test_unimplemented_calls_found_by_name(self):
        out = os.path.join(self.tmp, "stdout.log")
        with open(out, "w") as f:
            f.write("abort_with_payload: reason: mach_eventlink_create is not implemented by this Darling host "
                    "libsystem_kernel; code: 1\n")
        self.assertEqual(hello.unimplemented_calls([out, os.path.join(self.tmp, "absent")]), ["mach_eventlink_create"])

    def test_inventory_keeps_traps_apart_from_implemented(self):
        abi = hello.LOCK["host_abi"]
        exports = {e["export"].lstrip("_") for e in abi["implemented"] if "export" in e}
        self.assertEqual(len(abi["fail_closed"]["names"]), 23)
        self.assertFalse(exports & set(abi["fail_closed"]["names"]))

    def test_gdb_stop_reads_x8_and_the_fault_address(self):
        s = self.stop(**{"x0             0x14                20": "x0             0x14                20\n"
                         "x8             0x0                 0", "process 1234": "process 1234\n$1 = 0x18"})
        self.assertEqual((s["x8"], s["si_addr"]), (0, 0x18))
        self.assertEqual((self.stop()["x8"], self.stop()["si_addr"]), (None, None))

    def test_removed_exports_are_neither_implemented_nor_fail_closed(self):
        abi = hello.LOCK["host_abi"]
        removed = {e["export"] for e in abi["removed"]}
        self.assertEqual(removed, {"_os_unfair_lock_lock", "_os_unfair_lock_unlock"})
        self.assertFalse(removed & {e.get("export") for e in abi["implemented"]})
        self.assertFalse({r.lstrip("_") for r in removed} & set(abi["fail_closed"]["names"]))


ANNOUNCEMENT = ("darling: experimental-tpidrro-fault-emulation on: TPIDRRO_EL0 is emulated only at 3 pinned sites in "
                "dyld_sim BA544D9A-46AB-3C59-A00F-ABA1479D2079 (+0x35410, +0x3543c) and libdyld "
                "2B7568E6-5EEE-33E0-B471-2FDAAE4FF448 (+0x15674), inside sigexc_handler; 3 of them prebound to "
                "authenticated runtime mappings; every other signal is handled as before")
PREBOUND = [
    "darling: tpidrro-emulation prebound image=dyld_sim path=%(dyld_sim)s "
    "sha256=13e618780deeb4b3d93d1c9306f4a96744782a9399c1578acc9d8a211a0159bf dev=8:1 inode=8655128 base=0x500000000 "
    "vma=0x500000000-0x500050000 offset=0x0 perms=r-xp",
    "darling: tpidrro-emulation prebound site=0 image=dyld_sim pc=0x500035410",
    "darling: tpidrro-emulation prebound site=1 image=dyld_sim pc=0x50003543c",
    "darling: tpidrro-emulation prebound image=libdyld.dylib path=%(libdyld)s "
    "sha256=4acd7af11b89c041c64e0af76ac33757f2e424be97868fb12c510bd85fb28674 dev=8:1 inode=8655137 base=0x508000000 "
    "vma=0x508000000-0x50802c000 offset=0x0 perms=r-xp",
    "darling: tpidrro-emulation prebound site=2 image=libdyld.dylib pc=0x508015674"]
HIT_A = ("darling: tpidrro-emulation hit site=dyld_sim:_os_unfair_lock_assert_not_owner tid=%(main)d thread=0x200149E00 "
         "tsd=0x200149EE0 pc=0x50003543C addr=0x18 image=0x500000000")
HIT_B = ("darling: tpidrro-emulation hit site=dyld_sim:_os_unfair_lock_assert_owner tid=%(main)d thread=0x200149E00 "
         "tsd=0x200149EE0 pc=0x500035410 addr=0x18 image=0x500000000")
HIT_TLV = ("darling: tpidrro-emulation hit site=libdyld:__tlv_get_addr tid=%(tid)d thread=0x%(thread)X tsd=0x%(tsd)X "
           "pc=0x508015674 addr=0x810 image=0x508000000")


class RuntimeTree(unittest.TestCase):
    """A runtime tree with the two pinned files' manifest paths (their bytes do not matter here: the
    manifest gives the pinned hashes) and mldr's prebound lines naming them."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="hello-runtime-")
        pin = hello.LOCK["host_experimental"]["tpidrro_emulation"]["images"]
        self.paths = {}
        for key, img in pin.items():
            path = os.path.join(self.tmp, img["manifest_path"])
            os.makedirs(os.path.dirname(path), exist_ok=True)
            open(path, "wb").close()
            self.paths[key] = os.path.realpath(path)
        self.runtime = {"tree": self.tmp, "manifest": {img["manifest_path"]: {"sha256": img["sha256"]}
                                                       for img in pin.values()}}
        self.prebound = "\n".join(PREBOUND) % {"dyld_sim": self.paths["dyld_sim"], "libdyld": self.paths["libdyld"]}
        self.prefix = "/x/exec/a1/p"
        self.maps = "\n".join([
            "200000000-20013c000 r-xp 00000000 08:01 4552431 %s/usr/lib/dyld" % self.prefix,
            "500000000-500050000 r-xp 00000000 08:01 8655128 %s" % self.paths["dyld_sim"],
            "500050000-500058000 r--p 00050000 08:01 8655128 %s" % self.paths["dyld_sim"],
            "508000000-50802c000 r-xp 00000000 08:01 8655137 %s" % self.paths["libdyld"]]) + "\n"
        self.binding = {"mapped_files": [{"path": self.paths[k], "sha256": pin[k]["sha256"], "kind": "runtime",
                                          "ok": True} for k in pin],
                        "images": [{"index": 8, "uuid": "2b7568e65eee33e0b4712fdaae4ff448", "header": 0x508000000,
                                    "slide": 0x508000000, "ok": True,
                                    "path": "/Volumes/SystemRoot" + self.paths["libdyld"]}]}

    def tearDown(self):
        shutil.rmtree(self.tmp)


class TpidrroEmulation(RuntimeTree):
    """The emulation switch, its stderr lines (as measured on build h15), the TLS fixture's checks and
    the fault the runtime takes without the emulation."""

    # dev/20261029T170628Z-tls2 (build h15, observed), stdout then stderr
    TLS_OUT = ("arm-hello-tls nonce=n-tls2 main_tid=775116 worker_tid=775117 main_self=0x200149e00 "
               "worker_self=0xf2ae06d0e000 main_addr=0x525013680 worker_addr=0x525013690 main_value=0x7830263696dd7e72 "
               "worker_value=0x7830253696dd7cbf main_stable=1 worker_stable=1 rereads=64")
    TLS_ERR_REST = [
        HIT_A % {"main": 775116}, HIT_B % {"main": 775116},
        HIT_TLV % {"tid": 775116, "thread": 0x200149E00, "tsd": 0x200149EE0},
        HIT_TLV % {"tid": 775117, "thread": 0xF2AE06D0E000, "tsd": 0xF2AE06D0E0E0},
        "darling: tpidrro-emulation summary status=0 hits=374 dyld_sim:_os_unfair_lock_assert_owner=121 "
        "dyld_sim:_os_unfair_lock_assert_not_owner=121 libdyld:__tlv_get_addr=132 threads=2 untracked=0 declined=0 "
        "emulate_ticks=1897104 cntfrq=1000000000",
        "darling: tpidrro-emulation thread tid=775116 thread=0x200149E00 tsd=0x200149EE0 "
        "dyld_sim:_os_unfair_lock_assert_owner=121 dyld_sim:_os_unfair_lock_assert_not_owner=121 libdyld:__tlv_get_addr=66",
        "darling: tpidrro-emulation thread tid=775117 thread=0xF2AE06D0E000 tsd=0xF2AE06D0E0E0 "
        "dyld_sim:_os_unfair_lock_assert_owner=0 dyld_sim:_os_unfair_lock_assert_not_owner=0 libdyld:__tlv_get_addr=66"]
    # dev/20261029T170655Z-f2-nobase (build h15)
    NOBASE_ERR = "darling: tpidrro-emulation declined reason=no_tsd_base signal=11 code=1 pc=0x508015674 addr=0x810"

    def tls_err(self):
        return "\n".join(["darling: experimental host profile experimental-darwin23: kern.osrelease answers 23.0.0; "
                          "this is not a Darwin 23 kernel", self.prebound, ANNOUNCEMENT] + self.TLS_ERR_REST)

    def tls_record(self, out=None, err=None, live=(775116, 775117)):
        return {"exit": 0, "timed_out": False, "tls_marker": hello.parse_tls_marker([out or self.TLS_OUT], "n-tls2"),
                "emulation": hello.parse_emulation(err or self.tls_err()), "binding": self.binding,
                "stops": {"ready": {"tasks": [{"tid": t, "comm": "hello", "state": "S"} for t in live]}}}

    def observed(self, rec, maps=None, main_thread=0x200149E00):
        return hello.judge_tls(rec, self.maps if maps is None else maps, main_thread)

    def test_emulation_selection(self):
        self.assertEqual(hello.emulation_env("off"), {})
        self.assertEqual(hello.emulation_env(hello.EMULATION), {"__mldr_tpidrro_emulation": hello.EMULATION})
        self.assertEqual(hello.EMULATION, hello.LOCK["host_experimental"]["tpidrro_emulation"]["mode"])

    def test_launch_environment_names_the_runtime_root_twice(self):
        env = hello.base_env("/p", {"runtime_root": "/x/RuntimeRoot"}, None)
        self.assertEqual(env["DYLD_ROOT_PATH"], "/Volumes/SystemRoot/x/RuntimeRoot")
        self.assertEqual(env["IPHONE_SIMULATOR_ROOT"], env["DYLD_ROOT_PATH"])
        self.assertNotIn("IPHONE_SIMULATOR_ROOT",
                         hello.base_env("/p", {"runtime_root": "/x/RuntimeRoot"}, {"IPHONE_SIMULATOR_ROOT": None}))

    def test_measured_lines_parsed(self):
        e = hello.parse_emulation(self.tls_err())
        self.assertTrue(e["announced"])
        self.assertEqual(e["announced_prebound"], 3)
        self.assertEqual(len(e["hits"]), 4)
        hit = dict(e["hits"][3])
        hit.pop("pos")
        self.assertEqual(hit, {"site": "libdyld:__tlv_get_addr", "tid": 775117, "thread": 0xF2AE06D0E000,
                               "tsd": 0xF2AE06D0E0E0, "pc": 0x508015674, "addr": 0x810, "image": 0x508000000})
        s = e["summary"]
        self.assertEqual((s["status"], s["hits"], s["threads"], s["untracked"], s["declined"]), (0, 374, 2, 0, 0))
        self.assertEqual(s["sites"]["libdyld:__tlv_get_addr"], 132)
        self.assertAlmostEqual(s["emulate_seconds"], 0.001897104)
        self.assertEqual([(t["tid"], t["thread"], t["tsd"]) for t in e["threads"]],
                         [(775116, 0x200149E00, 0x200149EE0), (775117, 0xF2AE06D0E000, 0xF2AE06D0E0E0)])
        self.assertEqual(e["declined"], [])
        self.assertEqual([(i["name"], i["dev"], i["inode"], i["base"], i["vma"]) for i in e["prebound_images"]],
                         [("dyld_sim", [8, 1], 8655128, 0x500000000, [0x500000000, 0x500050000]),
                          ("libdyld.dylib", [8, 1], 8655137, 0x508000000, [0x508000000, 0x50802c000])])
        self.assertEqual([(x["site"], x["pc"]) for x in e["prebound_sites"]],
                         [(0, 0x500035410), (1, 0x50003543c), (2, 0x508015674)])
        self.assertEqual(e["not_prebound"], [])

    def test_declined_fault_parsed_without_summary(self):
        e = hello.parse_emulation(self.NOBASE_ERR)
        self.assertEqual([dict(d, pos=0) for d in e["declined"]],
                         [{"reason": "no_tsd_base", "signal": 11, "code": 1, "pc": 0x508015674, "addr": 0x810, "pos": 0}])
        self.assertEqual((e["summary"], e["summaries"], e["announced"], e["any_line"]), (None, 0, False, True))
        self.assertFalse(hello.parse_emulation("hello\n")["any_line"])
        self.assertEqual(hello.parse_emulation("darling: tpidrro-emulation not prebound image=dyld_sim reason=not_mapped\n"
                                               "darling: tpidrro-emulation not prebound: DYLD_ROOT_PATH is not set")
                         ["not_prebound"], [{"image": "dyld_sim", "reason": "not_mapped"},
                                            {"image": None, "reason": "DYLD_ROOT_PATH is not set"}])

    def test_tls_seed_is_the_fixtures(self):
        # the values fixtures/tls.c computed in the simulator process for nonce n-tls2
        self.assertEqual(hello.tls_seed("n-tls2", 1), 0x7830263696dd7e72)
        self.assertEqual(hello.tls_seed("n-tls2", 2), 0x7830253696dd7cbf)

    def test_measured_tls_run_accepted(self):
        checks = hello.judge_tls(self.tls_record())
        self.assertTrue(all(checks.values()), checks)
        checks = self.observed(self.tls_record())
        self.assertTrue(all(checks.values()), checks)
        self.assertIn("tlv_hit_threads_are_pthread_self", checks)

    def test_tls_failures_rejected(self):
        same = self.TLS_OUT.replace("worker_addr=0x525013690", "worker_addr=0x525013680")
        self.assertFalse(hello.judge_tls(self.tls_record(out=same))["distinct_addresses"])
        swapped = self.TLS_OUT.replace("main_value=0x7830263696dd7e72", "main_value=0x7830253696dd7cbf")
        self.assertFalse(hello.judge_tls(self.tls_record(out=swapped))["main_holds_own_value"])
        unstable = self.TLS_OUT.replace("worker_stable=1", "worker_stable=0")
        self.assertFalse(hello.judge_tls(self.tls_record(out=unstable))["stable_across_yields"])
        one_base = self.tls_err().replace("tsd=0xF2AE06D0E0E0", "tsd=0x200149EE0")
        self.assertFalse(hello.judge_tls(self.tls_record(err=one_base))["distinct_tsd_bases"])
        main_only = "\n".join(l for l in self.tls_err().splitlines() if "tid=775117" not in l)
        self.assertFalse(hello.judge_tls(self.tls_record(err=main_only))["tlv_emulated_on_both_threads"])
        self.assertFalse(hello.judge_tls(self.tls_record(out=self.TLS_OUT.replace("n-tls2", "n-other")))["marker_nonce"])

    def test_observed_tls_failures_rejected(self):
        self.assertFalse(self.observed(self.tls_record(live=(775116,)))["both_threads_live_at_capture"])
        elsewhere = self.tls_err().replace("tid=775117 thread=0xF2AE06D0E000 tsd=0xF2AE06D0E0E0 pc=0x508015674",
                                           "tid=775117 thread=0xF2AE06D0E000 tsd=0xF2AE06D0E0E0 pc=0x508015678")
        self.assertFalse(self.observed(self.tls_record(err=elsewhere))["tlv_hits_at_prebound_libdyld_site"])
        other_image = self.tls_err().replace("addr=0x810 image=0x508000000", "addr=0x810 image=0x509000000", 1)
        self.assertFalse(self.observed(self.tls_record(err=other_image))["tlv_hits_at_prebound_libdyld_site"])
        not_self = self.TLS_OUT.replace("worker_self=0xf2ae06d0e000", "worker_self=0xf2ae06d0f000")
        self.assertFalse(self.observed(self.tls_record(out=not_self))["tlv_hit_threads_are_pthread_self"])
        third = self.tls_err() + "\n" + HIT_TLV % {"tid": 775118, "thread": 0xE000, "tsd": 0xE0E0}
        self.assertFalse(self.observed(self.tls_record(err=third))["tlv_hits_on_exactly_the_two_threads"])
        not_own = self.tls_err().replace("thread=0xF2AE06D0E000 tsd=0xF2AE06D0E0E0", "thread=0xF2AE06D0E000 tsd=0xF2AE06D0E1E0")
        self.assertFalse(self.observed(self.tls_record(err=not_own))["tlv_hit_bases_are_own_tsd"])
        self.assertFalse(self.observed(self.tls_record(), main_thread=0x200149F00)["main_thread_is_host_dyld_main_thread"])
        self.assertFalse(self.observed(self.tls_record(), main_thread=None)["main_thread_is_host_dyld_main_thread"])
        rec = self.tls_record()
        rec["binding"] = dict(self.binding, images=[dict(self.binding["images"][0], uuid="0" * 32)])
        self.assertFalse(self.observed(rec)["libdyld_reported_at_prebound_base_with_pinned_uuid"])
        rec["binding"] = dict(self.binding, images=[dict(self.binding["images"][0], header=0x509000000)])
        self.assertFalse(self.observed(rec)["libdyld_reported_at_prebound_base_with_pinned_uuid"])


class Prebinding(RuntimeTree):
    """mldr's prebound lines against the pins, the receipt tree and the live maps."""

    def judge(self, text=None, maps=None, binding=None):
        e = hello.parse_emulation((self.prebound if text is None else text) + "\n" + ANNOUNCEMENT)
        return hello.judge_prebinding(e, self.runtime, maps, binding)

    def test_measured_prebinding_accepted(self):
        checks = self.judge()
        self.assertTrue(all(checks.values()), checks)
        checks = self.judge(maps=self.maps, binding=self.binding)
        self.assertTrue(all(checks.values()), checks)
        self.assertEqual(len(checks), 7)

    def test_refusals(self):
        lines = self.prebound.splitlines()
        self.assertFalse(self.judge("\n".join(lines[:3]))["prebound_every_pinned_image_once"])
        self.assertFalse(self.judge("\n".join(lines[:4]))["prebound_every_site_at_pinned_offset"])
        self.assertFalse(self.judge(self.prebound + "\ndarling: tpidrro-emulation not prebound image=x reason=y")
                         ["nothing_left_unbound"])
        self.assertFalse(self.judge(self.prebound.replace("pc=0x50003543c", "pc=0x500035440"))
                         ["prebound_every_site_at_pinned_offset"])
        copy = self.prebound.replace("path=" + self.paths["dyld_sim"], "path=/elsewhere/usr/lib/dyld_sim")
        self.assertFalse(self.judge(copy)["prebound_images_are_receipt_files"])
        other = self.prebound.replace("13e618780deeb4b3", "13e618780deeb4b4")
        self.assertFalse(self.judge(other)["prebound_images_are_receipt_files"])
        e = hello.parse_emulation(self.prebound + "\n" + ANNOUNCEMENT.replace("3 of them", "2 of them"))
        self.assertFalse(hello.judge_prebinding(e, self.runtime)["announced_every_site_prebound"])

    def test_maps_must_show_the_bound_mapping(self):
        for old, new in (("500000000-500050000 r-xp", "500000000-500040000 r-xp"),
                         ("500000000-500050000 r-xp 00000000 08:01 8655128", "500000000-500050000 rwxp 00000000 08:01 8655128"),
                         ("500000000-500050000 r-xp 00000000 08:01 8655128", "500000000-500050000 r-xp 00000000 08:02 8655128"),
                         ("508000000-50802c000 r-xp 00000000 08:01 8655137", "508000000-50802c000 r-xp 00000000 08:01 8655138")):
            self.assertFalse(self.judge(maps=self.maps.replace(old, new), binding=self.binding)
                             ["prebound_mappings_live_at_capture"], new)
        twice = self.maps + "600000000-600050000 r-xp 00000000 08:01 8655128 %s\n" % self.paths["dyld_sim"]
        self.assertFalse(self.judge(maps=twice, binding=self.binding)["prebound_mappings_live_at_capture"])
        changed = {"mapped_files": [dict(f, ok=False) for f in self.binding["mapped_files"]]}
        self.assertFalse(self.judge(maps=self.maps, binding=changed)["prebound_files_hashed_as_pinned_at_capture"])

    def test_hits_and_identities(self):
        e = hello.parse_emulation(self.prebound + "\n" + "\n".join(TpidrroEmulation.TLS_ERR_REST))
        self.assertTrue(hello.hits_at_prebound_sites(e))
        self.assertTrue(hello.identities_consistent(e))
        moved = hello.parse_emulation(self.prebound + "\n" + HIT_A.replace("pc=0x50003543C", "pc=0x500035440") % {"main": 1})
        self.assertFalse(hello.hits_at_prebound_sites(moved))
        self.assertFalse(hello.hits_at_prebound_sites(hello.parse_emulation(self.prebound)))
        two = hello.parse_emulation(HIT_TLV % {"tid": 5, "thread": 0x1000, "tsd": 0x10E0} + "\n"
                                    + HIT_TLV % {"tid": 5, "thread": 0x2000, "tsd": 0x20E0})
        self.assertFalse(hello.identities_consistent(two))
        shared = hello.parse_emulation(HIT_TLV % {"tid": 5, "thread": 0x1000, "tsd": 0x10E0} + "\n"
                                       + HIT_TLV % {"tid": 6, "thread": 0x1000, "tsd": 0x10E0})
        self.assertFalse(hello.identities_consistent(shared))
        foreign = hello.parse_emulation(HIT_TLV % {"tid": 5, "thread": 0x1000, "tsd": 0x30E0})
        self.assertFalse(hello.identities_consistent(foreign))


def dyld_bytes(symbols, text_vmaddr=0):
    """A thin arm64 Mach-O with __TEXT and LC_SYMTAB over symbols [(name, n_type, n_value)]."""
    strtab = b"\0"
    entries = b""
    for name, ntype, value in symbols:
        entries += struct.pack("<IBBHQ", len(strtab), ntype, 1, 0, value)
        strtab += name.encode() + b"\0"
    seg = struct.pack("<II16sQQQQiiII", 0x19, 72, b"__TEXT", text_vmaddr, 0x1000, 0, 0x1000, 5, 5, 0, 0)
    symoff = 32 + 72 + 24
    symtab = struct.pack("<IIIIII", 0x2, 24, symoff, len(symbols), symoff + len(entries), len(strtab))
    header = struct.pack("<IIIIIIII", 0xFEEDFACF, 0x0100000C, 0, 7, 2, 72 + 24, 0, 0)
    return header + seg + symtab + entries + strtab


class HostDyldSymbol(unittest.TestCase):
    """The main thread's Darwin thread from host dyld's own symbol table and mapping."""

    def test_symbol_found_once_and_relocated_by_the_mapping(self):
        data = dyld_bytes([("__main_thread", 0x0e, 0x149e00), ("_other", 0x0f, 0x10)])
        self.assertEqual(hello.macho_symbol(data, "__main_thread"), 0x149e00)
        self.assertEqual(hello.macho_text_vmaddr(data), 0)
        tmp = tempfile.mkdtemp(prefix="hello-dyld-")
        try:
            path = os.path.join(tmp, "dyld")
            with open(path, "wb") as f:
                f.write(data)
            build = {"artifacts": {hello.HOST_FILES["usr/lib/dyld"]: {"path": path}}}
            maps = "200000000-20013c000 r-xp 00000000 08:01 4552431 /p/usr/lib/dyld\n" \
                   "20013c000-200144000 r--p 0013c000 08:01 4552431 /p/usr/lib/dyld\n"
            self.assertEqual(hello.host_dyld_main_thread(build, maps, "/p"), 0x200149e00)
            self.assertIsNone(hello.host_dyld_main_thread(build, maps, "/q"))
        finally:
            shutil.rmtree(tmp)

    def test_debug_duplicate_and_undefined_entries_do_not_count(self):
        self.assertIsNone(hello.macho_symbol(dyld_bytes([("__main_thread", 0x0e, 1), ("__main_thread", 0x0e, 2)]),
                                             "__main_thread"))
        self.assertEqual(hello.macho_symbol(dyld_bytes([("__main_thread", 0x24, 1), ("__main_thread", 0x0e, 2)]),
                                            "__main_thread"), 2)
        self.assertIsNone(hello.macho_symbol(dyld_bytes([("__main_thread", 0x01, 1)]), "__main_thread"))


class FaultControls(RuntimeTree):
    """fixtures/fault.c's modes as build h15 ran them (dev/20261029T1706*Z-f2-<mode>)."""

    MAIN = {"null": 775215, "ownsite": 775242, "otherbase": 775381, "bogusbase": 775325, "anonsite": 775409,
            "filecopy": 775436, "wprotect": 775517}
    WORKER = {"otherbase": (775382, 0xFA03C7E2E000), "bogusbase": (775326, 0xE957FB28E000)}
    SETUP = {"otherbase": "tid=775382 base=0x200149ee0", "bogusbase": "tid=775326 base=0x10000b000",
             "anonsite": "tid=775409 base=0xff88fd204000", "filecopy": "tid=775436 base=0xe18826444000",
             "wprotect": "tid=775517 page=0x508015000"}
    DECLINED = {"null": "no_pinned_site signal=11 code=1 pc=0x100003340 addr=0x18",
                "ownsite": "image_not_prebound signal=11 code=1 pc=0x100003780 addr=0x18",
                "otherbase": "tsd_not_established signal=11 code=1 pc=0x508015674 addr=0x810",
                "bogusbase": "tsd_not_established signal=11 code=1 pc=0x508015674 addr=0x810",
                "anonsite": "image_not_prebound signal=11 code=1 pc=0xFF88FD239410 addr=0x18",
                "filecopy": "image_not_prebound signal=11 code=1 pc=0xE18826479410 addr=0x18",
                "wprotect": "mapping_changed signal=11 code=1 pc=0x508015674 addr=0x810"}
    REASON = {mode: reason for mode, reason, _ in hello.FAULT_CONTROLS}

    def record(self, mode, declined=None, setup=None, hits=None, exit=-11):
        main = self.MAIN[mode]
        lines = [self.prebound, ANNOUNCEMENT, HIT_A % {"main": main}, HIT_B % {"main": main}]
        lines += hits if hits is not None else [HIT_TLV % {"tid": main, "thread": 0x200149E00, "tsd": 0x200149EE0}] + (
            [HIT_TLV % {"tid": self.WORKER[mode][0], "thread": self.WORKER[mode][1], "tsd": self.WORKER[mode][1] + 0xE0}]
            if mode in self.WORKER else [])
        lines.append("darling: tpidrro-emulation declined reason=" + (declined or self.DECLINED[mode]))
        out = [] if mode not in self.SETUP else [
            "arm-hello-fault-setup nonce=n-%s mode=%s %s" % (mode, mode, setup or self.SETUP[mode])]
        rec = {"exit": exit, "timed_out": False, "stdout_lines": out, "pid": main, "nonce": "n-" + mode,
               "emulation": hello.parse_emulation("\n".join(lines))}
        if mode == "filecopy":
            rec["file_copy"] = {"sha256": hello.LOCK["host_experimental"]["tpidrro_emulation"]["images"]["dyld_sim"]["sha256"]}
        return rec

    def judge(self, mode, **kw):
        return hello.judge_fault(self.record(mode, **kw), mode, self.REASON[mode], self.runtime)

    def test_measured_controls_accepted(self):
        for mode in self.MAIN:
            checks = self.judge(mode)
            self.assertTrue(all(checks.values()), (mode, checks))

    def test_every_mode_has_a_reason_and_an_argument(self):
        self.assertEqual([m for m, _, _ in hello.FAULT_CONTROLS],
                         ["null", "ownsite", "nobase", "badbase", "bogusbase", "forgedbase", "otherbase", "anonsite",
                          "filecopy", "remap", "writable", "wprotect", "reuse"])
        self.assertEqual(hello.fault_argument("dyld_sim"), "0x35408")
        self.assertEqual(hello.fault_argument("libdyld"), "0x15674")
        reasons = hello.LOCK["host_experimental"]["tpidrro_emulation"]["decline_reasons"]
        self.assertTrue(all(r in reasons for _, r, _ in hello.FAULT_CONTROLS))

    def test_mutations_rejected(self):
        self.assertFalse(self.judge("otherbase", declined=self.DECLINED["bogusbase"].replace("tsd_not_established",
                                                                                            "bad_tsd_base"))
                         ["declined_once_for_tsd_not_established"])
        self.assertFalse(self.judge("otherbase", setup="tid=775382 base=0x10000b000")["base_as_the_mode_sets_it"])
        self.assertFalse(self.judge("bogusbase", setup="tid=775326 base=0x200149ee0")["base_as_the_mode_sets_it"])
        self.assertFalse(self.judge("otherbase", setup="tid=775381 base=0x200149ee0")["worker_hit_its_own_base_first"])
        self.assertFalse(self.judge("otherbase", hits=[HIT_TLV % {"tid": 775381, "thread": 0x200149E00, "tsd": 0x200149EE0}])
                         ["positive_tlv_hits_before_the_decline"])
        self.assertFalse(self.judge("anonsite", setup="tid=775409 base=0xff88fd205000")["fault_at_the_copy_s_pinned_load"])
        self.assertFalse(self.judge("anonsite", declined="image_not_prebound signal=11 code=1 pc=0x500035410 addr=0x18")
                         ["fault_at_the_copy_s_pinned_load"])
        self.assertFalse(self.judge("wprotect", setup="tid=775517 page=0x508014000")["changed_the_bound_site_s_page"])
        self.assertFalse(self.judge("wprotect", declined="mapping_changed signal=11 code=1 pc=0x508015670 addr=0x810")
                         ["fault_at_bound_tlv_site"])
        self.assertFalse(self.judge("null", declined="no_pinned_site signal=11 code=1 pc=0x500035410 addr=0x18")
                         ["fault_at_0x18_off_every_bound_site"])
        self.assertFalse(hello.judge_fault(self.record("null", exit=1), "null", "no_pinned_site", self.runtime)
                         ["killed_by_sigsegv"])
        rec = self.record("filecopy")
        rec["file_copy"] = {"sha256": "0" * 64}
        self.assertFalse(hello.judge_fault(rec, "filecopy", "image_not_prebound", self.runtime)["file_copy_is_byte_identical"])
        rec = self.record("wprotect")
        late = rec["emulation"]
        late["declined"][0]["pos"] = 0
        self.assertFalse(hello.judge_fault(rec, "wprotect", "mapping_changed", self.runtime)
                         ["positive_tlv_hits_before_the_decline"])
        rec = self.record("ownsite")
        rec["stdout_lines"] = ["arm-hello-fault-setup nonce=n-ownsite mode=ownsite tid=1 base=0x1000"]
        self.assertFalse(hello.judge_fault(rec, "ownsite", "image_not_prebound", self.runtime)["setup_line"])


class NativeProbe(unittest.TestCase):
    """The harness's own list of the probe's checks decides, not the probe's."""

    def record(self, checks=None, **change):
        rec = {"compile": {"exit": 0, "warnings": 0}, "exit": 0, "timed_out": False,
               "checks": checks if checks is not None else [
                   {"name": n, "want": w, "got": w, "ok": True, "detail": ""} for n, w in hello.PROBE_CHECKS],
               "limits": [{"name": n, "observed": o, "detail": ""} for n, o in hello.PROBE_LIMITS],
               "summary": {"checks": len(hello.PROBE_CHECKS), "failures": 0},
               "runtime_files_after": {k: v["sha256"] for k, v in
                                       hello.LOCK["host_experimental"]["tpidrro_emulation"]["images"].items()},
               "sources": {k: {"sha256": v} for k, v in
                           hello.LOCK["host_experimental"]["tpidrro_emulation"]["patched_sources"].items()}}
        rec.update(change)
        return rec

    def test_complete_run_accepted(self):
        checks = hello.judge_probe(self.record())
        self.assertTrue(all(checks.values()), checks)

    def test_positive_checks_before_their_refusals(self):
        names = [n for n, _ in hello.PROBE_CHECKS]
        self.assertLess(names.index("prebind_genuine_mapped_once"), names.index("prebind_nothing_mapped"))
        self.assertLess(names.index("emulated_tlv_second_thread"), names.index("anonymous_rw_image_copy"))
        for counterexample in ("anonymous_rw_image_copy", "unrelated_base_nonzero_self_slot", "si_code_accerr",
                               "fault_address_not_computed", "other_live_thread_base"):
            self.assertIn(counterexample, names)
        # every lifecycle case binds and emulates with the genuine mapping before it changes anything
        positive = ("3", "1", "emulated", "same")
        for case in {n.split(".")[0] for n in names if "." in n}:
            own = [(n.split(".", 1)[1], w) for n, w in hello.PROBE_CHECKS if n.startswith(case + ".")]
            self.assertEqual(own[0], ("prebind", "3"), case)
            first_refusal = next((i for i, (_, w) in enumerate(own) if w not in positive), len(own))
            self.assertIn("emulated", [w for _, w in own[:first_refusal]], case)

    def test_whole_mapping_counterexample_now_refused(self):
        # the Standards review at 070a24d: lookup 1, whole mapping gone -3, genuine file mapped back 1
        want = dict(hello.PROBE_CHECKS)
        case = "whole_mapping_seen_by_lookup."
        self.assertEqual([want[case + n] for n in ("genuine_site_at", "unmapped_site_at", "remapped_maps_line",
                                                   "remapped_site_at", "remapped_tlv")],
                         ["1", "-3", "same", "-5", "binding_revoked"])
        self.assertEqual(want["whole_mapping_seen_by_fault.remapped_tlv"], "binding_revoked")
        self.assertEqual(want["revoked_for_every_thread.thread_b_remapped_tlv"], "binding_revoked")

    def test_limit_recorded_as_observed_not_as_refusal(self):
        self.assertEqual(hello.PROBE_LIMITS, [("identical_remap_between_lookups.remapped_site_at", "1"),
                                              ("identical_remap_between_lookups.remapped_tlv", "emulated")])
        self.assertNotIn("identical_remap_between_lookups.remapped_tlv", dict(hello.PROBE_CHECKS))
        refused = [{"name": n, "observed": "binding_revoked" if n.endswith("tlv") else "-5", "detail": ""}
                   for n, _ in hello.PROBE_LIMITS]
        self.assertFalse(hello.judge_probe(self.record(limits=refused))["limits_observed_as_documented"])
        self.assertFalse(hello.judge_probe(self.record(limits=[]))["limits_observed_as_documented"])

    def test_missing_reordered_weakened_or_failed_checks_rejected(self):
        full = self.record()["checks"]
        self.assertFalse(hello.judge_probe(self.record(checks=full[:-1]))["every_expected_check_in_order"])
        swapped = [full[1], full[0]] + full[2:]
        self.assertFalse(hello.judge_probe(self.record(checks=swapped))["every_expected_check_in_order"])
        weakened = [dict(c, want="image_not_prebound", got="image_not_prebound") if c["name"] == "other_live_thread_base"
                    else c for c in full]
        self.assertFalse(hello.judge_probe(self.record(checks=weakened))["every_check_wants_what_this_harness_expects"])
        failed = [dict(c, ok=False) if c["name"] == "forked_child" else c for c in full]
        self.assertFalse(hello.judge_probe(self.record(checks=failed))["every_check_held"])
        self.assertFalse(hello.judge_probe(self.record(summary={"checks": 3, "failures": 0}))["summary_counts_every_check"])
        self.assertFalse(hello.judge_probe(self.record(runtime_files_after={}))["runtime_files_unchanged_after"])
        self.assertFalse(hello.judge_probe(self.record(compile={"exit": 0, "warnings": 1}))["compiled_without_warnings"])
        other = {k: {"sha256": "0" * 64} for k in hello.LOCK["host_experimental"]["tpidrro_emulation"]["patched_sources"]}
        self.assertFalse(hello.judge_probe(self.record(sources=other))["compiled_the_patched_sources"])


class NativeProbeRun(unittest.TestCase):
    """native_probe itself, with the compiler and the probe replaced: what it launches and what it
    keeps from the probe's lines."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="hello-probe-")
        self.src = os.path.join(self.tmp, "src")
        for rel in (hello.PROBE_EMULATION, hello.PROBE_MLDR + "/tpidrro.c", hello.PROBE_MLDR + "/tpidrro.h",
                    hello.PROBE_MLDR + "/elfcalls.h"):
            self.write(os.path.join(self.src, rel), rel.encode())
        self.tree = os.path.join(self.tmp, "tree")
        for v in hello.LOCK["host_experimental"]["tpidrro_emulation"]["images"].values():
            self.write(os.path.join(self.tree, v["manifest_path"]), b"image")
        self.tool = self.write(os.path.join(self.tmp, "bin", "tool"), b"tool")
        self.launched = []

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def write(self, path, data):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as f:
            f.write(data)
        return path

    def compile(self, argv, log):
        with open(log, "xb") as f:
            f.write(b"$ cc\n")
        self.write(argv[argv.index("-o") + 1], b"probe")
        return 0

    def run_probe(self, argv, stdout=None, **_kw):
        self.launched.append(argv)
        if argv[1:] == ["--version"]:
            return subprocess.CompletedProcess(argv, 0, stdout=b"cc 1\n")
        lines = ["probe-check name=%s want=%s got=%s ok=1" % (n, w, w) for n, w in hello.PROBE_CHECKS]
        lines[3:3] = ["probe-limit name=%s observed=%s mapped back" % (n, o) for n, o in hello.PROBE_LIMITS]
        lines.append("probe-summary checks=%d failures=0" % len(hello.PROBE_CHECKS))
        stdout.write(("\n".join(lines) + "\n").encode())
        return subprocess.CompletedProcess(argv, 0)

    def test_launched_under_the_lab_limits_and_its_limit_lines_kept(self):
        # h16's first formal run stopped here: the limit lines' local name hid limits()
        with mock.patch.object(hello.shutil, "which", lambda name: self.tool), \
                mock.patch.object(hello, "run_logged", self.compile), \
                mock.patch.object(hello.subprocess, "run", self.run_probe):
            rec = hello.native_probe(os.path.join(self.tmp, "run"), {"source_dir": self.src},
                                     {"runtime_root": "/runtime-root", "tree": self.tree})
            launcher = hello.limits()
        out = os.path.join(self.tmp, "run", "p-native")
        self.assertEqual(rec["argv"], launcher + [os.path.join(out, "tpidrro-probe"), "/runtime-root", os.path.join(out, "work")])
        self.assertEqual(self.launched[-1], rec["argv"])
        self.assertEqual(rec["limits"], [{"name": n, "observed": o, "detail": "mapped back"} for n, o in hello.PROBE_LIMITS])
        # only the stand-in runtime files and sources differ from the lock
        judged = hello.judge_probe(rec)
        self.assertEqual([k for k in judged if not judged[k]], ["runtime_files_unchanged_after", "compiled_the_patched_sources"])


class UnemulatedFault(unittest.TestCase):
    """The stop without the emulation, against the pinned dyld_sim load."""

    GDB = "\n".join([
        "Program received signal SIGSEGV, Segmentation fault.",
        "0x000000050003543c in ?? ()",
        "pc             0x50003543c         0x50003543c",
        "x0             0x5                 5",
        "x8             0x0                 0",
        "process 1234",
        "Mapped address spaces:",
        "",
        "          Start Addr           End Addr       Size     Offset  Perms  objfile",
        "         0x500000000        0x500058000    0x58000        0x0  r-xp   %(lib)s",
        "$1 = 0x18"])

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="hello-unemulated-")
        self.rel = "R/usr/lib/dyld_sim"
        self.lib = os.path.join(self.tmp, self.rel)
        os.makedirs(os.path.dirname(self.lib))
        with open(self.lib, "wb") as f:
            f.write(b"\0" * 0x3543c + bytes.fromhex("081940b9") + b"\0" * 16)
        sha = hello.sha256_file(self.lib)
        self.runtime = {"tree": self.tmp, "manifest": {self.rel: {"sha256": sha}}}
        images = hello.LOCK["host_experimental"]["tpidrro_emulation"]["images"]
        self.saved = images["dyld_sim"]
        images["dyld_sim"] = dict(self.saved, manifest_path=self.rel, sha256=sha)

    def tearDown(self):
        hello.LOCK["host_experimental"]["tpidrro_emulation"]["images"]["dyld_sim"] = self.saved
        shutil.rmtree(self.tmp)

    def judge(self, **change):
        text = self.GDB % {"lib": self.lib}
        for old, new in change.items():
            text = text.replace(old, new)
        return hello.judge_unemulated(hello.parse_gdb_stop(text), self.runtime)

    def test_the_measured_fault_is_recognised(self):
        rec, checks = self.judge()
        self.assertTrue(all(checks.values()), checks)
        self.assertEqual((rec["file_offset"], rec["instruction"]), (0x3543c, "b9401908"))

    def test_other_registers_addresses_offsets_and_signals_are_not(self):
        self.assertFalse(self.judge(**{"x8             0x0                 0": "x8             0x8                 8"})[1]["base_register_zero"])
        self.assertFalse(self.judge(**{"$1 = 0x18": "$1 = 0x20"})[1]["fault_address"])
        self.assertFalse(self.judge(**{"$1 = 0x18": ""})[1]["fault_address"])
        self.assertFalse(self.judge(**{"pc             0x50003543c": "pc             0x500035440"})[1]["at_pinned_offset"])
        self.assertFalse(self.judge(**{"signal SIGSEGV": "signal SIGBUS"})[1]["sigsegv"])
        with open(self.lib, "r+b") as f:
            f.seek(0x10)
            f.write(b"\1")
        self.assertFalse(self.judge()[1]["in_pinned_image"])


class TailLines(unittest.TestCase):
    """the server-death tails read the prefix's log by folder fd below the prefix"""

    def setUp(self):
        base = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, base, True)
        self.prefix = os.path.join(base, "p")
        self.logs = os.path.join(self.prefix, "private/var/log")
        os.makedirs(self.logs)
        self.outside = os.path.join(base, "outside")
        os.makedirs(os.path.join(self.outside, "private/var/log"))
        with open(os.path.join(self.outside, "private/var/log/dserver.log"), "w") as f:
            f.write("outside\n")

    def tail(self):
        box = []
        t = threading.Thread(target=lambda: box.append(hello._tail_lines(self.prefix, "private/var/log/dserver.log")), daemon=True)
        t.start()
        t.join(10)
        self.assertTrue(box, "the tail waited")
        return box[0]

    def test_a_plain_log_gives_its_last_lines(self):
        with open(os.path.join(self.logs, "dserver.log"), "w") as f:
            f.write("".join("line %d\n" % i for i in range(100)))
        self.assertEqual(self.tail(), ["line %d" % i for i in range(60, 100)])

    def test_a_link_at_the_log_or_a_folder_above_it_is_not_read(self):
        for name in ("private/var/log/dserver.log", "private/var/log", "private"):
            with self.subTest(link=name):
                self.setUp()
                shutil.rmtree(os.path.join(self.prefix, "private"))
                os.makedirs(os.path.dirname(os.path.join(self.prefix, name)), exist_ok=True)
                os.symlink(os.path.join(self.outside, name), os.path.join(self.prefix, name))
                self.assertIsNone(self.tail())

    def test_a_fifo_or_a_hard_link_is_not_read(self):
        os.mkfifo(os.path.join(self.logs, "dserver.log"))
        self.assertIsNone(self.tail())
        os.unlink(os.path.join(self.logs, "dserver.log"))
        os.link(os.path.join(self.outside, "private/var/log/dserver.log"), os.path.join(self.logs, "dserver.log"))
        self.assertIsNone(self.tail())


if __name__ == "__main__":
    unittest.main()
