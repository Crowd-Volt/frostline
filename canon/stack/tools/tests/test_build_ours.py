"""build_ours.py: our dylibs built from this tree with every input pinned by content (canon/stack/kit/ours.lock.json).

Run: python3 -m unittest canon/stack/tools/tests/test_build_ours.py
Offline: git sources are local repositories, downloads are local files. The real fetch and build need the network and the
builder's own SDK (BOOTSTRAP-public.md)."""

from __future__ import annotations

import gzip
import hashlib
import importlib.util
import io
import os
import re
import subprocess
import sys
import tarfile
import tempfile
import unittest
from collections.abc import Callable
from pathlib import Path
from types import ModuleType
from unittest import mock

REPO = Path(__file__).resolve().parents[4]
KIT = REPO / "canon/stack/kit"


def load(name: str, path: Path) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


BO = load("build_ours_t", KIT / "build_ours.py")


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sh(cwd: Path, *args: str) -> str:
    env = dict(
        BO.git_env(),
        GIT_AUTHOR_NAME="t",
        GIT_AUTHOR_EMAIL="t@example.com",
        GIT_COMMITTER_NAME="t",
        GIT_COMMITTER_EMAIL="t@example.com",
    )
    return subprocess.run(
        ["git", "-C", str(cwd), *args],
        check=True,
        capture_output=True,
        text=True,
        env=env,
    ).stdout.strip()


def upstream(top: Path, files: dict[str, bytes]) -> dict:
    """A local repository standing in for darlinghq/indium: its pin (git url, commit, tree)."""
    r = top / "up"
    r.mkdir()
    sh(r, "init", "-q")
    for rel, data in files.items():
        (r / rel).parent.mkdir(parents=True, exist_ok=True)
        (r / rel).write_bytes(data)
    sh(r, "add", "-A")
    sh(r, "commit", "-q", "-m", "base")
    sh(r, "config", "uploadpack.allowAnySHA1InWant", "true")
    return {
        "git": r.as_uri(),
        "commit": sh(r, "rev-parse", "HEAD"),
        "tree": sh(r, "rev-parse", "HEAD^{tree}"),
    }


def patch(rel: str, old: str, new: str) -> bytes:
    return (
        f"diff --git a/{rel} b/{rel}\n--- a/{rel}\n+++ b/{rel}\n@@ -1 +1 @@\n-{old}\n+{new}\n"
    ).encode()


class TheLock(unittest.TestCase):
    def test_it_names_every_built_file_of_the_derive_spec_and_nothing_else(
        self,
    ) -> None:
        lk = BO.lock()
        self.assertEqual(
            set(lk["dylibs"]) | {BO.lavapipe_lock()["output"]}, set(BO.pins())
        )

    def test_git_sources_are_pinned_by_commit_and_tree_and_downloads_by_sha256_and_size(
        self,
    ) -> None:
        lk = BO.lock()
        for pin in (
            lk["indium"],
            lk["toolchain"]["libtapi"],
            lk["toolchain"]["cctools"],
        ):
            self.assertRegex(pin["commit"], "^[0-9a-f]{40}$")
            self.assertRegex(pin["tree"], "^[0-9a-f]{40}$")
            self.assertTrue(pin["git"].startswith("https://"))
        for pin in (
            lk["toolchain"]["swift"],
            lk["toolchain"]["uuid_dev"],
            lk["headers"]["vulkan"],
            lk["headers"]["llvm"],
        ):
            self.assertRegex(pin["sha256"], "^[0-9a-f]{64}$")
            self.assertGreater(pin["bytes"], 0)
            self.assertTrue(pin["url"].startswith("https://"))

    def test_build_sh_checks_the_same_indium_commit(self) -> None:
        sh_text = (REPO / "runtime/indium-metal/build.sh").read_text()
        self.assertIn(f"read-tree {BO.lock()['indium']['commit']}", sh_text)

    def test_the_series_gives_the_pinned_elfcalls_header(self) -> None:
        got = BO.elfcalls(BO.lock()["headers"]["elfcalls"])
        self.assertEqual(
            BO.blob_id(got["bytes"]), BO.lock()["headers"]["elfcalls"]["blob"]
        )
        self.assertIn(b"struct elf_calls", got["bytes"])

    def test_every_guard_source_exists(self) -> None:
        for name, d in BO.lock()["dylibs"].items():
            if d["kind"] == "guard":
                for s in [d["source"], *d["extra"]]:
                    self.assertTrue((BO.GUARDS_SRC / s).is_file(), (name, s))


