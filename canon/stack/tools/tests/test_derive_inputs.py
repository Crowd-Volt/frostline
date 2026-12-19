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
                "build": "libFrostlineX.dylib",
                "sha256": sha(self.lib),
            },
            "resources/usr/lib/v/libx.so": {
                "package": "p",
                "member": "usr/lib/aarch64-linux-gnu/libx.so",
                "sha256": sha(b"ELF lib"),
            },
        }
        sealed = {}
        for name in DI.TREES:
            src = (
                "usr/share/icu/icudt.dat"
                if name == "icu"
                else "System/Library/Fonts/A.ttc"
            )
            rows = [{"relative": src, "sha256": self.by_path[src]}]
            if name.startswith("additions"):
                rows.append(
                    {
                        "relative": "usr/lib/libFrostlineX.dylib",
                        "sha256": sha(self.lib),
                        "size": len(self.lib),
                    }
                )
            receipt = {"kind": "t", "resources": rows}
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

    def built(self) -> Path:
        """build_ours.py's out folder holding the pinned dylib (the spec carries none)"""
        folder = self.top / "built-pinned"
        if not folder.is_dir():
            ours_build(folder, {"libFrostlineX.dylib": self.lib})
        return folder

    def derive(self, out: Path | None = None, **kw: object) -> dict:
        args: dict[str, object] = dict(
            ours=self.built(),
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

    def test_a_file_changed_from_the_release_is_no_longer_sealed(self) -> None:
        """spec and repin drop a changed file's sealed pin; a hand edit that names a file changed and keeps its sealed pin makes
        every derive say it differs from the release (12-14: #2817 left derive/runtime/receipt.template.json sealed at
        4.38.36's bytes, and the kit build from derived inputs stopped at make_kit)"""
        spec = DI.read_spec(DI.SPEC)
        kit = {
            rel: "infra/" + rel
            if rel.startswith("runtime-transfer/")
            else "derive/" + rel
            for rel in spec["changed_from_release"]
        }
        self.assertEqual(sorted(k for k in kit.values() if k in spec["sealed"]), [])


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


def ours_build(
    folder: Path, files: dict[str, bytes], layer_stamp: object = False
) -> Path:
    """build_ours.py's out folder: the files and a build-ours.json that names them."""
    folder.mkdir(parents=True)
    outputs = {}
    for name, data in files.items():
        (folder / name).write_bytes(data)
        outputs[name] = {"sha256": sha(data), "size": len(data)}
    (folder / "build-ours.json").write_text(
        json.dumps(
            {
                "format": DI.OURS_BUILD_FORMAT,
                "outputs": outputs,
                "layer_stamp": layer_stamp,
            }
        )
    )
    return folder


class OurDylibs(unittest.TestCase):
    """--ours: a build of this tree's dylibs enters the trees only when it equals the pins, unless --ours-not-release says
    otherwise, and derive.json says which."""

    TREE = "resources/usr/lib/libFrostlineX.dylib"

    def setUp(self) -> None:
        self.top = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.f = Fixture(self.top)

    def tree_file(self, out: Path, rel: str) -> bytes:
        return (out / DI.TREES["additions"] / "files" / rel).read_bytes()

    def test_without_ours_derive_refuses_the_spec_carries_no_dylib(self) -> None:
        with self.assertRaisesRegex(
            DI.Refused, "carries no copy: build them .*build_ours.py.* --ours DIR/out"
        ):
            self.f.derive(ours=None)
        self.assertFalse((self.top / "out/derive.json").exists())
        self.assertEqual(list(self.f.spec.rglob("*.dylib")), [])

    def test_a_build_equal_to_the_pins_is_taken_and_recorded_as_built(self) -> None:
        b = ours_build(self.top / "b", {"libFrostlineX.dylib": self.f.lib})
        top = self.f.derive(ours=b)
        self.assertEqual(top["ours"]["source"], DI.BUILT_EQUAL)
        self.assertEqual(
            top["ours"]["files"][self.TREE],
            {"sha256": sha(self.f.lib), "pin": sha(self.f.lib), "from": "built"},
        )
        self.assertEqual(self.tree_file(self.top / "out", self.TREE), self.f.lib)
        self.assertEqual(
            self.tree_file(self.top / "out", "receipt.json"),
            self.f.expected["additions"],
        )
        on_disk = json.loads((self.top / "out/derive.json").read_text())
        self.assertEqual(
            on_disk["ours"]["build_record_sha256"],
            sha((b / "build-ours.json").read_bytes()),
        )

    def test_a_build_that_differs_from_a_pin_is_refused_by_default(self) -> None:
        b = ours_build(self.top / "b", {"libFrostlineX.dylib": b"other sources"})
        with self.assertRaisesRegex(DI.Refused, "--ours-not-release"):
            self.f.derive(ours=b)
        self.assertFalse((self.top / "out/derive.json").exists())

    def test_not_release_takes_it_rewrites_the_receipts_and_says_so(self) -> None:
        other = b"other sources"
        b = ours_build(self.top / "b", {"libFrostlineX.dylib": other})
        top = self.f.derive(ours=b, ours_not_release=True)
        self.assertEqual(top["ours"]["source"], DI.BUILT_NOT_RELEASE)
        self.assertEqual(top["ours"]["differ_from_pins"], ["libFrostlineX.dylib"])
        out = self.top / "out"
        # the marker is not only in the top record: every place the file went is named, and every folder says so
        for name in ("additions", "additions-car", "additions-glass", "additions-xct"):
            self.assertIn(
                f"derive/{name}/files/{self.TREE}", top["differs_from_release"]
            )
        for folder in top["folders"]:
            rec = json.loads((out / folder / "derive.json").read_text())
            self.assertEqual(rec["ours"], DI.BUILT_NOT_RELEASE, folder)
        self.assertEqual(self.tree_file(out, self.TREE), other)
        for name in ("additions", "additions-car", "additions-glass", "additions-xct"):
            receipt = json.loads(
                (out / DI.TREES[name] / "files/receipt.json").read_bytes()
            )
            row = next(
                r
                for r in receipt["resources"]
                if r["relative"] == "usr/lib/libFrostlineX.dylib"
            )
            self.assertEqual(
                (row["sha256"], row["size"]), (sha(other), len(other)), name
            )
            self.assertIn(DI.BUILT_NOT_RELEASE, row["origin"])
            layout = json.loads((out / DI.TREES[name] / "layout.json").read_bytes())
            rsha = sha((out / DI.TREES[name] / "files/receipt.json").read_bytes())
            self.assertEqual(layout["receipt_sha256"], rsha, name)

    def test_not_release_without_ours_is_refused(self) -> None:
        with self.assertRaisesRegex(DI.Refused, "needs --ours"):
            self.f.derive(ours=None, ours_not_release=True)

    def test_a_dylib_the_build_lacks_is_refused_not_taken_from_the_pins(self) -> None:
        b = ours_build(self.top / "b", {})
        with self.assertRaisesRegex(DI.Refused, "the build has no libFrostlineX.dylib"):
            self.f.derive(ours=b)

    def test_a_stamped_overlay_build_or_a_record_without_the_field_is_refused(
        self,
    ) -> None:
        for i, stamp in enumerate((True, None)):
            b = ours_build(
                self.top / f"b{i}", {"libFrostlineX.dylib": self.f.lib}, stamp
            )
            with self.assertRaisesRegex(DI.Refused, "labctl's overlay"):
                self.f.derive(ours=b, ours_not_release=True)

    def test_a_stamped_dylib_is_refused_whatever_its_record_says(self) -> None:
        stamped = b"macho fl-layer-sources:" + b"0" * 64
        b = ours_build(self.top / "b", {"libFrostlineX.dylib": stamped})
        with self.assertRaisesRegex(DI.Refused, "carries a layer stamp"):
            self.f.derive(ours=b, ours_not_release=True)

    def test_a_build_equal_to_the_pins_marks_every_folder_built_equal(self) -> None:
        top = self.f.derive()
        for folder in top["folders"]:
            rec = json.loads((self.top / "out" / folder / "derive.json").read_text())
            self.assertEqual(rec["ours"], DI.BUILT_EQUAL, folder)

    def test_a_file_changed_after_its_record_is_refused(self) -> None:
        b = ours_build(self.top / "b", {"libFrostlineX.dylib": self.f.lib})
        (b / "libFrostlineX.dylib").write_bytes(b"swapped")
        with self.assertRaisesRegex(DI.Refused, "build-ours.json says"):
            self.f.derive(ours=b, ours_not_release=True)

    def test_a_symlink_or_fifo_in_the_build_is_refused(self) -> None:
        b = ours_build(self.top / "b", {"libFrostlineX.dylib": self.f.lib})
        real = self.top / "real.dylib"
        real.write_bytes(self.f.lib)
        (b / "libFrostlineX.dylib").unlink()
        (b / "libFrostlineX.dylib").symlink_to(real)
        with self.assertRaisesRegex(DI.Refused, "regular file"):
            self.f.derive(ours=b)
        (b / "libFrostlineX.dylib").unlink()
        os.mkfifo(b / "libFrostlineX.dylib")
        with self.assertRaisesRegex(DI.Refused, "regular file"):
            self.f.derive(ours=b)

    def test_a_record_naming_a_file_the_spec_lacks_is_refused(self) -> None:
        b = ours_build(
            self.top / "b", {"libFrostlineX.dylib": self.f.lib, "libExtra.dylib": b"x"}
        )
        with self.assertRaisesRegex(DI.Refused, "libExtra.dylib"):
            self.f.derive(ours=b)


if __name__ == "__main__":
    unittest.main()


class SpecRepinFollowsTheRelease(unittest.TestCase):
    """derive_inputs.py spec: our dylibs are re-pinned to the release's bytes only when the train's build_ours.py build of
    the release's sources made exactly those bytes."""

    LIB = "resources/usr/lib/libFrostlineX.dylib"

    def setUp(self) -> None:
        self.top = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.kit, self.sealed, self.out = (
            self.top / "kit",
            self.top / "sealed",
            self.top / "spec",
        )
        (self.kit / "derive").mkdir(parents=True)
        (self.kit / "derive/TOKENS.json").write_text(
            json.dumps({"files": {}, "inventory_rows": 0})
        )
        (self.kit / "infra/runtime-transfer").mkdir(parents=True)
        for rel in ("receipt.json", "manifest.jsonl"):
            (self.kit / "infra/runtime-transfer" / rel).write_text("{}")
        (self.kit / "stack").mkdir()
        (self.kit / "stack/core.json").write_text(
            json.dumps({"runtime_base": {"runtime_build": "23F77"}})
        )
        (self.sealed / "stack").mkdir(parents=True)
        (self.sealed / "stack/KIT-VERSION.json").write_text(
            json.dumps({"release": "canon4.38.99"})
        )
        self.shipped = b"the release's dylib"
        lib = self.sealed / "derive/additions/files" / self.LIB
        lib.parent.mkdir(parents=True)
        lib.write_bytes(self.shipped)
        self.old = {
            self.LIB: {
                "build": "libFrostlineX.dylib",
                "sha256": sha(b"the last release's"),
            }
        }

    def spec(self, built: bytes) -> dict:
        b = ours_build(self.top / "b", {"libFrostlineX.dylib": built})
        return DI.make_spec(self.kit, self.sealed, self.out, self.old, {}, b)

    def test_the_pin_follows_a_release_its_sources_build(self) -> None:
        spec = self.spec(self.shipped)
        self.assertEqual(
            spec["ours"][self.LIB],
            {"build": "libFrostlineX.dylib", "sha256": sha(self.shipped)},
        )
        self.assertEqual(
            list(self.out.rglob("*.dylib")),
            [],
            "the spec pins the dylib, it carries no copy",
        )
        self.assertEqual(spec["format"], DI.SPEC_FORMAT)
        self.assertEqual(
            self.old[self.LIB]["sha256"],
            sha(b"the last release's"),
            "the old table is not edited",
        )

    def test_a_binary_the_old_table_carries_as_a_spec_file_is_refused(self) -> None:
        """SEC-2933 F2: a carried file is judged by its bytes, so a dylib the table still names as `spec` is refused"""
        self.shipped = b"\xcf\xfa\xed\xfe the release's dylib"
        (self.sealed / "derive/additions/files" / self.LIB).write_bytes(self.shipped)
        self.old[self.LIB] = {
            "spec": "ours/libFrostlineX.dylib",
            "sha256": sha(self.shipped),
        }
        with self.assertRaisesRegex(
            DI.Refused, "is a binary: the spec carries text only"
        ):
            self.spec(self.shipped)
        self.assertFalse((self.out / "ours/libFrostlineX.dylib").exists())

    def test_a_release_whose_sources_build_other_bytes_is_refused(self) -> None:
        with self.assertRaisesRegex(DI.Refused, "its sources build"):
            self.spec(b"what the sources build")
        self.assertFalse((self.out / "spec.json").exists())

    def test_a_stamped_or_missing_build_is_refused(self) -> None:
        b = ours_build(self.top / "s", {"libFrostlineX.dylib": self.shipped}, True)
        with self.assertRaisesRegex(DI.Refused, "unstamped"):
            DI.make_spec(self.kit, self.sealed, self.out, self.old, {}, b)
        b = ours_build(self.top / "m", {})
        with self.assertRaisesRegex(DI.Refused, "the build has no libFrostlineX.dylib"):
            DI.make_spec(self.kit, self.sealed, self.out, self.old, {}, b)


class RepinFromTheBuild(unittest.TestCase):
    """derive_inputs.py repin: the committed spec's dylib pins set to an unstamped build's, so that a build of the same
    sources is then "built, equal to the release's pins". Runs on a copy of the committed spec."""

    def setUp(self) -> None:
        self.top = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.spec_dir = self.top / "derive-spec"
        shutil.copytree(DI.SPEC, self.spec_dir)
        self.spec = DI.read_spec(self.spec_dir)
        # the spec carries no dylib: stand-in bytes for a build, first re-pinned so that it is "the pinned build"
        self.pinned = {
            src["build"]: b"a build of " + src["build"].encode()
            for src in self.spec["ours"].values()
            if "build" in src
        }
        DI.repin(self.spec_dir, ours_build(self.top / "first", self.pinned))
        self.spec = DI.read_spec(self.spec_dir)
        self.indium = "libFrostlineIndiumMetal.dylib"
        self.new = self.pinned[self.indium] + b"another build"

    def build(self, name: str, **change: bytes) -> Path:
        return ours_build(self.top / name, dict(self.pinned, **change))

    def test_the_committed_spec_carries_no_dylib(self) -> None:
        self.assertEqual(sorted(p.name for p in DI.SPEC.rglob("*.dylib")), [])
        binaries = sorted(
            str(p)
            for p in DI.SPEC.rglob("*")
            if p.is_file() and DI.binary(p.read_bytes())
        )
        self.assertEqual(
            binaries, [], "the derive spec carries text only, whatever a file is named"
        )
        spec = DI.read_spec(DI.SPEC)
        self.assertEqual(spec["format"], DI.SPEC_FORMAT)
        dylibs = {r: s for r, s in spec["ours"].items() if r.endswith(".dylib")}
        self.assertEqual(len(dylibs), 5)
        for rel, src in dylibs.items():
            self.assertEqual(set(src), {"build", "sha256"}, rel)
            self.assertEqual(src["build"], rel.rsplit("/", 1)[1])
        self.assertFalse([r for r in spec["files"] if r.endswith(".dylib")])
        # lavapipe is built too (build_ours.py, LLVM 19), never taken from Ubuntu's mesa-vulkan-drivers (LLVM 20)
        lvp = spec["ours"]["resources/usr/lib/frostline-vulkan/libvulkan_lvp.so"]
        self.assertEqual(
            (lvp["build"], set(lvp) - {"origin"}),
            ("libvulkan_lvp.so", {"build", "sha256"}),
        )
        self.assertNotIn("mesa-vulkan-drivers", spec["packages"])

    def test_a_format_1_spec_is_refused(self) -> None:
        raw = json.loads((self.spec_dir / "spec.json").read_text())
        raw["format"] = "frostline-derive-spec-1"
        (self.spec_dir / "spec.json").write_text(json.dumps(raw))
        with self.assertRaisesRegex(
            DI.Refused, "format 'frostline-derive-spec-1', this script reads"
        ):
            DI.read_spec(self.spec_dir)

    def test_a_mach_o_under_any_name_is_refused(self) -> None:
        """SEC-2933 F2 (M9): a Mach-O pinned in `files` and named as a `spec` source, without .dylib in its name"""
        committed = (self.spec_dir / "spec.json").read_text()
        for magic in (b"\xcf\xfa\xed\xfe", b"\xca\xfe\xba\xbe", b"text, then a \0"):
            raw = json.loads(committed)
            data = (
                magic + b" a built file"
            )  # no NUL past the magic: the magic alone says binary
            (self.spec_dir / "ours/libFrostlineExtra").write_bytes(data)
            raw["files"]["ours/libFrostlineExtra"] = sha(data)
            raw["ours"]["resources/usr/lib/libFrostlineExtra"] = {
                "spec": "ours/libFrostlineExtra",
                "sha256": sha(data),
            }
            (self.spec_dir / "spec.json").write_text(json.dumps(raw))
            with self.assertRaisesRegex(
                DI.Refused, "derive spec file ours/libFrostlineExtra is a binary"
            ):
                DI.read_spec(self.spec_dir)

    def test_a_built_dylib_is_never_read_from_the_spec(self) -> None:
        """the second line behind derive's --ours refusal: a `build` entry with no build is refused, not read"""
        rel = "resources/usr/lib/" + self.indium
        with self.assertRaisesRegex(DI.Refused, "is built, not carried"):
            DI.ours_bytes(self.spec, self.spec_dir, self.top, rel)

    def test_a_format_2_spec_that_carries_a_dylib_is_refused(self) -> None:
        raw = json.loads((self.spec_dir / "spec.json").read_text())
        raw["ours"]["resources/usr/lib/" + self.indium] = {
            "spec": "ours/" + self.indium,
            "sha256": "ab" * 32,
        }
        (self.spec_dir / "spec.json").write_text(json.dumps(raw))
        with self.assertRaisesRegex(
            DI.Refused, "come from spec files spec.json does not pin"
        ):
            DI.read_spec(self.spec_dir)

    def test_the_changed_dylib_is_repinned_everywhere_it_is_listed(self) -> None:
        b = self.build("b", **{self.indium: self.new})
        with self.assertRaisesRegex(DI.Refused, "a build of other sources"):
            DI.read_ours_build(b, self.spec, False)
        self.assertEqual(DI.repin(self.spec_dir, b), [self.indium])
        spec = DI.read_spec(
            self.spec_dir
        )  # every file the spec pins still hashes as pinned
        rel = "resources/usr/lib/" + self.indium
        self.assertEqual(spec["ours"][rel]["sha256"], sha(self.new))
        self.assertEqual(
            DI.read_ours_build(b, spec, False)[1]["source"], DI.BUILT_EQUAL
        )
        rows = 0
        for tree in DI.TREES:
            receipt = self.spec_dir / tree / "files/receipt.json"
            if not receipt.is_file():
                continue
            for r in json.loads(receipt.read_text()).get("resources", []):
                if r["relative"] == "usr/lib/" + self.indium:
                    rows += 1
                    self.assertEqual(
                        (r["sha256"], r["size"]), (sha(self.new), len(self.new))
                    )
                    self.assertIn(f"build {sha(self.new)[:8]}", r["origin"])
            for e in json.loads((self.spec_dir / tree / "layout.json").read_text())[
                "entries"
            ]:
                if e["p"] == rel:
                    self.assertEqual((e["h"], e["s"]), (sha(self.new), len(self.new)))
        self.assertGreater(rows, 0)
        rels = {
            src["build"]: rel for rel, src in spec["ours"].items() if "build" in src
        }
        for name, data in self.pinned.items():
            if name != self.indium:
                self.assertEqual(spec["ours"][rels[name]]["sha256"], sha(data))
        self.assertEqual(
            DI.repin(self.spec_dir, b), [], "a second re-pin changes nothing"
        )

    def test_a_build_of_the_pinned_sources_changes_nothing(self) -> None:
        before = (self.spec_dir / "spec.json").read_bytes()
        self.assertEqual(DI.repin(self.spec_dir, self.build("b")), [])
        self.assertEqual(
            json.loads((self.spec_dir / "spec.json").read_bytes()), json.loads(before)
        )

    def test_a_stamped_or_partial_build_is_refused_and_nothing_written(self) -> None:
        before = (self.spec_dir / "spec.json").read_bytes()
        stamped = ours_build(
            self.top / "s", dict(self.pinned, **{self.indium: self.new}), True
        )
        with self.assertRaisesRegex(DI.Refused, "unstamped"):
            DI.repin(self.spec_dir, stamped)
        partial = dict(self.pinned)
        del partial[self.indium]
        with self.assertRaisesRegex(DI.Refused, "the spec pins"):
            DI.repin(self.spec_dir, ours_build(self.top / "p", partial))
        self.assertEqual((self.spec_dir / "spec.json").read_bytes(), before)
