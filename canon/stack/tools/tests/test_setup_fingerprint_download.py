"""The download route of a kit with no manifest (the public kit carries no list of Apple's file hashes, so no APFS layout
either): the DMG is extracted by 7-Zip into a throwaway folder, the runtime's fingerprint is checked there, and only a match
is moved into place. Everything runs on a synthetic runtime and a stand-in 7-Zip: no Apple file is used.
Run: python3 -m unittest canon/stack/tools/tests/test_setup_fingerprint_download.py"""

import argparse
import contextlib
import json
import os
import plistlib
import shutil
import stat
import struct
import sys
import tempfile
import time
import unittest
from collections.abc import Callable, Generator
from pathlib import Path
from typing import Any
from unittest import mock

TOOLS = Path(__file__).resolve().parents[1]
REPO = TOOLS.parents[2]
sys.path.insert(0, str(TOOLS))
import frostline_fetch as F  # noqa: E402
import frostline_setup as S  # noqa: E402
import frostline_stream as FS  # noqa: E402

CPU = 0x0100000C
BUILD, VERSION = "99Z1", "99.1"
PREFIX = "Library/Runtimes/X.simruntime/Contents/Resources/RuntimeRoot"
BASE_LAYER = REPO / "runtime/ui-runtime-inputs/base_layer.py"
# 7-Zip's argv. Like 7-Zip on Linux, it writes an absolute link /X as <output folder>/X; it reports the patterns it was
# given and the folder it wrote into, so a test can tell where the bytes went before the check.
STAND_IN = """#!/usr/bin/python3 -I
import json, os, shutil, sys
out = next(a[2:] for a in sys.argv[1:] if a.startswith('-o'))
patterns = [a for a in sys.argv[1:] if not a.startswith('-') and a not in ('x',)][1:]
with open({seen!r}, 'a') as f:
    f.write(json.dumps({{'out': out, 'patterns': patterns}}) + '\\n')
if patterns != [{prefix!r} + '/*']:
    print('ERROR: no files to process', file=sys.stderr)
    sys.exit(2)
root = os.path.join(out, {prefix!r})
shutil.copytree({source!r}, root, symlinks=True)
for at, dirs, files in os.walk(root):
    for n in dirs + files:
        p = os.path.join(at, n)
        if os.path.islink(p) and os.readlink(p).startswith('/'):
            t = os.readlink(p)
            os.unlink(p)
            os.symlink(out + t, p)
{extra}
"""


def macho() -> bytes:
    return struct.pack("<II", 0xFEEDFACF, CPU) + os.urandom(64)


def runtime_tree(root: Path) -> None:
    """a tiny RuntimeRoot: SystemVersion, the four key binaries, a relative and an absolute link, an empty folder, an
    executable"""
    (root / "System/Library/CoreServices").mkdir(parents=True)
    (root / "System/Library/CoreServices/SystemVersion.plist").write_bytes(
        plistlib.dumps(
            {
                "ProductName": "iPhone OS",
                "ProductVersion": VERSION,
                "ProductBuildVersion": BUILD,
            }
        )
    )
    for rel in S.KEY_BINARIES:
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_bytes(macho())
    (root / "usr/lib/libz.dylib").write_bytes(macho())
    os.symlink("libz.dylib", root / "usr/lib/libz.1.dylib")
    os.symlink("/usr/lib/libz.dylib", root / "usr/lib/libz.abs.dylib")
    (root / "usr/share/empty").mkdir(parents=True)
    (root / "usr/bin").mkdir()
    (root / "usr/bin/tool").write_bytes(macho())
    (root / "usr/bin/tool").chmod(0o755)


OWN = {
    "directory": "System/Library/Caches/com.apple.dyld",
    "stem": "dyld_sim_shared_cache_arm64",
    "uuid": "5c" * 16,
}


def cache_header(uuid: str = OWN["uuid"], magic: bytes = b"dyld_v1   arm64\0") -> bytes:
    return (magic + bytes(0x48) + bytes.fromhex(uuid)).ljust(0x200, b"\0")


def only_in_its_cache(root: Path) -> None:
    """the tiny RuntimeRoot as iOS 27.2 has it: of the key binaries only the loader is a file, the libraries lie in one cache"""
    for rel in S.KEY_BINARIES:
        if rel != S.LOADER:
            (root / rel).unlink()
    (root / OWN["directory"]).mkdir(parents=True)
    (root / OWN["directory"] / OWN["stem"]).write_bytes(cache_header())


def row(pin: str | None) -> dict:
    """a download row of a kit with no manifest file (its descriptor names one; the kit does not carry it)"""
    return {
        "platform": "iOS",
        "version": VERSION,
        "build": BUILD,
        "arch": "arm64",
        "download": True,
        "mach_o_cpu": CPU,
        "volume_runtime_root": PREFIX,
        "manifest": "manifests/absent.manifest.jsonl.xz",
        "manifest_sha256": "f" * 64,
        "manifest_prefix": "Contents/Resources/RuntimeRoot/",
        "inventory_sha256": pin,
        "runtime_tools_sha256": None,
        "runtime_bytes": 0,
        "archive_bytes": 1,
        "dmg_bytes": 1,
    }