class TheBuildScriptsNameEveryInput(unittest.TestCase):
    def test_build_sh_and_build_guard_sh_have_no_lab_or_home_default(self) -> None:
        for p in (
            REPO / "runtime/indium-metal/build.sh",
            REPO / "runtime/ui-runtime-inputs/guards/build_guard.sh",
        ):
            text = p.read_text()
            for word in (
                "/run/ios-linux-lab",
                "/home/",
                "native-build",
                "FROSTLINE_NATIVE_BUILD",
                "lab3-c46",
            ):
                self.assertNotIn(word, text, p.name)

    def test_the_sdk_is_named_once_and_the_headers_name_the_one_that_was_used(
        self,
    ) -> None:
        """ours.lock.json has the version; no script writes one of its own into a library, and the iOS of the runtime is
        another thing"""
        want = BO.lock()["sdk"]["version"]
        self.assertEqual(BO.load_derive_inputs().sdk_link_version(), want)
        self.assertIn(f"iOS {want} simulator SDK", (REPO / "BUILDING.md").read_text())
        for p in (
            "runtime/indium-metal/build.sh",
            "runtime/ui-runtime-inputs/guards/build_guard.sh",
            "canon/stack/kit/build_xct_helper.sh",
        ):
            text = (REPO / p).read_text()
            self.assertIn('-platform_version ios-simulator 15.1 "$SDKV"', text, p)
            self.assertIn('"$SDK/SDKSettings.json")', text, p)

    def test_build_sh_refuses_with_an_input_unset(self) -> None:
        r = subprocess.run(
            ["bash", str(REPO / "runtime/indium-metal/build.sh")],
            capture_output=True,
            text=True,
            env={"PATH": os.environ["PATH"]},
        )
        self.assertEqual(r.returncode, 2)
        self.assertIn("set INDIUM", r.stderr)

    def test_build_guard_sh_refuses_with_a_tool_unset(self) -> None:
        r = subprocess.run(
            [
                "bash",
                str(REPO / "runtime/ui-runtime-inputs/guards/build_guard.sh"),
                "a.m",
                "/n",
                "o.dylib",
            ],
            capture_output=True,
            text=True,
            env={"PATH": os.environ["PATH"]},
        )
        self.assertEqual(r.returncode, 2)
        self.assertIn("set CLANG", r.stderr)


class ReadingOnce(unittest.TestCase):
    def setUp(self) -> None:
        self.top = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def test_a_symlink_a_fifo_and_a_folder_are_not_read_as_files(self) -> None:
        (self.top / "f").write_bytes(b"x")
        (self.top / "l").symlink_to(self.top / "f")
        os.mkfifo(self.top / "p")
        self.assertEqual(BO.read_regular(self.top / "f"), b"x")
        for n in ("l", "p", ""):
            with self.assertRaises(BO.Refused):
                BO.read_regular(self.top / n)

    def test_a_tree_with_a_symlink_or_fifo_is_refused(self) -> None:
        (self.top / "t/a").mkdir(parents=True)
        (self.top / "t/a/x").write_bytes(b"x")
        self.assertEqual(BO.read_tree(self.top / "t"), {"a/x": b"x"})
        (self.top / "t/a/l").symlink_to("x")
        with self.assertRaisesRegex(BO.Refused, "neither"):
            BO.read_tree(self.top / "t")

    def test_a_patch_folder_with_anything_but_patches_and_its_readme_is_refused(
        self,
    ) -> None:
        d = self.top / "p"
        d.mkdir()
        (d / "README.md").write_text("r")
        (d / "0002-b.patch").write_bytes(b"2")
        (d / "0001-a.patch").write_bytes(b"1")
        self.assertEqual(
            BO.series_patches(d), [("0001-a.patch", b"1"), ("0002-b.patch", b"2")]
        )
        (d / "0003-c.patch").symlink_to(d / "0001-a.patch")
        with self.assertRaises(BO.Refused):
            BO.series_patches(d)
        (d / "0003-c.patch").unlink()
        (d / "notes.txt").write_text("n")
        with self.assertRaisesRegex(BO.Refused, "not a patch"):
            BO.series_patches(d)

    def test_the_work_folder_has_no_default_and_is_never_in_the_repository(
        self,
    ) -> None:
        old = os.environ.pop("FROSTLINE_OURS_WORK", None)
        try:
            with self.assertRaisesRegex(BO.Refused, "no default"):
                BO.work_dir(None)
            with self.assertRaisesRegex(BO.Refused, "inside the repository"):
                BO.work_dir(str(REPO / "w"))
            self.assertEqual(
                BO.work_dir(str(self.top / "w")), (self.top / "w").resolve()
            )
            self.assertTrue((self.top / "w" / BO.WORK_MARK).is_file())
            for bad in (Path.home(), REPO.parent, Path("/")):
                with self.assertRaisesRegex(BO.Refused, "of its own"):
                    BO.work_dir(str(bad))
            full = self.top / "full"
            (full / "build").mkdir(parents=True)
            (full / "build/mine.txt").write_text("keep")
            with self.assertRaisesRegex(BO.Refused, "not empty"):
                BO.work_dir(str(full))
            self.assertEqual((full / "build/mine.txt").read_text(), "keep")
            with self.assertRaisesRegex(BO.Refused, "nothing deleted"):
                BO.fresh(full / "build")
            self.assertEqual((full / "build/mine.txt").read_text(), "keep")
        finally:
            if old is not None:
                os.environ["FROSTLINE_OURS_WORK"] = old


class WorkFolderLockAndPaths(unittest.TestCase):
    def setUp(self) -> None:
        self.top = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def test_a_second_run_on_the_same_work_folder_is_refused(self) -> None:
        w = BO.work_dir(str(self.top / "w"))
        fd = BO.hold_work(w)
        self.addCleanup(os.close, fd)
        r = subprocess.run(
            [
                sys.executable,
                "-I",
                "-c",
                "import fcntl, os, sys; fd = os.open(sys.argv[1], os.O_RDWR); "
                "fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)",
                str(w / ".lock"),
            ],
            capture_output=True,
        )
        self.assertNotEqual(r.returncode, 0, "the lock is held across processes")

    def test_write_tree_refuses_paths_that_leave_the_folder(self) -> None:
        (self.top / BO.WORK_MARK).touch()
        for bad in ("../x", "a/../../x", "/etc/x", "a//b", "./a", "a/.git/config", ""):
            with self.assertRaises(BO.Refused, msg=bad):
                BO.write_tree(self.top / "t", {bad: b"x"})
        self.assertFalse((self.top / "x").exists())
        BO.write_tree(self.top / "t", {"a/b.h": b"ok"})
        self.assertEqual((self.top / "t/a/b.h").read_bytes(), b"ok")

    def test_a_link_chain_is_resolved_not_read_as_text(self) -> None:
        links = {"a/L1": "..", "L2": "a/L1/.."}
        self.assertEqual(BO.resolve_inside("a/L1", links), "")
        self.assertIsNone(BO.resolve_inside("L2", links))
        self.assertEqual(BO.resolve_inside("x", {"x": "y/z", "y": "w"}), "w/z")
        self.assertIsNone(BO.resolve_inside("x", {"x": "x"}))
        self.assertIsNone(BO.resolve_inside("x", {"x": "/etc"}))


