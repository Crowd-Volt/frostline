#!/usr/bin/env python3
"""Static gate over an acquired iOS simulator runtime closure (Linux side).

  static_gate.py --tree EXTRACT/simruntime --extraction EXTRACT/extraction.json \
      --closure SUBSET_TRANSFER/closure.json \
      --full-transfer FULL_TRANSFER --full-receipt-sha256 SHA256 \
      --helpers-header DARLING_SRC/src/external/dyld/src/dyldSyscallInterface.h \
      --objdump TOOLCHAIN/usr/bin/llvm-objdump --out NEW_DIR

Files are only read: no Apple binary is executed or modified. The gate

1. re-derives the dyld_sim + libSystem load closure from the extracted tree (edge kinds, paths,
   symlink chains, hashes), compares it with the closure recorded on the Mac, cross-checks every
   image's dylib list with LLVM's Mach-O parser and, given the full acquisition, binds each image
   and link to the full manifest and confirms that missing paths are absent from the whole runtime;
2. validates each image: arm64 slice and subtype, file type, platform, install name, segment
   layout, encryption and signature presence, fixup format;
3. resolves every import through two-level re-export chains and lists what only the three
   host-provided libraries can supply (the host ABI surface);
4. finds MRS/MSR, PSTATE MSR, SYS and exception instruction words in code sections, marks those
   inside LC_DATA_IN_CODE ranges and places each in its function;
5. disassembles every code section with LLVM to give each site a window and a pattern class, and
   lists x18/w18 operands, commpage-range constants and undecodable words (AMX encodings named);
6. follows dyld_sim's loads of gSyscallHelpers slots and its version comparisons, naming slots
   from the Darling fork's dyldSyscallInterface.h;
7. resolves absolute path strings and lists dlopen-family importers.

Pattern classes and counts are static evidence, not proof of run-time behavior.
"""
import argparse
import bisect
import collections
import datetime
import hashlib
import json
import multiprocessing
import os
import posixpath
import re
import stat
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(1, os.path.join(os.path.dirname(HERE), "arm-inputs"))
import closure  # noqa: E402
import macho  # noqa: E402
import verify_extract  # noqa: E402

RUNTIME_PREFIX = "Contents/Resources/RuntimeRoot"
STARTS = ["/usr/lib/dyld_sim", "/usr/lib/libSystem.B.dylib"]
HOST_PROVIDED = ["/usr/lib/system/libsystem_kernel.dylib", "/usr/lib/system/libsystem_platform.dylib",
                 "/usr/lib/system/libsystem_pthread.dylib"]
# Scan window for commpage addresses: the arm64 user commpage base 0xFFFFFC000 and the pages below it.
COMMPAGE = (0x0000000FFFFF0000, 0x0000001000000000)

SYSREGS = {(3, 3, 13, 0, 2): "TPIDR_EL0", (3, 3, 13, 0, 3): "TPIDRRO_EL0", (3, 3, 13, 0, 5): "TPIDR2_EL0",
           (3, 3, 14, 0, 0): "CNTFRQ_EL0", (3, 3, 14, 0, 1): "CNTPCT_EL0", (3, 3, 14, 0, 2): "CNTVCT_EL0",
           (3, 3, 14, 0, 5): "CNTPCTSS_EL0", (3, 3, 14, 0, 6): "CNTVCTSS_EL0", (3, 3, 4, 2, 0): "NZCV",
           (3, 3, 4, 2, 1): "DAIF", (3, 3, 4, 2, 2): "SVCR", (3, 3, 4, 2, 5): "DIT", (3, 3, 4, 2, 6): "SSBS",
           (3, 3, 4, 2, 7): "TCO", (3, 3, 4, 4, 0): "FPCR", (3, 3, 4, 4, 1): "FPSR", (3, 3, 0, 0, 1): "CTR_EL0",
           (3, 3, 0, 0, 7): "DCZID_EL0", (3, 3, 2, 4, 0): "RNDR", (3, 3, 2, 4, 1): "RNDRRS",
           (3, 3, 9, 13, 0): "PMCCNTR_EL0", (3, 0, 0, 0, 0): "MIDR_EL1", (3, 0, 0, 0, 5): "MPIDR_EL1",
           (3, 0, 0, 0, 6): "REVIDR_EL1"}
COUNT_ONLY = {"NZCV", "FPCR", "FPSR"}
PSTATE_FIELDS = {(0, 3): "UAO", (0, 4): "PAN", (0, 5): "SPSel", (3, 1): "SSBS", (3, 2): "DIT", (3, 3): "SVCR",
                 (3, 4): "TCO", (3, 6): "DAIFSet", (3, 7): "DAIFClr"}
SYS_OPS = {(3, 7, 4, 1): "DC ZVA", (3, 7, 10, 1): "DC CVAC", (3, 7, 11, 1): "DC CVAU", (3, 7, 12, 1): "DC CVAP",
           (3, 7, 13, 1): "DC CVADP", (3, 7, 14, 1): "DC CIVAC", (3, 7, 5, 1): "IC IVAU"}
# Linux /proc/cpuinfo feature each access needs; an absent flag is reported, not interpreted.
FEATURE = {"RNDR": "rng", "RNDRRS": "rng", "DIT": "dit", "SSBS": "ssbs", "TCO": "mte", "CNTPCTSS_EL0": "ecv",
           "CNTVCTSS_EL0": "ecv", "TPIDR2_EL0": "sme", "SVCR": "sme"}
DLOPEN_FAMILY = {"_dlopen", "_dlopen_preflight", "_dlopen_from", "_dlopen_audited", "_NSAddImage",
                 "_NSCreateObjectFileImageFromFile", "_NSCreateObjectFileImageFromMemory", "__dyld_dlopen"}
LOADABLE = re.compile(r"\.(dylib|framework|bundle)(/|$)")

