#!/usr/bin/env python3
"""Verify and safely extract a simulator runtime acquisition (Linux side).

  verify_extract.py extract --transfer DIR --dest NEW_DIR [--receipt-sha256 HEX]
  verify_extract.py verify  --transfer DIR --tree DIR --out NEW_FILE [--receipt-sha256 HEX]
  verify_extract.py extract-prefix --transfer DIR --dest NEW_DIR [--receipt-sha256 HEX]

extract checks receipt.json, manifest.jsonl.xz and every part against the
receipt, decompresses the parts as one stream, and extracts the tar under
NEW_DIR/simruntime. Each tar member must equal the next manifest entry.
Extraction only uses directory file descriptors opened with O_NOFOLLOW, never
writes through a symlink, never replaces an existing path, and keeps symlink
text (including absolute Darwin targets) exactly as recorded. Afterwards the
tree is re-walked and compared with the manifest independently of the tar.

verify repeats only that independent comparison for an existing tree, so the
acquisition can be checked on Linux with the Mac off.

extract-prefix handles a transfer that is still arriving: it uses the parts
present from part-00000 onward whose hashes equal the receipt, extracts every
archive member that is complete in that prefix, verifies those entries against
the manifest, and records the result as partial. Standard library only.
"""
import argparse
import datetime
import hashlib
import io
import json
import lzma
import os
import stat
import sys
import tarfile

CHUNK = 1 << 20
TYPES = {tarfile.DIRTYPE: "dir", tarfile.REGTYPE: "file", tarfile.AREGTYPE: "file",
         tarfile.SYMTYPE: "symlink", tarfile.LNKTYPE: "hardlink"}
DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC


class Reject(Exception):
    pass


def utc_now():
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(CHUNK), b""):
            h.update(block)
    return h.hexdigest()


def split_member(name):
    """Relative path components; anything that could leave the root is rejected."""
    if not name or name.startswith("/") or "\0" in name:
        raise Reject("unsafe member name %r" % name)
    parts = name.split("/")
    if any(p in ("", ".", "..") for p in parts):
        raise Reject("unsafe member name %r" % name)
    return parts


