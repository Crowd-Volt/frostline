#!/usr/bin/env python3
"""Exact Mach-O load closure of simulator images inside one runtime root.

  closure.py --root RUNTIME_ROOT --start usr/lib/dyld_sim --start usr/lib/libSystem.B.dylib \
             --host-provided /usr/lib/system/libsystem_kernel.dylib ... --out NEW_FILE.json

Follows LC_LOAD_DYLIB, LC_LOAD_WEAK_DYLIB, LC_REEXPORT_DYLIB, LC_LOAD_UPWARD_DYLIB and
LC_LAZY_LOAD_DYLIB the way dyld_sim does with DYLD_ROOT_PATH: an absolute install
name is looked up under the root. Every path component is resolved by hand; a
relative symlink is followed only while it stays inside the root, and an
absolute symlink or an escape is reported, never followed. A dependency missing
from the root is accepted only if it is named with --host-provided; that
exception and every image that relies on it are recorded. Nothing is executed.
Python 3.9 standard library.
"""
import argparse
import hashlib
import json
import os
import posixpath
import re
import stat
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import macho  # noqa: E402

PATH_STRING = re.compile(rb"(?<![\w./-])(/(?:System|usr|Library|private|var|etc|bin|sbin|AppleInternal|Developer)"
                         rb"/[\x21-\x7e]{1,200})")


def sha256_bytes(b):
    return hashlib.sha256(b).hexdigest()


class Root:
    def __init__(self, root):
        self.root = os.path.abspath(root)

    def lstat(self, rel):
        try:
            return os.lstat(os.path.join(self.root, rel) if rel else self.root)
        except FileNotFoundError:
            return None

    def readlink(self, rel):
        return os.readlink(os.path.join(self.root, rel))

    def resolve(self, path, limit=40):
        """Resolve an absolute Darwin path inside the root without following escapes.

        Returns {"status", "file", "chain"}; status is one of found, missing,
        absolute-symlink, escape, loop, not-a-file."""
        if not path.startswith("/"):
            return {"status": "not-absolute", "file": None, "chain": []}
        parts = [p for p in path.split("/") if p not in ("", ".")]
        cur, chain, hops = [], [], 0
        while parts:
            c = parts.pop(0)
            if c == "..":
                if not cur:
                    return {"status": "escape", "file": None, "chain": chain}
                cur.pop()
                continue
            rel = "/".join(cur + [c])
            st = self.lstat(rel)
            if st is None:
                return {"status": "missing", "file": rel, "chain": chain}
            if stat.S_ISLNK(st.st_mode):
                hops += 1
                if hops > limit:
                    return {"status": "loop", "file": rel, "chain": chain}
                target = self.readlink(rel)
                chain.append({"link": rel, "target": target})
                if target.startswith("/"):
                    return {"status": "absolute-symlink", "file": rel, "chain": chain}
                parts = [p for p in target.split("/") if p not in ("", ".")] + parts
                continue
            if parts and not stat.S_ISDIR(st.st_mode):
                return {"status": "not-a-directory", "file": rel, "chain": chain}
            cur.append(c)
        rel = "/".join(cur)
        st = self.lstat(rel)
        if st is None or not stat.S_ISREG(st.st_mode):
            return {"status": "not-a-file", "file": rel, "chain": chain}
        return {"status": "found", "file": rel, "chain": chain}


def describe(rootobj, rel):
    full = os.path.join(rootobj.root, rel)
    data = open(full, "rb").read()
    img, sl = macho.arm64_image(data)
    d = {"file": rel, "bytes": len(data), "sha256": sha256_bytes(data), "slices": sl}
    if img is None:
        d["error"] = "no arm64 slice"
        return d, None
    d.update({"cputype": img.cputype, "cpusubtype": img.cpusubtype, "cpusubtype_caps": img.cpusubtype_caps,
              "filetype": macho.FILETYPES.get(img.filetype, img.filetype), "build": img.build,
              "id": img.id_dylib["path"] if img.id_dylib else None, "uuid": img.uuid,
              "rpaths": img.rpaths, "load_commands": img.commands})
    return d, img


def string_paths(img):
    """Absolute path strings in C-string sections (static evidence of possible runtime opens)."""
    found = set()
    for seg in img.segments:
        for s in seg["sections"]:
            if s["sectname"] in ("__cstring", "__const", "__oslogstring") and s["size"] and not s["zerofill"]:
                for m in PATH_STRING.finditer(img.section_bytes(s)):
                    found.add(m.group(1).split(b"\0")[0].decode("latin1"))
    return sorted(found)


def walk(root, starts, host_provided, skip_kinds=()):
    r = Root(root)
    images, order, problems, host_refs = {}, [], [], {}
    queue = [(s, None, "start") for s in starts]
    while queue:
        path, parent, kind = queue.pop(0)
        if path in images:
            continue
        res = r.resolve(path)
        if res["status"] != "found":
            if res["status"] == "missing" and path in host_provided:
                host_refs.setdefault(path, []).append({"by": parent, "kind": kind})
                continue
            if res["status"] == "missing" and kind == "weak":
                problems.append({"path": path, "by": parent, "kind": kind, "status": "weak-missing"})
                continue
            problems.append({"path": path, "by": parent, "kind": kind, "status": res["status"], "chain": res["chain"]})
            continue
        desc, img = describe(r, res["file"])
        desc.update({"install_path": path, "chain": res["chain"], "loaded_by": parent, "edge": kind})
        images[path] = desc
        order.append(path)
        if img is None:
            problems.append({"path": path, "status": "no-arm64-slice"})
            continue
        desc["dependencies"] = []
        for dep in img.dylibs:
            target = dep["path"]
            if target.startswith("@loader_path/"):
                target = posixpath.normpath(posixpath.join(posixpath.dirname(path), target[len("@loader_path/"):]))
            elif target.startswith("@"):
                problems.append({"path": target, "by": path, "kind": dep["kind"], "status": "unsupported-dynamic-path"})
                continue
            desc["dependencies"].append({"kind": dep["kind"], "path": target})
            if dep["kind"] not in skip_kinds:
                queue.append((target, path, dep["kind"]))
        desc["path_strings"] = string_paths(img)
    return r, images, order, problems, host_refs