OBJDUMP_LINE = re.compile(r"^\s*([0-9a-f]+):\s+(\S.*)$")
X18 = re.compile(r"\b[xw]18\b")
IMM = re.compile(r"#0x([0-9a-f]+)\b")
CANDIDATE = re.compile(rb"[\xd4\xd5]")
H_ADRP = re.compile(r"^adrp x(\d+), 0x([0-9a-f]+)")
H_ADD = re.compile(r"^add x(\d+), x(\d+), #0x([0-9a-f]+)$")
H_LDR = re.compile(r"^ldr ([xw])(\d+), \[x(\d+)(?:, #0x([0-9a-f]+))?\]$")
H_MOV = re.compile(r"^mov x(\d+), x(\d+)$")
H_CMP = re.compile(r"^cmp ([xw])(\d+), #0x([0-9a-f]+)$")
H_CALL = re.compile(r"^(blr|br|blraaz|blrabz|braaz|brabz) x(\d+)$")
H_LDP = re.compile(r"^ldp ([xw])(\d+), ([xw])(\d+),")
H_DEST = re.compile(r"^(\S+) ([xw])(\d+)\b")
NO_GPR_DEST = ("b.", "cb", "tb", "st", "cmp", "cmn", "tst", "prfm", "ccmp", "ccmn", "fcmp", "nop", "dmb", "dsb",
               "isb", "hint", "msr", "sys", "dc", "ic", "svc", "brk", "bti", "yield", "wfe", "sev")
DYLIB_USED = re.compile(r"^\s+(\S.*?) \(compatibility version [^,]+, current version [^,)]+(?:, (\w+))?\)$")


def utc_now():
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def tool_identity():
    repo = os.path.dirname(os.path.dirname(HERE))
    ident = {"component": "runtime/arm-bootstrap", "file": "static_gate.py"}
    try:
        git = lambda *a: subprocess.run(["git", "-C", repo] + list(a), check=True, stdout=subprocess.PIPE,
                                        stderr=subprocess.DEVNULL).stdout.decode().strip()
        ident["commit"] = git("log", "-1", "--format=%H", "--", "runtime/arm-bootstrap", "runtime/arm-inputs")
        ident["dirty"] = bool(git("status", "--porcelain", "--", "runtime/arm-bootstrap", "runtime/arm-inputs"))
        for rel in ("runtime/arm-bootstrap/static_gate.py", "runtime/arm-bootstrap/closure.py",
                    "runtime/arm-bootstrap/macho.py", "runtime/arm-inputs/verify_extract.py"):
            ident[os.path.basename(rel).replace(".", "_") + "_blob"] = git("hash-object", os.path.join(repo, rel))
    except Exception as exc:  # recorded, not fatal
        ident["error"] = str(exc)
    return ident


def dep_path(dep, loader):
    if dep.startswith("@loader_path/"):
        return posixpath.normpath(posixpath.join(posixpath.dirname(loader), dep[len("@loader_path/"):]))
    return dep


class ManifestRoot(closure.Root):
    """closure.Root over a verified manifest instead of a directory, for paths outside the subset."""
    MODES = {"dir": stat.S_IFDIR, "file": stat.S_IFREG, "hardlink": stat.S_IFREG, "symlink": stat.S_IFLNK}

    def __init__(self, entries, prefix):
        self.root, self.prefix = "manifest:" + prefix, prefix
        self.entries = {e["path"]: e for e in entries}

    def key(self, rel):
        return posixpath.join(self.prefix, rel) if rel else self.prefix

    def lstat(self, rel):
        e = self.entries.get(self.key(rel))
        if e is None:
            return None
        return os.stat_result((self.MODES[e["type"]] | 0o755, 0, 0, 1, 0, 0, e.get("size") or 0, 0, 0, 0))

    def readlink(self, rel):
        return self.entries[self.key(rel)]["target"]


# ---- instruction words ---------------------------------------------------------------------------
def decode_sysreg(w):
    """MRS/MSR (register): (op, (op0, op1, CRn, CRm, op2), Rt) or None."""
    if w & 0xFFD00000 != 0xD5100000:
        return None
    key = (2 + ((w >> 19) & 1), (w >> 16) & 7, (w >> 12) & 0xF, (w >> 8) & 0xF, (w >> 5) & 7)
    return ("mrs" if (w >> 21) & 1 else "msr", key, w & 0x1F)


def sysreg_name(key):
    if key in SYSREGS:
        return SYSREGS[key]
    return "S%d_%d_C%d_C%d_%d" % key


def sysreg_kind(key):
    op0, op1, crn = key[0], key[1], key[2]
    if op0 == 3 and op1 == 0 and crn == 0:
        return "id-register"
    if op0 == 3 and crn in (11, 15):
        return "implementation-defined"
    return "architected" if key in SYSREGS else "other"


def exception_insn(w):
    if w & 0xFF000000 == 0xD4000000:
        n = {(0, 1): "svc", (0, 2): "hvc", (0, 3): "smc", (1, 0): "brk", (2, 0): "hlt"}.get(((w >> 21) & 7, w & 0x1F))
        if n:
            return n, (w >> 5) & 0xFFFF
    return None


def classify_word(w):
    """(category, name, rt, register class) for system and exception instruction words, else None."""
    sr = decode_sysreg(w)
    if sr:
        op, key, rt = sr
        return ("sysreg", "%s %s" % (op, sysreg_name(key)), rt, sysreg_kind(key))
    if w & 0xFFF8F01F == 0xD500401F:
        op1, op2 = (w >> 16) & 7, (w >> 5) & 7
        return ("pstate", "msr %s" % PSTATE_FIELDS.get((op1, op2), "PSTATE(op1=%d,op2=%d)" % (op1, op2)),
                (w >> 8) & 0xF, None)
    if w & 0xFFF80000 == 0xD5080000:
        key = ((w >> 16) & 7, (w >> 12) & 0xF, (w >> 8) & 0xF, (w >> 5) & 7)
        return ("sys", SYS_OPS.get(key, "SYS #%d, C%d, C%d, #%d" % key), w & 0x1F, None)
    ex = exception_insn(w)
    if ex:
        return ("exception", "%s #0x%x" % ex, None, None)
    return None


