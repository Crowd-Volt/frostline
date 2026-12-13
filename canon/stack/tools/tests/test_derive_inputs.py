"""derive_inputs.py: the kit build's Apple-derived inputs, derived from a user's own runtime by the committed tokenised spec.
Everything runs on a synthetic runtime and a synthetic spec in the real format: no Apple file is used.
Run: python3 -m unittest canon/stack/tools/tests/test_derive_inputs.py"""

from __future__ import annotations

import hashlib
import importlib.util
import io
import json
import lzma
import os
import plistlib
import shutil
import struct
import tarfile
import tempfile
import unittest
from pathlib import Path
from types import ModuleType

TOOLS = Path(__file__).resolve().parents[1]
STACK = TOOLS.parent
REPO = STACK.parents[1]
BUILD, VERSION = "99Z1", "99.1"


def load(name: str, path: Path) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None, path
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


DI = load("derive_inputs_t", STACK / "kit/derive_inputs.py")
KV = load("kit_variant_t2", STACK / "kit/kit_variant.py")
BL = load("base_layer_t2", REPO / "runtime/ui-runtime-inputs/base_layer.py")
CAP = "canon/stack/capabilities/iphone-17.capabilities.plist"
T_NS = 1_700_000_000_123_456_789


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def runtime_tree(root: Path) -> None:
    """a tiny RuntimeRoot: SystemVersion, a few files (one executable), a link"""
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
    (root / "usr/lib").mkdir(parents=True)
    (root / "usr/lib/libobjc-trampolines.dylib").write_bytes(
        struct.pack("<II", 0xFEEDFACF, 0x0100000C) + b"t" * 64
    )
    (root / "usr/share/icu").mkdir(parents=True)
    (root / "usr/share/icu/icudt.dat").write_bytes(b"icu data" * 100)
    (root / "System/Library/Fonts").mkdir(parents=True)
    (root / "System/Library/Fonts/A.ttc").write_bytes(b"font" * 50)
    os.symlink("libobjc-trampolines.dylib", root / "usr/lib/libobjc.link.dylib")
    (root / "usr/bin").mkdir()
    (root / "usr/bin/tool").write_bytes(b"#!tool")
    (root / "usr/bin/tool").chmod(0o755)


def fake_deb(path: Path, member: str, data: bytes, link: str = "") -> None:
    """a Debian package (ar) whose data.tar.xz holds MEMBER, and LINK (in the same folder) a symlink to it, as dpkg-deb
    writes them: every name under ./"""
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:xz") as t:
        info = tarfile.TarInfo("./" + member)
        info.size = len(data)
        t.addfile(info, io.BytesIO(data))
        if link:
            sym = tarfile.TarInfo("./" + link)
            sym.type, sym.linkname = tarfile.SYMTYPE, Path(member).name
            t.addfile(sym)
    out = b"!<arch>\n"
    for name, body in ((b"debian-binary", b"2.0\n"), (b"data.tar.xz", buf.getvalue())):
        out += (
            name.ljust(16)
            + b"0".ljust(12)
            + b"0".ljust(6)
            + b"0".ljust(6)
            + b"100644".ljust(8)
            + str(len(body)).encode().ljust(10)
            + b"`\n"
        )
        out += body + (b"\n" if len(body) & 1 else b"")
    path.write_bytes(out)