class SafeTree:
    """Creates entries below one root through O_NOFOLLOW directory descriptors."""
    CACHE_MAX, CACHE_DROP = 256, 128  # past CACHE_MAX open directories, close the oldest CACHE_DROP

    def __init__(self, root):
        os.mkdir(root, 0o700)
        self.root_fd = os.open(root, DIR_FLAGS)
        self.cache = {}
        self.dirs = []

    def dir_fd(self, parts):
        key = "/".join(parts)
        if not parts:
            return self.root_fd
        fd = self.cache.get(key)
        if fd is None:
            parent = self.dir_fd(parts[:-1])
            try:
                fd = os.open(parts[-1], DIR_FLAGS, dir_fd=parent)
            except OSError as exc:
                raise Reject("parent %r is not a real directory: %s" % (key, exc))
            if len(self.cache) > self.CACHE_MAX:
                for k in list(self.cache)[:self.CACHE_DROP]:
                    os.close(self.cache.pop(k))
            self.cache[key] = fd
        return fd

    def mkdir(self, parts, mode, mtime_ns):
        os.mkdir(parts[-1], 0o700, dir_fd=self.dir_fd(parts[:-1]))
        self.dirs.append((parts, mode, mtime_ns))

    def write_file(self, parts, stream, size, mode, mtime_ns):
        fd = os.open(parts[-1], os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600,
                     dir_fd=self.dir_fd(parts[:-1]))
        h, left = hashlib.sha256(), size
        try:
            while left:
                block = stream.read(min(CHUNK, left))
                if not block:
                    raise Reject("truncated member data")
                h.update(block)
                os.write(fd, block) if len(block) < 65536 else _write_all(fd, block)
                left -= len(block)
            os.fchmod(fd, stat.S_IMODE(mode))
            os.utime(fd, ns=(mtime_ns, mtime_ns))
        finally:
            os.close(fd)
        return h.hexdigest()

    def symlink(self, parts, target, mtime_ns):
        parent = self.dir_fd(parts[:-1])
        os.symlink(target, parts[-1], dir_fd=parent)
        os.utime(parts[-1], ns=(mtime_ns, mtime_ns), dir_fd=parent, follow_symlinks=False)

    def held(self, parts):
        """An owned duplicate of a directory descriptor, the caller closes it. Unlike the cached
        descriptor it stays open, and keeps its number, while later lookups evict cache entries."""
        return os.dup(self.dir_fd(parts))

    def hardlink(self, parts, target_parts):
        # Two directories are needed at once: looking up the destination can evict and close the
        # source's cached descriptor, whose number the next directory opened may then reuse.
        src_parent = self.held(target_parts[:-1])
        try:
            dst_parent = self.held(parts[:-1])
            try:
                st = os.stat(target_parts[-1], dir_fd=src_parent, follow_symlinks=False)
                if not stat.S_ISREG(st.st_mode):
                    raise Reject("hardlink target is not a regular file: %s" % "/".join(target_parts))
                os.link(target_parts[-1], parts[-1], src_dir_fd=src_parent, dst_dir_fd=dst_parent,
                        follow_symlinks=False)
                made = os.stat(parts[-1], dir_fd=dst_parent, follow_symlinks=False)
                if not stat.S_ISREG(made.st_mode) or (made.st_dev, made.st_ino) != (st.st_dev, st.st_ino):
                    raise Reject("hardlink %s is not the target's inode" % "/".join(parts))
            finally:
                os.close(dst_parent)
        finally:
            os.close(src_parent)

    def finish(self, root_mode, root_mtime_ns):
        for fd in self.cache.values():
            os.close(fd)
        self.cache.clear()
        for parts, mode, mtime_ns in sorted(self.dirs, key=lambda d: -len(d[0])):
            fd = os.open(parts[-1], DIR_FLAGS, dir_fd=self.dir_fd(parts[:-1]))
            os.fchmod(fd, stat.S_IMODE(mode))
            os.utime(fd, ns=(mtime_ns, mtime_ns))
            os.close(fd)
            for k in [k for k in self.cache if k == "/".join(parts) or k.startswith("/".join(parts) + "/")]:
                os.close(self.cache.pop(k))
        os.fchmod(self.root_fd, stat.S_IMODE(root_mode))
        os.utime(self.root_fd, ns=(root_mtime_ns, root_mtime_ns))
        os.close(self.root_fd)


def _write_all(fd, data):
    view = memoryview(data)
    while view:
        n = os.write(fd, view)
        view = view[n:]


class PartsReader(io.RawIOBase):
    """Concatenates the parts in order and re-checks each part's hash while reading."""

    def __init__(self, partdir, parts):
        self.partdir, self.parts, self.index = partdir, list(parts), -1
        self.f = None
        self.next_part()

    def next_part(self):
        if self.f:
            p = self.parts[self.index]
            if self.h.hexdigest() != p["sha256"] or self.n != p["bytes"]:
                raise Reject("part changed while reading: %s" % p["name"])
            self.f.close()
        self.index += 1
        self.f = None
        if self.index < len(self.parts):
            self.f = open(os.path.join(self.partdir, self.parts[self.index]["name"]), "rb")
            self.h, self.n = hashlib.sha256(), 0

    def readable(self):
        return True

    def readinto(self, buf):
        while self.f:
            n = self.f.readinto(buf)
            if n:
                self.h.update(memoryview(buf)[:n])
                self.n += n
                return n
            self.next_part()
        return 0


class HashingStream(io.RawIOBase):
    def __init__(self, inner):
        self.inner, self.hash, self.size = inner, hashlib.sha256(), 0

    def readable(self):
        return True

    def readinto(self, buf):
        # read1: return what is decodable now instead of forcing a full buffer, so a
        # truncated prefix still yields every complete byte before EOFError.
        data = self.inner.read1(len(buf))
        n = len(data)
        buf[:n] = data
        self.hash.update(data)
        self.size += n
        return n