class ImageCode:
    def __init__(self, img):
        self.img = img
        self.dic = sorted((off, off + ln, kind) for off, ln, kind in img.data_in_code())
        self.dic_starts = [d[0] for d in self.dic]
        self.starts = img.function_starts()
        self.syms = img.symbols()
        self.sym_addrs = sorted(self.syms)

    def in_dic(self, fileoff):
        i = bisect.bisect_right(self.dic_starts, fileoff) - 1
        return i >= 0 and self.dic[i][0] <= fileoff < self.dic[i][1]

    def place(self, addr):
        i = bisect.bisect_right(self.starts, addr) - 1
        j = bisect.bisect_right(self.sym_addrs, addr) - 1
        return {"function_start": "0x%x" % self.starts[i] if i >= 0 else None,
                "symbol": self.syms[self.sym_addrs[j]] if j >= 0 else None,
                "symbol_offset": addr - self.sym_addrs[j] if j >= 0 else None}

    def candidates(self):
        for s in self.img.code_sections():
            data = self.img.section_bytes(s)
            for m in CANDIDATE.finditer(data):
                i = m.start() - 3
                if i < 0 or (s["addr"] + i) % 4:
                    continue
                yield s, s["addr"] + i, s["offset"] + i, int.from_bytes(data[i:i + 4], "little")


# ---- one llvm-objdump pass per image (worker process) -------------------------------------------
class HelperTracker:
    """Follows registers holding &gSyscallHelpers, the table pointer and loaded slots, in linear order."""

    def __init__(self, targets):
        self.targets, self.regs = set(targets), {}
        self.accesses, self.loads, self.calls, self.compares, self.pending = 0, collections.Counter(), \
            collections.Counter(), [], None

    def clobber_call(self):
        for r in [r for r in self.regs if r <= 18 or r == 30]:
            del self.regs[r]

    def step(self, addr, text):
        regs = self.regs
        if self.pending is not None:
            self.pending["next"] = text
            self.compares.append(self.pending)
            self.pending = None
        mn = text.split(" ", 1)[0]
        m = H_ADRP.match(text)
        if m:
            regs[int(m.group(1))] = ("page", int(m.group(2), 16))
            return
        m = H_ADD.match(text)
        if m:
            d, base = int(m.group(1)), regs.get(int(m.group(2)))
            if base and base[0] == "page":
                regs[d] = ("addr", base[1] + int(m.group(3), 16))
            else:
                regs.pop(d, None)
            return
        m = H_LDR.match(text)
        if m:
            d, base, off = int(m.group(2)), regs.get(int(m.group(3))), int(m.group(4) or "0", 16)
            new = None
            if base and base[0] in ("page", "addr") and base[1] + off in self.targets and m.group(1) == "x":
                new, self.accesses = ("table",), self.accesses + 1
            elif base == ("table",):
                slot = off // 8 if off % 8 == 0 else "unaligned+0x%x" % off
                self.loads[slot] += 1
                new = ("slot", slot)
            if new:
                regs[d] = new
            else:
                regs.pop(d, None)
            return
        m = H_MOV.match(text)
        if m:
            d, s = int(m.group(1)), int(m.group(2))
            if s in regs:
                regs[d] = regs[s]
            else:
                regs.pop(d, None)
            return
        m = H_CMP.match(text)
        if m:
            if regs.get(int(m.group(2))) == ("slot", 0):
                self.pending = {"addr": "0x%x" % addr, "insn": text, "imm": int(m.group(3), 16)}
            return
        m = H_CALL.match(text)
        if m:
            st = regs.get(int(m.group(2)))
            if st and st[0] == "slot":
                self.calls[st[1]] += 1
            if m.group(1).startswith("blr"):
                self.clobber_call()
            else:
                regs.clear()
            return
        if mn == "bl":
            self.clobber_call()
            return
        if mn in ("b", "ret", "retaa", "retab", "braa", "brab"):
            regs.clear()
            return
        if mn.startswith(NO_GPR_DEST):
            return
        m = H_LDP.match(text)
        if m:
            regs.pop(int(m.group(2)), None)
            regs.pop(int(m.group(4)), None)
            return
        m = H_DEST.match(text)
        if m:
            regs.pop(int(m.group(3)), None)

    def result(self):
        return {"table_pointer_loads": self.accesses, "slot_loads": dict(self.loads), "slot_calls": dict(self.calls),
                "version_compares": self.compares}


