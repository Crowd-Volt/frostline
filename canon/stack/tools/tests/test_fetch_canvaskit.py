"""kit/fetch_canvaskit.py: only the two pinned files reach CACHE/canvaskit, from a folder or from a release of ours."""

from __future__ import annotations

import hashlib
import importlib.util
import io
import json
import os
import signal
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest
import zipfile
from pathlib import Path
from types import ModuleType
from unittest import mock

KIT = Path(__file__).resolve().parents[2] / "kit"
RELEASE = ["--release-repo", "owner/app"]  # a neutral name: the fake gh reads none


def load() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "fetch_canvaskit_under_test", KIT / "fetch_canvaskit.py"
    )
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


JS, WASM = b"var CanvasKitInit;", b"\0asm\1\0\0\0"


class FetchCanvasKit(unittest.TestCase):
    def setUp(self) -> None:
        self.fc = load()
        vars(self.fc)["FILES"] = {
            "canvaskit.js": sha(JS),
            "canvaskit.wasm": sha(WASM),
        }  # the fakes' pin
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.cache = self.tmp / "cache"
        self.cache.mkdir()
        self.src = self.tmp / "src"
        self.src.mkdir()

    def files(self, folder: Path, wasm: bytes = WASM) -> Path:
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "canvaskit.js").write_bytes(JS)
        (folder / "canvaskit.wasm").write_bytes(wasm)
        return folder

    def test_the_two_pinned_files_are_kept_and_nothing_else(self) -> None:
        self.files(self.src)
        (self.src / "other.js").write_bytes(b"no")
        target = self.fc.take(self.cache, self.src)
        self.assertEqual(
            sorted(p.name for p in target.iterdir()), ["canvaskit.js", "canvaskit.wasm"]
        )
        self.assertEqual((target / "canvaskit.wasm").read_bytes(), WASM)
        self.assertEqual(self.fc.canvaskit_dir(self.cache), target)

    def test_a_changed_file_is_refused_and_the_old_copy_stays(self) -> None:
        self.fc.take(self.cache, self.files(self.src))
        self.files(self.src, WASM + b"x")
        with self.assertRaisesRegex(
            SystemExit, "canvaskit.wasm is not the pinned file"
        ):
            self.fc.take(self.cache, self.src)
        self.assertEqual(
            (self.cache / "canvaskit" / "canvaskit.wasm").read_bytes(), WASM
        )

    def test_a_link_or_a_missing_file_is_refused(self) -> None:
        (self.src / "canvaskit.js").write_bytes(JS)
        with self.assertRaisesRegex(SystemExit, "not a regular file"):
            self.fc.take(self.cache, self.src)
        (self.src / "canvaskit.wasm").symlink_to(
            self.files(self.tmp / "real") / "canvaskit.wasm"
        )
        with self.assertRaisesRegex(SystemExit, "not a regular file"):
            self.fc.take(self.cache, self.src)
        self.assertFalse((self.cache / "canvaskit").exists())

    def test_an_extra_file_in_the_cache_fails_the_check(self) -> None:
        target = self.fc.take(self.cache, self.files(self.src))
        (target / "planted.js").write_bytes(b"x")
        with self.assertRaisesRegex(SystemExit, "holds"):
            self.fc.canvaskit_dir(self.cache)

    def test_a_cache_that_holds_the_pin_is_kept_without_asking_a_release(self) -> None:
        self.fc.take(self.cache, self.files(self.src))
        with mock.patch.object(self.fc, "from_release") as release:
            self.assertEqual(self.fc.main([str(self.cache)]), 0)
        release.assert_not_called()

    def gh(self, releases: dict[str, Path], hang: str = "") -> None:
        """a fake gh on PATH: `release list` names RELEASES newest first, `release download TAG -D DIR -p NAME...` copies
        each named file of that release's folder; at HANG (list, sums or files) it answers nothing for 60 s"""
        bin_dir = self.tmp / "bin"
        bin_dir.mkdir(exist_ok=True)
        script = bin_dir / "gh"
        script.write_text(
            textwrap.dedent(f"""\
            #!/usr/bin/env python3
            import json, shutil, sys, time
            from pathlib import Path
            releases = {{k: Path(v) for k, v in {dict((k, str(v)) for k, v in releases.items())!r}.items()}}
            a = sys.argv[1:]
            stage = 'list' if a[:2] == ['release', 'list'] else 'sums' if a[-1] == 'SHA256SUMS' else 'files'
            if stage == {hang!r}:
                import subprocess
                child = subprocess.Popen(['sleep', '60'])
                Path({str(self.tmp / "gh-child")!r}).write_text(str(child.pid))
                time.sleep(60)
            if a[:2] == ['release', 'list']:
                print(json.dumps([{{'tagName': t}} for t in releases])); sys.exit(0)
            tag, out = a[2], Path(a[a.index('-D') + 1])
            out.mkdir(parents=True, exist_ok=True)
            for i, x in enumerate(a):
                if x == '-p':
                    src = releases[tag] / a[i + 1]
                    if not src.exists():
                        sys.exit(1)
                    shutil.copyfile(src, out / a[i + 1])
            """)
        )
        script.chmod(0o755)
        patch = mock.patch.dict(os.environ, {"PATH": f"{bin_dir}:{os.environ['PATH']}"})
        patch.start()
        self.addCleanup(patch.stop)

    def release(self, name: str, wasm: bytes, listed: bytes | None = None) -> Path:
        folder = self.files(self.tmp / "releases" / name, wasm)
        (folder / "SHA256SUMS").write_text(
            f"{sha(JS)}  canvaskit.js\n{sha(listed if listed is not None else wasm)}  canvaskit.wasm\n"
            f"{'0' * 64}  frostline-kit-{name}.tar\n"
        )
        return folder

    def test_a_missing_cache_comes_from_the_newest_release_that_lists_the_pin(
        self,
    ) -> None:
        old = self.release("r1", WASM)
        other = self.release(
            "r2", b"\0asm other"
        )  # a newer release with other bytes is passed over
        bare = self.files(self.tmp / "releases" / "r3")  # no SHA256SUMS at all
        self.gh({"r3": bare, "r2": other, "r1": old})
        self.assertEqual(self.fc.main([str(self.cache), *RELEASE]), 0)
        self.assertEqual(
            (self.cache / "canvaskit" / "canvaskit.wasm").read_bytes(), WASM
        )
        self.assertEqual(sorted(p.name for p in self.cache.iterdir()), ["canvaskit"])

    def test_a_gh_that_hangs_is_given_up_on_in_its_time(self) -> None:
        # SEC-3368 FU4: a hung gh held the canary's derive step until the tick's outer limit
        vars(self.fc)["GH_SECONDS"] = vars(self.fc)["GH_DOWNLOAD_SECONDS"] = 1
        for hang, seen in (
            ("list", "did not list"),
            ("sums", "did not fetch the SHA256SUMS"),
        ):
            with self.subTest(hang), tempfile.TemporaryDirectory() as scratch:
                self.gh({"r1": self.release("r1-" + hang, WASM)}, hang)
                out, t0 = io.StringIO(), time.monotonic()
                with mock.patch("sys.stdout", out):
                    self.assertIsNone(self.fc.from_release(scratch, "owner/app"))
                self.assertLess(time.monotonic() - t0, 20)
                self.assertIn(seen, out.getvalue())
                self.child_is_gone()
        self.gh({"r1": self.release("r1-files", WASM)}, "files")
        t0 = time.monotonic()
        with tempfile.TemporaryDirectory() as scratch:
            with self.assertRaisesRegex(SystemExit, "ran past the build's deadline"):
                self.fc.from_release(scratch, "owner/app")
        self.assertLess(time.monotonic() - t0, 20)
        self.child_is_gone()

    def child_is_gone(self) -> None:
        """SEC-3413 FU-3: what the hung gh started is stopped with it, not left running"""
        pid = int((self.tmp / "gh-child").read_text())
        end = time.monotonic() + 10
        while alive(pid) and time.monotonic() < end:
            time.sleep(0.05)
        self.assertFalse(alive(pid), "the hung gh's child still runs")
        (self.tmp / "gh-child").unlink()

    def test_a_release_whose_files_are_not_its_sums_is_refused(self) -> None:
        self.gh({"r1": self.release("r1", b"\0asm swapped", listed=WASM)})
        with self.assertRaisesRegex(
            SystemExit, "canvaskit.wasm is not the pinned file"
        ):
            self.fc.main([str(self.cache), *RELEASE])
        self.assertFalse((self.cache / "canvaskit").exists())

    def test_no_cache_and_no_release_names_the_two_other_routes(self) -> None:
        self.gh({"r1": self.release("r1", b"\0asm other")})
        with self.assertRaisesRegex(SystemExit, "--build SKIA.*--from DIR"):
            self.fc.main([str(self.cache), *RELEASE])

    def test_without_a_release_repo_no_release_is_asked(self) -> None:
        # the public tree names no repository: its kit builds take the build route
        self.gh({"r1": self.release("r1", WASM)})
        with mock.patch.object(self.fc, "from_release") as release:
            with self.assertRaisesRegex(SystemExit, "--build SKIA"):
                self.fc.main([str(self.cache)])
        release.assert_not_called()
        self.assertEqual(self.fc.main([str(self.cache), *RELEASE]), 0)

    def test_the_routes_go_cache_then_release_then_build(self) -> None:
        built = self.files(self.tmp / "built")
        calls: list[str] = []
        release = self.release("r1", WASM)
        self.gh({"r1": release})
        real = self.fc.from_release

        def from_release(scratch: str, repo: str) -> Path | None:
            calls.append("release")
            self.assertEqual(repo, RELEASE[1])
            return real(scratch, repo)

        def build(skia: Path) -> Path:
            calls.append("build")
            return built

        with (
            mock.patch.object(self.fc, "from_release", from_release),
            mock.patch.object(self.fc, "build", build),
        ):
            skia = ["--build-in", str(self.tmp / "trees"), *RELEASE]
            self.assertEqual(
                self.fc.main([str(self.cache), *skia]), 0
            )  # a release has them
            self.assertEqual(
                self.fc.main([str(self.cache), *skia]), 0
            )  # the cache has them now
            self.assertEqual(calls, ["release"])
            (release / "SHA256SUMS").write_text("")  # no release has them: built
            for f in (self.cache / "canvaskit").iterdir():
                f.unlink()
            self.assertEqual(self.fc.main([str(self.cache), *skia]), 0)
            self.assertEqual(calls, ["release", "release", "build"])
            self.files(built, WASM + b"x")  # a build that is not the pin is refused
            for f in (self.cache / "canvaskit").iterdir():
                f.unlink()
            with self.assertRaisesRegex(
                SystemExit, "canvaskit.wasm is not the pinned file"
            ):
                self.fc.main([str(self.cache), *skia])
            with self.assertRaisesRegex(
                SystemExit, "--build SKIA"
            ):  # no --build-in: no build
                self.fc.main([str(self.cache), *RELEASE])
        self.assertEqual(
            calls, ["release", "release", "build", "release", "build", "release"]
        )

    def test_a_build_in_a_folder_leaves_nothing_there(self) -> None:
        # SEC-3368 F4: the canary's Skia tree was kept in its home across pins
        trees, seen = self.tmp / "trees", []

        def build(skia: Path) -> Path:
            seen.append(skia)
            self.assertEqual(skia.parent.parent, trees)
            return self.files(skia / "out")

        with mock.patch.object(self.fc, "build", build):
            self.assertEqual(
                self.fc.main([str(self.cache), "--build-in", str(trees)]), 0
            )
        self.assertEqual(len(seen), 1)
        self.assertEqual(list(trees.iterdir()), [])
        self.assertEqual(
            (self.cache / "canvaskit" / "canvaskit.wasm").read_bytes(), WASM
        )

    def test_the_recipe_is_pinned(self) -> None:
        fc = load()
        self.assertRegex(fc.SKIA_COMMIT, "^[0-9a-f]{40}$")
        self.assertIn("no_font", fc.FLAGS)
        self.assertEqual(sorted(fc.FILES), ["canvaskit.js", "canvaskit.wasm"])