def load_transfer(transfer, receipt_sha256=None):
    receipt_path = os.path.join(transfer, "receipt.json")
    actual = sha256_file(receipt_path)
    if receipt_sha256 and actual != receipt_sha256:
        raise Reject("receipt.json sha256 %s != pinned %s" % (actual, receipt_sha256))
    with open(receipt_path) as f:
        receipt = json.load(f)
    m = receipt["manifest"]
    xz_path = os.path.join(transfer, m["xz_name"])
    if sha256_file(xz_path) != m["xz_sha256"]:
        raise Reject("manifest.jsonl.xz hash mismatch")
    with lzma.open(xz_path, "rb") as f:
        raw = f.read()
    if hashlib.sha256(raw).hexdigest() != m["sha256"]:
        raise Reject("manifest.jsonl hash mismatch")
    lines = raw.decode("utf-8").splitlines()
    header, entries, trailer = json.loads(lines[0]), [json.loads(x) for x in lines[1:-1]], json.loads(lines[-1])
    if header.get("kind") != "simruntime-manifest" or not trailer.get("trailer"):
        raise Reject("manifest framing")
    if len(entries) != m["entries"] or trailer["tar_sha256"] != receipt["archive"]["tar_sha256"]:
        raise Reject("manifest does not match receipt")
    return receipt, actual, header, entries, trailer


def check_parts(transfer, receipt):
    partdir = os.path.join(transfer, "parts")
    expected = {p["name"] for p in receipt["archive"]["parts"]}
    present = set(os.listdir(partdir))
    stray = sorted(present - expected)
    missing = sorted(expected - present)
    if missing:
        raise Reject("missing parts: %s" % missing[:5])
    total = hashlib.sha256()
    for p in receipt["archive"]["parts"]:
        path = os.path.join(partdir, p["name"])
        st = os.lstat(path)
        if not stat.S_ISREG(st.st_mode) or st.st_size != p["bytes"]:
            raise Reject("part size/type mismatch: %s" % p["name"])
        h = hashlib.sha256()
        with open(path, "rb") as f:
            for block in iter(lambda: f.read(CHUNK), b""):
                h.update(block)
                total.update(block)
        if h.hexdigest() != p["sha256"] or p.get("remote_sha256", p["sha256"]) != p["sha256"]:
            raise Reject("part hash mismatch: %s" % p["name"])
    if total.hexdigest() != receipt["archive"]["xz_sha256"]:
        raise Reject("concatenated parts do not match the archive hash")
    return stray