class Fixture:
    """A runtime, its inventory, and a spec built from it the way `spec` builds the real one (layouts tokenised)."""

    def __init__(self, top: Path) -> None:
        self.top = top
        self.runtime = top / "RuntimeRoot"
        runtime_tree(self.runtime)
        inv, self.pin = BL.tree_inventory(self.runtime)
        self.hashes = [i.get("h") for i in inv]
        self.rows = len(inv)
        self.by_path = {i["p"]: i["h"] for i in inv if i["t"] == "f"}
        self.index = {h: n for n, h in reversed(list(enumerate(self.hashes))) if h}
        self.spec = top / "spec"
        self.cache = top / "cache"
        (self.cache / "derive-inputs").mkdir(parents=True)
        self.lib = b"\xcf\xfa\xed\xfe ours"
        fake_deb(
            self.cache / "derive-inputs/pkg.deb",
            "usr/lib/aarch64-linux-gnu/libx.so",
            b"ELF lib",
        )
        self.expected: dict[str, bytes] = {}
        self.make()

    def tok(self, data: bytes) -> bytes:
        return KV.tokenise(data, self.index)

    def write(self, rel: str, data: bytes) -> None:
        p = self.spec / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)

    def make(self) -> None:
        cap = (REPO / CAP).read_bytes()
        ours = {
            "resources/Library/Frostline/cap.plist": {"tree": CAP, "sha256": sha(cap)},
            "resources/usr/lib/libFrostlineX.dylib": {
                "spec": "ours/libFrostlineX.dylib",
                "sha256": sha(self.lib),
            },
            "resources/usr/lib/v/libx.so": {
                "package": "p",
                "member": "usr/lib/aarch64-linux-gnu/libx.so",
                "sha256": sha(b"ELF lib"),
            },
        }
        self.write("ours/libFrostlineX.dylib", self.lib)
        sealed = {}
        for name in DI.TREES:
            src = (
                "usr/share/icu/icudt.dat"
                if name == "icu"
                else "System/Library/Fonts/A.ttc"
            )
            receipt = {
                "kind": "t",
                "resources": [{"relative": src, "sha256": self.by_path[src]}],
            }
            rtext = (json.dumps(receipt, indent=1, sort_keys=True) + "\n").encode()
            entries = [
                {"p": "bundle", "m": 0o755, "t_ns": T_NS, "k": "d"},
                {
                    "p": "bundle/" + Path(src).name,
                    "m": 0o444,
                    "t_ns": T_NS,
                    "k": "f",
                    "h": self.by_path[src],
                    "s": 1,
                    "src": "layer:" + src,
                },
                {
                    "p": "receipt.json",
                    "m": 0o444,
                    "t_ns": T_NS,
                    "k": "f",
                    "h": sha(rtext),
                    "s": len(rtext),
                    "src": "kit",
                },
            ]
            if name.startswith("additions"):
                entries += [
                    {"p": "resources", "m": 0o755, "t_ns": T_NS, "k": "d"},
                    {"p": "resources/usr", "m": 0o755, "t_ns": T_NS, "k": "d"},
                    {"p": "resources/usr/lib", "m": 0o755, "t_ns": T_NS, "k": "d"},
                    {
                        "p": "resources/usr/lib/libFrostlineX.dylib",
                        "m": 0o555,
                        "t_ns": T_NS,
                        "k": "f",
                        "h": "0" * 64,
                        "s": 0,
                        "src": "kit",
                    },
                    {"p": "resources/usr/lib/v", "m": 0o755, "t_ns": T_NS, "k": "d"},
                    {
                        "p": "resources/usr/lib/v/libx.so",
                        "m": 0o444,
                        "t_ns": T_NS,
                        "k": "f",
                        "h": "0" * 64,
                        "s": 0,
                        "src": "kit",
                    },
                    {"p": "resources/Library", "m": 0o755, "t_ns": T_NS, "k": "d"},
                    {
                        "p": "resources/Library/Frostline",
                        "m": 0o755,
                        "t_ns": T_NS,
                        "k": "d",
                    },
                    {
                        "p": "resources/Library/Frostline/cap.plist",
                        "m": 0o444,
                        "t_ns": T_NS,
                        "k": "f",
                        "h": "0" * 64,
                        "s": 0,
                        "src": "kit",
                    },
                ]
            if name == "additions-xct":
                entries.append(
                    {"p": "resources/Developer", "m": 0o755, "t_ns": T_NS, "k": "d"}
                )
                entries.append(
                    {
                        "p": "resources/Developer/XCTest",
                        "m": 0o444,
                        "t_ns": T_NS,
                        "k": "f",
                        "src": "xcode",
                    }
                )
            layout = {
                "name": name,
                "root_mode": 0o755,
                "root_t_ns": T_NS,
                "receipt_sha256": sha(rtext),
                "entries": entries,
            }
            self.write(f"{name}/files/receipt.json", self.tok(rtext))
            self.write(f"{name}/layout.json", self.tok(DI.compact(layout)))
            self.expected[name] = rtext
            if not name.startswith(
                "additions"
            ):  # a tree with no Frostline file but its receipt: its layout is the release's
                sealed[f"derive/{name}/layout.json"] = sha(DI.compact(layout))
        tail = "usr/share/icu/icudt.dat"
        combined = {
            "name": "runtime",
            "header": {},
            "trailer": {},
            "dropped": [],
            "entries": [
                {
                    "path": "Contents/Resources/RuntimeRoot/" + tail,
                    "type": "file",
                    "sha256": self.by_path[tail],
                    "src": "layer:" + tail,
                }
            ],
        }
        self.write("runtime/layout.json", self.tok(DI.compact(combined)))
        self.write(
            "runtime/receipt.template.json",
            self.tok(b'{"sha": "%s"}\n' % self.by_path[tail].encode()),
        )
        self.write("runtime-transfer/receipt.json", b"{}\n")
        self.write(
            "runtime-transfer/manifest.jsonl",
            self.tok(b'{"h": "%s"}\n' % self.by_path[tail].encode()),
        )
        sealed["infra/runtime-transfer/manifest.jsonl"] = sha(
            b'{"h": "%s"}\n' % self.by_path[tail].encode()
        )
        deb = self.cache / "derive-inputs/pkg.deb"
        files = {
            str(p.relative_to(self.spec)): sha(p.read_bytes())
            for p in sorted(self.spec.rglob("*"))
            if p.is_file()
        }
        spec = {
            "format": DI.SPEC_FORMAT,
            "from_release": "canon9.9",
            "runtime_build": BUILD,
            "inventory_rows": self.rows,
            "files": files,
            "sealed": sealed,
            "ours": ours,
            "packages": {
                "p": {
                    "file": "pkg.deb",
                    "url": deb.as_uri(),
                    "sha256": sha(deb.read_bytes()),
                    "bytes": deb.stat().st_size,
                }
            },
        }
        (self.spec / "spec.json").write_text(
            json.dumps(spec, indent=1, sort_keys=True) + "\n"
        )

    def row(self) -> dict:
        return {"build": BUILD, "version": VERSION, "inventory_sha256": self.pin}

    def derive(self, out: Path | None = None, **kw: object) -> dict:
        args: dict[str, object] = dict(
            runtime=self.runtime,
            out=out or self.top / "out",
            cache=self.cache,
            sdk=None,
            native=None,
            xct="omit",
            jobs=2,
            spec_dir=self.spec,
            row=self.row(),
            base_layer=REPO / "runtime/ui-runtime-inputs/base_layer.py",
        )
        args.update(kw)
        return DI.derive(**args)