def zipped(name: str, data: bytes) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        z.writestr(name, data)
    return out.getvalue()


class Toolchain(unittest.TestCase):
    """SEC-3368 F1: gn, ninja, emscripten and node are fetched here, checked against their pins and put where Skia's
    scripts and emsdk look first; nothing they download unchecked is run."""

    def setUp(self) -> None:
        self.fc = load()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.skia = self.tmp / "skia"
        (self.skia / "bin").mkdir(parents=True)
        (self.skia / "third_party" / "externals" / "emsdk").mkdir(parents=True)
        self.name_tools(self.fc.NINJA, self.fc.EMSCRIPTEN)
        self.archives = {
            "gn": zipped("gn", b"#!/bin/sh\necho gn\n"),
            "ninja": zipped("ninja", b"#!/bin/sh\necho ninja\n"),
            "emscripten": b"emscripten archive",
            "node": b"node archive",
        }
        self.pins = {}
        for name, data in self.archives.items():
            path = (
                self.tmp
                / "served"
                / name
                / (
                    "wasm-binaries-arm64.tar.xz"
                    if name == "emscripten"
                    else "node-v1-linux-arm64.tar.xz"
                    if name == "node"
                    else name
                )
            )
            path.parent.mkdir(parents=True)
            path.write_bytes(data)
            self.pins[name] = (path.as_uri(), sha(data))

    def name_tools(
        self,
        ninja: str,
        emscripten: str,
        deps_extra: str = "",
        node: str = "",
        node_file: str = "",
        uses: str = "",
    ) -> None:
        """the checkout's DEPS (as Skia's) and emsdk's releases table name NINJA and, for EMSDK, EMSCRIPTEN; its manifest
        names NODE (or node) for the releases sdk, and for each machine our node file (or node_file for x86_64)"""
        node = node or self.fc.NODE
        tools = [
            {
                "id": "node",
                "version": node,
                "bitness": 64,
                "arch": arch,
                "linux_url": (
                    node_file
                    if node_file and machine == "x86_64"
                    else pins["node"][0].rsplit("/", 1)[1]
                ),
            }
            for machine, pins in self.fc.TOOLCHAIN.items()
            for arch in [{"x86_64": "x86_64", "aarch64": "arm64"}[machine]]
        ]
        sdks = [
            {
                "version": "releases-%releases-tag%",
                "bitness": 64,
                "os": "linux",
                "uses": [f"node-{uses or node}-64bit", "releases-%releases-tag%-64bit"],
            },
            {
                "version": "releases-%releases-tag%",
                "bitness": 64,
                "os": "macos",
                "uses": ["node-1.0.0-64bit"],
            },
        ]
        (
            self.skia / "third_party" / "externals" / "emsdk" / "emsdk_manifest.json"
        ).write_text(json.dumps({"tools": tools, "sdks": sdks}))
        (self.skia / "DEPS").write_text(
            f"vars = {{\n  'checkout_chromium': False,\n  'ninja_version': '{ninja}',\n{deps_extra}}}\n"
        )
        (
            self.skia
            / "third_party"
            / "externals"
            / "emsdk"
            / "emscripten-releases-tags.json"
        ).write_text(
            json.dumps(
                {
                    "aliases": {"latest": self.fc.EMSDK},
                    "releases": {self.fc.EMSDK: emscripten},
                }
            )
        )

    def test_a_download_past_the_builds_deadline_stops_and_leaves_nothing(self) -> None:
        # SEC-3413 FU-4: a slow server held the build past BUILD_SECONDS: each read had 300 s, the whole no end
        url, want = self.pins["node"]
        dest = self.tmp / "out" / "node.tar.xz"
        with self.assertRaisesRegex(SystemExit, "ran past the build's deadline"):
            self.fc.fetch_checked(url, want, dest, deadline=time.monotonic() - 1)
        self.assertFalse(dest.exists())
        self.assertEqual(list(dest.parent.iterdir()), [])
        self.assertEqual(
            self.fc.fetch_checked(url, want, dest, deadline=time.monotonic() + 60), dest
        )

    def test_a_tampered_archive_is_refused_and_nothing_is_left(self) -> None:
        url, want = self.pins["gn"]
        Path(url[len("file://") :]).write_bytes(b"swapped")
        with self.assertRaisesRegex(SystemExit, "is not the pinned one"):
            self.fc.put_gn(self.skia, self.pins)
        self.assertFalse((self.skia / "bin" / "gn").exists())
        self.assertEqual(list((self.skia / "out" / "toolchain").iterdir()), [])
        with self.assertRaisesRegex(SystemExit, "larger than"):
            self.fc.fetch_checked(*self.pins["node"], self.tmp / "n", most=4)
        self.assertEqual(sorted(p.name for p in self.tmp.iterdir()), ["served", "skia"])

    def test_the_checked_tools_are_where_skias_scripts_and_emsdk_look_first(
        self,
    ) -> None:
        self.fc.put_gn(self.skia, self.pins)
        self.fc.put_ninja_and_emsdk(self.skia, self.pins)
        gn = self.skia / "bin" / "gn"
        self.assertEqual(gn.read_bytes(), b"#!/bin/sh\necho gn\n")
        self.assertEqual(
            (self.skia / "third_party" / "gn" / "gn").read_bytes(), gn.read_bytes()
        )
        self.assertTrue(os.access(gn, os.X_OK))
        fetch_gn = [sys.executable, str(self.skia / "bin" / "fetch-gn")]
        self.assertEqual(
            subprocess.run(fetch_gn, cwd=self.tmp).returncode, 0
        )  # fetches nothing
        gn.write_bytes(b"other")
        self.assertIn(
            b"not the checked gn", subprocess.run(fetch_gn, capture_output=True).stderr
        )
        gn.write_bytes(
            b"#!/bin/sh\necho gn\n"
        )  # SEC-3413 FU-2: depot_tools' copy is checked too
        (self.skia / "third_party" / "gn" / "gn").write_bytes(b"other")
        self.assertIn(
            b"third_party/gn/gn is not the checked gn",
            subprocess.run(fetch_gn, capture_output=True).stderr,
        )
        ninja = self.skia / "third_party" / "ninja" / "ninja"
        self.assertEqual(ninja.read_bytes(), b"#!/bin/sh\necho ninja\n")
        fetch_ninja = [sys.executable, str(self.skia / "bin" / "fetch-ninja")]
        self.assertEqual(  # SEC-3368 FU1: fetches nothing, whatever DEPS names
            subprocess.run(fetch_ninja, cwd=self.tmp).returncode, 0
        )
        ninja.write_bytes(b"other")
        self.assertIn(
            b"not the checked ninja",
            subprocess.run(fetch_ninja, capture_output=True).stderr,
        )
        downloads = self.skia / "third_party" / "externals" / "emsdk" / "downloads"
        self.assertEqual(  # the names emsdk gives them: its release's prefix, then the URL's last part
            sorted(p.name for p in downloads.iterdir()),
            [
                self.fc.EMSCRIPTEN + "-wasm-binaries-arm64.tar.xz",
                "node-v1-linux-arm64.tar.xz",
            ],
        )

    def test_the_build_puts_them_in_place_before_the_scripts_that_would_fetch_them(
        self,
    ) -> None:
        steps: list[tuple[str, dict[str, str]]] = []

        def run(
            argv: list[object],
            cwd: Path | None = None,
            env: dict[str, str] | None = None,
            deadline: float | None = None,
            log: object = None,
        ) -> None:
            self.assertIsNotNone(deadline)
            steps.append(
                (
                    " ".join(map(str, argv[1:3]))
                    if "python" in str(argv[0])
                    else str(argv[0]),
                    env or {},
                )
            )

        with (
            mock.patch.object(self.fc, "run", run),
            mock.patch.object(self.fc, "machine", return_value="x86_64"),
            mock.patch.object(
                self.fc,
                "put_gn",
                lambda skia, pins, deadline: steps.append(
                    ("put_gn", {"deadline": deadline})
                ),
            ),
            mock.patch.object(
                self.fc,
                "put_ninja_and_emsdk",
                lambda skia, pins, deadline: steps.append(
                    ("put_rest", {"deadline": deadline})
                ),
            ),
            mock.patch.object(
                self.fc,
                "expect_our_pins",
                lambda skia, pins, real=self.fc.expect_our_pins: (
                    steps.append(("pins", {})),
                    real(skia, pins),
                ),
            ),
            mock.patch.object(
                self.fc,
                "expect_only_checked_downloads",
                lambda skia, pins: steps.append(("downloads", {})),
            ),
        ):
            self.fc.build(self.skia)
        names = [n for n, _ in steps]
        self.assertLess(names.index("put_gn"), names.index("tools/git-sync-deps"))
        emsdk = [i for i, n in enumerate(names) if "emsdk.py" in n]
        self.assertEqual(  # FU1: our pins checked after the deps came, before anything is put or fetched for them
            names.index("pins"), names.index("tools/git-sync-deps") + 1
        )
        self.assertEqual(
            names.index("downloads"), emsdk[0] + 1
        )  # after install, before activate
        self.assertTrue(
            all(dict(steps)[n]["deadline"] for n in ("put_gn", "put_rest"))
        )  # SEC-3413 FU-4
        self.assertLess(
            names.index("put_rest"),
            next(i for i, n in enumerate(names) if "emsdk.py" in n),
        )
        self.assertEqual(
            dict(steps)["tools/git-sync-deps"].get("GIT_SYNC_DEPS_SKIP_EMSDK"), "1"
        )
        self.assertTrue(
            all(
                e.get("EMSDK_KEEP_DOWNLOADS") == "1"
                for n, e in steps
                if "emsdk.py" in n
            )
        )
        self.assertEqual(names[-1], "./compile.sh")

    def build_steps(self, steps: list[str]) -> None:
        """the build with every step faked, each step it runs added to STEPS"""
        with (
            mock.patch.object(
                self.fc,
                "run",
                lambda argv, **kw: steps.append(" ".join(map(str, argv[:3]))),
            ),
            mock.patch.object(self.fc, "machine", return_value="x86_64"),
            mock.patch.object(
                self.fc, "put_gn", lambda skia, pins, deadline: steps.append("put_gn")
            ),
            mock.patch.object(
                self.fc,
                "put_ninja_and_emsdk",
                lambda skia, pins, deadline: steps.append("put_rest"),
            ),
            mock.patch.object(
                self.fc, "expect_only_checked_downloads", lambda skia, pins: None
            ),
        ):
            self.fc.build(self.skia)

    def test_a_checkout_that_names_other_tools_stops_the_build_before_they_could_run(
        self,
    ) -> None:
        # SEC-3368 FU1: on a pin bump that left NINJA or EMSCRIPTEN behind, Skia's fetch-ninja and emsdk would fetch theirs
        steps: list[str] = []
        self.build_steps(steps)
        self.assertTrue(steps[-1].startswith("./compile.sh"), steps)
        tags = (
            self.skia
            / "third_party"
            / "externals"
            / "emsdk"
            / "emscripten-releases-tags.json"
        )
        for ninja, emscripten, extra, seen in (
            ("version:2@1.13.0", self.fc.EMSCRIPTEN, "", "names ninja"),
            (self.fc.NINJA, "2" * 40, "", "names emscripten"),
            (
                self.fc.NINJA,
                self.fc.EMSCRIPTEN,
                "  'ninja_version': 'version:2@1.13.0',\n",
                "names ninja",
            ),
            (self.fc.NINJA, None, "", "names emscripten None"),
            # SEC-3413 FU-1: emsdk's node, by version and by this machine's file; or no manifest to read it from
            (self.fc.NINJA, self.fc.EMSCRIPTEN, "node:22.0.0", "installs node"),
            (
                self.fc.NINJA,
                self.fc.EMSCRIPTEN,
                "uses:22.0.0",
                "installs node",
            ),  # the sdk's, its tools still ours
            (
                self.fc.NINJA,
                self.fc.EMSCRIPTEN,
                "file:node-v20.18.0-linux-x64.tar.gz",
                "installs node",
            ),
            (
                self.fc.NINJA,
                self.fc.EMSCRIPTEN,
                "nomanifest",
                "no readable emsdk_manifest",
            ),
        ):
            with self.subTest(seen=seen, ninja=ninja, extra=extra):
                node = extra[5:] if extra.startswith("node:") else ""
                node_file = extra[5:] if extra.startswith("file:") else ""
                uses = extra[5:] if extra.startswith("uses:") else ""
                self.name_tools(
                    ninja,
                    emscripten or "",
                    "" if node or node_file or uses or extra == "nomanifest" else extra,
                    node,
                    node_file,
                    uses,
                )
                if extra == "nomanifest":
                    (
                        self.skia
                        / "third_party"
                        / "externals"
                        / "emsdk"
                        / "emsdk_manifest.json"
                    ).unlink()
                if emscripten is None:
                    tags.write_text(json.dumps({"releases": {}}))
                steps = []
                with self.assertRaisesRegex(SystemExit, seen):
                    self.build_steps(steps)
                self.assertEqual(
                    steps[-1], f"{sys.executable} tools/git-sync-deps", steps
                )  # nothing after the deps

    def test_skias_own_fetch_scripts_are_back_after_the_build_and_after_a_failed_one(
        self,
    ) -> None:
        # a later checkout of another commit must not be refused over our stubs, nor run them as Skia's
        git = ["git", "-C", str(self.skia), "-c", "user.name=t", "-c", "user.email=t@t"]
        subprocess.run([*git, "init", "-q"], check=True)
        for name in ("fetch-gn", "fetch-ninja"):
            (self.skia / "bin" / name).write_text("skia's own " + name)
        subprocess.run([*git, "add", "bin"], check=True)
        subprocess.run([*git, "commit", "-qm", "skia"], check=True)

        def put(skia: Path, pins: object, name: str) -> None:
            (skia / "bin" / name).write_text("ours")

        for fail in (False, True):
            with (
                self.subTest(fail=fail),
                (
                    mock.patch.object(
                        self.fc,
                        "put_gn",
                        lambda skia, pins, deadline: put(skia, pins, "fetch-gn"),
                    )
                ),
                (
                    mock.patch.object(
                        self.fc,
                        "put_ninja_and_emsdk",
                        lambda skia, pins, deadline: put(skia, pins, "fetch-ninja"),
                    )
                ),
                (
                    mock.patch.object(
                        self.fc,
                        "expect_only_checked_downloads",
                        lambda skia, pins: None,
                    )
                ),
                mock.patch.object(self.fc, "machine", return_value="x86_64"),
            ):

                def run(argv: list[object], fail: bool = fail, **kw: object) -> None:
                    if fail and str(argv[0]) == "./compile.sh":
                        raise SystemExit("compile.sh exited 1")

                with mock.patch.object(self.fc, "run", run):
                    if fail:
                        with self.assertRaisesRegex(SystemExit, "compile.sh"):
                            self.fc.build(self.skia)
                    else:
                        self.fc.build(self.skia)
                for name in ("fetch-gn", "fetch-ninja"):
                    self.assertEqual(
                        (self.skia / "bin" / name).read_text(), "skia's own " + name
                    )

    def test_after_emsdk_install_only_the_checked_archives_are_in_its_downloads(
        self,
    ) -> None:
        # SEC-3368 FU1: a file emsdk fetched itself (its release or file name moved) is unchecked: the build stops
        self.fc.put_ninja_and_emsdk(self.skia, self.pins)
        self.fc.expect_only_checked_downloads(self.skia, self.pins)
        downloads = self.skia / "third_party" / "externals" / "emsdk" / "downloads"
        node = next(downloads.glob("node-*"))
        for change in ("extra", "swapped", "link", "dotfile"):
            with self.subTest(change):
                if (
                    change == "dotfile"
                ):  # SEC-3413 FU-2: a listing that skips dotfiles would miss it
                    (downloads / ".node-v22.0.0-linux-arm64.tar.xz").write_bytes(
                        b"theirs"
                    )
                elif change == "extra":
                    (downloads / "node-v22.0.0-linux-arm64.tar.xz").write_bytes(
                        b"theirs"
                    )
                elif change == "swapped":
                    node.write_bytes(b"theirs")
                else:
                    node.unlink()
                    node.symlink_to(self.tmp / "served" / "node" / node.name)
                with self.assertRaisesRegex(SystemExit, "not only the checked"):
                    self.fc.expect_only_checked_downloads(self.skia, self.pins)
                for p in downloads.iterdir():
                    p.unlink()
                self.fc.put_ninja_and_emsdk(self.skia, self.pins)

    def test_every_machine_has_all_four_pinned(self) -> None:
        for arch, pins in self.fc.TOOLCHAIN.items():
            self.assertEqual(sorted(pins), ["emscripten", "gn", "ninja", "node"], arch)
            for url, want in pins.values():
                self.assertTrue(url.startswith("https://"), url)
                self.assertRegex(want, "^[0-9a-f]{64}$")