def disassemble(job):
    objdump, image, path, fat, sites, sections, helper_targets = job
    arch = ["--arch=arm64"] if fat else []
    cmd = [objdump, "-d", "--no-show-raw-insn", "--print-imm-hex"] + arch + [path]
    site_set = set(sites)
    before, open_windows, windows = collections.deque(maxlen=6), [], {}
    x18, commpage, unknown, n, func = [], [], [], 0, None
    tracker = HelperTracker(helper_targets) if helper_targets else None
    with tempfile.TemporaryFile() as err:
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=err)
        for raw in proc.stdout:
            line = raw.decode("utf-8", "replace").rstrip("\n")
            if line.endswith(">:"):
                func = line[line.find("<") + 1:-2]
                if tracker:
                    tracker.regs.clear()
                continue
            m = OBJDUMP_LINE.match(line)
            if not m:
                continue
            n += 1
            addr = int(m.group(1), 16)
            text = " ".join(m.group(2).split())
            entry = "%x %s" % (addr, text)
            if open_windows:
                for w in open_windows:
                    w[1].append(entry)
                    w[2] -= 1
                open_windows = [w for w in open_windows if w[2] > 0]
            if addr in site_set:
                lines = list(before) + [entry]
                windows[addr] = lines
                open_windows.append([addr, lines, 10])
            before.append(entry)
            if "18" in text and X18.search(text):
                x18.append({"addr": "0x%x" % addr, "insn": text, "function": func})
            if "<unknown>" in text:
                unknown.append(addr)
            elif "#0xf" in text:
                for imm in IMM.findall(text):
                    if COMMPAGE[0] <= int(imm, 16) < COMMPAGE[1]:
                        commpage.append({"addr": "0x%x" % addr, "insn": text, "function": func})
            if tracker:
                tracker.step(addr, text)
        rc = proc.wait()
        err.seek(0)
        stderr = err.read().decode("utf-8", "replace")
    words = []
    if unknown:
        with open(path, "rb") as f:
            for addr in unknown:
                for s_addr, s_size, s_off in sections:
                    if s_addr <= addr < s_addr + s_size:
                        f.seek(s_off + addr - s_addr)
                        words.append((addr, int.from_bytes(f.read(4), "little")))
                        break
                else:
                    words.append((addr, None))
    used = subprocess.run([objdump, "--macho", "--dylibs-used"] + arch + [path], stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE)
    dylibs = []
    for line in used.stdout.decode("utf-8", "replace").splitlines():
        m = DYLIB_USED.match(line)
        if m:
            dylibs.append([m.group(1), m.group(2) or "load"])
    return {"image": image, "instructions": n, "objdump_exit": rc, "objdump_stderr": stderr[-800:],
            "x18": x18, "commpage": commpage, "undecodable": words, "windows": windows,
            "helpers": tracker.result() if tracker else None,
            "llvm_dylibs": dylibs, "llvm_dylibs_exit": used.returncode}


def classify_site(window, addr, reg, rt):
    """Pattern class from the instructions after the site that use its destination register."""
    me = next((i for i, l in enumerate(window) if int(l.split(" ", 1)[0], 16) == addr), None)
    if me is None:
        return "no-disassembly-at-site", []
    if not window[me].split(" ", 1)[1].startswith("mrs"):
        return "disassembles-differently", [window[me]]
    x = "x%d" % rt
    uses = [l for l in window[me + 1:me + 9] if re.search(r"\b[xw]%d\b" % rt, l.split(" ", 1)[1])]
    for l in uses:
        insn = l.split(" ", 1)[1]
        if reg == "TPIDRRO_EL0":
            if re.match(r"(and|bic) %s, %s, #" % (x, x), insn):
                return "tsd-base-masked", [l]
            if re.match(r"ldr\S* \S+, \[%s(, #0x[0-9a-f]+)?\]$" % x, insn):
                return "tsd-slot-load", [l]
            if re.match(r"ldr\S* \S+, \[%s, x\d+, lsl #3\]$" % x, insn):
                return "tsd-indexed-load", [l]
            if re.match(r"st\S* \S+, \[%s(, #0x[0-9a-f]+)?\]$" % x, insn):
                return "tsd-slot-store", [l]
            if re.match(r"(add|mov|orr) ", insn):
                return "tsd-base-derived", [l]
            return "tsd-other-use", [l]
        if reg == "TPIDR_EL0":
            if re.match(r"and [xw]\d+, [xw]%d, #0xfff$" % rt, insn):
                return "cpu-number-low12", [l]
            if re.match(r"(ubfx|lsr|and|bfxil) ", insn):
                return "tpidr-field-extract", [l]
            return "tpidr-other-use", [l]
    return "no-use-in-window", []


# ---- host ABI surface ---------------------------------------------------------------------------
class Resolver:
    """dyld's two-level lookup through re-exports, starting at the image an import names."""

    def __init__(self, images, host):
        self.images, self.host, self.exports, self.memo = images, set(host), {}, {}

    def exp(self, path):
        if path not in self.exports:
            self.exports[path] = self.images[path].exports()
        return self.exports[path]

    def search(self, name, path, depth=0):
        """Steps in lookup order: ("host", lib) for each host library consulted (its exports are not
        known here) and, last, ("image", path) for the first closure image that exports the name."""
        key = (name, path)
        if key in self.memo:
            return self.memo[key]
        if depth > 32:
            return [("too-deep", path)]
        if path in self.host:
            out = [("host", path)]
        elif path not in self.images:
            out = [("missing", path)]
        else:
            img = self.images[path]
            deps = [dep_path(d["path"], path) for d in img.dylibs]
            e = self.exp(path).get(name)
            if e is not None and e["reexport"]:
                ordinal, other = e["reexport"]
                out = (self.search(other or name, deps[ordinal - 1], depth + 1) if 1 <= ordinal <= len(deps)
                       else [("bad-reexport-ordinal", path)])
            elif e is not None:
                out = [("image", path)]
            else:
                out = []
                for d, dp in zip(img.dylibs, deps):
                    if d["kind"] != "reexport":
                        continue
                    sub = self.search(name, dp, depth + 1)
                    out.extend(s for s in sub if s[0] == "host")
                    if sub and sub[-1][0] == "image":
                        out.append(sub[-1])
                        break
        self.memo[key] = out
        return out