def tool_identity():
    import subprocess
    ident = {"component": "runtime/arm-bootstrap", "file": "closure.py"}
    try:
        git = lambda *a: subprocess.run(["git", "-C", HERE] + list(a), check=True, stdout=subprocess.PIPE,
                                        stderr=subprocess.DEVNULL).stdout.decode().strip()
        ident["commit"] = git("log", "-1", "--format=%H", "--", ".")
        ident["dirty"] = bool(git("status", "--porcelain", "--", "."))
        ident["closure_py_blob"] = git("hash-object", os.path.join(HERE, "closure.py"))
        ident["macho_py_blob"] = git("hash-object", os.path.join(HERE, "macho.py"))
    except Exception as exc:  # recorded, not fatal
        ident["error"] = str(exc)
    return ident


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--root", required=True, help="the runtime root (RuntimeRoot)")
    ap.add_argument("--start", action="append", required=True, help="root-relative path of a starting image")
    ap.add_argument("--host-provided", action="append", default=[], help="absolute install name supplied by the host")
    ap.add_argument("--bundle-prefix", default="Contents/Resources/RuntimeRoot",
                    help="prefix of the root inside the acquired bundle, for subset paths")
    ap.add_argument("--out", required=True)
    args = ap.parse_args()
    starts = ["/" + s.lstrip("/") for s in args.start]
    r, images, order, problems, host_refs = walk(args.root, starts, set(args.host_provided))
    _, layer_images, layer_order, _, _ = walk(args.root, starts, set(args.host_provided), skip_kinds=("upward",))
    fatal = [p for p in problems if p["status"] != "weak-missing"]
    unused_exceptions = sorted(set(args.host_provided) - set(host_refs))

    def members_of(paths):
        out = []
        for p in paths:
            d = images[p]
            for link in d["chain"]:
                out.append(link["link"])
            out.append(d["file"])
        return out

    layer_set = set(layer_order)
    tier1 = members_of(layer_order)
    tier2 = members_of([p for p in order if p not in layer_set])
    seen, ordered = set(), []
    for tier, items in (("libsystem-layer", tier1), ("launch-closure-rest", tier2)):
        for m in items:
            if m not in seen:
                seen.add(m)
                ordered.append({"path": posixpath.join(args.bundle_prefix, m), "tier": tier})
    referenced = {}
    for p in order:
        for s in images[p].get("path_strings", []):
            res = r.resolve(s)
            referenced.setdefault(s, {"status": res["status"], "file": res["file"], "by": []})["by"].append(p)
    cut_upward = sorted({(p, dep["path"]) for p in layer_order for dep in images[p].get("dependencies", [])
                         if dep["kind"] == "upward" and dep["path"] not in layer_set})
    tiers = {
        "libsystem-layer": {"images": len(layer_order), "bytes": sum(images[p]["bytes"] for p in layer_order),
                            "definition": "start images plus load, reexport, weak and lazy edges, not crossing upward "
                                          "edges; not launchable by itself",
                            "upward_edges_not_followed": [{"from": a, "to": b} for a, b in cut_upward]},
        "launch-closure": {"images": len(order), "bytes": sum(images[p]["bytes"] for p in order),
                           "definition": "every edge kind, as dyld_sim loads it; the set a launch needs"},
    }
    result = {
        "schema": 1, "kind": "simruntime-load-closure", "root": r.root, "starts": starts, "tool": tool_identity(),
        "host_provided_declared": sorted(args.host_provided),
        "host_provided_used": {k: v for k, v in sorted(host_refs.items())},
        "host_provided_unused": unused_exceptions,
        "images": [images[p] for p in order], "image_count": len(order), "tiers": tiers,
        "problems": problems, "complete": not fatal and not unused_exceptions,
        "subset_members": ordered,
        "referenced_path_strings": referenced,
        "notes": [
            "launch closure = load, weak, reexport, upward and lazy dylib commands from the start images, resolved under "
            "the root; weak dependencies that exist are included because dyld loads them",
            "subset_members lists the files and symlinks dyld_sim would open, libSystem layer first; ancestors are implied",
            "referenced_path_strings are static C strings that look like absolute paths; they are evidence of possible "
            "runtime opens, not a proven runtime file list",
        ],
    }
    with open(args.out, "x") as f:
        json.dump(result, f, indent=1, sort_keys=True)
        f.write("\n")
    print(json.dumps({"complete": result["complete"], "problems": len(problems),
                      "tiers": {k: (v["images"], v["bytes"]) for k, v in tiers.items()},
                      "host_provided_used": sorted(host_refs), "subset_members": len(ordered)}))
    return 0 if result["complete"] else 1


if __name__ == "__main__":
    sys.exit(main())