class TheIndiumFetch(unittest.TestCase):
    def setUp(self) -> None:
        self.top = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (
            self.top / BO.WORK_MARK
        ).touch()  # the temp folder stands in for a work folder: fresh() deletes only inside one
        self.pin = upstream(self.top, {"src/a.cpp": b"one\n", "include/b.h": b"two\n"})
        self.repo = self.top / "work/indium.git"

    def test_the_pinned_commit_and_tree_are_fetched_and_patches_applied_in_order(
        self,
    ) -> None:
        BO.git_fetch(self.pin, self.repo)
        patches = [
            ("0001-a.patch", patch("src/a.cpp", "one", "uno")),
            ("0002-b.patch", patch("src/a.cpp", "uno", "eins")),
        ]
        tree = BO.apply_patches(self.repo, self.pin["tree"], patches, "p")
        got = BO.materialize(self.repo, tree, self.top / "out")
        self.assertEqual((self.top / "out/src/a.cpp").read_bytes(), b"eins\n")
        self.assertEqual(got["include/b.h"], sha(b"two\n"))

    def test_a_patch_out_of_order_is_refused_naming_it(self) -> None:
        BO.git_fetch(self.pin, self.repo)
        patches = [
            ("0001-a.patch", patch("src/a.cpp", "uno", "eins")),
            ("0002-b.patch", patch("src/a.cpp", "one", "uno")),
        ]
        with self.assertRaisesRegex(BO.Refused, "p/0001-a.patch does not apply"):
            BO.apply_patches(self.repo, self.pin["tree"], patches, "p")

    def test_another_tree_or_commit_is_refused(self) -> None:
        for bad in ({"tree": "0" * 40}, {"commit": "f" * 40}):
            with self.assertRaises(BO.Refused):
                BO.git_fetch(dict(self.pin, **bad), self.repo)

    def test_the_users_git_config_and_replace_objects_are_not_read(self) -> None:
        home = self.top / "home"
        home.mkdir()
        (home / ".gitconfig").write_text(
            '[url "file:///nonexistent/"]\n\tinsteadOf = ' + self.pin["git"] + "\n"
        )
        old = os.environ.get("HOME")
        os.environ["HOME"] = str(home)
        try:
            BO.git_fetch(
                self.pin, self.repo
            )  # an insteadOf in the user's config would send the fetch elsewhere
        finally:
            if old is not None:
                os.environ["HOME"] = old
        env = BO.git_env()
        self.assertEqual(env["GIT_NO_REPLACE_OBJECTS"], "1")
        self.assertEqual(env["GIT_CONFIG_GLOBAL"], os.devnull)
        self.assertFalse(
            any(
                k.startswith("GIT_")
                and k
                not in (
                    "GIT_CONFIG_NOSYSTEM",
                    "GIT_CONFIG_GLOBAL",
                    "GIT_NO_REPLACE_OBJECTS",
                    "GIT_TERMINAL_PROMPT",
                )
                for k in env
            )
        )

    def test_a_symlink_in_the_source_tree_is_refused_unless_allowed_and_inside(
        self,
    ) -> None:
        up = Path(self.pin["git"].removeprefix("file://"))
        (up / "src/link").symlink_to("a.cpp")
        sh(up, "add", "-A")
        sh(up, "commit", "-q", "-m", "link")
        pin = dict(
            self.pin,
            commit=sh(up, "rev-parse", "HEAD"),
            tree=sh(up, "rev-parse", "HEAD^{tree}"),
        )
        BO.git_fetch(pin, self.repo)
        with self.assertRaisesRegex(BO.Refused, "symlink"):
            BO.materialize(self.repo, pin["tree"], self.top / "out")
        BO.materialize(self.repo, pin["tree"], self.top / "out", links=True)
        self.assertEqual(os.readlink(self.top / "out/src/link"), "a.cpp")
        (up / "src/escape").symlink_to("../../etc/passwd")
        sh(up, "add", "-A")
        sh(up, "commit", "-q", "-m", "escape")
        pin = dict(
            self.pin,
            commit=sh(up, "rev-parse", "HEAD"),
            tree=sh(up, "rev-parse", "HEAD^{tree}"),
        )
        BO.git_fetch(pin, self.repo)
        with self.assertRaisesRegex(BO.Refused, "symlink"):
            BO.materialize(self.repo, pin["tree"], self.top / "out2", links=True)