def host_surface(order, images, resolver):
    required = collections.defaultdict(lambda: collections.defaultdict(set))
    weak_only = collections.defaultdict(dict)
    shadow = collections.defaultdict(lambda: collections.defaultdict(set))
    unresolved, special, dlopen = [], collections.Counter(), collections.defaultdict(list)
    for p in order:
        img = images[p]
        deps = [dep_path(d["path"], p) for d in img.dylibs]
        for imp in img.imports():
            name, o = imp["name"], imp["ordinal"]
            if name in DLOPEN_FAMILY:
                dlopen[name].append(p)
            if o <= 0:
                special[{0: "self", -1: "main-executable", -2: "flat-lookup", -3: "weak-lookup"}.get(o, str(o))] += 1
                continue
            if o > len(deps):
                unresolved.append({"image": p, "symbol": name, "weak": imp["weak"], "reason": "ordinal %d" % o})
                continue
            steps = resolver.search(name, deps[o - 1])
            hosts = tuple(s[1] for s in steps if s[0] == "host")
            provider = steps[-1][1] if steps and steps[-1][0] == "image" else None
            if hosts and provider is None:
                required[hosts][name].add(p)
                weak_only[hosts][name] = weak_only[hosts].get(name, True) and imp["weak"]
            elif hosts:
                shadow[hosts][name].add(provider)
            elif provider is None:
                unresolved.append({"image": p, "symbol": name, "weak": imp["weak"], "via": deps[o - 1],
                                   "steps": steps})
    surface = {}
    for hosts in sorted(set(required) | set(shadow)):
        surface[" | ".join(hosts)] = {
            "required": {n: {"importers": len(v), "weak_only": weak_only[hosts][n]}
                         for n, v in sorted(required.get(hosts, {}).items())},
            "host_or_closure": {n: sorted(v) for n, v in sorted(shadow.get(hosts, {}).items())}}
    return surface, unresolved, dict(special), {k: sorted(set(v)) for k, v in dlopen.items()}


# ---- dyld_sim helper table names ----------------------------------------------------------------
def helper_slot_names(path):
    """[(name, version_added)] in declaration order from the fork's struct SyscallHelpers."""
    with open(path) as f:
        text = f.read()
    body = text[text.index("struct SyscallHelpers"):]
    body = body[body.index("{") + 1:body.index("};")]
    names, stack, version, unparsed = [], [], 1, []
    for line in body.splitlines():
        s = line.strip()
        vm = re.search(r"Add(?:ed)? in version (\d+)", s)
        if vm:
            version = int(vm.group(1))
        s = s.split("//")[0].strip()
        if s.startswith("#if"):
            stack.append(False)
            continue
        if s.startswith(("#else", "#elif")):
            stack[-1] = True
            continue
        if s.startswith("#endif"):
            stack.pop()
            continue
        if not s or s.startswith("#") or any(stack):
            continue
        m = (re.match(r"DYLD_SYSCALL_VTABLE_ENTRY\((\w+)\);", s) or re.search(r"\(\s*\*\s*(\w+)\s*\)\s*\(", s)
             or re.match(r"uintptr_t\s+(\w+);", s))
        if m:
            names.append((m.group(1), version))
        else:
            unparsed.append(s)
    return names, unparsed


def host_cpu_features():
    feats, part = set(), None
    try:
        for line in open("/proc/cpuinfo"):
            if line.startswith("Features") and not feats:
                feats = set(line.split(":", 1)[1].split())
            elif line.startswith("CPU part") and part is None:
                part = line.split(":", 1)[1].strip()
    except OSError:
        pass
    return feats, part