# What Skia's own scripts expect at each Skia commit we pinned, read from upstream: DEPS `ninja_version`,
# the `rev` in bin/fetch-gn, EMSDK_VERSION in bin/activate-emsdk, then at the emsdk commit DEPS names,
# emscripten-releases-tags.json `releases[emsdk]` and the node of emsdk_manifest.json's releases sdk. When our pins differ,
# fetch-ninja and emsdk download their own, unchecked, and the build runs them; so a new SKIA_COMMIT needs its row here,
# read from upstream (UpstreamPins checks the row there), and pins that equal it.
UPSTREAM = {
    "66108990f8f6edbfe9650d7023b5cf1154d71910": {
        "ninja": "version:2@1.12.1.chromium.4",
        "gn": "b2afae122eeb6ce09c52d63f67dc53fc517dbdc8",
        "emsdk": "4.0.7",
        "emsdk_commit": "c69d433d8509c5c64564c2f0d054bf102a5cf67e",
        "emscripten": "ef4e9cedeac3332e4738087567552063f4f250d3",
        "node": "20.18.0",
    },
}
NODE_FILES = {
    "x86_64": "node-v%s-linux-x64.tar.xz",
    "aarch64": "node-v%s-linux-arm64.tar.xz",
}


def tool_pins(fc: ModuleType) -> dict[str, str]:
    """our pins, as upstream names them"""
    return {
        "ninja": fc.NINJA,
        "gn": fc.GN.removeprefix("git_revision:"),
        "emsdk": fc.EMSDK,
        "emscripten": fc.EMSCRIPTEN,
        "node": fc.NODE,
    }