@contextlib.contextmanager
def pinned_base_layer(top: Path, pin: str) -> Generator[Path]:
    """base_layer.py beside a stand-in runtime_pins.py whose one runtime has fingerprint PIN"""
    d = top / "bl"
    d.mkdir()
    shutil.copy(BASE_LAYER, d / "base_layer.py")
    (d / "runtime_pins.py").write_text(
        f"MANIFESTS = {{{BUILD!r}: ({VERSION!r}, {'f' * 64!r})}}\n"
        f"INVENTORIES = {{{pin!r}: [{BUILD!r}, {VERSION!r}, {'f' * 64!r}]}}\nADDITIONS = {{}}\n"
        f'DEFAULT_BUILD = {BUILD!r}\ndef digest(table):\n    return "0" * 64\n'
    )
    yield d / "base_layer.py"


class Fixture:
    """a top folder with the synthetic runtime, its fingerprint, a work folder, a staging folder and a stand-in 7-Zip"""

    def __init__(
        self, top: Path, extra: str = "", change: Callable[[Path], None] | None = None
    ) -> None:
        self.top = top
        self.source = top / "source/RuntimeRoot"
        runtime_tree(self.source)
        if change:
            change(self.source)
        bl = S.base_layer_module(BASE_LAYER)[0]
        self.pin = bl.tree_inventory(self.source)[1]
        self.cache = top / "cache"
        self.seen = top / "seen.jsonl"
        self.sevenz = top / "bin/7zz"
        self.sevenz.parent.mkdir()
        self.sevenz.write_text(
            STAND_IN.format(
                seen=str(self.seen), prefix=PREFIX, source=str(self.source), extra=extra
            )
        )
        self.sevenz.chmod(0o755)
        self.dmg = top / "runtime.dmg"
        self.dmg.write_bytes(b"pinned image")

    def work(self, key: str = "key") -> S.Work:
        return S.Work(self.cache, key)

    def writes(self) -> list[dict[str, Any]]:
        return [json.loads(line) for line in self.seen.read_text().splitlines()]


def leftovers(work: S.Work) -> list[str]:
    """unchecked trees left anywhere in the cache (the box is made in runtimes/, beside staging)"""
    return sorted(p.name for p in work.dir.parents[1].rglob(".unverified-*"))