# ---- main -----------------------------------------------------------------------------------------
def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--tree", required=True, help="extracted simruntime bundle directory")
    ap.add_argument("--extraction", required=True, help="extraction.json written by verify_extract.py")
    ap.add_argument("--closure", help="closure.json recorded on the Mac")
    ap.add_argument("--full-transfer", help="full acquisition transfer; only receipt.json and manifest.jsonl.xz are read")
    ap.add_argument("--full-receipt-sha256")
    ap.add_argument("--helpers-header", help="Darling fork src/external/dyld/src/dyldSyscallInterface.h")
    ap.add_argument("--objdump", required=True)
    ap.add_argument("--jobs", type=int, default=2)
    ap.add_argument("--out", required=True, help="new output directory")
    args = ap.parse_args()
    if bool(args.full_transfer) != bool(args.full_receipt_sha256):
        raise SystemExit("--full-transfer and --full-receipt-sha256 go together")
    os.mkdir(args.out, 0o700)
    pool = multiprocessing.get_context("fork").Pool(args.jobs)  # forked before anything large is loaded
    started = utc_now()
    ext = json.load(open(args.extraction))
    if not ext.get("pass"):
        raise SystemExit("extraction record did not pass")
    root = os.path.join(args.tree, RUNTIME_PREFIX)

    # 1. closure, independently
    r, images, order, problems, host_refs = closure.walk(root, list(STARTS), set(HOST_PROVIDED))
    fatal = [p for p in problems if p["status"] != "weak-missing"]
    comparison = None
    if args.closure:
        mac = json.load(open(args.closure))
        mac_images = {i["install_path"]: i for i in mac["images"]}
        lin = [images[p] for p in order]
        edges = lambda imgs: {(i["install_path"], d["kind"], d["path"]) for i in imgs for d in i.get("dependencies", [])}
        links = lambda imgs: {(i["install_path"], c["link"], c["target"]) for i in imgs for c in i.get("chain", [])}
        probs = lambda ps: {(p["path"], p.get("by"), p.get("kind"), p["status"]) for p in ps}
        comparison = {
            "mac_closure_sha256": sha256_file(args.closure), "mac_tool": mac.get("tool"),
            "mac_images": len(mac_images), "linux_images": len(order),
            "only_on_mac": sorted(set(mac_images) - set(order)), "only_on_linux": sorted(set(order) - set(mac_images)),
            "file_or_hash_differences": sorted(p for p in set(order) & set(mac_images) if (
                mac_images[p]["file"], mac_images[p]["sha256"]) != (images[p]["file"], images[p]["sha256"])),
            "edge_differences": sorted(edges(mac["images"]) ^ edges(lin), key=json.dumps),
            "symlink_differences": sorted(links(mac["images"]) ^ links(lin), key=json.dumps),
            "problem_differences": sorted(probs(mac["problems"]) ^ probs(problems), key=json.dumps),
            "same_order": [i["install_path"] for i in mac["images"]] == order}
        comparison["identical"] = not any(comparison[k] for k in (
            "only_on_mac", "only_on_linux", "file_or_hash_differences", "edge_differences", "symlink_differences",
            "problem_differences"))
    binding, mroot = None, None
    if args.full_transfer:
        receipt, rsha, _, entries, _ = verify_extract.load_transfer(args.full_transfer, args.full_receipt_sha256)
        by_path = {e["path"]: e for e in entries}
        mism = []
        for p in order:
            d = images[p]
            e = by_path.get(posixpath.join(RUNTIME_PREFIX, d["file"]))
            if e is None or e["type"] not in ("file", "hardlink") or e["sha256"] != d["sha256"]:
                mism.append({"image": p, "file": d["file"], "manifest": e and {k: e.get(k) for k in ("type", "sha256")}})
            for c in d["chain"]:
                e = by_path.get(posixpath.join(RUNTIME_PREFIX, c["link"]))
                if e is None or e["type"] != "symlink" or e["target"] != c["target"]:
                    mism.append({"image": p, "link": c, "manifest": e and {k: e.get(k) for k in ("type", "target")}})
        mroot = ManifestRoot(entries, RUNTIME_PREFIX)
        absent = {q["path"]: mroot.resolve(q["path"])["status"] for q in problems}
        absent.update({h: mroot.resolve(h)["status"] for h in host_refs})
        binding = {"transfer": os.path.abspath(args.full_transfer), "receipt_sha256": rsha,
                   "acquisition_id": receipt.get("acquisition_id"), "manifest_sha256": receipt["manifest"]["sha256"],
                   "manifest_entries": len(entries), "images_checked": len(order), "mismatches": mism,
                   "missing_paths_in_full_manifest": absent,
                   "pass": not mism and all(v == "missing" for v in absent.values())}

    # 2. validation
    loaded, code, validations, framework_shapes = {}, {}, [], collections.Counter()
    for p in order:
        d = images[p]
        data = open(os.path.join(root, d["file"]), "rb").read()
        if hashlib.sha256(data).hexdigest() != d["sha256"]:
            raise SystemExit("file changed during the gate: %s" % d["file"])
        img, _ = macho.arm64_image(data)
        loaded[p] = img
        b = img.build or {}
        v = {"image": p, "file": d["file"], "sha256": d["sha256"], "bytes": d["bytes"], "cpusubtype": img.cpusubtype,
             "cpusubtype_caps": img.cpusubtype_caps, "filetype": macho.FILETYPES.get(img.filetype, img.filetype),
             "platform": b.get("platform"), "minos": b.get("minos"), "sdk": b.get("sdk"),
             "id": (img.id_dylib or {}).get("path"), "dylinker": img.dylinker,
             "code_signature": "code_signature" in img.linkedit, "encryption_command": "ENCRYPTION_INFO_64" in img.commands,
             "fixups": "chained" if "dyld_chained_fixups" in img.linkedit else (
                 "dyld_info" if any(k.startswith("dyld_info") for k in img.linkedit) else "none"),
             "code_sections": len(img.code_sections()), "data_in_code_entries": len(img.data_in_code()),
             "function_starts": len(img.function_starts()),
             "fat": len(d["slices"]) > 1 or d["slices"][0]["offset"] != 0}
        issues = []
        if img.cputype != macho.CPU_TYPE_ARM64 or img.cpusubtype != 0:
            issues.append("cpu %x/%d" % (img.cputype, img.cpusubtype))
        if b.get("platform_id") != 7:
            issues.append("platform %s" % b.get("platform"))
        if v["filetype"] not in ("dylib", "dylinker"):
            issues.append("filetype %s" % v["filetype"])
        if v["filetype"] == "dylib":
            if v["id"] is None:
                issues.append("no LC_ID_DYLIB")
            elif v["id"] != p:
                alt = r.resolve(v["id"])
                if alt["status"] == "found" and alt["file"] == d["file"]:
                    v["id_resolves_via"] = alt["chain"]
                else:
                    issues.append("install name %s does not resolve to this file" % v["id"])
        ranges = sorted((s["vmaddr"], s["vmaddr"] + s["vmsize"], s["name"]) for s in img.segments if s["vmsize"])
        for a, c in zip(ranges, ranges[1:]):
            if a[1] > c[0]:
                issues.append("segments %s and %s overlap" % (a[2], c[2]))
        if any(s["initprot"] & 2 and s["initprot"] & 4 for s in img.segments):
            issues.append("segment initially writable and executable")
        if v["encryption_command"]:
            issues.append("LC_ENCRYPTION_INFO_64 present (cryptid not parsed)")
        fw = re.search(r"/([^/]+)\.framework/(.+)$", p)
        if fw:
            shape = "flat" if fw.group(2) == fw.group(1) else (
                "versioned" if fw.group(2).startswith("Versions/") else "nested-or-other")
            framework_shapes[shape] += 1
            v["framework_shape"] = shape
        v["issues"], v["ok"] = issues, not issues
        validations.append(v)
        code[p] = ImageCode(img)

    # 3. host ABI surface
    resolver = Resolver(loaded, HOST_PROVIDED)
    surface, unresolved, special, dlopen = host_surface(order, loaded, resolver)

    # 4. instruction words
    host_feats, cpu_part = host_cpu_features()
    sites, totals = [], collections.Counter()
    for p in order:
        c = code[p]
        for s, addr, off, w in c.candidates():
            k = classify_word(w)
            if not k:
                continue
            cat, name, rt, kind = k
            dic = c.in_dic(off)
            totals[(cat, name, kind, dic)] += 1
            if (cat == "sysreg" and name.split()[1] not in COUNT_ONLY) or cat == "pstate" or (
                    cat == "exception" and not name.startswith("brk")):
                site = {"image": p, "addr": addr, "category": cat, "kind": name, "rt": rt, "register_class": kind,
                        "in_data_in_code": dic, "section": "%s,%s" % (s["segname"], s["sectname"])}
                site.update(c.place(addr))
                feat = FEATURE.get(name.split()[1].split("(")[0]) if cat in ("sysreg", "pstate") else None
                if feat:
                    site["needs_host_feature"] = feat
                    site["host_has_feature"] = feat in host_feats
                sites.append(site)

    # 5-6. disassembly pass
    helper_info, helper_targets = None, []
    if "/usr/lib/dyld_sim" in loaded:
        helper_syms = {a: n for a, n in code["/usr/lib/dyld_sim"].syms.items() if "gSyscallHelpers" in n}
        helper_targets = sorted(helper_syms)
        helper_info = {"symbols": {"0x%x" % a: n for a, n in helper_syms.items()}}
    site_addrs = collections.defaultdict(list)
    for s in sites:
        site_addrs[s["image"]].append(s["addr"])
    jobs = []
    for v in validations:
        p, img = v["image"], loaded[v["image"]]
        secs = [(s["addr"], s["size"], img.base + s["offset"]) for s in img.code_sections()]
        jobs.append((args.objdump, p, os.path.join(root, v["file"]), v["fat"], site_addrs.get(p, []), secs,
                     helper_targets if p == "/usr/lib/dyld_sim" else None))
    dis = {}
    for res in pool.imap_unordered(disassemble, jobs):
        dis[res["image"]] = res
    pool.close()
    pool.join()
    for s in sites:
        w = dis[s["image"]]["windows"].get(s["addr"])
        s["window"] = w
        if s["in_data_in_code"]:
            s["class"] = "inside-data-in-code"
        elif w is None:
            s["class"] = "no-disassembly-at-site"
        elif s["kind"] in ("mrs TPIDRRO_EL0", "mrs TPIDR_EL0"):
            s["class"], s["evidence"] = classify_site(w, s["addr"], s["kind"].split()[1], s["rt"])
        else:
            s["class"] = "listed"
        s["addr"] = "0x%x" % s["addr"]
    llvm_edges = []
    for p in order:
        mine = [[dep_path(d["path"], p), d["kind"]] for d in loaded[p].dylibs]
        theirs = [[dep_path(a, p), k] for a, k in dis[p]["llvm_dylibs"]]
        if mine != theirs:
            llvm_edges.append({"image": p, "macho_py": mine, "llvm": theirs})
    undecodable = []
    for p in order:
        for addr, w in dis[p]["undecodable"]:
            amx = w is not None and w & 0xFFFFFC00 == 0x00201000 and (w >> 5) & 0x1F <= 22
            row = {"image": p, "addr": "0x%x" % addr, "word": None if w is None else "0x%08x" % w,
                   "class": "apple-amx" if amx else "unknown", "amx_op": (w >> 5) & 0x1F if amx else None}
            row.update(code[p].place(addr))
            undecodable.append(row)
    if helper_info is not None:
        res = dis["/usr/lib/dyld_sim"]["helpers"] or {}
        helper_info.update(res)
        if args.helpers_header:
            names, unparsed = helper_slot_names(args.helpers_header)
            used = sorted(set(res.get("slot_loads", {})) | set(res.get("slot_calls", {})), key=str)
            helper_info["fork_header"] = {"path": os.path.abspath(args.helpers_header),
                                          "sha256": sha256_file(args.helpers_header), "slots": len(names),
                                          "highest_version": max(v for _, v in names), "unparsed_lines": unparsed}
            helper_info["slots_used"] = [
                {"slot": s, "name": names[s][0] if isinstance(s, int) and s < len(names) else None,
                 "fork_version_added": names[s][1] if isinstance(s, int) and s < len(names) else None,
                 "loads": res["slot_loads"].get(s, 0), "calls": res["slot_calls"].get(s, 0)} for s in used]
            helper_info["slots_beyond_fork_header"] = [s for s in used if not isinstance(s, int) or s >= len(names)]

    # 7. path strings
    strings = {}
    for p in order:
        for sp in images[p].get("path_strings", []):
            strings.setdefault(sp, {"by": []})["by"].append(p)
    closure_files = {images[p]["file"] for p in order}
    for sp, ent in strings.items():
        sub = r.resolve(sp)
        ent["subset"] = sub["status"]
        ent["in_closure"] = sub["status"] == "found" and sub["file"] in closure_files
        if mroot is not None:
            ent["full_runtime"] = mroot.resolve(sp)["status"]
        ent["loadable_name"] = bool(LOADABLE.search(sp))

    integrity = {
        "closure_complete": not fatal,
        "mac_closure_identical": comparison["identical"] if comparison else None,
        "full_manifest_binding": binding["pass"] if binding else None,
        "llvm_dylib_lists_agree": not llvm_edges,
        "all_images_valid": all(v["ok"] for v in validations),
        "objdump_ok": all(dis[p]["objdump_exit"] == 0 and dis[p]["llvm_dylibs_exit"] == 0 for p in order),
    }
    integrity["pass"] = all(v is not False for v in integrity.values())
    x18_hits = [dict(h, image=p) for p in order for h in dis[p]["x18"]]
    commpage = [dict(h, image=p) for p in order for h in dis[p]["commpage"]]
    summary = {
        "schema": 1, "kind": "simruntime-static-gate", "started_utc": started, "finished_utc": utc_now(),
        "tool": tool_identity(),
        "objdump": {"path": args.objdump, "sha256": sha256_file(args.objdump), "version": subprocess.run(
            [args.objdump, "--version"], stdout=subprocess.PIPE).stdout.decode().strip().splitlines()[:3]},
        "host": {"cpu_part": cpu_part, "features": sorted(host_feats), "kernel": os.uname().release},
        "inputs": {"tree": os.path.abspath(args.tree), "extraction": os.path.abspath(args.extraction),
                   "extraction_sha256": sha256_file(args.extraction), "extraction_kind": ext.get("kind"),
                   "extraction_complete": ext.get("complete", True), "acquisition_id": ext.get("acquisition_id"),
                   "receipt_sha256": ext.get("receipt_sha256"), "receipt_pinned": ext.get("receipt_pinned"),
                   "manifest_sha256": ext.get("manifest_sha256")},
        "integrity": integrity,
        "closure": {"starts": STARTS, "images": len(order), "bytes": sum(images[p]["bytes"] for p in order),
                    "edges_by_kind": dict(collections.Counter(d["kind"] for p in order
                                                              for d in images[p].get("dependencies", []))),
                    "problems": problems, "host_provided_used": host_refs, "comparison_with_mac": comparison,
                    "full_manifest_binding": binding, "llvm_dylib_list_differences": llvm_edges},
        "validation": {"images": len(validations), "not_ok": [v for v in validations if not v["ok"]],
                       "platforms": dict(collections.Counter(str(v["platform"]) for v in validations)),
                       "filetypes": dict(collections.Counter(v["filetype"] for v in validations)),
                       "cpusubtypes": dict(collections.Counter(v["cpusubtype"] for v in validations)),
                       "fixups": dict(collections.Counter(v["fixups"] for v in validations)),
                       "without_code_signature": [v["image"] for v in validations if not v["code_signature"]],
                       "without_code_sections": [v["image"] for v in validations if not v["code_sections"]],
                       "framework_shapes": dict(framework_shapes),
                       "minos": dict(collections.Counter(str(v["minos"]) for v in validations))},
        "host_abi_surface": {k: {"required": len(v["required"]),
                                 "required_non_weak": sum(1 for x in v["required"].values() if not x["weak_only"]),
                                 "host_or_closure": len(v["host_or_closure"])} for k, v in surface.items()},
        "imports": {"unresolved": len(unresolved),
                    "unresolved_non_weak": sum(1 for u in unresolved if not u.get("weak")),
                    "special_ordinals": special, "dlopen_family_importers": dlopen},
        "instruction_words": [{"category": c, "name": n, "register_class": k, "in_data_in_code": d, "count": cnt}
                              for (c, n, k, d), cnt in sorted(totals.items(), key=lambda t: json.dumps(t[0]))],
        "sites": {"total": len(sites),
                  "by_kind_and_class": dict(collections.Counter("%s / %s" % (s["kind"], s["class"]) for s in sites)),
                  "images_with_sites": len({s["image"] for s in sites}),
                  "needing_host_feature_absent_from_cpuinfo": dict(collections.Counter(
                      "%s needs %s" % (s["kind"], s["needs_host_feature"]) for s in sites
                      if s.get("needs_host_feature") and not s["host_has_feature"]))},
        "x18": {"instructions_disassembled": sum(dis[p]["instructions"] for p in order), "hits": len(x18_hits),
                "images_with_hits": sorted({h["image"] for h in x18_hits})},
        "commpage_constants": {"hits": len(commpage), "images": sorted({h["image"] for h in commpage})},
        "undecodable_words": {"total": len(undecodable),
                              "by_class": dict(collections.Counter(u["class"] for u in undecodable)),
                              "images": dict(collections.Counter(u["image"] for u in undecodable))},
        "dyld_sim_helpers": helper_info,
        "path_strings": {"total": len(strings),
                         "status_in_subset": dict(collections.Counter(e["subset"] for e in strings.values())),
                         "status_in_full_runtime": dict(collections.Counter(
                             e.get("full_runtime") for e in strings.values())) if mroot else None,
                         "loadable_names_outside_closure": sorted(
                             sp for sp, e in strings.items() if e["loadable_name"] and not e["in_closure"])},
        "not_established": [
            "a pattern class comes from the few instructions after a site; it is not proof of run-time meaning",
            "data embedded in code without LC_DATA_IN_CODE entries cannot be told from instructions; sites are "
            "placed in their function and disassembled in context so such cases can be audited",
            "the helper-slot tracker follows registers linearly inside one function; slots reached through other "
            "data flow are not counted",
            "commpage use is found only where one instruction carries an address in the commpage range",
            "host libraries' exports are unknown here: 'host_or_closure' symbols bind to the host only if it "
            "exports them; 'required' symbols must come from the host",
            "code generated at run time, and images opened by dlopen or bundle loading outside this closure, "
            "are not covered; path strings are static evidence of possible opens",
            "a feature missing from /proc/cpuinfo may be hidden by the hypervisor; executing such sites is not "
            "established either way",
        ],
        "execution": "none: no Apple binary was executed or modified",
    }

    def dump(name, obj):
        with open(os.path.join(args.out, name), "x") as f:
            json.dump(obj, f, indent=1, sort_keys=True, default=str)
            f.write("\n")

    def dump_lines(name, rows):
        with open(os.path.join(args.out, name), "x") as f:
            for row in rows:
                f.write(json.dumps(row, sort_keys=True, default=str) + "\n")

    dump("static-gate.json", summary)
    dump("host-surface.json", {"surface": surface, "unresolved": unresolved})
    dump("path-strings.json", strings)
    dump_lines("sites.jsonl", sites)
    dump_lines("x18.jsonl", x18_hits)
    dump_lines("commpage.jsonl", commpage)
    dump_lines("undecodable.jsonl", undecodable)
    dump_lines("validation.jsonl", validations)
    print(json.dumps({"integrity": integrity, "closure_images": len(order),
                      "host_abi_surface": summary["host_abi_surface"],
                      "unresolved_non_weak": summary["imports"]["unresolved_non_weak"],
                      "sites": summary["sites"]["total"], "site_classes": summary["sites"]["by_kind_and_class"],
                      "x18_hits": len(x18_hits), "undecodable": summary["undecodable_words"]["by_class"],
                      "commpage_hits": len(commpage),
                      "helpers": {k: (helper_info or {}).get(k) for k in ("table_pointer_loads",
                                                                         "slots_beyond_fork_header")},
                      "out": args.out}, indent=1, default=str))
    return 0 if integrity["pass"] else 1


if __name__ == "__main__":
    sys.exit(main())
