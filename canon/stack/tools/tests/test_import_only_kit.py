"""The import-only kit (DESIGN-import-only): an import checked by the runtime's fingerprint alone, the kit made without any
Apple-derived file list or download route (kit_variant.py), and derive putting the tokenised hashes back from the sealed layer.
Everything runs on a synthetic runtime: no Apple file is used.
Run: python3 -m unittest canon/stack/tools/tests/test_import_only_kit.py"""

import bz2
import contextlib
import gzip
import hashlib
import importlib.util
import io
import json
import lzma
import os
import plistlib
import re
import shutil
import struct
import sys
import tarfile
import tempfile
import unittest
import zipfile
from collections.abc import Generator
from pathlib import Path
from types import ModuleType
from typing import Any
from unittest import mock

TOOLS = Path(__file__).resolve().parents[1]
STACK = TOOLS.parent
REPO = STACK.parents[1]
sys.path.insert(0, str(TOOLS))
import frostline_setup as S  # noqa: E402


def load(name: str, path: Path) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None, path
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


KV = load("kit_variant_t", STACK / "kit/kit_variant.py")
KP = load("kit_pyc_t", STACK / "kit/kit_pyc.py")
KVER = load("kit_verify_t", TOOLS / "kit_verify.py")
CPU = 0x0100000C
BUILD, VERSION = "99Z1", "99.1"


def macho() -> bytes:
    return struct.pack("<II", 0xFEEDFACF, CPU) + os.urandom(64)


def runtime_tree(root: Path) -> None:
    """a tiny RuntimeRoot: SystemVersion, the four key binaries, a link, an empty folder, an executable"""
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
    (root / "usr/share/empty").mkdir(parents=True)
    (root / "usr/bin").mkdir()
    (root / "usr/bin/tool").write_bytes(macho())
    (root / "usr/bin/tool").chmod(0o755)


@contextlib.contextmanager
def pinned_base_layer(top: Path, pin: str | None) -> Generator[Path]:
    """base_layer.py beside a stand-in runtime_pins.py whose one runtime has fingerprint PIN"""
    d = top / "bl"
    d.mkdir()
    shutil.copy(REPO / "runtime/ui-runtime-inputs/base_layer.py", d / "base_layer.py")
    inv = {pin: [BUILD, VERSION, "f" * 64]} if pin else {}
    (d / "runtime_pins.py").write_text(
        f"MANIFESTS = {{{BUILD!r}: ({VERSION!r}, {'f' * 64!r})}}\nINVENTORIES = {inv!r}\nADDITIONS = {{}}\n"
        f'DEFAULT_BUILD = {BUILD!r}\ndef digest(table):\n    return "0" * 64\n'
    )
    yield d / "base_layer.py"


def row(pin: str | None) -> dict:
    return {
        "platform": "iOS",
        "version": VERSION,
        "build": BUILD,
        "arch": "arm64",
        "download": False,
        "mach_o_cpu": CPU,
        "volume_runtime_root": "X/RuntimeRoot",
        "manifest_sha256": "f" * 64,
        "manifest_prefix": "Contents/Resources/RuntimeRoot/",
        "inventory_sha256": pin,
        "runtime_tools_sha256": None,
        "runtime_bytes": 0,
    }


class TheFingerprint(unittest.TestCase):
    def setUp(self) -> None:
        self.top = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.src = self.top / "src/RuntimeRoot"
        runtime_tree(self.src)
        bl = load("bl_probe", REPO / "runtime/ui-runtime-inputs/base_layer.py")
        self.pin = bl.tree_inventory(self.src)[1]

    def test_a_genuine_copy_passes_and_is_sealed_with_the_same_inventory(self) -> None:
        with pinned_base_layer(self.top, self.pin) as blp:
            report, shas = S.inspect_import(self.src, row(self.pin), 2, blp)
            self.assertTrue(report["ok"], report.get("failure"))
            self.assertEqual(report["inventory_sha256"], self.pin)
            stage = self.top / "stage"
            stage.mkdir()
            shutil.copytree(self.src, stage / "RuntimeRoot", symlinks=True)
            digest, record, _, _ = S.seal(
                stage, row(self.pin), shas, 2, blp, manifest=None
            )
            self.assertEqual(record["inventory_sha256"], self.pin)
            self.assertTrue(record["complete"])
            self.assertEqual(record["source_full_manifest_sha256"], "f" * 64)

    def test_one_flipped_byte_one_extra_file_or_one_lost_link_is_refused(self) -> None:
        for change in ("byte", "extra", "link", "exec"):
            with self.subTest(change=change), tempfile.TemporaryDirectory() as t:
                copy = Path(t) / "RuntimeRoot"
                shutil.copytree(self.src, copy, symlinks=True)
                if change == "byte":
                    data = bytearray((copy / "usr/lib/libz.dylib").read_bytes())
                    data[-1] ^= 1
                    (copy / "usr/lib/libz.dylib").write_bytes(bytes(data))
                elif change == "extra":
                    (copy / "usr/share/empty/x").write_text("x")
                elif change == "link":
                    (copy / "usr/lib/libz.1.dylib").unlink()
                else:
                    (copy / "usr/bin/tool").chmod(0o644)
                with pinned_base_layer(Path(t), self.pin) as blp:
                    report, _ = S.inspect_import(copy, row(self.pin), 1, blp)
                self.assertFalse(report["ok"])
                self.assertIn("differs from the iOS", report["failure"])

    def test_the_seal_checks_the_fingerprint_again(self) -> None:
        """a tree changed after the check (or never checked) is not sealed: base_layer.make reads it again"""
        with pinned_base_layer(self.top, self.pin) as blp:
            stage = self.top / "stage"
            stage.mkdir()
            shutil.copytree(self.src, stage / "RuntimeRoot", symlinks=True)
            (stage / "RuntimeRoot/usr/share/empty/late").write_text("x")
            with self.assertRaisesRegex(
                AssertionError,
                f"differs from the {BUILD} runtime this kit pins",
            ):
                S.seal(stage, row(self.pin), {}, 1, blp, manifest=None)

    def test_another_build_or_architecture_is_named_as_such(self) -> None:
        plist = self.src / "System/Library/CoreServices/SystemVersion.plist"
        plist.write_bytes(
            plistlib.dumps(
                {
                    "ProductName": "iPhone OS",
                    "ProductVersion": "1.0",
                    "ProductBuildVersion": "1A1",
                }
            )
        )
        with pinned_base_layer(self.top, self.pin) as blp:
            report, _ = S.inspect_import(self.src, row(self.pin), 1, blp)
        self.assertFalse(report["ok"])
        self.assertIn(f"is not iOS {VERSION}", report["failure"])

    def test_no_pin_no_import_and_the_seal_refuses_an_unpinned_fingerprint(
        self,
    ) -> None:
        with pinned_base_layer(self.top, None) as blp:
            report, shas = S.inspect_import(self.src, row(None), 1, blp)
            self.assertFalse(report["ok"])
            stage = self.top / "stage"
            stage.mkdir()
            shutil.copytree(self.src, stage / "RuntimeRoot", symlinks=True)
            with self.assertRaisesRegex(AssertionError, "no runtime fingerprint pins"):
                S.seal(stage, row(self.pin), shas, 1, blp, manifest=None)