class TheFingerprintUnpack(unittest.TestCase):
    def setUp(self) -> None:
        self.top = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()

    def unpack(
        self, fx: Fixture, pin: str | None = None, **own: object
    ) -> tuple[dict, dict, dict, Path, S.Work]:
        work = fx.work()
        staging = fx.cache / "runtimes/.staging-key"
        staging.mkdir(parents=True, mode=0o700)
        with pinned_base_layer(self.top, fx.pin) as blp:
            rep, shas, meta = S.unpack_by_fingerprint(
                fx.sevenz,
                fx.dmg,
                row(pin or fx.pin) | own,
                work,
                staging,
                2,
                str(blp),
            )
        return rep, shas, meta, staging, work

    def test_a_genuine_download_is_checked_then_moved_into_place(self) -> None:
        fx = Fixture(self.top)
        rep, shas, meta, staging, work = self.unpack(fx)
        self.assertTrue(rep["ok"])
        self.assertEqual(rep["check"], "fingerprint")
        self.assertEqual(rep["inventory_sha256"], fx.pin)
        root = staging / "RuntimeRoot"
        self.assertEqual(
            (root / "System/Library/CoreServices/SystemVersion.plist").read_bytes(),
            (
                fx.source / "System/Library/CoreServices/SystemVersion.plist"
            ).read_bytes(),
        )
        self.assertEqual(
            os.readlink(root / "usr/lib/libz.abs.dylib"), "/usr/lib/libz.dylib"
        )
        self.assertEqual(meta["absolute_symlinks_unprefixed"], 1)
        self.assertEqual(set(shas), {r for r in shas if (root / r).is_file()})
        self.assertIn("usr/bin/tool", shas)
        self.assertEqual(leftovers(work), [])

    def test_a_runtime_whose_libraries_lie_only_in_its_cache_is_moved_into_place(
        self,
    ) -> None:
        """iOS 27.2: Foundation, UIKitCore and libSystem are no files there. Its genuine download was refused as "fingerprint A, pinned A"."""
        fx = Fixture(self.top, change=only_in_its_cache)
        with self.assertRaisesRegex(
            S.SetupError,
            "its fingerprint is the pinned one, but it is .* without System/Library/Frameworks/Foundation.framework/Foundation, ",
        ):
            self.unpack(fx)  # the same tree under a row that expects files
        shutil.rmtree(self.top / "bl")
        rep, _shas, _meta, staging, work = self.unpack(fx, own_cache=OWN)
        self.assertTrue(rep["ok"])
        self.assertEqual(rep["own_cache_uuid"], OWN["uuid"])
        self.assertTrue(
            (staging / "RuntimeRoot" / OWN["directory"] / OWN["stem"]).is_file()
        )
        self.assertEqual(leftovers(work), [])

    def test_the_cache_must_be_the_one_the_descriptor_names(self) -> None:
        cache = OWN["directory"] + "/" + OWN["stem"]
        cases: dict[str, Callable[[Path], object]] = {
            "library cache %s, expected" % ("6d" * 16): lambda r: (
                r / cache
            ).write_bytes(cache_header("6d" * 16)),
            "library cache none, expected 5c5c": lambda r: (r / cache).unlink(),
            "library cache none, expected 5c": lambda r: (r / cache).write_bytes(
                cache_header(magic=b"dyld_v1  x86_64\0")
            ),
            "library cache none, expected 5": lambda r: (r / cache).write_bytes(
                cache_header()[:0x60]
            ),
            "library cache none, expected ": lambda r: (
                os.rename(r / cache, r / "moved"),
                os.symlink("../../../../moved", r / cache),
            ),
            "without usr/lib/dyld_sim, library cache 5c": lambda r: (
                r / S.LOADER
            ).unlink(),
            '"thin_other": 1': lambda r: (r / S.LOADER).write_bytes(
                struct.pack("<II", 0xFEEDFACF, 7) + bytes(64)
            ),
        }
        for said, change in cases.items():
            with self.subTest(said), tempfile.TemporaryDirectory() as t:
                self.top = Path(t).resolve()

                def tree(root: Path, change: Callable[[Path], object] = change) -> None:
                    only_in_its_cache(root)
                    change(root)

                fx = Fixture(self.top, change=tree)
                with self.assertRaises(S.SetupError) as cm:
                    self.unpack(fx, own_cache=OWN)
                self.assertIn(said, str(cm.exception))
                self.assertEqual(leftovers(fx.work()), [])

    def test_7zip_writes_only_into_a_fresh_private_folder_and_nothing_is_in_place_before_the_check(
        self,
    ) -> None:
        fx = Fixture(self.top)
        staging = fx.cache / "runtimes/.staging-key"
        seen: list[tuple[Path, int, bool]] = []
        real = S.inspect_import

        def check(root: Path, *a: object, **k: object) -> tuple[dict, dict]:
            box = Path(root).parents[len(PREFIX.split("/"))]
            seen.append(
                (
                    box,
                    stat.S_IMODE(box.stat().st_mode),
                    (staging / "RuntimeRoot").exists(),
                )
            )
            return real(root, *a, **k)

        with mock.patch.object(S, "inspect_import", check):
            _rep, _shas, _meta, staging, work = self.unpack(fx)
        [(box, mode, in_place)] = seen
        self.assertEqual(
            box.parent, staging.parent
        )  # runtimes/: not below the work folder (SEC-2829 fold 1)
        self.assertTrue(box.name.startswith(".unverified-"))
        self.assertEqual(mode, 0o700)
        self.assertFalse(in_place)
        [w] = fx.writes()
        self.assertEqual(Path(w["out"]), box / "volume")
        self.assertEqual(w["patterns"], [PREFIX + "/*"])
        self.assertFalse(box.exists())

    def test_a_mismatch_is_refused_and_leaves_nothing(self) -> None:
        cases = {
            "byte": "open(os.path.join(root, 'usr/lib/libz.dylib'), 'ab').write(b'!')",
            "extra": "open(os.path.join(root, 'usr/share/empty/x'), 'w').write('x')",
            "link": "os.unlink(os.path.join(root, 'usr/lib/libz.1.dylib'))",
            "exec": "os.chmod(os.path.join(root, 'usr/bin/tool'), 0o644)",
        }
        for name, extra in cases.items():
            with self.subTest(change=name), tempfile.TemporaryDirectory() as t:
                self.top = Path(t).resolve()
                fx = Fixture(self.top, extra)
                with self.assertRaisesRegex(
                    S.SetupError,
                    "fingerprint check failed, nothing was installed: fingerprint [0-9a-f]{12}, pinned "
                    + fx.pin[:12],
                ):
                    self.unpack(fx)
                work = fx.work()
                self.assertEqual(leftovers(work), [])
                self.assertFalse((fx.cache / "runtimes/.staging-key").exists())
                failed = json.loads((work.dir / "verification-failed.json").read_text())
                self.assertFalse(failed["ok"])

    def test_another_build_is_named_as_such(self) -> None:
        fx = Fixture(
            self.top,
            "import plistlib\n"
            "open(os.path.join(root, 'System/Library/CoreServices/SystemVersion.plist'), 'wb').write(plistlib.dumps("
            "{'ProductName': 'iPhone OS', 'ProductVersion': '1.0', 'ProductBuildVersion': '1A1'}))",
        )
        with self.assertRaisesRegex(
            S.SetupError,
            r"fingerprint check failed, nothing was installed: .*; it is .*\"1A1\".*, [0-9]+ entries",
        ):
            self.unpack(fx)

    def test_an_entry_of_another_account_is_refused(self) -> None:
        """inspect_import keeps its owner check: what 7-Zip writes as this account is this account's"""
        fx = Fixture(self.top)
        me = os.geteuid()
        with (
            mock.patch.object(S.os, "geteuid", return_value=me + 1),
            self.assertRaisesRegex(
                S.SetupError, f"owned by uid {me}, not by this account"
            ),
        ):
            self.unpack(fx)
        self.assertEqual(leftovers(fx.work()), [])

    def test_entries_7zip_left_unreadable_are_made_readable_in_the_box(self) -> None:
        fx = Fixture(
            self.top,
            "os.chmod(os.path.join(root, 'usr/lib/libz.dylib'), 0o000)\n"
            "os.chmod(os.path.join(root, 'usr/share/empty'), 0o500)",
        )
        rep, _shas, meta, staging, _work = self.unpack(fx)
        self.assertTrue(rep["ok"])
        self.assertEqual(meta["made_readable"], 2)
        self.assertEqual(
            stat.S_IMODE((staging / "RuntimeRoot/usr/lib/libz.dylib").stat().st_mode),
            0o600,
        )

    def test_a_failed_7zip_leaves_nothing(self) -> None:
        fx = Fixture(self.top, "sys.exit(8)")
        with self.assertRaisesRegex(S.SetupError, "7-Zip extraction failed"):
            self.unpack(fx)
        self.assertEqual(leftovers(fx.work()), [])
        self.assertFalse((fx.cache / "runtimes/.staging-key").exists())

    def test_7zip_is_stopped_past_its_bytes_or_its_time(self) -> None:
        """a hostile image is bounded by the runtime's pinned size (extract_limit), not only by the disk"""
        cases = {
            "bytes": (
                (600.0, 1 << 20),
                "open(os.path.join(out, 'bomb'), 'wb').write(b'0' * (4 << 20)); import time; time.sleep(20)",
                "7-Zip was stopped: it wrote [0-9,]+ bytes, more than the 1,048,576",
            ),
            "time": (
                (1.0, 1 << 40),
                "import time; time.sleep(20)",
                "7-Zip was stopped: it ran longer than 1 s",
            ),
        }
        for name, (limit, extra, said) in cases.items():
            with self.subTest(bound=name), tempfile.TemporaryDirectory() as t:
                self.top = Path(t).resolve()
                fx = Fixture(self.top, extra)
                t0 = time.monotonic()
                with (
                    mock.patch.object(S, "extract_limit", return_value=limit),
                    self.assertRaisesRegex(S.SetupError, said),
                ):
                    self.unpack(fx)
                self.assertLess(time.monotonic() - t0, 10)
                self.assertEqual(leftovers(fx.work()), [])
                self.assertFalse((fx.cache / "runtimes/.staging-key").exists())

    def test_the_bounds_follow_the_pinned_runtime_size(self) -> None:
        seconds, nbytes = S.extract_limit(
            dict(row("a" * 64), runtime_bytes=16_907_322_654)
        )
        self.assertGreater(seconds, 10 * 286)  # MEASURED extract: 286 s
        self.assertGreater(nbytes, 16_907_322_654 * 1.4)

    def test_an_extended_attribute_is_refused(self) -> None:
        fx = Fixture(
            self.top,
            "os.setxattr(os.path.join(root, 'usr/bin/tool'), 'user.planted', b'1')",
        )
        probe = self.top / "probe"
        probe.write_text("")
        try:
            os.setxattr(probe, "user.planted", b"1")
        except OSError:
            self.skipTest("this file system takes no user xattrs")
        with self.assertRaisesRegex(
            S.SetupError,
            "holds usr/bin/tool with the extended attributes user.planted.*nothing was installed",
        ):
            self.unpack(fx)
        self.assertEqual(leftovers(fx.work()), [])
        self.assertFalse((fx.cache / "runtimes/.staging-key").exists())

    def test_what_linux_puts_on_a_file_is_not_foreign(self) -> None:
        with mock.patch.object(
            S.os,
            "listxattr",
            return_value=["security.selinux", "system.posix_acl_access", "user.x"],
        ):
            self.assertEqual(S.foreign_xattrs("p"), ["user.x"])

    def test_a_killed_runs_box_is_swept_and_nothing_else(self) -> None:
        rt = self.top / "runtimes"
        (rt / ".unverified-old/volume").mkdir(parents=True)
        (rt / ".unverified-old/volume/x").write_text("x")
        (rt / "key").mkdir()
        (rt / ".unverified-file").write_text("not a folder of ours")
        self.assertEqual(S.sweep_unverified(rt), 1)
        self.assertEqual(
            sorted(p.name for p in rt.iterdir()), [".unverified-file", "key"]
        )