def deb(path: Path, entries: list[tarfile.TarInfo], data: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as t:
        for e in entries:
            t.addfile(e, io.BytesIO(data[e.name]) if e.isreg() else None)
    tar = buf.getvalue()

    def member(name: str, body: bytes) -> bytes:
        h = f"{name:<16}{0:<12}{0:<6}{0:<6}{100644:<8}{len(body):<10}`\n".encode()
        return h + body + (b"\n" if len(body) % 2 else b"")

    out = b"!<arch>\n" + member("debian-binary", b"2.0\n") + member("data.tar.gz", tar)
    path.write_bytes(out)
    return out


def reg(name: str, data: bytes) -> tarfile.TarInfo:
    i = tarfile.TarInfo(name)
    i.size = len(data)
    return i


class ThePinnedDownloads(unittest.TestCase):
    def setUp(self) -> None:
        self.top = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (self.top / BO.WORK_MARK).touch()

    def test_header_folders_are_taken_from_a_package_and_a_symlink_in_them_is_refused(
        self,
    ) -> None:
        data = {
            "./usr/include/v/a.h": b"A",
            "./usr/include/v/sub/b.h": b"B",
            "./usr/share/x": b"X",
        }
        raw = deb(self.top / "p.deb", [reg(n, d) for n, d in data.items()], data)
        self.assertEqual(
            BO.deb_tree(raw, {"usr/include/v/": "v/"}),
            {"v/a.h": b"A", "v/sub/b.h": b"B"},
        )
        link = tarfile.TarInfo("./usr/include/v/c.h")
        link.type, link.linkname = tarfile.SYMTYPE, "/etc/passwd"
        raw = deb(
            self.top / "q.deb", [reg(n, d) for n, d in data.items()] + [link], data
        )
        with self.assertRaisesRegex(BO.Refused, "not a regular file"):
            BO.deb_tree(raw, {"usr/include/v/": "v/"})
        with self.assertRaisesRegex(BO.Refused, "nothing under"):
            BO.deb_tree(raw, {"usr/include/none/": "n/"})

    def test_a_download_that_is_not_the_pinned_file_is_refused(self) -> None:
        f = self.top / "src/x.deb"
        f.parent.mkdir()
        f.write_bytes(b"the pinned bytes")
        pin = {"url": f.as_uri(), "sha256": sha(b"the pinned bytes"), "bytes": 16}
        work = self.top / "w"
        self.assertEqual(BO.read_pinned(pin, work), b"the pinned bytes")
        (work / "downloads/x.deb").write_bytes(
            b"other bytes, sam"
        )  # same size: the hash catches it
        with self.assertRaisesRegex(BO.Refused, "not the pinned file"):
            BO.read_pinned(pin, work)
        (work / "downloads/x.deb").unlink()
        f.write_bytes(b"changed upstream")
        with self.assertRaisesRegex(BO.Refused, "did not give the pinned file"):
            BO.read_pinned(pin, work)
        self.assertFalse((work / "downloads/x.deb").exists())

    def test_a_tar_is_extracted_from_the_bytes_it_hashes_and_left_out_on_a_mismatch(
        self,
    ) -> None:
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w") as t:
            t.addfile(reg("tc/bin/clang", b"clang"), io.BytesIO(b"clang"))
        raw = gzip.compress(buf.getvalue())
        f = self.top / "src/tc.tar.gz"
        f.parent.mkdir()
        f.write_bytes(raw)
        work = self.top / "w"
        (work / "t").mkdir(parents=True)
        pin = {"url": f.as_uri(), "sha256": sha(raw), "bytes": len(raw)}
        BO.unpack_pinned_tar(pin, work, work / "t/x")
        self.assertEqual((work / "t/x/tc/bin/clang").read_bytes(), b"clang")
        bad = dict(pin, sha256="0" * 64)
        with self.assertRaisesRegex(BO.Refused, "not the pinned file"):
            BO.unpack_pinned_tar(bad, work, work / "t/y")
        self.assertEqual(sorted(os.listdir(work / "t")), ["x"])


def elf(
    dynamic: list[tuple[int, int]] | None, ident: bytes = b"\x7fELF\x02\x01"
) -> bytes:
    """A minimal 64-bit little-endian ELF: a header, one program header (PT_DYNAMIC holding DYNAMIC, else PT_LOAD) and the
    dynamic entries, DT_NULL-terminated."""
    import struct

    body = b"".join(struct.pack("<qQ", t, v) for t, v in [*(dynamic or []), (0, 0)])
    hdr = bytearray(64)
    hdr[:6] = ident
    struct.pack_into("<Q", hdr, 0x20, 64)  # e_phoff
    struct.pack_into("<HH", hdr, 0x36, 56, 1)  # e_phentsize, e_phnum
    ph = struct.pack(
        "<IIQQQQQQ",
        2 if dynamic is not None else 1,
        0,
        120,
        0,
        0,
        len(body),
        len(body),
        8,
    )
    return bytes(hdr) + ph + body


class TheLavapipeRoute(unittest.TestCase):
    """lavapipe built against shared LLVM 19 (one LLVM per Metal app): Mesa's source, a sysroot of pinned packages, pinned tools"""

    def setUp(self) -> None:
        self.top = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (self.top / BO.WORK_MARK).touch()

    def test_every_input_is_pinned_and_lavapipe_links_llvm_19(self) -> None:
        self.assertNotIn(
            "lavapipe", BO.lock()
        )  # its own lock: a lavapipe pin never moves ours-sources.json
        lv = BO.lavapipe_lock()
        pins = BO.lavapipe_pins(lv)
        self.assertGreater(len(pins), 20)
        for pin in pins:
            self.assertRegex(pin["sha256"], "^[0-9a-f]{64}$")
            self.assertIsInstance(pin["bytes"], int)
            self.assertTrue(pin["url"].startswith("https://"), pin["url"])
        names = [p["url"].rsplit("/", 1)[1] for p in lv["sysroot"]]
        self.assertTrue(any(n.startswith("libllvm19_") for n in names), names)
        self.assertFalse([n for n in names if "llvm-20" in n or "libllvm20" in n])
        self.assertIn("-Dshared-llvm=enabled", lv["meson_options"])
        self.assertIn("-Dvulkan-drivers=swrast", lv["meson_options"])
        self.assertEqual(lv["output"], "libvulkan_lvp.so")

    def test_our_patch_keeps_the_surface_extensions_without_a_window_system(
        self,
    ) -> None:
        patches = BO.series_patches(REPO / BO.lavapipe_lock()["patches"])
        self.assertEqual(
            [n for n, _ in patches],
            [
                "0001-lavapipe-surface-extensions-with-headless-wsi.patch",
                "0002-gallivm-no-load-through-an-address-nobody-has.patch",
                "0003-llvmpipe-shaders-store-srgb-images.patch",
                "0004-gallivm-pack-colours-with-neon.patch",
                "0005-llvmpipe-resolve-copies-equal-samples.patch",
                "0006-llvmpipe-no-depth-read-for-a-test-that-always-passes.patch",
                "0007-gallivm-nearest-half-with-fcvtn.patch",
                "0008-llvmpipe-triangle-masks-with-neon.patch",
                "0009-gallivm-truncated-half-with-fcvtn.patch",
                "0010-gallivm-exp2-of-halves-in-vectors.patch",
                "0011-llvmpipe-colours-converted-once-for-all-samples.patch",
            ],
        )
        body = patches[0][1].decode()
        self.assertEqual(
            sorted(
                set(
                    line.split()[-1]
                    for line in body.splitlines()
                    if line.startswith("+++ ")
                )
            ),
            ["b/src/gallium/frontends/lavapipe/lvp_device.c"],
        )
        self.assertIn("+    defined(__linux__)", body)

    def test_the_loop_patch_touches_only_the_shader_builder_and_names_its_proof(
        self,
    ) -> None:
        name, data = BO.series_patches(REPO / BO.lavapipe_lock()["patches"])[1]
        body = data.decode()
        files = {
            line.split()[-1] for line in body.splitlines() if line.startswith("+++ ")
        }
        self.assertEqual(
            files, {"b/src/gallium/auxiliary/gallivm/lp_bld_nir_soa.c"}, name
        )
        self.assertIn(BO.DRIVER_TEST, body)

    def test_the_srgb_patch_names_its_proof_and_the_program_has_every_case(
        self,
    ) -> None:
        body = BO.series_patches(REPO / BO.lavapipe_lock()["patches"])[2][1].decode()
        self.assertEqual(
            sorted(
                line.split()[-1]
                for line in body.splitlines()
                if line.startswith("+++ ")
            ),
            [
                "b/src/gallium/auxiliary/gallivm/lp_bld_format_soa.c",
                "b/src/gallium/drivers/llvmpipe/lp_screen.c",
            ],
        )
        self.assertIn(BO.SRGB_TEST, body)
        here = REPO / BO.SRGB_TEST
        program = (here / "srgb_storage_test.c").read_text()
        self.assertEqual(
            sorted(re.findall(r'^#include "(\S+)\.h"', program, re.M)),
            sorted(made for made, _, _ in BO.SRGB_SHADERS),
        )
        self.assertEqual(
            {source for _, source, _ in BO.SRGB_SHADERS},
            {p.name for p in here.iterdir() if p.suffix != ".c"},
        )
        self.assertEqual(len(BO.SRGB_CASES), 8)
        for word in {
            w
            for case in BO.SRGB_CASES
            for w in (
                case.split()[0],
                case.split(" ", 1)[1].split(" by a ")[0],
                case.rsplit(" ", 1)[1],
            )
        }:
            self.assertIn(f'"{word}"', program)

    def test_the_patches_for_speed_name_their_proof_and_the_program_has_every_case(
        self,
    ) -> None:
        body = BO.series_patches(REPO / BO.lavapipe_lock()["patches"])[3][1].decode()
        self.assertIn(BO.COLOUR_TEST, body)
        here = REPO / BO.COLOUR_TEST
        program = (here / "colour_values_test.c").read_text()
        self.assertEqual(
            sorted(re.findall(r'^#include "(\S+)\.h"', program, re.M)),
            sorted(made for made, _, _ in BO.COLOUR_SHADERS),
        )
        self.assertEqual(
            {source for _, source, _ in BO.COLOUR_SHADERS},
            {p.name for p in here.iterdir() if p.suffix != ".c"},
        )
        names = re.findall(
            r'^\t(?:packed|blended|resolved|summed|say)\("([^"]+)"', program, re.M
        )
        # in the order in which they are printed: half_floats() stands above main() and runs last
        self.assertEqual(names[2:] + names[:2], BO.COLOUR_CASES)
        self.assertEqual(len(BO.COLOUR_CASES), 29)

    def test_a_driver_that_stores_srgb_wrong_is_refused(self) -> None:
        self.a_wrong_driver_is_refused(
            BO.prove_srgb, BO.SRGB_CASES, "does not store sRGB images"
        )

    def test_a_driver_that_gives_other_colours_is_refused(self) -> None:
        self.a_wrong_driver_is_refused(
            BO.prove_colours, BO.COLOUR_CASES, "gives other colours"
        )

    def a_wrong_driver_is_refused(
        self, prover: Callable[..., list[str]], cases: list[str], fault: str
    ) -> None:
        w, tc_bin = self.top / "w", self.top / "bin"
        right = "\n".join(f"{case}: right" for case in cases)

        def prove(program: str) -> list[str]:
            (self.top / "logs").mkdir(exist_ok=True)
            (self.top / "program").write_text("#!/bin/sh\n" + program + "\n")
            for path, body in (
                (w / "tools/usr/bin/glslangValidator", 'echo 1 > "$2"'),
                (tc_bin / "clang", f'cp {self.top}/program "$2"'),
            ):
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(
                    '#!/bin/sh\nwhile [ "$1" != -o ]; do shift; done\n' + body + "\n"
                )
                path.chmod(0o755)
            (self.top / "program").chmod(0o755)
            return prover(self.top, w, tc_bin, Path("/d.so"), {"PATH": "/usr/bin:/bin"})

        self.assertEqual(prove(f"echo '{right}'"), right.splitlines())
        for wrong in (
            f"echo '{right}'; exit 1",
            "true",
            f"echo '{right}' | head -7",
            f"echo '{right}' | sed '3s/right/wrong, 128 for 188/'",
            "kill -SEGV $$",
        ):
            with self.assertRaisesRegex(BO.Refused, fault):
                prove(wrong)
        with (
            mock.patch.object(BO, "DRIVER_SECONDS", 0.5),
            self.assertRaisesRegex(BO.Refused, "hangs"),
        ):
            prove("exec sleep 5")

    def test_every_case_and_shader_of_the_driver_test_is_used(self) -> None:
        here = REPO / BO.DRIVER_TEST
        program = (here / "loop_pointer_helper_test.c").read_text()
        cases = re.findall(r'^\t\{ "(\w+)", vert', program, re.M)
        self.assertEqual(list(BO.DRIVER_CASES), cases)
        self.assertGreaterEqual(len(cases), 15)
        for case in cases:  # the program's head says what each is, the README names it
            self.assertRegex(program, rf"(?m)^//   {case}  ")
            self.assertRegex(
                (REPO / "runtime/lavapipe/README.md").read_text(), rf"\b{case}\b"
            )
        headers = re.findall(r'^#include "(\S+)\.h"', program, re.M)
        self.assertEqual(
            sorted(f"{s}.{m}" if m else s for s, m in BO.DRIVER_SHADERS),
            sorted(headers),
        )
        self.assertEqual(
            {s for s, _ in BO.DRIVER_SHADERS},
            {p.name for p in here.iterdir() if p.suffix != ".c"},
        )

    def test_only_a_helper_s_derivatives_may_be_anything(self) -> None:
        self.assertEqual(
            {c for c, want in BO.DRIVER_CASES.items() if None in want},
            {"steps", "far", "before", "low", "endless", "again", "vertex"},
        )
        self.assertEqual(  # the derivative of the load beside the loop
            [c for c, want in BO.DRIVER_CASES.items() if want[2] is None], ["low"]
        )
        for case, want in BO.DRIVER_CASES.items():
            self.assertEqual(len(want), 4)
            self.assertIsNotNone(want[0], case)
            self.assertEqual(want[3], 0 if case in ("discarded", "gone") else 0.5)

    def driver_cases(self, wrong: str = "", at: str = "discarded") -> list[str]:
        """run_driver_cases with a program that prints what is right, and in case AT runs the shell words WRONG first"""
        program = self.top / "program"
        rows = "".join(
            f"{case}) p='{' '.join(str(9 if v is None else v) for v in (*want, 0, 0, 0, 0) * 2)}';;\n"
            for case, want in BO.DRIVER_CASES.items()
        )
        program.write_text(
            f'#!/bin/sh\ncase "$2" in\n{rows}esac\n[ "$2" != {at} ] || {{ {wrong or "true"}; }}\n'
            'echo "$1 $MESA_SHADER_CACHE_DISABLE ${LP_NUM_THREADS-unset}: $2: $p"\n'
        )
        program.chmod(0o755)
        return BO.run_driver_cases(program, Path("/d.so"), {"PATH": "/usr/bin:/bin"})

    def test_a_driver_that_dies_hangs_or_draws_nothing_is_refused(self) -> None:
        lines = self.driver_cases()
        self.assertEqual([line.split(": ")[1] for line in lines], list(BO.DRIVER_CASES))
        with self.assertRaisesRegex(BO.Refused, "no pixels for case discarded: ''"):
            self.driver_cases("exit 0")
        with self.assertRaisesRegex(BO.Refused, "no pixels for case discarded"):
            self.driver_cases('echo "x: steps: $p"; exit 0')  # another case's
        with self.assertRaisesRegex(BO.Refused, "no pixels for case discarded"):
            self.driver_cases('echo "x: discarded: $p" >&2; exit 0')
        with self.assertRaisesRegex(BO.Refused, "no pixels for case discarded"):
            self.driver_cases('p="${p% *}"')  # fifteen numbers
        with self.assertRaisesRegex(BO.Refused, "dies with signal 11.*discarded"):
            self.driver_cases("kill -SEGV $$")
        with self.assertRaisesRegex(BO.Refused, r"fails \(2\).*discarded: no mmap"):
            self.driver_cases("echo no mmap; exit 2")
        with (
            mock.patch.object(BO, "DRIVER_SECONDS", 0.5),
            self.assertRaisesRegex(BO.Refused, "hangs.*discarded"),
        ):
            self.driver_cases("exec sleep 5")

    def test_a_driver_that_draws_a_wrong_pixel_is_refused(self) -> None:
        for case, want in BO.DRIVER_CASES.items():
            right = [9 if v is None else v for v in (*want, 0, 0, 0, 0) * 2]
            for i in range(16):
                pixels = [v + 3 * (i == at) for at, v in enumerate(right)]
                words = "p='" + " ".join(map(str, pixels)) + "'"
                if i % 8 < 4 and want[i % 4] is None:
                    self.driver_cases(words, case)
                    continue
                with self.assertRaisesRegex(BO.Refused, f"case {case}, wrong"):
                    self.driver_cases(words, case)
        with self.assertRaisesRegex(BO.Refused, "case steps, wrong"):
            self.driver_cases("p='10 9 nan 0.5 0 0 0 0 10 9 7 0.5 0 0 0 0'", "steps")

    def test_the_driver_is_run_in_the_build_s_environment_only(self) -> None:
        with mock.patch.dict(os.environ, {"LP_NUM_THREADS": "0"}):
            lines = self.driver_cases()
        self.assertEqual({line.split(": ")[0] for line in lines}, {"/d.so true unset"})

    def test_the_driver_that_is_kept_is_drawn_with_and_recorded(self) -> None:
        source = (REPO / "canon/stack/kit/build_ours.py").read_text()
        build = source[
            source.index("def build_lavapipe(") : source.index("def lavapipe_only(")
        ]
        steps = [
            "search_path_tags(",
            "drawn = prove_driver(work, w, tc_bin, out, env)",
            "stored = prove_srgb(work, w, tc_bin, out, env)",
            "coloured = prove_colours(work, w, tc_bin, out, env)",
            '"drawn": drawn,',
            '"stored": stored,',
            '"coloured": coloured,',
            'stage="built"',
            "return out, ",
        ]
        self.assertEqual([build.count(s) for s in steps], [1] * len(steps))
        self.assertEqual(steps, sorted(steps, key=build.index))

    def test_the_libraries_the_driver_takes_from_the_host_have_to_be_there(
        self,
    ) -> None:
        pinned = {p["url"].rsplit("/", 1)[1] for p in BO.lavapipe_lock()["sysroot"]}
        self.assertEqual(
            [p for _, p in BO.DRIVER_HOST_LIBRARIES], ["libllvm19", "libdrm2"]
        )
        for _, package in BO.DRIVER_HOST_LIBRARIES:
            self.assertTrue([n for n in pinned if n.startswith(package + "_")], package)
        for missing, package in BO.DRIVER_HOST_LIBRARIES:

            def load(so: str, missing: str = missing) -> None:
                if so == missing:
                    raise OSError("no such file")

            with (
                mock.patch.object(BO.ctypes, "CDLL", side_effect=load),
                mock.patch.object(BO.sys, "version_info", (3, 12)),
                mock.patch.object(BO.shutil, "which", return_value="/bin/true"),
                self.assertRaisesRegex(BO.Refused, f"{missing}.*install {package}"),
            ):
                BO.lavapipe_host()

    def test_a_driver_test_that_cannot_be_built_is_refused(self) -> None:
        w, tc_bin = self.top / "w", self.top / "bin"
        glslang, clang = w / "tools/usr/bin/glslangValidator", tc_bin / "clang"

        def tool(path: Path, body: str) -> None:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("#!/bin/sh\n" + body + "\n")
            path.chmod(0o755)

        def prove() -> list[str]:
            (self.top / "logs").mkdir(exist_ok=True)
            return BO.prove_driver(
                self.top, w, tc_bin, Path("/d.so"), {"PATH": "/usr/bin:/bin"}
            )

        out = 'while [ "$1" != -o ]; do shift; done; '
        with self.assertRaisesRegex(BO.Refused, "cannot be checked.*glslangValidator"):
            prove()
        tool(glslang, 'all="$*"; ' + out + 'echo "$all" > "$2"')
        with self.assertRaisesRegex(BO.Refused, "cannot be checked.*bin/clang"):
            prove()
        tool(clang, "echo no such header; exit 1")
        with self.assertRaisesRegex(BO.Refused, "lavapipe-test"):
            prove()
        self.driver_cases()
        tool(clang, out + f'cp {self.top}/program "$2"')
        self.assertEqual(
            [line.split(": ")[1] for line in prove()], list(BO.DRIVER_CASES)
        )
        made = {h.name: h.read_text() for h in (w / "test").glob("*.h")}
        self.assertEqual(len(made), len(BO.DRIVER_SHADERS))
        for shader, macro in BO.DRIVER_SHADERS:
            words = made[f"{shader}.{macro}.h" if macro else f"{shader}.h"].split()
            self.assertEqual(
                [x for x in words if x.startswith("-D")],
                [f"-D{macro}"] if macro else [],
            )
            self.assertEqual(Path(words[-2]).name, shader)
        tool(glslang, "exit 1")
        with self.assertRaisesRegex(BO.Refused, "lavapipe-test-full.vert"):
            prove()

    def test_a_patch_that_does_not_apply_is_refused_naming_it(self) -> None:
        src = self.top / "src"
        src.mkdir()
        (src / "f.c").write_text("one\n")
        BO.apply_to(src, "good.patch", patch("f.c", "one", "two"))
        self.assertEqual((src / "f.c").read_text(), "two\n")
        with self.assertRaisesRegex(BO.Refused, "bad.patch does not apply"):
            BO.apply_to(src, "bad.patch", patch("f.c", "one", "three"))

    def test_sysroot_links_stay_inside_and_a_link_out_is_refused(self) -> None:
        lib = "./usr/lib/aarch64-linux-gnu/"
        data = {lib + "libz.so.1": b"Z"}
        link = tarfile.TarInfo(lib + "libz.so")
        link.type, link.linkname = (
            tarfile.SYMTYPE,
            "/usr/lib/aarch64-linux-gnu/libz.so.1",
        )
        raw = deb(self.top / "z.deb", [reg(lib + "libz.so.1", b"Z"), link], data)
        pin = {
            "url": (self.top / "z.deb").as_uri(),
            "sha256": sha(raw),
            "bytes": len(raw),
        }
        work, dest = self.top / "w", self.top / "w/sysroot"
        BO.unpack_debs([pin], work, dest)
        made = dest / "usr/lib/aarch64-linux-gnu/libz.so"
        self.assertEqual(os.readlink(made), "libz.so.1")
        self.assertEqual(made.read_bytes(), b"Z")
        self.assertEqual(
            os.readlink(dest / "lib"), "usr/lib"
        )  # merged /usr: libc.so names /lib/...
        out = tarfile.TarInfo(lib + "evil.so")
        out.type, out.linkname = tarfile.SYMTYPE, "../../../../../etc/passwd"
        raw = deb(self.top / "e.deb", [out], {})
        pin = {
            "url": (self.top / "e.deb").as_uri(),
            "sha256": sha(raw),
            "bytes": len(raw),
        }
        with self.assertRaisesRegex(BO.Refused, "e.deb"):
            BO.unpack_debs([pin], work, self.top / "w/sysroot2")

    def test_a_built_driver_with_a_search_path_is_refused(self) -> None:
        # SEC-3478 F1: libLLVM.so.19.1 and libdrm.so.2 come from the host's search path only
        needed = [(1, 1), (1, 9)]  # DT_NEEDED
        self.assertEqual(BO.search_path_tags(elf(needed)), [])
        self.assertEqual(BO.search_path_tags(elf([*needed, (29, 5)])), ["DT_RUNPATH"])
        self.assertEqual(
            BO.search_path_tags(elf([(15, 5), *needed, (29, 5)])),
            ["DT_RPATH", "DT_RUNPATH"],
        )
        self.assertEqual(
            BO.search_path_tags(elf(needed) + elf([(29, 5)])[64 + 56 :]), []
        )  # after DT_NULL: not read
        with self.assertRaisesRegex(BO.Refused, "no dynamic segment"):
            BO.search_path_tags(elf(None))
        with self.assertRaisesRegex(BO.Refused, "64-bit little-endian"):
            BO.search_path_tags(elf(needed, b"\x7fELF\x01\x01"))
        with self.assertRaisesRegex(BO.Refused, "truncated"):
            BO.search_path_tags(elf([*needed, (29, 5)])[:100])

    def test_the_work_path_is_quoted_for_the_shell_and_for_meson(self) -> None:
        # SEC-3478 F3: a path with a quote, $ or a backtick is data, not shell or Meson syntax
        root = self.top / "it's \"$(touch PWNED)` x"
        real = root / "usr/lib/llvm-19/bin/llvm-config"
        real.parent.mkdir(parents=True)
        real.write_text(
            '#!/bin/sh\necho "--libs $*" /s/usr/lib/llvm-19/lib/libLLVM-19.so -lm\n'
        )
        real.chmod(0o755)
        wrapper = self.top / "llvm-config"
        wrapper.write_text(BO.llvm_config_wrapper(root))
        wrapper.chmod(0o755)
        out = subprocess.run(
            [str(wrapper), "x"],
            capture_output=True,
            text=True,
            cwd=self.top,
            check=True,
        ).stdout
        self.assertEqual(
            out, "--libs x -L/s/usr/lib/llvm-19/lib -l:libLLVM-19.so -lm\n"
        )
        self.assertFalse((self.top / "PWNED").exists())
        import ast

        for v in (root, "back\\slash", "plain"):
            self.assertEqual(ast.literal_eval(BO.meson_str(v)), str(v))
        ini = BO.native_ini(Path("/t/bin"), root / "llvm-config", "/usr/bin/pkgconf")
        self.assertIn("llvm-config = " + BO.meson_str(root / "llvm-config") + "\n", ini)
        self.assertEqual(ini.splitlines()[:2], ["[binaries]", "c = '/t/bin/clang'"])

    def test_a_work_path_meson_would_split_is_refused(self) -> None:
        work = self.top / "a b"
        work.mkdir()
        (work / BO.WORK_MARK).touch()
        tc = self.top / "tc"
        tc.mkdir()
        for t in ("clang", "clang++", "ld.lld", "llvm-ar", "llvm-nm", "llvm-objcopy"):
            (tc / t).touch()
        with mock.patch.object(BO, "lavapipe_host", lambda: {}):
            with self.assertRaisesRegex(BO.Refused, "c_args, which split on spaces"):
                BO.build_lavapipe(work, tc)

    def test_another_python_than_the_wheels_is_refused(self) -> None:
        with mock.patch.object(BO.sys, "version_info", (3, 14, 0)):
            with self.assertRaisesRegex(BO.Refused, "CPython 3.12"):
                BO.lavapipe_host()


class TheToolchainRecord(unittest.TestCase):
    def test_a_changed_file_or_link_changes_the_digest(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root / "bin").mkdir()
            (root / "bin/ld").write_bytes(b"ld")
            (root / "bin/cc").symlink_to("ld")
            (root / "toolchain.json").write_text("{}")
            a = BO.toolchain_files(root)
            self.assertEqual(set(a), {"bin/ld", "bin/cc"})
            (root / "bin/cc").unlink()
            (root / "bin/cc").symlink_to("other")
            self.assertNotEqual(BO.digest(a), BO.digest(BO.toolchain_files(root)))


if __name__ == "__main__":
    unittest.main()