def extract(args):
    receipt, receipt_sha, header, entries, trailer = load_transfer(args.transfer, args.receipt_sha256)
    stray = check_parts(args.transfer, receipt)
    os.mkdir(args.dest, 0o700)
    root = os.path.join(args.dest, "simruntime")
    tree = SafeTree(root)
    parts_reader = PartsReader(os.path.join(args.transfer, "parts"), receipt["archive"]["parts"])
    tar_stream = HashingStream(lzma.LZMAFile(io.BufferedReader(parts_reader, CHUNK)))
    counts = {"dir": 0, "file": 0, "symlink": 0, "hardlink": 0}
    with tarfile.open(fileobj=io.BufferedReader(tar_stream, CHUNK), mode="r|", encoding="utf-8") as tf:
        it = iter(entries)
        for member in tf:
            e = next(it, None)
            if e is None:
                raise Reject("archive has more members than the manifest: %r" % member.name)
            parts = split_member(member.name)
            kind = TYPES.get(member.type)
            if member.name != e["path"] or kind != e["type"]:
                raise Reject("member %r/%s != manifest %r/%s" % (member.name, kind, e["path"], e["type"]))
            if stat.S_IMODE(e["mode"]) != member.mode:
                raise Reject("mode mismatch: %s" % e["path"])
            if kind == "dir":
                tree.mkdir(parts, e["mode"], e["mtime_ns"])
            elif kind == "file":
                if member.size != e["size"]:
                    raise Reject("size mismatch: %s" % e["path"])
                digest = tree.write_file(parts, tf.extractfile(member), member.size, e["mode"], e["mtime_ns"])
                if digest != e["sha256"]:
                    raise Reject("content mismatch: %s" % e["path"])
            elif kind == "symlink":
                if member.linkname != e["target"]:
                    raise Reject("symlink text mismatch: %s" % e["path"])
                tree.symlink(parts, member.linkname, e["mtime_ns"])
            elif kind == "hardlink":
                if member.linkname != e["target"]:
                    raise Reject("hardlink target mismatch: %s" % e["path"])
                tree.hardlink(parts, split_member(member.linkname))
            counts[kind] += 1
        if next(it, None) is not None:
            raise Reject("manifest has entries missing from the archive")
    while tar_stream.read(CHUNK):
        pass
    if tar_stream.hash.hexdigest() != receipt["archive"]["tar_sha256"] or tar_stream.size != receipt["archive"]["tar_bytes"]:
        raise Reject("tar stream hash mismatch")
    if counts != trailer["counts"]:
        raise Reject("counts %s != manifest %s" % (counts, trailer["counts"]))
    tree.finish(trailer["root"]["mode"], trailer["root"]["mtime_ns"])
    check = verify_tree(root, entries, trailer)
    result = {
        "schema": 1, "kind": "simruntime-extraction", "checked_utc": utc_now(),
        "tool": tool_identity(), "acquisition_id": receipt["acquisition_id"],
        "receipt_sha256": receipt_sha, "receipt_pinned": bool(args.receipt_sha256),
        "manifest_sha256": receipt["manifest"]["sha256"], "tar_sha256": tar_stream.hash.hexdigest(),
        "xz_sha256": receipt["archive"]["xz_sha256"], "parts": len(receipt["archive"]["parts"]),
        "stray_files_in_transfer": stray, "extracted_counts": counts, "tree": root,
        "source_system_version": receipt["source"]["system_version"]["content"],
        "excluded_contents": trailer["excluded_contents"], "verification": check,
        "pass": check["pass"] and not stray,
        "execution": "none: files were extracted and hashed only",
    }
    out = os.path.join(args.dest, "extraction.json")
    with open(out, "x") as f:
        json.dump(result, f, indent=1, sort_keys=True)
        f.write("\n")
    os.chmod(args.dest, 0o555)
    print(json.dumps({"pass": result["pass"], "counts": counts, "mismatches": check["mismatch_count"],
                      "tree": root, "result": out}))
    return 0 if result["pass"] else 1


