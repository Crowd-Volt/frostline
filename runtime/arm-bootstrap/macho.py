"""Bounds-checked Mach-O reader for arm64 simulator images. Standard library only.

Parses thin and fat files, load commands, segments and sections, dylib
references, build versions, symbol tables, export tries, chained-fixup and
dyld-info imports, function starts and data-in-code ranges. Offsets into the
file (slices, segments, sections, link-edit tables, strings) are checked
against the slice, and malformed input there raises MachOError. Load commands
are checked against sizeofcmds, but a command's fixed fields are read without
checking them against that command's own cmdsize.
"""
import struct

FAT_MAGIC, FAT_MAGIC_64, MH_MAGIC_64 = 0xCAFEBABE, 0xCAFEBABF, 0xFEEDFACF
CPU_TYPE_ARM64 = 0x0100000C
CPU_SUBTYPE_MASK = 0x00FFFFFF
FILETYPES = {1: "object", 2: "execute", 6: "dylib", 7: "dylinker", 8: "bundle", 9: "dylib_stub", 0xB: "kext"}
PLATFORMS = {1: "macos", 2: "ios", 6: "maccatalyst", 7: "iossimulator"}
LC_REQ_DYLD = 0x80000000
LC = {
    0x1: "SEGMENT", 0x2: "SYMTAB", 0x4: "THREAD", 0x5: "UNIXTHREAD", 0xB: "DYSYMTAB", 0xC: "LOAD_DYLIB",
    0xD: "ID_DYLIB", 0xE: "LOAD_DYLINKER", 0xF: "ID_DYLINKER", 0x19: "SEGMENT_64", 0x1B: "UUID",
    0x1D: "CODE_SIGNATURE", 0x1E: "SEGMENT_SPLIT_INFO", 0x20: "LAZY_LOAD_DYLIB", 0x22: "DYLD_INFO",
    0x24: "VERSION_MIN_MACOSX", 0x25: "VERSION_MIN_IPHONEOS", 0x26: "FUNCTION_STARTS", 0x27: "DYLD_ENVIRONMENT",
    0x29: "DATA_IN_CODE", 0x2A: "SOURCE_VERSION", 0x2B: "DYLIB_CODE_SIGN_DRS", 0x2C: "ENCRYPTION_INFO_64",
    0x2E: "LINKER_OPTIMIZATION_HINT", 0x32: "BUILD_VERSION", 0x35: "FILESET_ENTRY", 0x36: "ATOM_INFO",
    0x18 | LC_REQ_DYLD: "LOAD_WEAK_DYLIB", 0x1C | LC_REQ_DYLD: "RPATH", 0x1F | LC_REQ_DYLD: "REEXPORT_DYLIB",
    0x22 | LC_REQ_DYLD: "DYLD_INFO_ONLY", 0x23 | LC_REQ_DYLD: "LOAD_UPWARD_DYLIB", 0x28 | LC_REQ_DYLD: "MAIN",
    0x33 | LC_REQ_DYLD: "DYLD_EXPORTS_TRIE", 0x34 | LC_REQ_DYLD: "DYLD_CHAINED_FIXUPS",
}
DYLIB_KINDS = {"LOAD_DYLIB": "load", "LOAD_WEAK_DYLIB": "weak", "REEXPORT_DYLIB": "reexport",
               "LOAD_UPWARD_DYLIB": "upward", "LAZY_LOAD_DYLIB": "lazy"}
S_ATTR_PURE_INSTRUCTIONS, S_ATTR_SOME_INSTRUCTIONS = 0x80000000, 0x00000400
S_ZEROFILL_TYPES = {0x1, 0xC, 0x12}  # S_ZEROFILL, S_GB_ZEROFILL, S_THREAD_LOCAL_ZEROFILL
VM_PROT_EXECUTE = 0x4
EXPORT_SYMBOL_FLAGS_REEXPORT, EXPORT_SYMBOL_FLAGS_STUB_AND_RESOLVER = 0x08, 0x10


class MachOError(Exception):
    pass


def uleb(data, p, end):
    result = shift = 0
    while True:
        if p >= end:
            raise MachOError("uleb128 runs past its table")
        b = data[p]
        p += 1
        result |= (b & 0x7F) << shift
        shift += 7
        if not b & 0x80:
            return result, p
        if shift > 63:
            raise MachOError("uleb128 too long")