class PinsMatchSkia(unittest.TestCase):
    """SEC-3368 FU1: a Skia commit whose scripts expect another ninja, gn, emscripten or node than ours fails here, not on a
    runner that would run what they download unchecked."""

    def test_our_tool_pins_are_what_the_pinned_skia_commit_expects(self) -> None:
        fc = load()
        want = UPSTREAM.get(fc.SKIA_COMMIT)
        self.assertIsNotNone(
            want,
            f"SKIA_COMMIT {fc.SKIA_COMMIT} has no row in UPSTREAM: read what its DEPS, bin/fetch-gn, bin/activate-emsdk "
            "and emsdk expect, add the row, and pin those",
        )
        assert want is not None
        self.assertEqual(tool_pins(fc), {k: want[k] for k in tool_pins(fc)})
        for arch, pins in fc.TOOLCHAIN.items():
            url = pins["ninja"][0]
            self.assertTrue(url.endswith("/+/" + want["ninja"]), (arch, url))
            self.assertTrue(
                pins["gn"][0].endswith("/+/git_revision:" + want["gn"]), arch
            )
            self.assertIn(f"/{want['emscripten']}/", pins["emscripten"][0], arch)
            self.assertTrue(
                pins["node"][0].endswith("/" + NODE_FILES[arch] % want["node"]), arch
            )

    def test_a_skia_bump_without_its_row_or_with_other_tools_fails(self) -> None:
        fc = load()
        with mock.patch.object(fc, "SKIA_COMMIT", "0" * 40):
            with self.assertRaisesRegex(AssertionError, "has no row in UPSTREAM"):
                self.run_check(fc)
        for name, value in (
            ("NINJA", "version:2@1.13.0"),
            ("GN", "git_revision:" + "1" * 40),
            ("EMSDK", "4.0.8"),
            ("EMSCRIPTEN", "2" * 40),
            ("NODE", "22.0.0"),
        ):
            with self.subTest(name), mock.patch.object(fc, name, value):
                with self.assertRaises(AssertionError):
                    self.run_check(fc)

    def run_check(self, fc: ModuleType) -> None:
        with mock.patch(__name__ + ".load", return_value=fc):
            PinsMatchSkia(
                "test_our_tool_pins_are_what_the_pinned_skia_commit_expects"
            ).test_our_tool_pins_are_what_the_pinned_skia_commit_expects()