class TheImportOnlyKitsSetup(unittest.TestCase):
    def test_setup_without_import_from_names_the_import(self) -> None:
        with self.assertRaisesRegex(
            S.SetupError, "only from your own copy: frostline setup --import-from"
        ):
            S._fetch(row("a" * 64))
        what, _why, nxt = S.explain(S.IMPORT_ONLY, "/c")
        self.assertIn("your own copy", what)
        self.assertIn("--import-from", nxt["hint"])

    def test_an_installed_runtime_is_kept_without_a_route(self) -> None:
        """the fresh-VM proof: the installer's own `frostline setup` (no --import-from) on a box whose runtime is set up"""
        with tempfile.TemporaryDirectory() as t:
            key = "k"
            (Path(t) / "runtimes" / key).mkdir(parents=True)
            (Path(t) / "runtimes" / (key + ".setup.json")).write_text("{}")
            ui = mock.MagicMock()  # ui.stage(...) is a context manager (setup's stages)
            ui.elapsed.return_value = 0.0
            with (
                mock.patch.dict(
                    "os.environ", {"FROSTLINE_HOME": t, "FROSTLINE_STATE": t}
                ),
                mock.patch.dict(
                    sys.modules,
                    {"frostline_ui": mock.Mock(UI=mock.Mock(return_value=ui))},
                ),
                mock.patch.object(S, "select", return_value=(key, row("a" * 64))),
                mock.patch.object(S, "DEFAULT_KEY", key),
                mock.patch.object(S, "require_available"),
                mock.patch.object(S, "image_layer"),
                mock.patch.object(
                    S, "already_set_up", return_value={"already": True, "key": key}
                ) as kept,
                mock.patch.object(
                    S,
                    "_fetch",
                    side_effect=AssertionError("no route for a set-up runtime"),
                ),
                mock.patch.object(S, "start_lab2_check"),
                mock.patch.object(S, "refresh_base_layer_custody"),
                mock.patch.object(S, "derive_stale", return_value=False),
                mock.patch.object(S, "data_only", return_value=False),
                mock.patch.dict(S.STATUS, {"k": "complete"}),
                mock.patch.object(S, "_prewarm_core", return_value=(None, None, None)),
                mock.patch.object(S, "_prewarm_kits", return_value=(None, [])),
                mock.patch.object(S, "kick_shared_cache") as kick,
                mock.patch.object(S, "gc_views_after_derive"),
            ):
                kick.return_value = {"state": "building"}
                self.assertEqual(S.main(["--cache-dir", t, "--json", "--quiet"]), 0)
                kept.assert_called_once()
                self.assertIn("Nothing to do.", ui.result.call_args.args[1][0])
                # no cache can be made here: that is something to do, and the person reads it, not the JSON alone
                kick.return_value = {
                    "state": "unavailable",
                    "note": "two file systems",
                    "next": "frostline wait --for cache-ready",
                    "hint": "first put both on one",
                }
                self.assertEqual(S.main(["--cache-dir", t, "--json", "--quiet"]), 0)
            said = "\n".join(map(str, ui.result.call_args.args[1]))
            self.assertNotIn("Nothing to do", said)
            self.assertIn("about four times the memory", said)
            self.assertIn(
                "Why: two file systems\n  To change it: first put both on one\n    frostline wait --for cache-ready",
                said,
            )

    def test_the_state_and_image_routes_say_they_need_the_download_kit(self) -> None:
        with self.assertRaisesRegex(
            S.SetupError, "--import works only with the download kit"
        ):
            S.needs_manifest(row("a" * 64), "--import")

    def test_an_export_folder_resolves_to_its_large_dmg(self) -> None:
        with tempfile.TemporaryDirectory() as t:
            (Path(t) / "Restore").mkdir()
            (Path(t) / "Restore/small.dmg").write_bytes(b"x")
            (Path(t) / "Restore/094-00000-000.dmg").write_bytes(b"x" * 100)
            self.assertEqual(
                S.locate_import(Path(t), row(None)).name, "094-00000-000.dmg"
            )

    def test_the_runtime_tools_are_checked_by_their_one_digest(self) -> None:
        with tempfile.TemporaryDirectory() as t:
            top = Path(t)
            (top / "ex").mkdir()
            sources = {}
            for n in S.RUNTIME_TOOLS:
                data = macho() if n == S.RUNTIME_TOOLS[0] else b"/usr/lib/x\n"
                (top / "ex" / n).write_bytes(data)
                sources[n] = {
                    "bytes": len(data),
                    "sha256": hashlib.sha256(data).hexdigest(),
                }
            r = dict(row(None), runtime_tools_sha256=S.tools_digest(sources))
            with mock.patch.object(S, "retarget_builder", lambda data: (data, [])):
                S.runtime_tools(r, top / "ex", {}, top / "layer", "r")
                (top / "ex" / S.RUNTIME_TOOLS[1]).write_bytes(b"/usr/lib/y\n")
                with self.assertRaisesRegex(
                    S.SetupError, "differ from the ones this kit pins"
                ):
                    S.runtime_tools(r, top / "ex", {}, top / "layer2", "r")

    def test_setup_ships_no_apple_address_or_decrypt_word(self) -> None:
        """frostline_setup.py, frostline_hostcheck.py and frostline_derive.py ship in the import-only kit"""
        for name in (
            "frostline_setup.py",
            "frostline_hostcheck.py",
            "frostline_derive.py",
        ):
            self.assertEqual(
                KV.FORBIDDEN.findall((TOOLS / name).read_bytes()), [], name
            )

    def test_no_kept_module_imports_the_download_route_at_load(self) -> None:
        dropped = {Path(p).stem for p in KV.DROP_FILES if p.startswith("stack/tools/")}
        top_level = re.compile(
            r"^(?:import|from)\s+({})\b".format("|".join(dropped)), re.M
        )
        for p in sorted(TOOLS.glob("*.py")):
            if p.stem not in dropped:
                self.assertIsNone(top_level.search(p.read_text()), p.name)


