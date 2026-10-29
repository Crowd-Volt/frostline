#!/usr/bin/env python3
"""hello.py's checks on synthetic data: markers, maps, image binding, refusals. Nothing executes."""
import json
import os
import shutil
import struct
import sys
import tempfile
import unittest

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

    def test_removed_exports_are_neither_implemented_nor_fail_closed(self):
        abi = hello.LOCK["host_abi"]
        removed = {e["export"] for e in abi["removed"]}
        self.assertEqual(removed, {"_os_unfair_lock_lock", "_os_unfair_lock_unlock"})
        self.assertFalse(removed & {e.get("export") for e in abi["implemented"]})
        self.assertFalse({r.lstrip("_") for r in removed} & set(abi["fail_closed"]["names"]))


if __name__ == "__main__":
    unittest.main()