def sleb(data, p, end):
    result = shift = 0
    while True:
        if p >= end:
            raise MachOError("sleb128 runs past its table")
        b = data[p]
        p += 1
        result |= (b & 0x7F) << shift
        shift += 7
        if not b & 0x80:
            if b & 0x40:
                result -= 1 << shift
            return result, p


def cstr(data, p, end):
    q = data.find(b"\0", p, end)
    if q < 0:
        raise MachOError("unterminated string")
    return data[p:q].decode("utf-8", "surrogateescape"), q + 1


def slices(data):
    """[(cputype, cpusubtype_full, offset, size)] for thin or fat input."""
    if len(data) < 8:
        raise MachOError("too short")
    magic = struct.unpack_from(">I", data, 0)[0]
    if magic in (FAT_MAGIC, FAT_MAGIC_64):
        n = struct.unpack_from(">I", data, 4)[0]
        if n > 64:
            raise MachOError("implausible fat arch count %d" % n)
        out = []
        for i in range(n):
            if magic == FAT_MAGIC:
                cpu, sub, off, size, _ = struct.unpack_from(">IIIII", data, 8 + i * 20)
            else:
                cpu, sub, off, size, _, _ = struct.unpack_from(">IIQQII", data, 8 + i * 32)
            if off + size > len(data):
                raise MachOError("fat slice outside file")
            out.append((cpu, sub, off, size))
        return out
    if struct.unpack_from("<I", data, 0)[0] == MH_MAGIC_64:
        cpu, sub = struct.unpack_from("<II", data, 4)
        return [(cpu, sub, 0, len(data))]
    raise MachOError("not a 64-bit Mach-O or fat file")