class TheDerivedInputs(unittest.TestCase):
    def setUp(self) -> None:
        self.top = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.f = Fixture(self.top)

    def test_every_folder_of_the_inputs_format_is_written_with_hashes_back(
        self,
    ) -> None:
        top = self.f.derive()
        out = self.top / "out"
        self.assertEqual(top["fingerprint"], self.f.pin)
        self.assertEqual(top["differs_from_release"], [])
        for folder in [
            *DI.TREES.values(),
            "runtime-base",
            "runtime-combined",
            "runtime-transfer",
        ]:
            self.assertTrue((out / folder / "derive.json").is_file(), folder)
        for name, folder in DI.TREES.items():
            layout = json.loads((out / folder / "layout.json").read_text())
            self.assertNotIn("@L", json.dumps(layout))
            self.assertEqual(
                (out / folder / "files/receipt.json").read_bytes(),
                self.f.expected[name],
            )
            self.assertEqual(layout["receipt_sha256"], sha(self.f.expected[name]))
            rows = {e["p"]: e for e in layout["entries"]}
            if name.startswith(
                "additions"
            ):  # Frostline's own rows: the bytes written, from each source
                self.assertEqual(
                    rows["resources/usr/lib/libFrostlineX.dylib"]["h"], sha(self.f.lib)
                )
                self.assertEqual(
                    (out / folder / "files/resources/usr/lib/v/libx.so").read_bytes(),
                    b"ELF lib",
                )
                self.assertEqual(
                    rows["resources/Library/Frostline/cap.plist"]["s"],
                    (REPO / CAP).stat().st_size,
                )
            if name in DI.NO_TREE:
                self.assertFalse((out / folder / "tree").exists())
                continue
            tree = out / folder / "tree"
            src = (
                "usr/share/icu/icudt.dat"
                if name == "icu"
                else "System/Library/Fonts/A.ttc"
            )
            self.assertEqual(
                (tree / "bundle" / Path(src).name).read_bytes(),
                (self.f.runtime / src).read_bytes(),
            )
            self.assertEqual((tree / "bundle").stat().st_mtime_ns, T_NS)
            self.assertEqual(tree.stat().st_mtime_ns, T_NS)
        self.assertEqual(
            json.loads((out / "runtime-combined/layout.json").read_text())["entries"][
                0
            ]["sha256"],
            self.f.by_path["usr/share/icu/icudt.dat"],
        )
        inv = lzma.decompress((out / "runtime-base/inventory.jsonl.xz").read_bytes())
        self.assertEqual(sha(inv), self.f.pin)
        self.assertFalse((out / ".home").exists())
        rec = json.loads((out / "additions/derive.json").read_text())
        self.assertEqual(
            rec["files"]["layout.json"],
            sha((out / "additions/layout.json").read_bytes()),
        )

    def test_a_layout_that_differs_from_the_release_is_named(self) -> None:
        spec = json.loads((self.f.spec / "spec.json").read_text())
        spec["sealed"]["derive/icu/layout.json"] = "1" * 64
        (self.f.spec / "spec.json").write_text(json.dumps(spec))
        self.assertEqual(
            self.f.derive()["differs_from_release"], ["derive/icu/layout.json"]
        )

    def test_another_build_is_refused_naming_both(self) -> None:
        (
            self.f.runtime / "System/Library/CoreServices/SystemVersion.plist"
        ).write_bytes(
            plistlib.dumps({"ProductVersion": "1.0", "ProductBuildVersion": "1A1"})
        )
        with self.assertRaisesRegex(
            DI.Refused, rf"wants the iOS {VERSION} \({BUILD}\) .* is iOS 1.0 \(1A1\)"
        ):
            self.f.derive()

    def test_not_a_runtimeroot_is_refused(self) -> None:
        with self.assertRaisesRegex(DI.Refused, "is not a RuntimeRoot"):
            self.f.derive(runtime=self.f.runtime / "usr")

    def test_one_changed_byte_is_refused_by_the_fingerprint(self) -> None:
        p = self.f.runtime / "System/Library/Fonts/A.ttc"
        p.write_bytes(p.read_bytes()[:-1] + b"X")
        with self.assertRaisesRegex(
            DI.Refused, "differs from the runtime this kit is built for"
        ):
            self.f.derive()

    def test_a_file_the_layout_needs_and_the_runtime_lacks_is_named(self) -> None:
        lp = self.f.spec / "font/layout.json"
        layout = json.loads(KV.hydrate(lp.read_bytes(), self.f.hashes))
        layout["entries"][1]["src"] = "layer:System/Library/Fonts/Gone.ttc"
        lp.write_bytes(self.f.tok(DI.compact(layout)))
        spec = json.loads((self.f.spec / "spec.json").read_text())
        spec["files"]["font/layout.json"] = sha(lp.read_bytes())
        (self.f.spec / "spec.json").write_text(json.dumps(spec))
        with self.assertRaisesRegex(
            DI.Refused, "font: the runtime lacks 1 file.*Gone.ttc"
        ):
            self.f.derive()

    def test_an_output_folder_in_the_repository_or_not_empty_is_refused(self) -> None:
        with self.assertRaisesRegex(DI.Refused, "inside the repository"):
            self.f.derive(out=REPO / "canon/derived-test-never-made")
        self.assertFalse((REPO / "canon/derived-test-never-made").exists())
        full = self.top / "full"
        full.mkdir()
        (full / "x").write_text("x")
        with self.assertRaisesRegex(DI.Refused, "is not empty"):
            self.f.derive(out=full)

    def test_a_changed_spec_file_is_refused(self) -> None:
        (self.f.spec / "icu/layout.json").write_bytes(b"{}\n")
        with self.assertRaisesRegex(DI.Refused, "icu/layout.json differs from its pin"):
            self.f.derive()

    def test_a_cache_without_the_packages_names_fetch(self) -> None:
        (self.f.cache / "derive-inputs/pkg.deb").unlink()
        with self.assertRaisesRegex(
            DI.Refused, "lacks the pinned package p: run derive_inputs.py fetch"
        ):
            self.f.derive()

    def test_fetch_takes_the_pinned_file_only(self) -> None:
        deb = self.f.cache / "derive-inputs/pkg.deb"
        src = self.top / "pkg.deb"
        shutil.move(deb, src)
        spec = json.loads((self.f.spec / "spec.json").read_text())
        spec["packages"]["p"]["url"] = src.as_uri()
        DI.fetch(self.f.cache, spec)
        self.assertEqual(sha(deb.read_bytes()), spec["packages"]["p"]["sha256"])
        deb.unlink()
        src.write_bytes(b"other")
        with self.assertRaisesRegex(DI.Refused, "did not give the pinned file"):
            DI.fetch(self.f.cache, spec)
        self.assertFalse(deb.exists())

    def test_xctest_needs_an_sdk_of_the_pinned_version(self) -> None:
        with self.assertRaisesRegex(DI.Refused, "needs your Xcode simulator SDK"):
            self.f.derive(xct="build")
        sdk = self.top / "iPhoneSimulator.sdk"
        (sdk / "usr/lib").mkdir(parents=True)
        (sdk / "SDKSettings.json").write_text(json.dumps({"Version": "27.0"}))
        with self.assertRaisesRegex(
            DI.Refused, rf"{DI.sdk_link_version()} SDK; .* is 27.0"
        ):
            self.f.derive(xct="build", sdk=sdk)
        (sdk / "SDKSettings.json").write_text(
            json.dumps({"Version": DI.sdk_link_version()})
        )
        with self.assertRaisesRegex(DI.Refused, "no XCT_CLANG tool"):
            self.f.derive(xct="build", sdk=sdk, native=self.top / "nothing")