def verify_tree(root, entries, trailer, prefix=False):
    """Independent comparison of an extracted tree with the manifest (or a prefix of it)."""
    rootb = os.fsencode(root)
    bad, seen = [], set()
    inode_of = {}

    def note(kind, path, detail=""):
        bad.append({"kind": kind, "path": path, "detail": detail})

    for e in entries:
        rel = os.fsencode(e["path"])
        seen.add(rel)
        full = os.path.join(rootb, rel)
        try:
            st = os.lstat(full)
        except OSError as exc:
            note("missing", e["path"], str(exc))
            continue
        want = {"dir": stat.S_ISDIR, "file": stat.S_ISREG, "hardlink": stat.S_ISREG, "symlink": stat.S_ISLNK}[e["type"]]
        if not want(st.st_mode):
            note("type", e["path"])
            continue
        if e["type"] == "symlink":
            if os.fsdecode(os.readlink(full)) != e["target"]:
                note("symlink-text", e["path"])
        elif stat.S_IMODE(st.st_mode) != stat.S_IMODE(e["mode"]):
            note("mode", e["path"], "%o != %o" % (stat.S_IMODE(st.st_mode), stat.S_IMODE(e["mode"])))
        if st.st_mtime_ns != e["mtime_ns"]:
            note("mtime", e["path"])
        if e["type"] == "file":
            inode_of[e["path"]] = st.st_ino
            if st.st_size != e["size"] or sha256_file(full) != e["sha256"]:
                note("content", e["path"])
        elif e["type"] == "hardlink":
            if inode_of.get(e["target"]) != st.st_ino:
                note("hardlink", e["path"], "not linked to %s" % e["target"])
    extra = []
    excluded = {os.fsencode(d["path"]) for d in trailer["excluded_contents"]}
    for dp, dns, fns in os.walk(rootb):
        rd = os.path.relpath(dp, rootb)
        rd = b"" if rd == b"." else rd
        for x in dns + fns:
            r = os.path.join(rd, x) if rd else x
            if r not in seen:
                extra.append(os.fsdecode(r))
    root_st = os.lstat(rootb)
    if stat.S_IMODE(root_st.st_mode) != stat.S_IMODE(trailer["root"]["mode"]):
        note("mode", "")
    limits = []
    for d in excluded:
        if prefix and d not in seen:
            continue
        if any(p.startswith(d + b"/") for p in seen):
            note("excluded-has-manifest-children", os.fsdecode(d))
        try:
            if os.listdir(os.path.join(rootb, d)):
                note("excluded-not-empty", os.fsdecode(d))
        except PermissionError as exc:
            # The recorded mode itself denies the owner; emptiness then rests on the
            # manifest having no children and on extraction creating only manifest paths.
            limits.append({"path": os.fsdecode(d), "detail": "not listable under its recorded mode: %s" % exc})
    return {"entries": len(entries), "mismatch_count": len(bad), "mismatches": bad[:100],
            "unlisted_count": len(extra), "unlisted": extra[:100], "pass": not bad and not extra,
            "limits": limits,
            "not_compared": ["ownership", "symlink permission bits (Linux symlinks are 0777)", "xattrs"]}


def extract_prefix(args):
    receipt, receipt_sha, header, entries, trailer = load_transfer(args.transfer, args.receipt_sha256)
    partdir = os.path.join(args.transfer, "parts")
    avail = []
    for p in receipt["archive"]["parts"]:
        path = os.path.join(partdir, p["name"])
        if not os.path.isfile(path) or os.path.getsize(path) != p["bytes"] or sha256_file(path) != p["sha256"]:
            break
        avail.append(p)
    if not avail:
        raise Reject("part-00000 is not present with its receipt hash")
    os.mkdir(args.dest, 0o700)
    root = os.path.join(args.dest, "simruntime")
    tree = SafeTree(root)
    stream = HashingStream(lzma.LZMAFile(io.BufferedReader(PartsReader(partdir, avail), CHUNK)))
    done, stop = 0, "all parts present: archive complete"
    tf = tarfile.open(fileobj=io.BufferedReader(stream, CHUNK), mode="r|", encoding="utf-8")
    try:
        for member in tf:
            e = entries[done]
            parts = split_member(member.name)
            kind = TYPES.get(member.type)
            if member.name != e["path"] or kind != e["type"] or stat.S_IMODE(e["mode"]) != member.mode:
                raise Reject("member %r does not match manifest entry %r" % (member.name, e["path"]))
            if kind == "dir":
                tree.mkdir(parts, e["mode"], e["mtime_ns"])
            elif kind == "file":
                try:
                    digest = tree.write_file(parts, tf.extractfile(member), member.size, e["mode"], e["mtime_ns"])
                except (EOFError, tarfile.ReadError, lzma.LZMAError, Reject):
                    os.unlink(parts[-1], dir_fd=tree.dir_fd(parts[:-1]))
                    raise EOFError("member data runs past the available parts: %s" % e["path"])
                if digest != e["sha256"]:
                    raise Reject("content mismatch: %s" % e["path"])
            elif kind == "symlink":
                if member.linkname != e["target"]:
                    raise Reject("symlink text mismatch: %s" % e["path"])
                tree.symlink(parts, member.linkname, e["mtime_ns"])
            elif kind == "hardlink":
                if member.linkname != e["target"]:
                    raise Reject("hardlink target mismatch: %s" % e["path"])
                tree.hardlink(parts, split_member(member.linkname))
            done += 1
    except (EOFError, tarfile.ReadError, lzma.LZMAError) as exc:
        stop = "end of available data: %s" % exc
    tree.finish(trailer["root"]["mode"], trailer["root"]["mtime_ns"])
    check = verify_tree(root, entries[:done], trailer, prefix=True)
    complete = done == len(entries)
    result = {
        "schema": 1, "kind": "simruntime-prefix-extraction", "checked_utc": utc_now(), "tool": tool_identity(),
        "acquisition_id": receipt["acquisition_id"], "receipt_sha256": receipt_sha,
        "receipt_pinned": bool(args.receipt_sha256), "manifest_sha256": receipt["manifest"]["sha256"],
        "parts_used": [p["name"] for p in avail], "parts_total": len(receipt["archive"]["parts"]),
        "entries_extracted": done, "entries_total": len(entries),
        "last_entry": entries[done - 1]["path"] if done else None, "stop": stop, "complete": complete,
        "tree": root, "verification": check, "pass": check["pass"],
        "scope_note": "partial unless complete is true: only the first entries_extracted manifest entries exist here; "
                      "each was checked against the pinned manifest",
        "execution": "none: files were extracted and hashed only",
    }
    out = os.path.join(args.dest, "extraction.json")
    with open(out, "x") as f:
        json.dump(result, f, indent=1, sort_keys=True)
        f.write("\n")
    os.chmod(args.dest, 0o555)
    print(json.dumps({"pass": result["pass"], "entries": "%d/%d" % (done, len(entries)),
                      "parts": "%d/%d" % (len(avail), len(receipt["archive"]["parts"])), "result": out}))
    return 0 if result["pass"] else 1