class TheCopyIsRootsOwn(unittest.TestCase):
    """REVIEW-2198 R1/R2: what is sealed is the importer's own files; refused links are made by root, inside its copy"""

    def test_an_entry_another_account_owns_is_refused(self) -> None:
        with tempfile.TemporaryDirectory() as t:
            runtime_tree(Path(t) / "RuntimeRoot")
            me = os.geteuid()
            with mock.patch.object(S.os, "geteuid", return_value=me + 1):
                with self.assertRaisesRegex(
                    S.SetupError, f"owned by uid {me}, not by this account"
                ):
                    S.inspect_import(
                        Path(t) / "RuntimeRoot",
                        row("a" * 64),
                        1,
                        REPO / "runtime/ui-runtime-inputs/base_layer.py",
                    )

    def test_a_folder_is_copied_without_owner_or_xattrs(self) -> None:
        self.assertNotIn("-a", S.ROOT_COPY)
        self.assertIn("--preserve=timestamps,links", S.ROOT_COPY)
        self.assertNotIn("-snld", " ".join(map(str, S.seven_zip.__code__.co_consts)))

    def refused(self, top: Path, lines: str) -> Path:
        vol = top / "volume"

        def seven_zip(
            sevenz: object,
            dmg: object,
            out: Path,
            patterns: object,
            logpath: Path,
            apart: object = None,
            limit: object = None,
        ) -> tuple[int, dict]:
            root = Path(out) / "X/RuntimeRoot"
            (root / "System/Library/CoreServices").mkdir(parents=True)
            (root / "System/Library/CoreServices/SystemVersion.plist").write_bytes(b"x")
            (root / "usr/lib").mkdir(parents=True)
            Path(logpath).write_text(lines)
            return 2, {}

        with mock.patch.object(S, "seven_zip", seven_zip):
            S.extract_root("7zz", "in.dmg", vol, "X/RuntimeRoot", top / "log")
        return vol / "X/RuntimeRoot"

    def test_the_links_7zip_refused_are_made_from_its_log(self) -> None:
        with tempfile.TemporaryDirectory() as t:
            root = self.refused(
                Path(t),
                "ERROR: Dangerous symbolic link path was ignored : X/RuntimeRoot/usr/lib/libS.dylib : ../../a/b\n",
            )
            self.assertEqual(os.readlink(root / "usr/lib/libS.dylib"), "../../a/b")

    def test_a_refused_link_outside_the_runtime_or_through_a_link_is_not_made(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as t:
            self.refused(
                Path(t),
                "ERROR: Dangerous symbolic link path was ignored : Y/elsewhere : ../x\n",
            )
            self.assertFalse(os.path.lexists(Path(t) / "volume/Y/elsewhere"))
        with tempfile.TemporaryDirectory() as t:
            top = Path(t)
            (top / "victim").mkdir()
            vol = top / "volume"

            def seven_zip(
                sevenz: object,
                dmg: object,
                out: Path,
                patterns: object,
                logpath: Path,
                apart: object = None,
                limit: object = None,
            ) -> tuple[int, dict]:
                root = Path(out) / "X/RuntimeRoot"
                (root / "System/Library/CoreServices").mkdir(parents=True)
                (root / "System/Library/CoreServices/SystemVersion.plist").write_bytes(
                    b"x"
                )
                os.symlink(top / "victim", root / "usr")
                Path(logpath).write_text(
                    "ERROR: Dangerous symbolic link path was ignored : X/RuntimeRoot/usr/evil : x\n"
                )
                return 2, {}

            with (
                mock.patch.object(S, "seven_zip", seven_zip),
                self.assertRaisesRegex(S.SetupError, "leads through a link"),
            ):
                S.extract_root("7zz", "in.dmg", vol, "X/RuntimeRoot", top / "log")
            self.assertEqual(os.listdir(top / "victim"), [])


class TheVariant(unittest.TestCase):
    """kit_variant.py on a staged kit holding the shapes the real one has"""

    def setUp(self) -> None:
        self.top = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.stage = self.top / "stage"
        rt = self.stage / "stack/runtimes"
        rt.mkdir(parents=True)
        for p in (STACK / "runtimes").glob("*.json"):
            if json.loads(p.read_text()).get("kind") == "frostline-runtime-descriptor":
                shutil.copy(p, rt / p.name)
        shutil.copy(STACK / "runtimes/runtime_descriptor.py", rt)
        (self.stage / "stack/setup/manifests").mkdir(parents=True)
        (self.stage / "stack/setup/manifests/m.jsonl.xz").write_bytes(
            lzma.compress(b"{}\n")
        )
        (self.stage / "stack/setup/vendor/ipsw").mkdir(parents=True)
        (self.stage / "stack/setup/vendor/ipsw/ipsw").write_bytes(b"elf")
        shutil.copy(STACK / "setup/tools.json", self.stage / "stack/setup/tools.json")
        shutil.copy(KV.LEGAL / KV.NOTICES, self.stage / KV.NOTICES)
        (self.stage / "stack/tools").mkdir()
        for n in (
            "frostline_fetch.py",
            "frostline_stream.py",
            "frostline_apfs.py",
            "kit_native_prebuilt.py",
        ):
            (self.stage / "stack/tools" / n).write_text("# download route\n")
        self.assertEqual(len(KP.write(self.stage)), 5)  # as the builder does
        # the runtime: three files; the inventory the sealed layer would hold
        self.hashes = [hashlib.sha256(b"apple %d" % i).hexdigest() for i in range(3)]
        rows = [{"p": "a", "t": "d", "m": 0o40555}] + [
            {"p": f"a/{i}", "t": "f", "m": 0o100444, "s": 7, "h": h}
            for i, h in enumerate(self.hashes)
        ]
        self.inventory = self.top / "inventory.jsonl.xz"
        self.inventory.write_bytes(
            lzma.compress(
                "".join(
                    json.dumps(r, sort_keys=True, separators=(",", ":")) + "\n"
                    for r in rows
                ).encode()
            )
        )
        ours = hashlib.sha256(b"frostline").hexdigest()
        layout = {
            "name": "additions",
            "receipt_sha256": ours,
            "entries": [
                {
                    "p": "resources/a/0",
                    "k": "f",
                    "h": self.hashes[0],
                    "s": 7,
                    "src": "layer:a/0",
                },
                {"p": "resources/x.dylib", "k": "f", "h": ours, "s": 9, "src": "kit"},
                # a trust-store certificate: named by its own sha256, in upper case
                {
                    "p": f"resources/Anchors/{self.hashes[1].upper()}.cer",
                    "k": "f",
                    "h": self.hashes[1],
                    "s": 7,
                    "src": f"layer:Anchors/{self.hashes[1].upper()}.cer",
                },
            ],
        }
        self.transfer = (f'{{"path": "a/2", "sha256": "{self.hashes[2]}"}}\n').encode()
        self.originals = {
            "derive/additions/layout.json": json.dumps(
                layout, separators=(",", ":")
            ).encode()
            + b"\n",
            "derive/additions/files/receipt.json": json.dumps(
                {
                    "resources": [
                        {"relative": "a/1", "sha256": self.hashes[1]},
                        {"relative": f"Anchors/{self.hashes[1].upper()}.cer"},
                    ]
                },
                indent=1,
            ).encode()
            + b"\n",
            "infra/runtime-transfer/receipt.json": json.dumps(
                {
                    "manifest": {
                        "name": "manifest.jsonl",
                        "sha256": hashlib.sha256(self.transfer).hexdigest(),
                    }
                }
            ).encode(),
        }
        for rel, data in self.originals.items():
            (self.stage / rel).parent.mkdir(parents=True, exist_ok=True)
            (self.stage / rel).write_bytes(data)
        (self.stage / "infra/runtime-transfer/manifest.jsonl.xz").write_bytes(
            lzma.compress(self.transfer)
        )
        xct = {
            "name": "additions-xct",
            "entries": [
                {
                    "p": "resources/Developer/X",
                    "k": "f",
                    "h": "c" * 64,
                    "s": 3,
                    "src": "xcode",
                }
            ],
        }
        (self.stage / KV.XCT_LAYOUT).parent.mkdir(parents=True)
        (self.stage / KV.XCT_LAYOUT).write_text(json.dumps(xct))
        (self.stage / KV.XCT_RECEIPT).parent.mkdir(parents=True)
        (self.stage / KV.XCT_RECEIPT).write_text(
            json.dumps({"resources": [{"relative": "Developer/X", "sha256": "c" * 64}]})
        )
        self.manifest = self.top / "apple.jsonl.xz"
        self.manifest.write_bytes(
            lzma.compress(
                "".join(
                    json.dumps(
                        {
                            "path": f"Contents/Resources/RuntimeRoot/a/{i}",
                            "sha256": h,
                            "size": 7,
                        }
                    )
                    + "\n"
                    for i, h in enumerate(self.hashes)
                ).encode()
            )
        )
        self.result = KV.make_import_only(self.stage, self.inventory)

    def problems(self) -> list[str]:
        # the synthetic runtime: the repo's own pin tables (real Apple hashes) are not counted against it
        with (
            mock.patch.object(KV, "ALLOW", self.top / "no-allow.json"),
            mock.patch.object(KV, "PIN_TABLES", ()),
        ):
            return KV.check(self.stage, [self.manifest])

    def test_the_variant_passes_its_check(self) -> None:
        self.assertEqual(self.problems(), [])
        self.assertEqual(
            self.result["tokenised"], 3
        )  # the two lists and the transfer manifest

    def test_a_hash_in_a_name_a_link_or_an_archive_is_a_problem(self) -> None:
        """REVIEW io4 M2: names, link targets and archive members were not read"""
        h = self.hashes[2]
        cases = {
            "a file named by its hash": lambda: (
                self.stage / f"stack/{h.upper()}.cer"
            ).write_text("x"),
            "a folder named by its hash": lambda: (self.stage / f"stack/{h}").mkdir(),
            "a link to a hashed name": lambda: (self.stage / "stack/link").symlink_to(
                f"Anchors/{h}.cer"
            ),
            "a zip": lambda: (self.stage / "stack/a.bin").write_bytes(
                b"PK\x03\x04" + b"\0" * 40
            ),
            "a tar": lambda: (self.stage / "stack/a.dat").write_bytes(
                b"\0" * 257 + b"ustar" + b"\0" * 250
            ),
        }
        snapshot = self.top / "snapshot"
        shutil.copytree(self.stage, snapshot, symlinks=True)
        for name, change in cases.items():
            with self.subTest(case=name):
                shutil.rmtree(self.stage)
                shutil.copytree(snapshot, self.stage, symlinks=True)
                change()
                self.assertEqual(len(self.problems()), 1, name)

    def test_the_variant_carries_its_own_notices(self) -> None:
        """io4: the import-only kit carried the download kit's notices (the manifest, the layout, ipsw, "setup downloads")"""
        notice = (self.stage / KV.NOTICES).read_text()
        self.assertEqual(
            notice, (KV.LEGAL / "THIRD-PARTY-NOTICES.import-only").read_text()
        )
        self.assertIn("--import-from", notice)
        for word in ("ipsw", "manifest.jsonl.xz", "apfs-layout", "setup downloads"):
            self.assertNotIn(word, notice)
        shutil.copy(KV.LEGAL / KV.NOTICES, self.stage / KV.NOTICES)
        found = self.problems()
        self.assertTrue(found)
        self.assertTrue(all(p.startswith(KV.NOTICES + ": ") for p in found), found)
        self.assertTrue(any("part of the download route" in p for p in found), found)
        self.assertTrue(any("is in the kit: setup" in p for p in found), found)
        (self.stage / KV.NOTICES).unlink()
        self.assertEqual(self.problems(), [KV.NOTICES + ": missing"])

    def test_a_kit_with_another_checkouts_notices_is_refused(self) -> None:
        stage = self.top / "other"
        shutil.copytree(self.stage, stage, symlinks=True)
        (stage / KV.NOTICES).write_text("an older release's notices\n")
        with self.assertRaises(SystemExit):
            KV.import_only_notices(stage)
        # REVIEW F7: refused before anything in the kit changes
        (stage / "stack/tools/frostline_fetch.py").write_text("# download route\n")
        with self.assertRaises(SystemExit):
            KV.make_import_only(stage, self.inventory)
        self.assertTrue((stage / "stack/tools/frostline_fetch.py").is_file())
        # REVIEW r2 N4: a run that failed after the pairing check can run again
        shutil.copy(KV.LEGAL / KV.NOTICES, stage / KV.NOTICES)
        with self.assertRaises(FileNotFoundError):
            KV.make_import_only(stage, self.top / "no-inventory.jsonl.xz")
        KV.import_only_notices(stage, write=False)

    def test_a_hash_as_raw_bytes_or_c_byte_literals_is_counted(self) -> None:
        """io4 M2a: Darling's libsystem_kernel holds two pinned hashes as raw bytes (D227's tpidrro table), uncounted"""
        h0, h1 = (bytes.fromhex(h) for h in self.hashes[:2])
        lib = self.stage / "core/artifacts/libsystem_kernel.dylib"
        lib.parent.mkdir(parents=True)
        lib.write_bytes(macho() + b"\0" * 3 + h0 + os.urandom(41) + h1 + b"\0" * 5)
        src = self.stage / "stack/tools/table.c"
        src.write_bytes(
            b"{ " + b", ".join(b"0x%02x" % c for c in os.urandom(4) + h0) + b" },\n"
        )
        self.assertEqual(
            sorted(self.problems()),
            [
                "core/artifacts/libsystem_kernel.dylib: 2 Apple file hashes beyond its allowance (import_only_allow.json)",
                "stack/tools/table.c: 1 Apple file hashes beyond its allowance (import_only_allow.json)",
            ],
        )
        allow = self.top / "allow.json"
        allow.write_text(
            json.dumps(
                {
                    "files": {
                        "core/artifacts/libsystem_kernel.dylib": self.hashes[:2],
                        "stack/tools/table.c": self.hashes[:1],
                    }
                }
            )
        )
        with (
            mock.patch.object(KV, "ALLOW", allow),
            mock.patch.object(KV, "PIN_TABLES", ()),
        ):
            self.assertEqual(KV.check(self.stage, [self.manifest]), [])
        # one byte off is no hash
        lib.write_bytes(macho() + h0[:31] + bytes([h0[31] ^ 1]))
        with (
            mock.patch.object(KV, "ALLOW", allow),
            mock.patch.object(KV, "PIN_TABLES", ()),
        ):
            self.assertIn(
                "core/artifacts/libsystem_kernel.dylib: 2 allowed Apple file hashes it no longer holds: remove them "
                "from import_only_allow.json",
                KV.check(self.stage, [self.manifest]),
            )

    def test_a_hash_the_pin_tables_record_is_counted_without_its_manifest(self) -> None:
        """a 27.2 file's hash (not in the 26.5 manifest) recorded by a tpidrro row or a descriptor is counted too"""
        other = hashlib.sha256(b"another build's dyld_sim").hexdigest()
        canon = self.top / "canon"
        (canon / "darling/tpidrro-pins").mkdir(parents=True)
        (canon / "darling/tpidrro-pins/99Z2.json").write_text(
            json.dumps({"images": [{"sha256": other}, {"sha256": "0" * 64}]})
        )
        (self.stage / "core/artifacts").mkdir(parents=True)
        (self.stage / "core/artifacts/libsystem_kernel.dylib").write_bytes(
            macho() + bytes.fromhex(other)
        )
        with (
            mock.patch.object(KV, "ALLOW", self.top / "no-allow.json"),
            mock.patch.object(KV, "CANON", canon),
        ):
            self.assertEqual(
                KV.check(self.stage, [self.manifest]),
                [
                    "core/artifacts/libsystem_kernel.dylib: 1 Apple file hashes beyond its allowance (import_only_allow.json)"
                ],
            )
        self.assertIn(
            b"fddea40733c1bcf35ce9b2cf58e6c3a7a99ac553c670490eb7ac011d7e46ade4",
            KV.recorded_pins(),
        )
        self.assertIn(
            b"12da24de1e85cfe0f8661bf76c36424fa7de9d32c64f619fd641982c7e3b3ccb",
            KV.recorded_pins(),
        )
        # the files that a view of iOS 27.2 shows from their own place
        d = json.loads((STACK / "runtimes/ios-27.2-24B8117.json").read_text())
        held = {f["sha256"].encode() for f in d["pins"]["files_in_view"]}
        self.assertTrue(held)
        self.assertLessEqual(held, KV.recorded_pins())

    def test_only_a_descriptor_an_import_can_use_ships(self) -> None:
        """io4 M1: a descriptor without a fingerprint (no import can use it) shipped its trampolines file hash, uncounted"""
        kept = sorted(p.name for p in (self.stage / "stack/runtimes").glob("*.json"))
        self.assertIn("ios-27.2-24B8117.json", kept)
        self.assertIn("ios-26.5-23F77.json", kept)
        for p in (self.stage / "stack/runtimes").glob("*.json"):
            self.assertTrue(KV.importable(json.loads(p.read_text())), p.name)
        rd = KV.descriptor_module(self.stage)
        with mock.patch.object(rd, "DESCRIPTOR_DIR", self.stage / "stack/runtimes"):
            self.assertEqual(rd.catalog()["default"], "ios-26.5-23F77")
        d = json.loads((STACK / "runtimes/ios-27.2-24B8117.json").read_text())
        del d["pins"]["base_layer"]["inventory_sha256"]
        (self.stage / "stack/runtimes/ios-27.2-24B8117.json").write_text(
            json.dumps(KV.descriptor_module(self.stage).strip_download(d))
        )
        self.assertEqual(
            self.problems(),
            [
                "stack/runtimes/ios-27.2-24B8117.json: pins no fingerprint, so no import can use it (kit_variant drops it)"
            ],
        )

    def test_a_descriptor_ships_exactly_the_hashes_its_row_allows(self) -> None:
        """a font pinned for 27.2 without its row: only the check of a packed kit said so, after the whole pack"""
        allow, _ = KV.allowances(KV.ALLOW)
        recorded = KV.recorded_pins()
        for p in sorted((self.stage / "stack/runtimes").glob("ios-*.json")):
            with self.subTest(p.name):
                held = {h.lower() for h in KV.HEX64.findall(p.read_bytes())} & recorded
                self.assertEqual(held, allow.get("stack/runtimes/" + p.name, set()))

    def test_a_module_that_goes_takes_its_compiled_file_along(self) -> None:
        rel = KP.compiled("stack/tools/frostline_fetch.py")
        self.assertFalse((self.stage / rel).exists())
        (self.stage / rel).parent.mkdir(exist_ok=True)
        (self.stage / rel).write_bytes(b"x")
        self.assertEqual(
            self.problems(), [f"{rel}: compiled from a part of the download route"]
        )

    def test_a_compiled_module_may_hold_the_pins_its_source_holds(self) -> None:
        source, allow = self.stage / "stack/tools/pins.py", self.top / "allow.json"
        source.write_text(f'PIN = "{self.hashes[0]}"\n')
        KP.write(self.stage)
        allow.write_text(
            json.dumps({"files": {"stack/tools/pins.py": [self.hashes[0]]}})
        )
        with (
            mock.patch.object(KV, "ALLOW", allow),
            mock.patch.object(KV, "PIN_TABLES", ()),
        ):
            self.assertEqual(KV.check(self.stage, [self.manifest]), [])
            pyc = self.stage / KP.compiled("stack/tools/pins.py")
            pyc.write_bytes(pyc.read_bytes() + self.hashes[1].encode())
            self.assertEqual(
                KV.check(self.stage, [self.manifest]),
                [
                    f"{pyc.relative_to(self.stage)}: 1 Apple file hashes beyond its allowance (import_only_allow.json)"
                ],
            )

    def test_the_variant_writes_no_bytecode_into_the_kit(self) -> None:
        made = self.stage / KP.compiled("stack/runtimes/runtime_descriptor.py")
        self.assertEqual(list(self.stage.rglob("*.pyc")), [made])  # the builder's
        self.assertEqual(KP.problems(self.stage), [])

    def test_no_download_route_is_left(self) -> None:
        for rel in KV.DROP_FILES + KV.DROP_TREES:
            self.assertFalse((self.stage / rel).exists(), rel)
        self.assertEqual(
            {"ipsw", "apple_root_ca"}
            & set(
                json.loads((self.stage / "stack/setup/tools.json").read_text())["tools"]
            ),
            set(),
        )
        rd = KV.descriptor_module(self.stage)
        for p in (self.stage / "stack/runtimes").glob("*.json"):
            d = json.loads(p.read_text())
            self.assertIs(rd.download_route(d), False, p.name)
            self.assertEqual(rd.validate_descriptor(d), [], p.name)

    def test_every_tokenised_file_comes_back_byte_for_byte(self) -> None:
        tokens = json.loads((self.stage / KV.TOKENS).read_text())["files"]
        hashes = KV.inventory_hashes(self.inventory)
        originals = dict(self.originals, **{KV.TRANSFER_RAW: self.transfer})
        for rel, data in originals.items():
            if rel in tokens:
                shipped = (self.stage / rel).read_bytes()
                self.assertEqual(
                    [
                        h
                        for h in KV.HEX64.findall(shipped)
                        if h.decode().lower() in self.hashes
                    ],
                    [],
                )
                self.assertEqual(KV.hydrate(shipped, hashes), data, rel)
                self.assertEqual(
                    hashlib.sha256(data).hexdigest(), tokens[rel]["sha256"]
                )

    def test_a_hash_written_in_upper_case_is_tokenised_and_counted(self) -> None:
        """Root 12-07: the trust store's certificates are named by their sha256 in upper case; the kit ships them as
        placeholders, and the check counts a hash in any case (main's check saw lower case only)"""
        rel = "derive/additions/layout.json"
        shipped = (self.stage / rel).read_bytes()
        self.assertNotIn(self.hashes[1].upper().encode(), shipped)
        self.assertEqual(shipped.count(b"@U2@"), 2)  # the path and the source
        # today's kit: the layout as sealed, its hashes tokenised but the certificate names left
        today = self.originals[rel].replace(self.hashes[0].encode(), b"@L1@")
        today = today.replace(self.hashes[1].encode(), b"@L2@")
        (self.stage / rel).write_bytes(today)
        self.assertEqual(
            self.problems(),
            [
                f"{rel}: 1 Apple file hashes beyond its allowance (import_only_allow.json)"
            ],
        )
        # a mixed-case hash cannot come back byte for byte: it is left, and counted
        mixed = self.hashes[2][:32] + self.hashes[2][32:].upper()
        self.assertEqual(
            KV.tokenise(mixed.encode(), {self.hashes[2]: 3}), mixed.encode()
        )
        (self.stage / rel).write_bytes(shipped)
        (self.stage / "stack/tools/x.py").write_text(f"PIN = {mixed!r}\n")
        self.assertEqual(
            self.problems(),
            [
                "stack/tools/x.py: 1 Apple file hashes beyond its allowance (import_only_allow.json)"
            ],
        )
        # an upper-case token goes back upper case, a lower-case one lower case
        hashes = KV.inventory_hashes(self.inventory)
        self.assertEqual(
            KV.hydrate(b"@U2@ @L2@", hashes),
            (self.hashes[1].upper() + " " + self.hashes[1]).encode(),
        )

    def test_derive_puts_the_hashes_back_from_the_sealed_layer_and_refuses_another(
        self,
    ) -> None:
        D = load("frostline_derive_t", TOOLS / "frostline_derive.py")
        cache = self.top / "cache"
        (cache / "runtimes" / D.RUNTIME).mkdir(parents=True)
        shutil.copy(
            self.inventory, cache / "runtimes" / D.RUNTIME / "inventory.jsonl.xz"
        )
        with (
            mock.patch.object(D, "HOME", self.stage),
            mock.patch.object(D, "CACHE", cache),
            mock.patch.object(D, "_HYDRATE", {}),
        ):
            rel = "derive/additions/files/receipt.json"
            self.assertEqual(D.kit_bytes(rel), self.originals[rel])
            self.assertEqual(
                D.kit_json("derive/additions/layout.json")["entries"][0]["h"],
                self.hashes[0],
            )
            out = D.runtime_transfer(self.top / "transfer")
            self.assertEqual(
                (self.top / "transfer/manifest.jsonl").read_bytes(), self.transfer
            )
            self.assertEqual(
                out["receipt_sha256"],
                hashlib.sha256(
                    self.originals["infra/runtime-transfer/receipt.json"]
                ).hexdigest(),
            )
        other = [
            {
                "p": f"a/{i}",
                "t": "f",
                "h": hashlib.sha256(b"other %d" % i).hexdigest(),
            }
            for i in range(4)
        ]
        (cache / "runtimes" / D.RUNTIME / "inventory.jsonl.xz").write_bytes(
            lzma.compress("".join(json.dumps(r) + "\n" for r in other).encode())
        )
        with (
            mock.patch.object(D, "HOME", self.stage),
            mock.patch.object(D, "CACHE", cache),
            mock.patch.object(D, "_HYDRATE", {}),
        ):
            with self.assertRaisesRegex(SystemExit, "does not hash as the kit records"):
                D.kit_bytes("derive/additions/files/receipt.json")

    def test_each_guard_fails_its_check(self) -> None:
        """the reviewer's checklist: undo each part of the variant and the check names it"""
        cases = {
            "manifest": lambda: (
                (self.stage / "stack/setup/manifests").mkdir()
                or (self.stage / "stack/setup/manifests/m.jsonl.xz").write_bytes(b"")
            ),
            "fetch module": lambda: (
                self.stage / "stack/tools/frostline_fetch.py"
            ).write_text(""),
            "address": lambda: (self.stage / "stack/tools/x.py").write_text(
                "URL = 'https://gdmf.apple.com/v2/assets'\n"
            ),
            "decrypt word": lambda: (self.stage / "stack/tools/y.py").write_text(
                "k = r['ArchiveDecryptionKey']\n"
            ),
            "hash in a list": lambda: (
                self.stage / "derive/additions/files/receipt.json"
            ).write_text(json.dumps({"resources": [{"sha256": self.hashes[1]}]})),
            "hash in code": lambda: (self.stage / "stack/tools/z.py").write_text(
                f"PIN = '{self.hashes[0]}'\n"
            ),
            "xcode pin": lambda: (self.stage / KV.XCT_LAYOUT).write_text(
                json.dumps(
                    {
                        "entries": [
                            {
                                "p": "resources/Developer/X",
                                "h": "c" * 64,
                                "src": "xcode",
                            }
                        ]
                    }
                )
            ),
            "hash list in a gzip": lambda: (self.stage / "derive/g.gz").write_bytes(
                gzip.compress(
                    b"".join(b'{"sha256": "%s"}\n' % h.encode() for h in self.hashes)
                )
            ),
            "hash list in a bzip2": lambda: (self.stage / "derive/b.bz2").write_bytes(
                bz2.compress(b'{"sha256": "%s"}\n' % self.hashes[1].encode())
            ),
            "address in a gzip of an xz": lambda: (
                self.stage / "derive/x.gz"
            ).write_bytes(
                gzip.compress(lzma.compress(b"https://gdmf.apple.com/v2/assets\n"))
            ),
            "zstd member": lambda: (self.stage / "derive/z.zst").write_bytes(
                b"\x28\xb5\x2f\xfd" + b"\0" * 20
            ),
            "damaged gzip": lambda: (self.stage / "derive/d.gz").write_bytes(
                gzip.compress(b"x" * 99)[:-9]
            ),
            "descriptor": lambda: shutil.copy(
                STACK / "runtimes/ios-26.5-23F77.json",
                self.stage / "stack/runtimes/ios-26.5-23F77.json",
            ),
            "tools row": lambda: shutil.copy(
                STACK / "setup/tools.json", self.stage / "stack/setup/tools.json"
            ),
        }
        snapshot = self.top / "snapshot"
        shutil.copytree(self.stage, snapshot, symlinks=True)
        for name, undo in cases.items():
            with self.subTest(guard=name):
                shutil.rmtree(self.stage)
                shutil.copytree(snapshot, self.stage, symlinks=True)
                undo()
                self.assertNotEqual(self.problems(), [], name)

    def test_a_check_without_the_apple_manifest_fails_and_the_variant_needs_it(
        self,
    ) -> None:
        with mock.patch.object(KV, "ALLOW", self.top / "no-allow.json"):
            self.assertTrue(any("--apple-manifest" in p for p in KV.check(self.stage)))
        with (
            contextlib.redirect_stderr(io.StringIO()),
            self.assertRaises(SystemExit) as stop,
        ):
            KV.main(
                [
                    "import-only",
                    str(self.stage),
                    "--layer-inventory",
                    str(self.inventory),
                ]
            )
        self.assertEqual(stop.exception.code, 2)

    def test_compressed_members_are_read_through_every_layer(self) -> None:
        data = b"https://gdmf.apple.com/\n"
        for packed in (
            lzma.compress(data),
            gzip.compress(data),
            bz2.compress(data),
            gzip.compress(bz2.compress(lzma.compress(data))),
        ):
            self.assertEqual(KV.unwrapped(packed), data)
        self.assertEqual(KV.unwrapped(b"plain BZh text"), b"plain BZh text")
        self.assertIsNone(KV.unwrapped(b"\x28\xb5\x2f\xfd" + b"\0" * 9))
        self.assertIsNone(KV.unwrapped(lzma.compress(data)[:-5]))
        self.assertIsNone(KV.unwrapped(b"\x1f\x8b\x08\x00" + b"\0" * 6 + b"\xff" * 20))

    def test_a_rebuilt_record_may_repeat_only_the_pins_our_code_holds(self) -> None:
        """canary-r23 on 4.38.33: #2250 changed DisplayHost's sources, so its five display-link records moved to new
        content-addressed keys with the same 9 identity pins, and a per-path allowlist failed them"""
        h0, h1, h2 = self.hashes
        source = "frostline/runtime/arm-x/host_scene.m"
        allow = self.top / "allow.json"
        allowed = {
            "files": {source: [h0, h1]},
            "steps": {
                "prebuilt:display-link/out0": {"records": 1, "pins": [h0, h1]},
                "prebuilt-dnssd:build.json": {"records": 1, "pins": [h1]},
            },
        }
        allow.write_text(json.dumps(allowed))
        pinned = f'pinnedImage("A",@"{h0}") || pinnedImage("B",@"{h1}")\n'
        (self.stage / source).parent.mkdir(parents=True)
        (self.stage / source).write_text(pinned)

        def record(key: str, data: bytes, name: str = "display-link") -> Path:
            out = self.stage / "prebuilt" / key / "out0"
            out.parent.mkdir(parents=True, exist_ok=True)
            (out.parent / "meta.json").write_text(json.dumps({"name": name}))
            out.write_bytes(data)
            return out

        linked = b"\xcf\xfa\xed\xfe\0" + h0.encode() + b"\0" + h1.encode() + b"\0"
        out = record("2" * 64, linked)
        dnssd = self.stage / "prebuilt-dnssd" / ("3" * 64) / "build.json"
        dnssd.parent.mkdir(parents=True)
        dnssd.write_text(json.dumps({"sdk": h1}))

        def problems() -> list[str]:
            with (
                mock.patch.object(KV, "ALLOW", allow),
                mock.patch.object(KV, "PIN_TABLES", ()),
            ):
                return KV.check(self.stage, [self.manifest])

        self.assertEqual(problems(), [])
        cases = {
            "a pin no file of ours holds": lambda: out.write_bytes(
                h0.encode() + b" " + h2.encode()
            ),
            "one more record of the step": lambda: record("4" * 64, linked),
            "a record of another step": lambda: record("4" * 64, linked, "other-link"),
            "a record without its step name": lambda: (
                out.parent / "meta.json"
            ).unlink(),
            "a pin in a record's other file": lambda: (
                out.parent / "build.log"
            ).write_text(h0),
            "a pin in another dnssd file": lambda: (
                dnssd.parent / "mdnsd.log"
            ).write_text(h1),
            "our code drops a pin": lambda: (self.stage / source).write_text(
                pinned.split("||")[1]
            ),
            "our code over its allowance": lambda: allow.write_text(
                json.dumps({**allowed, "files": {source: [h0]}})
            ),
            # root 12-07: counts let a file swap a pin and a dropped record leave a spare share
            "our code swaps a pin for another": lambda: (
                (self.stage / source).write_text(pinned.replace(h1, h2)),
                out.write_bytes(linked.replace(h1.encode(), h2.encode())),
            ),
            "a record of the step goes away": lambda: shutil.rmtree(out.parent),
            "a record holds fewer pins than its step lists": lambda: out.write_bytes(
                linked.replace(h1.encode(), b"0" * 8)
            ),
            "a listed file goes away": lambda: allow.write_text(
                json.dumps({**allowed, "files": {source: [h0, h1], "x/gone.m": [h2]}})
            ),
            "a step lists one record more": lambda: allow.write_text(
                json.dumps(
                    {
                        **allowed,
                        "steps": {
                            **allowed["steps"],
                            "prebuilt:display-link/out0": {
                                "records": 2,
                                "pins": [h0, h1],
                            },
                        },
                    }
                )
            ),
            "a file named like a step": lambda: (
                self.stage / "prebuilt:display-link" / "out0"
            ).write_text(h2),
        }
        (self.stage / "prebuilt:display-link").mkdir()
        snapshot = self.top / "snapshot"
        shutil.copytree(self.stage, snapshot, symlinks=True)
        for name, change in cases.items():
            with self.subTest(case=name):
                shutil.rmtree(self.stage)
                shutil.copytree(snapshot, self.stage, symlinks=True)
                allow.write_text(json.dumps(allowed))
                change()
                self.assertNotEqual(problems(), [], name)
        shipped = json.loads(KV.ALLOW.read_text())
        self.assertEqual([k for k in shipped["files"] if KV.RECORDED.match(k)], [])
        self.assertEqual(
            [
                k
                for k in shipped["steps"]
                if not k.startswith(("prebuilt:", "prebuilt-dnssd:"))
            ],
            [],
        )
        files, steps = KV.allowances(KV.ALLOW)
        self.assertEqual(
            shipped["total"],
            sum(map(len, files.values()))
            + sum(n * len(pins) for n, pins in steps.values()),
        )
        every = set().union(*files.values(), *(pins for _, pins in steps.values()))
        self.assertEqual(shipped["distinct"], len(every))
        self.assertTrue(all(re.fullmatch(rb"[0-9a-f]{64}", h) for h in every))

    def test_repin_keeps_the_derived_pins_and_repins_a_changed_runner(self) -> None:
        kit = self.top / "kit"
        (kit / "stack/runner").mkdir(parents=True)
        (kit / "derive/x/files").mkdir(parents=True)
        (kit / "stack/runner/launch.py").write_text("old")
        (kit / "derive/x/files/receipt.json").write_text("receipt @L1@")
        files = {
            r: hashlib.sha256((kit / r).read_bytes()).hexdigest()
            for r in ("stack/runner/launch.py", "derive/x/files/receipt.json")
        }
        old = hashlib.sha256(json.dumps(files, sort_keys=True).encode()).hexdigest()
        receipt_pin = hashlib.sha256(b"receipt with hashes").hexdigest()
        before = {
            "files": dict(files, **{"derive/x/files/receipt.json": receipt_pin}),
            "content_sha256": old,
        }
        (kit / "stack/core.json").write_text(
            json.dumps(
                {
                    "runner": files["stack/runner/launch.py"],
                    "derived": receipt_pin,
                    "kit": old,
                }
            )
        )
        (kit / "stack/KIT-VERSION.json").write_text(json.dumps({"content_sha256": old}))
        (kit / "stack/runner/launch.py").write_text("new")
        content = KV.repin(kit, before)
        core = json.loads((kit / "stack/core.json").read_text())
        self.assertEqual(core["runner"], hashlib.sha256(b"new").hexdigest())
        self.assertEqual(core["derived"], receipt_pin)
        self.assertEqual(core["kit"], content)
        kf = json.loads((kit / "stack/KIT-FILES.json").read_text())
        self.assertEqual(
            content,
            hashlib.sha256(
                json.dumps(kf["files"], sort_keys=True).encode()
            ).hexdigest(),
        )

    def test_the_download_kit_is_checked_for_its_own_shape(self) -> None:
        kit = self.top / "download"
        (kit / "stack/runtimes").mkdir(parents=True)
        shutil.copy(STACK / "runtimes/runtime_descriptor.py", kit / "stack/runtimes")
        shutil.copy(STACK / "runtimes/ios-26.5-23F77.json", kit / "stack/runtimes")
        self.assertEqual(KV.check(kit, route="download"), [])
        self.assertNotEqual(KV.check(self.stage, route="download"), [])


class TheSourceTarball(unittest.TestCase):
    """kit_variant.check_source: the Darling source tarball may hold only the Apple hashes the kit's core binaries hold
    (REVIEW F5: each guard has a case that fails without it)"""

    def setUp(self) -> None:
        self.top = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.apple = [hashlib.sha256(b"apple %d" % i).hexdigest() for i in range(2)]
        self.manifest = self.top / "m.jsonl.xz"
        self.manifest.write_bytes(
            lzma.compress(
                b"".join(
                    json.dumps({"sha256": h, "size": 3}).encode() + b"\n"
                    for h in self.apple
                )
            )
        )

    @staticmethod
    def tar(files: dict) -> bytes:
        raw = io.BytesIO()
        with tarfile.open(fileobj=raw, mode="w") as t:
            for rel, data in files.items():
                info = tarfile.TarInfo("./" + rel)
                info.size = len(data)
                t.addfile(info, io.BytesIO(data))
        return raw.getvalue()

    def problems(self, files: dict, core: set | None = None) -> list[str]:
        src = self.top / "src.tar.xz"
        src.write_bytes(lzma.compress(self.tar(files)))
        with mock.patch.object(KV, "PIN_TABLES", ()):
            return KV.check_source(
                src, [self.manifest], {self.apple[0].encode()} if core is None else core
            )

    def test_the_core_binaries_pins_pass_and_others_fail(self) -> None:
        table = b", ".join(b"0x%02x" % c for c in bytes.fromhex(self.apple[0]))
        self.assertEqual(
            self.problems({"darling/t.c": table, "b/D1.patch": self.apple[0].encode()}),
            [],
        )
        self.assertEqual(len(self.problems({"darling/t.c": table}, core=set())), 1)
        other = self.apple[1].encode()
        zipped = io.BytesIO()
        with zipfile.ZipFile(zipped, "w") as z:
            z.writestr("x", other)
        cases = {
            "a name": {f"darling/{self.apple[1]}.c": b"x"},
            "a gzip member": {"darling/t.gz": gzip.compress(other)},
            "a tar member": {"darling/t.tar": self.tar({"in": other})},
            "a zip member": {"darling/t.ods": zipped.getvalue()},
            "a 7z member": {"darling/t.7z": b"7z\xbc\xaf\x27\x1c" + b"\0" * 40},
        }
        for case, files in cases.items():
            with self.subTest(case=case):
                self.assertEqual(len(self.problems(files)), 1, case)

    def test_an_unreadable_member_or_tarball_is_a_problem_not_a_crash(self) -> None:
        """REVIEW F4: an encrypted zip and a damaged tarball raised out of the check"""
        zipped = io.BytesIO()
        with zipfile.ZipFile(zipped, "w") as z:
            z.writestr("x", b"data")
        locked = bytearray(zipped.getvalue())
        locked[6] |= 1  # the local header's "encrypted" flag
        locked[locked.rindex(b"PK\x01\x02") + 8] |= 1  # and the central directory's
        found = self.problems({"darling/locked.zip": bytes(locked)})
        self.assertEqual(len(found), 1, found)
        self.assertIn("cannot read inside", found[0])
        bad = self.top / "bad.tar.xz"
        bad.write_bytes(lzma.compress(b"not a tar" * 100))
        self.assertIn(
            "cannot be read as a tarball",
            KV.check_source(bad, [self.manifest], set())[0],
        )
        self.assertEqual(
            KV.check_source(bad, [], set()),
            [
                "no runtime manifest: the Apple file hashes in the source tarball cannot be counted"
            ],
        )


class TheClaimsAreTrue(unittest.TestCase):
    def test_no_document_says_the_kit_ships_no_list_of_apple_files(self) -> None:
        """REVIEW-2198 R5: paths, sizes and 300 file-identity hashes remain, so only hashes and contents are claimed absent"""
        for doc in (
            REPO / "docs" / "install.md",
            REPO / "canon/docs/SETUP.md",
            TOOLS / "frostline_setup.py",
        ):
            text = doc.read_text()
            for phrase in ("ships no list of Apple", "no list ships"):
                self.assertNotIn(phrase, text, doc.name)


class TheTransferReceiptIsPinned(unittest.TestCase):
    """REVIEW-2198 R3: kit_verify checks the derived runtime-transfer receipt against the kit and against machine.json"""

    REL = "infra/runtime-transfer/receipt.json"

    def kit(self, tokenised: bool) -> None:
        self.top = Path(self.enterContext(tempfile.TemporaryDirectory()))
        home, state = self.top / "home", self.top / "state"
        self.receipt = b'{"manifest": {"sha256": "' + b"d" * 64 + b'"}}\n'
        shipped = b'{"manifest": {"sha256": "@L1@"}}\n' if tokenised else self.receipt
        files = {self.REL: shipped}
        if tokenised:
            files["derive/TOKENS.json"] = json.dumps(
                {
                    "files": {
                        self.REL: {"sha256": hashlib.sha256(self.receipt).hexdigest()}
                    }
                }
            ).encode()
        for rel, data in files.items():
            (home / rel).parent.mkdir(parents=True, exist_ok=True)
            (home / rel).write_bytes(data)
        kf = {rel: hashlib.sha256(data).hexdigest() for rel, data in files.items()}
        content = hashlib.sha256(json.dumps(kf, sort_keys=True).encode()).hexdigest()
        (home / "stack").mkdir()
        (home / "stack/KIT-FILES.json").write_text(
            json.dumps({"files": kf, "content_sha256": content})
        )
        inv = "i" * 64
        (home / "stack/core.json").write_text(
            json.dumps(
                {
                    "version": "t",
                    "kit": {"recipe_content_sha256": content},
                    "derived": {},
                    "runtime_base": {"inventory_sha256": inv},
                }
            )
        )
        layer, out = self.top / "layer", state / "derived/runtime-transfer"
        for d in (layer, out, state / "derived/runtime"):
            d.mkdir(parents=True)
        for d in (layer, state / "derived/runtime"):
            (d / "receipt.json").write_text("{}")
        out.joinpath("receipt.json").write_bytes(self.receipt)
        self.machine: dict[str, Any] = {
            "kit_recipe_sha256": content,
            "runtime_base": {
                "path": str(layer),
                "receipt_sha256": KVER.sha(layer / "receipt.json"),
                "inventory_sha256": inv,
            },
            "derived": {
                "runtime": {
                    "path": str(state / "derived/runtime"),
                    "receipt_sha256": KVER.sha(layer / "receipt.json"),
                },
                "runtime-transfer": {
                    "path": str(out),
                    "receipt_sha256": hashlib.sha256(self.receipt).hexdigest(),
                },
            },
        }
        self.out, self.state_dir, self.home = out, state, home
        self.write_machine()

    def write_machine(self) -> None:
        (self.state_dir / "machine.json").write_text(json.dumps(self.machine))

    def verify(self) -> int:
        with (
            mock.patch.object(KVER, "HOME", self.home),
            mock.patch.object(KVER, "STATE", self.state_dir),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            return KVER.verify(read_only=True)

    def test_the_receipt_as_made_passes_in_both_kits(self) -> None:
        for tokenised in (False, True):
            with self.subTest(tokenised=tokenised):
                self.kit(tokenised)
                self.assertEqual(self.verify(), 0)

    def test_a_changed_receipt_fails_in_both_kits(self) -> None:
        for tokenised in (False, True):
            with self.subTest(tokenised=tokenised):
                self.kit(tokenised)
                self.out.joinpath("receipt.json").write_bytes(
                    self.receipt.replace(b"d", b"e")
                )
                self.assertEqual(self.verify(), 1)

    def test_a_receipt_matching_only_machine_json_fails(self) -> None:
        """whoever rewrote the receipt also rewrote machine.json's record of it: the kit's pin still refuses it"""
        for tokenised in (False, True):
            with self.subTest(tokenised=tokenised):
                self.kit(tokenised)
                forged = self.receipt.replace(b"d", b"e")
                self.out.joinpath("receipt.json").write_bytes(forged)
                self.machine["derived"]["runtime-transfer"]["receipt_sha256"] = (
                    hashlib.sha256(forged).hexdigest()
                )
                self.write_machine()
                self.assertEqual(self.verify(), 1)

    def test_a_receipt_matching_only_the_kit_fails_when_machine_json_records_another(
        self,
    ) -> None:
        for tokenised in (False, True):
            with self.subTest(tokenised=tokenised):
                self.kit(tokenised)
                self.machine["derived"]["runtime-transfer"]["receipt_sha256"] = "0" * 64
                self.write_machine()
                self.assertEqual(self.verify(), 1)

    def test_a_planted_tokens_file_is_no_pin_and_a_malformed_one_fails(self) -> None:
        """TOKENS.json counts only when the kit lists it: in the download kit, a file put there names nothing"""
        self.kit(False)
        forged = self.receipt.replace(b"d", b"e")
        self.out.joinpath("receipt.json").write_bytes(forged)
        forged_sha = hashlib.sha256(forged).hexdigest()
        self.machine["derived"]["runtime-transfer"]["receipt_sha256"] = forged_sha
        self.write_machine()
        (self.home / "derive").mkdir(exist_ok=True)
        (self.home / "derive/TOKENS.json").write_text(
            json.dumps({"files": {self.REL: {"sha256": forged_sha}}})
        )
        self.assertEqual(self.verify(), 1)
        self.kit(True)
        for shape in ({"files": {self.REL: ["x"]}}, {"files": []}, {}):
            (self.home / "derive/TOKENS.json").write_text(json.dumps(shape))
            self.assertEqual(self.verify(), 1, shape)

    def test_a_missing_receipt_or_record_fails(self) -> None:
        self.kit(False)
        self.out.joinpath("receipt.json").unlink()
        self.assertEqual(self.verify(), 1)
        self.kit(False)
        del self.machine["derived"]["runtime-transfer"]
        self.write_machine()
        self.assertEqual(self.verify(), 1)


if __name__ == "__main__":
    unittest.main()