class TheCommittedSpec(unittest.TestCase):
    def test_every_spec_file_matches_its_pin_and_every_frostline_row_has_a_source(
        self,
    ) -> None:
        spec = DI.read_spec(DI.SPEC)
        self.assertEqual(spec["runtime_build"], "23F77")
        for name in [*DI.TREES, "runtime"]:
            self.assertIn(f"{name}/layout.json", spec["files"])
        for name in DI.TREES:
            layout = json.loads((DI.SPEC / name / "layout.json").read_text())
            for e in layout["entries"]:
                if e.get("src") == "kit" and e["p"] != "receipt.json":
                    self.assertIn(e["p"], spec["ours"], (name, e["p"]))
        for rel, src in spec["ours"].items():
            if "tree" in src:
                self.assertEqual(
                    sha((REPO / src["tree"]).read_bytes()), src["sha256"], rel
                )
            if "spec" in src:
                self.assertEqual(
                    sha((DI.SPEC / src["spec"]).read_bytes()), src["sha256"], rel
                )


class ThePinnedPackages(unittest.TestCase):
    def test_a_soname_link_is_read_as_the_file_it_names(self) -> None:
        """libvulkan1's libvulkan.so.1 is a link to libvulkan.so.1.3.275, both under ./ (lab 3 12-13: the link's folder lost
        its ./ and the file was not found)"""
        with tempfile.TemporaryDirectory() as d:
            cache = Path(d)
            (cache / "derive-inputs").mkdir()
            deb = cache / "derive-inputs/lib.deb"
            fake_deb(
                deb,
                "usr/lib/aarch64-linux-gnu/libx.so.1.3.275",
                b"the library",
                "usr/lib/aarch64-linux-gnu/libx.so.1",
            )
            pkg = {"file": "lib.deb", "sha256": sha(deb.read_bytes())}
            self.assertEqual(
                DI.deb_member(cache, pkg, "usr/lib/aarch64-linux-gnu/libx.so.1"),
                b"the library",
            )


if __name__ == "__main__":
    unittest.main()