def upstream(url: str) -> bytes:
    """one file from googlesource, as its ?format=TEXT gives it (base64); three tries"""
    import base64
    import urllib.error
    import urllib.request

    for attempt in range(3):
        try:
            with urllib.request.urlopen(url + "?format=TEXT", timeout=20) as r:
                return base64.b64decode(r.read(4 << 20))
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            last = e
            time.sleep(2 * attempt)
    raise unittest.SkipTest(f"googlesource could not be reached: {last}")


class UpstreamPins(unittest.TestCase):
    """The UPSTREAM row of the pinned Skia commit is what upstream says (googlesource, read at the commits themselves)."""

    def test_the_row_of_the_pinned_skia_commit_is_upstreams(self) -> None:
        import re

        fc = load()
        row = UPSTREAM[fc.SKIA_COMMIT]
        skia = f"https://skia.googlesource.com/skia/+/{fc.SKIA_COMMIT}/"
        deps = upstream(skia + "DEPS").decode()
        self.assertEqual(
            re.findall(r"'ninja_version':\s*'([^']+)'", deps), [row["ninja"]]
        )
        self.assertEqual(
            re.findall(
                r'"third_party/externals/emsdk"\s*:\s*"[^"@]+@([0-9a-f]{40})"', deps
            ),
            [row["emsdk_commit"]],
        )
        self.assertEqual(
            re.findall(
                r"^\s*rev = '([0-9a-f]{40})'",
                upstream(skia + "bin/fetch-gn").decode(),
                re.M,
            ),
            [row["gn"]],
        )
        self.assertEqual(
            re.findall(
                r"^EMSDK_VERSION = '([^']+)'",
                upstream(skia + "bin/activate-emsdk").decode(),
                re.M,
            ),
            [row["emsdk"]],
        )
        emsdk = f"https://skia.googlesource.com/external/github.com/emscripten-core/emsdk.git/+/{row['emsdk_commit']}/"
        tags = json.loads(upstream(emsdk + "emscripten-releases-tags.json"))
        self.assertEqual(tags["releases"][row["emsdk"]], row["emscripten"])
        manifest = json.loads(upstream(emsdk + "emsdk_manifest.json"))
        [sdk] = [
            s
            for s in manifest["sdks"]
            if s["version"] == "releases-%releases-tag%"
            and s.get("bitness") == 64
            and s.get("os") == "linux"
        ]
        self.assertIn(f"node-{row['node']}-64bit", sdk["uses"])
        files = {
            t["linux_url"]
            for t in manifest["tools"]
            if t["id"] == "node"
            and t.get("version") == row["node"]
            and "linux_url" in t
        }
        self.assertLessEqual({NODE_FILES[a] % row["node"] for a in fc.TOOLCHAIN}, files)