class TheKitWithoutAManifest(unittest.TestCase):
    def test_it_can_set_the_runtime_up_by_its_fingerprint(self) -> None:
        self.assertFalse(S.has_manifest(row("a" * 64)))
        self.assertTrue(S.available(row("a" * 64)))
        self.assertFalse(S.available(row(None)))

    def test_the_kit_builder_takes_a_complete_runtime_that_pins_its_fingerprint(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as t:
            got = S.RD.check_catalog(Path(t))  # no manifest staged
        self.assertEqual(got["unstaged_partial"], [])  # each runtime pins one
        docs = S.RD.catalog()["docs"]
        second = next(k for k, d in docs.items() if d["status"] != "complete")
        nobody_measured = json.loads(json.dumps(docs))
        del nobody_measured[second]["pins"]["base_layer"]["inventory_sha256"]
        with (
            tempfile.TemporaryDirectory() as t,
            mock.patch.object(
                S.RD, "catalog", return_value=S.RD.catalog() | {"docs": nobody_measured}
            ),
        ):
            nobody_measured[second]["status"] = (
                "partial"  # data only: said, not refused
            )
            got = S.RD.check_catalog(Path(t))
            nobody_measured[second]["status"] = "opt-in"  # a person can ask for it
            with self.assertRaisesRegex(
                S.RD.DescriptorError, "nor a pinned fingerprint"
            ):
                S.RD.check_catalog(Path(t))
        self.assertEqual(got["unstaged_partial"], [second])

    def test_the_layout_route_needs_the_manifest(self) -> None:
        with (
            tempfile.TemporaryDirectory() as t,
            mock.patch.object(F, "SETUP_DATA", Path(t)),
        ):
            (Path(t) / "layout").write_bytes(b"layout")
            r = dict(
                row("a" * 64),
                apfs_layout="layout",
                apfs_layout_sha256=S.sha_file(Path(t) / "layout"),
            )
            with mock.patch.object(S, "SETUP_DATA", Path(t)):
                self.assertEqual(
                    F.apfs_layout(r),
                    (
                        None,
                        "no manifest in this kit (the layout route checks every file against it)",
                    ),
                )

    def test_the_state_and_image_routes_say_they_need_the_manifest(self) -> None:
        with self.assertRaisesRegex(
            S.SetupError,
            "--import rebuilds the runtime from its pinned manifest, which this kit does not carry",
        ):
            S.needs_manifest(row("a" * 64), "--import")

    def test_the_route_line_names_the_unpack_and_the_check(self) -> None:
        self.assertEqual(
            S.route_line(
                "downloaded",
                "extracted with 7-Zip",
                {"check": "fingerprint", "inventory_sha256": "0123456789abcdef" * 4},
            ),
            "downloaded, extracted with 7-Zip, verified by fingerprint 0123456789ab",
        )
        self.assertEqual(
            S.route_line("downloaded", "unpacked by the pinned APFS layout", {}),
            "downloaded, unpacked by the pinned APFS layout, every file checked against the pinned manifest",
        )

    def test_a_mismatch_explains_itself_as_a_download(self) -> None:
        what, _why, nxt = S.explain(
            "the downloaded runtime's fingerprint check failed, nothing was installed: fingerprint x",
            "/c",
        )
        self.assertIn("unpacked download", what)
        self.assertEqual(nxt, {"next": "frostline setup --force"})


STREAM = mock.Mock(LZFSE_SRC={"url": "u", "sha256": "s"})


def args(cache: Path, blp: Path) -> argparse.Namespace:
    return argparse.Namespace(
        cache_dir=str(cache),
        min_free_gb=0.0,
        jobs=2,
        import_from=None,
        tools_dir=None,
        keep_archive=False,
        keep_work=False,
        base_layer_module=str(blp),
        connections=1,
    )


class TheRoutes(unittest.TestCase):
    """Both download paths, resumed at their extract stage (the DMG is there), end with a sealed layer and the route line"""

    def setUp(self) -> None:
        self.top = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.fx = Fixture(self.top)
        work = self.fx.work()
        shutil.copy(self.fx.dmg, work.dir / "runtime.dmg")
        self.blp = self.enterContext(pinned_base_layer(self.top, self.fx.pin))
        self.enterContext(
            mock.patch.object(S, "select", return_value=("key", row(self.fx.pin)))
        )
        self.enterContext(
            mock.patch.object(F, "select", return_value=("key", row(self.fx.pin)))
        )
        self.enterContext(
            mock.patch.object(
                F,
                "download_tools",
                return_value={"7zip": self.fx.sevenz, "apple_root_ca": self.fx.dmg},
            )
        )
        self.enterContext(mock.patch.object(F, "need"))
        self.enterContext(
            mock.patch.dict(S.LAB2_VERIFY, clear=True)
        )  # the stream path records its check here
        self.enterContext(mock.patch.object(S, "need"))

    def sealed(self, prov: dict, folder: str = "key") -> None:
        layer = self.fx.cache / "runtimes" / folder
        self.assertEqual(
            prov["route"],
            "downloaded, extracted with 7-Zip, verified by fingerprint "
            + self.fx.pin[:12],
        )
        self.assertEqual(prov["inventory_sha256"], self.fx.pin)
        self.assertTrue(prov["complete"])
        self.assertEqual(prov["verification"]["check"], "fingerprint")
        self.assertTrue((layer / "receipt.json").is_file())
        self.assertFalse((self.fx.cache / "runtimes/.staging-key").exists())
        self.assertFalse((self.fx.cache / "work/key").exists())
        self.assertIn(
            "error", prov["runtime_tools"]
        )  # the stand-in has no runtime tools
        self.assertEqual([w["patterns"] for w in self.fx.writes()][0], [PREFIX + "/*"])

    def test_the_stream_path(self) -> None:
        work = self.fx.work()
        work.state.update(key="key", stage="extract")
        work.save()
        with (
            mock.patch.object(
                F, "stream_available", return_value=(STREAM, mock.Mock())
            ),
            mock.patch.object(F, "start_lab2_check"),
            mock.patch.object(F, "lab2_verifier"),
        ):
            prov = F.run_setup_stream(args(self.fx.cache, self.blp), S.Quiet())
        self.sealed(prov)
        self.assertEqual(prov["unpack_mode"]["why_dmg"], "no layout for this build")

    def test_the_file_path(self) -> None:
        work = self.fx.work()
        work.state.update(key="key", stage="extract")
        work.save()
        with (
            mock.patch.object(F, "apple_ctx"),
        ):
            prov = S.run_setup(args(self.fx.cache, self.blp))
        self.sealed(prov)

    def test_a_runtime_with_apples_folder_names(self) -> None:
        folder = "key.simruntime/Contents/Resources"
        self.enterContext(mock.patch.dict(S.LAYERS, key=folder))
        self.addCleanup(os.umask, os.umask(0o002))  # a user's own group may write
        for again in (False, True):  # the second one replaces the first
            work = self.fx.work()
            work.state.update(key="key", stage="extract")
            work.save()
            shutil.copy(self.fx.dmg, work.dir / "runtime.dmg")
            with mock.patch.object(F, "apple_ctx"):
                prov = S.run_setup(args(self.fx.cache, self.blp))
            self.sealed(prov, folder)
            runtimes = self.fx.cache / "runtimes"
            self.assertEqual(prov["path"], str(runtimes / folder))
            kept = {p.name for p in runtimes.iterdir()} - {"key.setup-logs"}
            self.assertEqual(kept, {"key.setup.json", "key.simruntime"}, again)
            for d in (runtimes / folder, *(runtimes / folder).parents[:2]):
                self.assertFalse(d.stat().st_mode & 0o022, d)
            (runtimes / "key.simruntime").chmod(0o775)  # the next setup closes it again
        self.assertTrue(
            S.already_set_up(self.fx.cache, "key", row(self.fx.pin), S.Quiet())[
                "already"
            ]
        )

    def test_a_mismatch_installs_nothing_on_either_path(self) -> None:
        (self.fx.source / "usr/share/empty/late").write_text(
            "x"
        )  # the stand-in now unpacks another tree
        for name in ("stream", "file"):
            with self.subTest(path=name):
                work = self.fx.work()
                work.state.clear()
                work.state.update(key="key", stage="extract")
                work.save()
                shutil.copy(self.fx.dmg, work.dir / "runtime.dmg")
                with (
                    mock.patch.object(
                        F, "stream_available", return_value=(STREAM, mock.Mock())
                    ),
                    mock.patch.object(F, "apple_ctx"),
                    self.assertRaisesRegex(
                        S.SetupError, "fingerprint check failed, nothing was installed"
                    ),
                ):
                    if name == "stream":
                        F.run_setup_stream(args(self.fx.cache, self.blp), S.Quiet())
                    else:
                        S.run_setup(args(self.fx.cache, self.blp))
                runtimes = self.fx.cache / "runtimes"
                self.assertFalse((runtimes / "key").exists())
                self.assertFalse((runtimes / ".staging-key").exists())
                self.assertEqual(leftovers(self.fx.work()), [])

    def boxes_while_checked(self) -> tuple[list[tuple[Path, int]], Any]:
        seen: list[tuple[Path, int]] = []
        real = S.inspect_import

        def check(root: Path, *a: object, **k: object) -> tuple[dict, dict]:
            box = Path(root).parents[len(PREFIX.split("/"))]
            seen.append((box.parent, stat.S_IMODE(box.parent.stat().st_mode)))
            return real(root, *a, **k)

        return seen, mock.patch.object(S, "inspect_import", check)

    def test_the_tree_is_checked_where_no_other_account_writes(self) -> None:
        """SEC-2829 fold 1: under umask 002 the folders are made 0775; the check runs in runtimes/, which the route makes
        private first, and not below work/, which another account of the group could swap between the check and the rename"""
        for name in ("stream", "file"):
            with self.subTest(path=name):
                runtimes = self.fx.cache / "runtimes"
                if (runtimes / "key").exists():
                    S.force_rmtree(runtimes / "key")
                runtimes.mkdir(exist_ok=True)
                runtimes.chmod(0o775)
                (runtimes / ".unverified-killed/volume").mkdir(
                    parents=True
                )  # a SIGKILLed run's box
                work = self.fx.work()
                work.state.clear()
                work.state.update(key="key", stage="extract")
                work.save()
                shutil.copy(self.fx.dmg, work.dir / "runtime.dmg")
                seen, patch = self.boxes_while_checked()
                with (
                    patch,
                    mock.patch.object(
                        F, "stream_available", return_value=(STREAM, mock.Mock())
                    ),
                    mock.patch.object(F, "start_lab2_check"),
                    mock.patch.object(F, "lab2_verifier"),
                    mock.patch.object(F, "apple_ctx"),
                ):
                    if name == "stream":
                        F.run_setup_stream(args(self.fx.cache, self.blp), S.Quiet())
                    else:
                        S.run_setup(args(self.fx.cache, self.blp))
                [(parent, mode)] = seen
                self.assertEqual(parent, runtimes)
                self.assertEqual(mode & 0o022, 0)
                self.assertEqual(leftovers(self.fx.work()), [])

    def test_a_stream_run_resumed_at_the_seal_says_its_route(self) -> None:
        staging = self.fx.cache / "runtimes/.staging-key"
        staging.mkdir(parents=True, mode=0o700)
        shutil.copytree(self.fx.source, staging / "RuntimeRoot", symlinks=True)
        work = self.fx.work()
        work.state.update(key="key", stage="seal")
        work.save()
        with (
            mock.patch.object(
                F, "stream_available", return_value=(STREAM, mock.Mock())
            ),
            mock.patch.object(F, "start_lab2_check"),
            mock.patch.object(F, "lab2_verifier"),
        ):
            prov = F.run_setup_stream(args(self.fx.cache, self.blp), S.Quiet())
        self.assertEqual(
            prov["route"],
            "downloaded, extracted with 7-Zip, verified by fingerprint "
            + self.fx.pin[:12],
        )
        # the seal re-hashed the tree; only the runtime tools were taken from the DMG, the tree was not extracted again
        self.assertNotIn([PREFIX + "/*"], [w["patterns"] for w in self.fx.writes()])


GOOD = b"the pinned archive bytes"
BAD = b"the pinned archive byteZ"  # the same length, another sha256


class TheDiskImageRouteSpace(unittest.TestCase):
    """SEC-3452 F4: the disk-image route (no layout here, or the streamed unpack fell back) checks its space once, before Apple
    is asked for anything, and names the fix. The installer's 36 GB --no-prewarm floor relies on this refusal."""

    def setUp(self) -> None:
        self.top = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.fx = Fixture(self.top)
        self.blp = self.enterContext(pinned_base_layer(self.top, self.fx.pin))
        big = dict(
            row(self.fx.pin), dmg_bytes=8_494_282_293, runtime_bytes=16_907_322_654
        )  # iOS 26.5's sizes
        for module in (F, S):
            self.enterContext(
                mock.patch.object(module, "select", return_value=("key", big))
            )
        self.enterContext(
            mock.patch.object(
                F,
                "download_tools",
                return_value={"7zip": self.fx.sevenz, "apple_root_ca": self.fx.dmg},
            )
        )
        self.enterContext(
            mock.patch.object(F, "stream_available", return_value=(STREAM, mock.Mock()))
        )
        self.apple = self.enterContext(
            mock.patch.object(F, "apple_ctx", side_effect=RuntimeError("asked Apple"))
        )

    def setup_with_free(self, gib: int) -> None:
        a = args(self.fx.cache, self.blp)
        a.min_free_gb = 15.0  # the installer's SETUP_KEEP_FREE_GB
        with mock.patch.object(S, "free_bytes", return_value=gib * 2**30):
            F.run_setup_stream(a, S.Quiet())

    def test_a_download_that_is_killed_at_once_is_on_the_record(self) -> None:
        """`setup --status` reads the state: 5.6 GB lay there and it said nothing (MEASURED 2026-12-29)"""
        self.apple.side_effect = None
        kept = []

        def killed(*_: object, **__: object) -> None:
            kept.append(json.loads((self.fx.cache / "work/key/state.json").read_text()))
            raise KeyboardInterrupt

        with (
            mock.patch.multiple(
                STREAM,
                stream_to_dmg=killed,
                Unsupported=ValueError,
                StreamError=ValueError,
            ),
            self.assertRaises(KeyboardInterrupt),
        ):
            self.setup_with_free(100)
        self.assertEqual([k["stage"] for k in kept], ["stream"])

    def test_a_36_gib_machine_is_refused_before_the_download_with_the_fix_named(
        self,
    ) -> None:
        with self.assertRaises(S.SetupError) as refused:
            self.setup_with_free(36)
        self.assertRegex(
            str(refused.exception),
            r"setup needs 26\.\d GB with 15\.0 GB kept free; 38\.\d GB free",
        )
        self.assertIn(
            "free more space or use a machine with a larger disk",
            str(refused.exception),
        )
        self.apple.assert_not_called()
        self.assertEqual([p.name for p in self.fx.cache.rglob("*.part")], [])

    def test_with_the_room_it_goes_on_to_ask_apple(self) -> None:
        with self.assertRaisesRegex(RuntimeError, "asked Apple"):
            self.setup_with_free(46)
        self.apple.assert_called_once()


def pinned(r: dict) -> dict:
    return dict(
        r,
        archive_bytes=len(GOOD),
        archive_sha256=S.hashlib.sha256(GOOD).hexdigest(),
        dmg_member="runtime.dmg",
    )


class Served:
    """one HTTP 200 reply of BAD, as urlopen gives it"""

    status = 200

    def __init__(self, *_a: object, **_k: object) -> None:
        self.body = BAD
        self.headers = {"Content-Length": str(len(BAD)), "ETag": '"e"'}

    def __enter__(self) -> "Served":
        return self

    def __exit__(self, *_a: object) -> None:
        return None

    def read(self, n: int = -1) -> bytes:
        b, self.body = self.body[:n], self.body[n:]
        return b


class TheArchivePin(unittest.TestCase):
    """SEC-2829 fold 2: the archive's pinned sha256 is the one check before 7-Zip parses anything, on both download paths.
    Bytes of the pinned length with another sha256 stop the run there: no archive or DMG is made, the partial download is
    removed, and neither the decrypter nor 7-Zip runs."""

    def setUp(self) -> None:
        self.top = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.fx = Fixture(self.top)
        self.blp = self.enterContext(pinned_base_layer(self.top, self.fx.pin))
        r = pinned(row(self.fx.pin))
        for module in (S, F):
            self.enterContext(
                mock.patch.object(module, "select", return_value=("key", r))
            )
            self.enterContext(mock.patch.object(module, "need"))
        self.enterContext(
            mock.patch.object(
                F,
                "download_tools",
                return_value={"7zip": self.fx.sevenz, "apple_root_ca": self.fx.dmg},
            )
        )
        self.enterContext(mock.patch.object(F, "apple_ctx"))
        self.enterContext(
            mock.patch.object(
                F, "resolve", return_value=({}, "https://example.invalid/a", "a2V5")
            )
        )
        self.enterContext(mock.patch.dict(S.LAB2_VERIFY, clear=True))

    def nothing_parsed(self, work: S.Work, *names: str) -> None:
        for n in names:
            self.assertFalse((work.dir / n).exists(), n)
        self.assertFalse(self.fx.seen.exists())  # 7-Zip never ran
        self.assertFalse((self.fx.cache / "runtimes/key").exists())

    def test_the_file_path_stops_at_the_pin(self) -> None:
        decrypt = mock.Mock()
        with (
            mock.patch.object(F, "pinned_tool", return_value=self.fx.sevenz),
            mock.patch.object(F, "decrypt", decrypt),
            mock.patch.object(F.urllib.request, "urlopen", Served),
            self.assertRaisesRegex(
                S.SetupError,
                r"archive sha256 [0-9a-f]{64} differs from pinned/_Measurement .*partial removed",
            ),
        ):
            S.run_setup(args(self.fx.cache, self.blp))
        decrypt.assert_not_called()
        self.nothing_parsed(
            self.fx.work(), "archive.aar", "archive.aar.part", "runtime.dmg"
        )

    def test_the_stream_path_stops_at_the_pin(self) -> None:
        class Fetcher:
            attempts = 0

            def __init__(self, *_a: object, **_k: object) -> None:
                self.left = BAD

            def read(self, n: int) -> bytes:
                b, self.left = self.left[:n], self.left[n:]
                return b

            def close(self) -> None:
                pass

        class AEA:
            """the decrypter: consumes the whole archive, so the pin is checked over every byte; it yields no plaintext"""

            clusters: list = []
            prologue = ""

            def __init__(
                self, reader: FS.HashingReader, *_a: object, **_k: object
            ) -> None:
                self.reader = reader

            def segments(self) -> Generator[bytes]:
                self.reader.read(len(BAD))
                yield from ()

        work = self.fx.work()
        with (
            mock.patch.object(F, "stream_available", return_value=(FS, None)),
            mock.patch.object(FS, "Fetcher", Fetcher),
            mock.patch.object(FS, "AEA", AEA),
            self.assertRaisesRegex(
                S.SetupError,
                r"archive sha256 [0-9a-f]{64} differs from the pin .*partial removed",
            ),
        ):
            F.run_setup_stream(args(self.fx.cache, self.blp), S.Quiet())
        self.nothing_parsed(work, "runtime.dmg", "runtime.dmg.part")
        self.assertNotIn("stream", S.Work(self.fx.cache, "key").state)


if __name__ == "__main__":
    unittest.main()