def tool_identity():
    here = os.path.dirname(os.path.abspath(__file__))
    ident = {"path": here}
    try:
        import subprocess
        git = lambda *a: subprocess.run(["git", "-C", here] + list(a), check=True, stdout=subprocess.PIPE,
                                        stderr=subprocess.DEVNULL).stdout.decode().strip()
        ident["commit"] = git("rev-parse", "HEAD")
        ident["dirty"] = bool(git("status", "--porcelain", "--", "."))
        ident["verify_extract_blob"] = git("hash-object", os.path.join(here, "verify_extract.py"))
    except Exception as exc:  # recorded, not fatal: the receipt still pins every input
        ident["error"] = str(exc)
    return ident


def verify(args):
    receipt, receipt_sha, header, entries, trailer = load_transfer(args.transfer, args.receipt_sha256)
    check = verify_tree(args.tree, entries, trailer)
    result = {"schema": 1, "kind": "simruntime-reverification", "checked_utc": utc_now(), "tool": tool_identity(),
              "acquisition_id": receipt["acquisition_id"], "receipt_sha256": receipt_sha,
              "manifest_sha256": receipt["manifest"]["sha256"], "tree": os.path.abspath(args.tree),
              "verification": check, "pass": check["pass"]}
    with open(args.out, "x") as f:
        json.dump(result, f, indent=1, sort_keys=True)
        f.write("\n")
    print(json.dumps({"pass": result["pass"], "mismatches": check["mismatch_count"], "unlisted": check["unlisted_count"]}))
    return 0 if result["pass"] else 1


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    x = sub.add_parser("extract")
    x.add_argument("--transfer", required=True)
    x.add_argument("--dest", required=True, help="new directory; must not exist")
    x.add_argument("--receipt-sha256")
    xp = sub.add_parser("extract-prefix")
    xp.add_argument("--transfer", required=True)
    xp.add_argument("--dest", required=True, help="new directory; must not exist")
    xp.add_argument("--receipt-sha256")
    v = sub.add_parser("verify")
    v.add_argument("--transfer", required=True)
    v.add_argument("--tree", required=True)
    v.add_argument("--out", required=True, help="new file; must not exist")
    v.add_argument("--receipt-sha256")
    args = ap.parse_args()
    try:
        return {"extract": extract, "extract-prefix": extract_prefix, "verify": verify}[args.cmd](args)
    except Reject as exc:
        print("REJECTED: %s" % exc, file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