class Image:
    """One 64-bit little-endian slice."""

    def __init__(self, data, offset=0, size=None):
        self.data, self.base = data, offset
        self.size = len(data) - offset if size is None else size
        self.end = offset + self.size
        if self.size < 32 or struct.unpack_from("<I", data, offset)[0] != MH_MAGIC_64:
            raise MachOError("not a 64-bit Mach-O slice")
        (_, self.cputype, sub, self.filetype, self.ncmds, self.sizeofcmds, self.flags,
         _) = struct.unpack_from("<IIIIIIII", data, offset)
        self.cpusubtype, self.cpusubtype_caps = sub & CPU_SUBTYPE_MASK, sub >> 24
        if 32 + self.sizeofcmds > self.size:
            raise MachOError("load commands exceed file")
        self.commands, self.segments, self.dylibs, self.rpaths = [], [], [], []
        self.build = None
        self.id_dylib = self.dylinker = self.uuid = self.entry = None
        self.linkedit = {}
        self.parse_commands()

    def rel(self, off, size, what):
        """File offset (slice relative) checked to lie in this slice."""
        if off < 0 or size < 0 or off + size > self.size:
            raise MachOError("%s outside the slice: off=%d size=%d" % (what, off, size))
        return self.base + off

    def parse_commands(self):
        d, p, stop = self.data, self.base + 32, self.base + 32 + self.sizeofcmds
        for i in range(self.ncmds):
            if p + 8 > stop:
                raise MachOError("load command %d header past sizeofcmds" % i)
            cmd, cmdsize = struct.unpack_from("<II", d, p)
            if cmdsize < 8 or cmdsize % 8 or p + cmdsize > stop:
                raise MachOError("load command %d bad size %d" % (i, cmdsize))
            name = LC.get(cmd, "0x%x" % cmd)
            self.commands.append(name)
            body = (p, p + cmdsize)
            if name == "SEGMENT_64":
                self.parse_segment(*body)
            elif name in DYLIB_KINDS or name == "ID_DYLIB":
                noff, ts, cur, compat = struct.unpack_from("<IIII", d, p + 8)
                if noff >= cmdsize:
                    raise MachOError("dylib name offset outside command")
                path, _ = cstr(d, p + noff, p + cmdsize)
                if name == "ID_DYLIB":
                    self.id_dylib = {"path": path, "current": cur, "compat": compat}
                else:
                    self.dylibs.append({"kind": DYLIB_KINDS[name], "path": path, "current": cur, "compat": compat})
            elif name in ("LOAD_DYLINKER", "ID_DYLINKER"):
                noff = struct.unpack_from("<I", d, p + 8)[0]
                path, _ = cstr(d, p + noff, p + cmdsize)
                self.dylinker = {"kind": name, "path": path}
            elif name == "RPATH":
                noff = struct.unpack_from("<I", d, p + 8)[0]
                self.rpaths.append(cstr(d, p + noff, p + cmdsize)[0])
            elif name == "BUILD_VERSION":
                plat, minos, sdk, ntools = struct.unpack_from("<IIII", d, p + 8)
                self.build = {"platform": PLATFORMS.get(plat, plat), "platform_id": plat,
                              "minos": ver(minos), "sdk": ver(sdk)}
            elif name in ("VERSION_MIN_IPHONEOS", "VERSION_MIN_MACOSX") and self.build is None:
                v, s = struct.unpack_from("<II", d, p + 8)
                self.build = {"platform": name, "minos": ver(v), "sdk": ver(s)}
            elif name == "UUID":
                self.uuid = d[p + 8:p + 24].hex()
            elif name == "MAIN":
                self.entry = {"kind": "main", "entryoff": struct.unpack_from("<Q", d, p + 8)[0]}
            elif name == "UNIXTHREAD":
                self.entry = {"kind": "unixthread"}
            elif name in ("SYMTAB",):
                symoff, nsyms, stroff, strsize = struct.unpack_from("<IIII", d, p + 8)
                self.rel(symoff, nsyms * 16, "symtab")
                self.rel(stroff, strsize, "string table")
                self.linkedit["symtab"] = (symoff, nsyms, stroff, strsize)
            elif name in ("DYLD_INFO", "DYLD_INFO_ONLY"):
                vals = struct.unpack_from("<10I", d, p + 8)
                for key, (o, s) in zip(("rebase", "bind", "weak_bind", "lazy_bind", "export"),
                                       zip(vals[0::2], vals[1::2])):
                    if s:
                        self.rel(o, s, "dyld_info " + key)
                        self.linkedit["dyld_info_" + key] = (o, s)
            elif name in ("DYLD_EXPORTS_TRIE", "DYLD_CHAINED_FIXUPS", "FUNCTION_STARTS", "DATA_IN_CODE",
                          "CODE_SIGNATURE", "SEGMENT_SPLIT_INFO"):
                o, s = struct.unpack_from("<II", d, p + 8)
                self.rel(o, s, name)
                self.linkedit[name.lower()] = (o, s)
            p += cmdsize

    def parse_segment(self, p, stop):
        d = self.data
        segname = d[p + 8:p + 24].rstrip(b"\0").decode("latin1")
        vmaddr, vmsize, fileoff, filesize, maxprot, initprot, nsects, flags = struct.unpack_from(
            "<QQQQiiII", d, p + 24)
        if 72 + nsects * 80 > stop - p:
            raise MachOError("segment %s sections exceed command" % segname)
        if filesize:
            self.rel(fileoff, filesize, "segment " + segname)
        if filesize > vmsize:
            raise MachOError("segment %s filesize > vmsize" % segname)
        seg = {"name": segname, "vmaddr": vmaddr, "vmsize": vmsize, "fileoff": fileoff, "filesize": filesize,
               "maxprot": maxprot, "initprot": initprot, "sections": []}
        for s in range(nsects):
            q = p + 72 + s * 80
            sect = d[q:q + 16].rstrip(b"\0").decode("latin1")
            addr, size, off, align, reloff, nreloc, sflags = struct.unpack_from("<QQIIIII", d, q + 32)
            kind = sflags & 0xFF
            zerofill = kind in S_ZEROFILL_TYPES
            if not (vmaddr <= addr and addr + size <= vmaddr + vmsize):
                raise MachOError("section %s,%s outside its segment" % (segname, sect))
            if size and not zerofill:
                self.rel(off, size, "section %s,%s" % (segname, sect))
                if not (fileoff <= off and off + size <= fileoff + filesize):
                    raise MachOError("section %s,%s file range outside segment" % (segname, sect))
            seg["sections"].append({"segname": segname, "sectname": sect, "addr": addr, "size": size,
                                    "offset": off, "flags": sflags, "zerofill": zerofill,
                                    "instructions": bool(sflags & (S_ATTR_PURE_INSTRUCTIONS | S_ATTR_SOME_INSTRUCTIONS))})
        self.segments.append(seg)

    # ---- address mapping -------------------------------------------------
    def text_vmaddr(self):
        for s in self.segments:
            if s["name"] == "__TEXT":
                return s["vmaddr"]
        return 0

    def code_sections(self):
        """Sections that may hold instructions, in executable segments, with file bytes."""
        out = []
        for seg in self.segments:
            if not (seg["initprot"] | seg["maxprot"]) & VM_PROT_EXECUTE:
                continue
            for s in seg["sections"]:
                if s["instructions"] and s["size"] and not s["zerofill"]:
                    out.append(s)
        return out

    def section_bytes(self, s):
        start = self.rel(s["offset"], s["size"], "section")
        return self.data[start:start + s["size"]]

    # ---- link-edit tables ------------------------------------------------
    def table(self, key):
        o, s = self.linkedit[key]
        start = self.rel(o, s, key)
        return start, start + s

    def function_starts(self):
        """Sorted function start addresses (vmaddr)."""
        if "function_starts" not in self.linkedit:
            return []
        p, end = self.table("function_starts")
        addr, out = self.text_vmaddr(), []
        while p < end:
            delta, p = uleb(self.data, p, end)
            if delta == 0:
                break
            addr += delta
            out.append(addr)
        return out

    def data_in_code(self):
        """[(file_offset_relative_to_slice, length, kind)]."""
        if "data_in_code" not in self.linkedit:
            return []
        p, end = self.table("data_in_code")
        if (end - p) % 8:
            raise MachOError("data_in_code size not a multiple of 8")
        return [struct.unpack_from("<IHH", self.data, q) for q in range(p, end, 8)]

    def symbols(self):
        """{address: name} for defined section symbols (locals included when present)."""
        if "symtab" not in self.linkedit:
            return {}
        symoff, nsyms, stroff, strsize = self.linkedit["symtab"]
        d, out = self.data, {}
        sbase, send = self.base + stroff, self.base + stroff + strsize
        for i in range(nsyms):
            strx, ntype, nsect, ndesc, value = struct.unpack_from("<IBBHQ", d, self.base + symoff + i * 16)
            if ntype & 0xE0 or (ntype & 0x0E) != 0x0E or strx >= strsize:
                continue  # stabs, or not N_SECT
            name, _ = cstr(d, sbase + strx, send)
            out.setdefault(value, name)
        return out

    def undefined_symbols(self):
        if "symtab" not in self.linkedit:
            return []
        symoff, nsyms, stroff, strsize = self.linkedit["symtab"]
        d, out = self.data, []
        sbase, send = self.base + stroff, self.base + stroff + strsize
        for i in range(nsyms):
            strx, ntype, nsect, ndesc, value = struct.unpack_from("<IBBHQ", d, self.base + symoff + i * 16)
            if ntype & 0xE0 or (ntype & 0x0E) != 0 or not ntype & 0x01 or strx >= strsize:
                continue
            out.append({"name": cstr(d, sbase + strx, send)[0], "ordinal": (ndesc >> 8) & 0xFF})
        return out

    def exports(self):
        """{name: {"flags", "reexport": (ordinal, imported_name) or None}} from the export trie."""
        key = "dyld_exports_trie" if "dyld_exports_trie" in self.linkedit else "dyld_info_export"
        if key not in self.linkedit:
            return {}
        start, end = self.table(key)
        d, out, seen = self.data, {}, set()
        stack = [(start, "")]
        while stack:
            node, prefix = stack.pop()
            if node in seen:
                raise MachOError("export trie cycle")
            seen.add(node)
            if not start <= node < end:
                raise MachOError("export trie node outside table")
            term, p = uleb(d, node, end)
            if term:
                q, info_end = p, p + term
                if info_end > end:
                    raise MachOError("export info outside table")
                flags, q = uleb(d, q, info_end)
                entry = {"flags": flags, "reexport": None}
                if flags & EXPORT_SYMBOL_FLAGS_REEXPORT:
                    ordinal, q = uleb(d, q, info_end)
                    name, q = cstr(d, q, info_end)
                    entry["reexport"] = (ordinal, name or prefix)
                out[prefix] = entry
                p = info_end
            nchild = d[p]
            p += 1
            for _ in range(nchild):
                edge, p = cstr(d, p, end)
                child, p = uleb(d, p, end)
                stack.append((start + child, prefix + edge))
        return out

    def imports(self):
        """[{"name", "ordinal", "weak"}] from chained fixups, or bind opcodes."""
        if "dyld_chained_fixups" in self.linkedit:
            return self.chained_imports()
        out = []
        for key in ("dyld_info_bind", "dyld_info_weak_bind", "dyld_info_lazy_bind"):
            if key in self.linkedit:
                out.extend(self.bind_imports(key))
        if not out:
            out = [{"name": u["name"], "ordinal": u["ordinal"], "weak": False} for u in self.undefined_symbols()]
        return out

    def chained_imports(self):
        start, end = self.table("dyld_chained_fixups")
        d = self.data
        (version, starts_off, imports_off, symbols_off, count, fmt,
         sym_fmt) = struct.unpack_from("<IIIIIII", d, start)
        if sym_fmt != 0:
            raise MachOError("compressed chained-fixup symbol names are not supported")
        width = {1: 4, 2: 8, 3: 16}.get(fmt)
        if width is None:
            raise MachOError("unknown chained import format %d" % fmt)
        if start + imports_off + count * width > end or start + symbols_off > end:
            raise MachOError("chained imports outside table")
        out = []
        for i in range(count):
            q = start + imports_off + i * width
            if fmt == 1:
                raw = struct.unpack_from("<I", d, q)[0]
                ordinal, weak, name_off = raw & 0xFF, (raw >> 8) & 1, raw >> 9
                if ordinal > 0xF0:
                    ordinal -= 0x100
            elif fmt == 2:
                raw = struct.unpack_from("<I", d, q)[0]
                ordinal, weak, name_off = raw & 0xFF, (raw >> 8) & 1, raw >> 9
                if ordinal > 0xF0:
                    ordinal -= 0x100
            else:
                raw = struct.unpack_from("<Q", d, q)[0]
                ordinal, weak, name_off = raw & 0xFFFF, (raw >> 16) & 1, raw >> 32
                if ordinal > 0xFFF0:
                    ordinal -= 0x10000
            name, _ = cstr(d, start + symbols_off + name_off, end)
            out.append({"name": name, "ordinal": ordinal, "weak": bool(weak)})
        return out

    def bind_imports(self, key):
        start, end = self.table(key)
        d, p, out = self.data, start, []
        ordinal, name, weak = 0, None, False
        while p < end:
            b = d[p]
            p += 1
            op, imm = b & 0xF0, b & 0x0F
            if op == 0x00:
                if key != "dyld_info_lazy_bind":
                    break
            elif op == 0x10:
                ordinal = imm
            elif op == 0x20:
                ordinal, p = uleb(d, p, end)
            elif op == 0x30:
                ordinal = (imm | 0xF0) - 0x100 if imm else 0
            elif op == 0x40:
                name, p = cstr(d, p, end)
                weak = bool(imm & 0x1)
            elif op == 0x50:
                pass
            elif op in (0x60, 0x70, 0x80):
                _, p = (sleb if op == 0x60 else uleb)(d, p, end)
            elif op in (0x90, 0xA0, 0xB0, 0xC0):
                if op == 0xA0:
                    _, p = uleb(d, p, end)
                elif op == 0xC0:
                    _, p = uleb(d, p, end)
                    _, p = uleb(d, p, end)
                if name is not None:
                    out.append({"name": name, "ordinal": ordinal, "weak": weak})
            elif op == 0xD0:
                if imm == 0:
                    _, p = uleb(d, p, end)
            else:
                raise MachOError("unknown bind opcode 0x%x" % b)
        dedup, seen = [], set()
        for imp in out:
            k = (imp["name"], imp["ordinal"])
            if k not in seen:
                seen.add(k)
                dedup.append(imp)
        return dedup

    def summary(self):
        return {"cputype": self.cputype, "cpusubtype": self.cpusubtype, "cpusubtype_caps": self.cpusubtype_caps,
                "filetype": FILETYPES.get(self.filetype, self.filetype), "build": self.build,
                "id": self.id_dylib["path"] if self.id_dylib else None, "dylinker": self.dylinker,
                "uuid": self.uuid, "dylibs": self.dylibs, "rpaths": self.rpaths, "entry": self.entry,
                "segments": [{k: s[k] for k in ("name", "vmaddr", "vmsize", "fileoff", "filesize", "maxprot", "initprot")}
                             for s in self.segments],
                "linkedit": sorted(self.linkedit), "load_commands": self.commands}


def ver(v):
    return "%d.%d.%d" % (v >> 16, (v >> 8) & 0xFF, v & 0xFF)


def arm64_image(data):
    """The arm64 slice of thin or fat data, plus a description of all slices."""
    found, desc = None, []
    for cpu, sub, off, size in slices(data):
        desc.append({"cputype": cpu, "cpusubtype": sub & CPU_SUBTYPE_MASK, "offset": off, "size": size})
        if cpu == CPU_TYPE_ARM64:
            if found is not None:
                raise MachOError("more than one arm64 slice")
            found = Image(data, off, size)
    return found, desc