def alive(pid: int) -> bool:
    try:
        with open(f"/proc/{pid}/stat") as f:
            return f.read().rsplit(")", 1)[1].split()[0] != "Z"
    except (
        FileNotFoundError,
        ProcessLookupError,
    ):  # gone before, or while, its stat was read
        return False


class Steps(unittest.TestCase):
    """SEC-3368 F2: each step runs in a process group of its own that ends with it: on its deadline, and when the process
    that started it dies."""

    def setUp(self) -> None:
        self.fc = load()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.pid = self.tmp / "pid"
        self.step = ["sh", "-c", f"sleep 300 & echo $! > {self.pid}; wait"]

    def gone(self, pid: int) -> bool:
        end = time.monotonic() + 10
        while alive(pid) and time.monotonic() < end:
            time.sleep(0.05)
        return not alive(pid)

    def started(self) -> int:
        end = time.monotonic() + 10
        while (
            not (self.pid.exists() and self.pid.read_text().strip())
            and time.monotonic() < end
        ):
            time.sleep(0.05)
        return int(self.pid.read_text())

    def test_a_step_past_its_deadline_is_stopped_with_all_it_started(self) -> None:
        with self.assertRaisesRegex(SystemExit, "deadline"):
            self.fc.run(self.step, deadline=time.monotonic() + 1)
        self.assertTrue(self.gone(self.started()))

    def test_a_step_that_fails_stops_the_build(self) -> None:
        with self.assertRaisesRegex(SystemExit, "exited 3"):
            self.fc.run(["sh", "-c", "exit 3"])

    def test_a_killed_starter_takes_its_steps_group_with_it(self) -> None:
        starter = subprocess.Popen(
            [
                sys.executable,
                "-B",
                "-c",
                textwrap.dedent(f"""\
            import importlib.util
            spec = importlib.util.spec_from_file_location("fc", {str(KIT / "fetch_canvaskit.py")!r})
            fc = importlib.util.module_from_spec(spec); spec.loader.exec_module(fc)
            fc.run({self.step!r})
            """),
            ]
        )
        try:
            sleeper = self.started()
            self.assertTrue(alive(sleeper))
            os.kill(
                starter.pid, signal.SIGKILL
            )  # the starter's own pid, as we started it
            starter.wait()
            self.assertTrue(self.gone(sleeper))
        finally:
            if starter.poll() is None:
                os.kill(starter.pid, signal.SIGKILL)
                starter.wait()

    def test_a_keeper_never_signals_a_group_it_does_not_lead(self) -> None:
        # a child of this process is in this process's group, never its leader
        r = subprocess.run(
            [
                sys.executable,
                "-B",
                str(KIT / "fetch_canvaskit.py"),
                "--keep-group",
                str(os.getpid()),
                "--",
                "true",
            ],
            capture_output=True,
            text=True,
        )
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("lead a process group", r.stderr)


if __name__ == "__main__":
    unittest.main()
