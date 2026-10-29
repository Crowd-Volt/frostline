#!/usr/bin/env python3
"""Static gate over an acquired iOS simulator runtime closure (Linux side).

  static_gate.py --tree EXTRACT/simruntime --extraction EXTRACT/extraction.json \
      --closure SUBSET_TRANSFER/closure.json \
      --full-transfer FULL_TRANSFER --full-receipt-sha256 SHA256 \
      --helpers-header DARLING_SRC/src/external/dyld/src/dyldSyscallInterface.h \
      --host-build BUILD/.../libsystem_kernel.dylib --host-build ... \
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
7. resolves absolute path strings and lists dlopen-family importers;
8. given --host-build, checks which required host symbols each built host library exports and
   which closure definitions a built host library would shadow.

Qualification (the default) needs --closure, --full-transfer and --full-receipt-sha256, refuses
before any analysis unless the extraction record and closure.json are bound to the extracted
receipt, and exits 0 only when every integrity check is exactly true. --analysis-only runs with
whatever inputs are given and is never qualified (exit 2, or 1 when a check fails).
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
SYS_OPS = {(3, 7, 4, 1): "DC ZVA", (3, 7, 4, 3): "DC GVA", (3, 7, 4, 4): "DC GZVA", (3, 7, 10, 1): "DC CVAC",
           (3, 7, 11, 1): "DC CVAU", (3, 7, 12, 1): "DC CVAP", (3, 7, 13, 1): "DC CVADP", (3, 7, 14, 1): "DC CIVAC",
           (3, 7, 5, 1): "IC IVAU", (3, 7, 3, 4): "CFP RCTX", (3, 7, 3, 5): "DVP RCTX", (3, 7, 3, 7): "CPP RCTX"}
# Linux /proc/cpuinfo feature each access needs; an absent flag is reported, not interpreted.
FEATURE = {"RNDR": "rng", "RNDRRS": "rng", "DIT": "dit", "SSBS": "ssbs", "TCO": "mte", "CNTPCTSS_EL0": "ecv",
           "CNTVCTSS_EL0": "ecv", "TPIDR2_EL0": "sme", "SVCR": "sme", "DC GVA": "mte", "DC GZVA": "mte"}
# Mnemonics of extensions an Apple core may implement and the host may not, with the cpuinfo flag.
FEATURE_MNEMONICS = [
    ("mte", "mte", re.compile(r"(irg|gmi|addg|subg|subps?|stg|stzg|st2g|stz2g|stgp|ldg|ldgm|stgm|stzgm)$")),
    ("mops", "mops", re.compile(r"(cpyf?[pme]|setg?[pme])[a-z]*$")),
    ("hbc", "hbc", re.compile(r"bc\.")),
    ("ls64", "ls64", re.compile(r"(ld64b|st64bv?0?)$")),
    ("wfxt", "wfxt", re.compile(r"(wfet|wfit)$")),
    ("sme", "sme", re.compile(r"(smstart|smstop)$")),
    ("lse128", "lse128", re.compile(r"(ldclrp|ldsetp|swpp)[al]*$")),
    ("rprfm", None, re.compile(r"rprfm$")),
]
CSSC = {"abs", "cnt", "ctz", "smax", "smin", "umax", "umin"}
FEATURE_RX = re.compile("|".join("(?:%s)" % rx.pattern for _, _, rx in FEATURE_MNEMONICS))
COMMPAGE_BASE = 0x0000000FFFFFC000
COMMPAGE_DEFINE = re.compile(r"#define\s+(_COMM_PAGE_\w+)\s+\(_COMM_PAGE_START_ADDRESS\s*\+\s*0x([0-9A-Fa-f]+)\)")
DLOPEN_FAMILY = {"_dlopen", "_dlopen_preflight", "_dlopen_from", "_dlopen_audited", "_NSAddImage",
                 "_NSCreateObjectFileImageFromFile", "_NSCreateObjectFileImageFromMemory", "__dyld_dlopen"}
LOADABLE = re.compile(r"\.(dylib|framework|bundle)(/|$)")

OBJDUMP_LINE = re.compile(r"^\s*([0-9a-f]+):\s+(\S.*)$")
COMMENT = re.compile(r"\s+(;|//)\s.*$")
X18 = re.compile(r"\b[xw]18\b")
CANDIDATE = re.compile(rb"[\xd4\xd5]")
C_MOV = re.compile(r"^mov x(\d+), #(-?0x[0-9a-f]+)$")
C_MOVK = re.compile(r"^movk x(\d+), #(0x[0-9a-f]+)(?:, lsl #(\d+))?$")
C_MEM = re.compile(r"\[x(\d+)(?:, #(-?0x[0-9a-f]+))?\]")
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
        self.addresses, self.functions, self.func = collections.Counter(), collections.defaultdict(set), None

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
            d, base, off = int(m.group(1)), regs.get(int(m.group(2))), int(m.group(3), 16)
            if base and base[0] == "page":
                regs[d] = ("addr", base[1] + off)
            elif base == ("table",) and off % 8 == 0:
                self.addresses[off // 8] += 1  # slot address formed; the load may follow a join
                self.functions[off // 8].add(self.func)
                regs.pop(d, None)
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
                self.functions[slot].add(self.func)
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
                "slot_addresses_formed": dict(self.addresses), "version_compares": self.compares,
                "slot_functions": {k: sorted(v, key=str) for k, v in self.functions.items()}}


class ConstantTracker:
    """mov/movk constants per register, reported when one is used as a load/store base in the commpage range."""

    def __init__(self):
        self.vals, self.hits = {}, []

    def step(self, addr, text, func):
        vals = self.vals
        mem = C_MEM.search(text)
        if mem and int(mem.group(1)) in vals:
            ea = (vals[int(mem.group(1))] + int(mem.group(2) or "0", 16)) & 0xFFFFFFFFFFFFFFFF
            if COMMPAGE[0] <= ea < COMMPAGE[1]:
                self.hits.append({"addr": "0x%x" % addr, "insn": text, "function": func, "effective_address": "0x%x" % ea})
        m = C_MOV.match(text)
        if m:
            vals[int(m.group(1))] = int(m.group(2), 16) & 0xFFFFFFFFFFFFFFFF
            return
        m = C_MOVK.match(text)
        if m:
            r, shift = int(m.group(1)), int(m.group(3) or "0")
            if r in vals:
                vals[r] = (vals[r] & ~(0xFFFF << shift)) | (int(m.group(2), 16) << shift)
            return
        mn = text.split(" ", 1)[0]
        if mn in ("b", "ret", "br") or mn == "bl" or mn.startswith("blr"):
            vals.clear()
            return
        if mn.startswith(NO_GPR_DEST):
            return
        m = H_LDP.match(text)
        if m:
            vals.pop(int(m.group(2)), None)
            vals.pop(int(m.group(4)), None)
            return
        m = H_DEST.match(text)
        if m:
            vals.pop(int(m.group(3)), None)


def disassemble(job):
    objdump, image, path, fat, sites, sections, helper_targets = job
    arch = ["--arch=arm64"] if fat else []
    cmd = [objdump, "-d", "--no-show-raw-insn", "--print-imm-hex"] + arch + [path]
    site_set = set(sites)
    before, open_windows, windows = collections.deque(maxlen=6), [], {}
    x18, unknown, n, func, prev = [], [], 0, None, None
    feature_hits, generic_sys = [], []
    mnemonics, sysreg_text = collections.Counter(), collections.Counter()
    tracker = HelperTracker(helper_targets) if helper_targets else None
    consts = ConstantTracker()
    with tempfile.TemporaryFile() as err:
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=err)
        for raw in proc.stdout:
            line = raw.decode("utf-8", "replace").rstrip("\n")
            if line.endswith(">:"):
                func = line[line.find("<") + 1:-2]
                consts.vals.clear()
                if tracker:
                    tracker.regs.clear()
                    tracker.func = func
                continue
            m = OBJDUMP_LINE.match(line)
            if not m:
                continue
            n += 1
            addr = int(m.group(1), 16)
            text = COMMENT.sub("", " ".join(m.group(2).split()))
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
            mn = text.split(" ", 1)[0]
            mnemonics[mn] += 1
            if mn in CSSC and text[len(mn) + 1:len(mn) + 2] in ("x", "w"):
                mnemonics["cssc:" + mn] += 1
                feature_hits.append({"addr": addr, "mnemonic": "cssc:" + mn, "function": func, "prev": prev})
            elif mn in ("mrs", "msr"):
                reg = text.split(", ", 1)[-1] if mn == "mrs" else text.split(" ", 2)[1].rstrip(",")
                sysreg_text[mn + " " + reg] += 1
                if reg.startswith(("S0_", "S1_")):
                    generic_sys.append({"addr": addr, "insn": text, "function": func, "prev": prev})
            elif FEATURE_RX.match(mn):
                feature_hits.append({"addr": addr, "mnemonic": mn, "function": func, "prev": prev})
            if "18" in text and X18.search(text):
                x18.append({"addr": "0x%x" % addr, "insn": text, "function": func, "prev": prev})
            if "<unknown>" in text:
                unknown.append(addr)
            consts.step(addr, text, func)
            if tracker:
                tracker.step(addr, text)
            prev = text
        rc = proc.wait()
        err.seek(0)
        stderr = err.read().decode("utf-8", "replace")
    near = lambda a: bisect.bisect_right(unknown, a + 32) - bisect.bisect_left(unknown, a - 32)
    for h in x18:
        h["unknown_neighbors"] = near(int(h["addr"], 16))
    for h in feature_hits + generic_sys:
        h["unknown_neighbors"] = near(h["addr"])
        h["addr"] = "0x%x" % h["addr"]
    site_neighbors = {a: near(a) for a in windows}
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
            "x18": x18, "commpage": consts.hits, "undecodable": words, "windows": windows,
            "site_unknown_neighbors": site_neighbors, "mnemonics": dict(mnemonics), "sysreg_text": dict(sysreg_text),
            "feature_hits": feature_hits, "generic_system_encodings": generic_sys,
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
    mask = []
    for l in uses:
        insn = l.split(" ", 1)[1]
        if reg == "TPIDRRO_EL0":
            pre = "tsd-masked-" if mask else "tsd-"
            if re.match(r"(and|bic) %s, %s, #" % (x, x), insn) and not mask:
                mask = [l]
                continue
            if re.match(r"ldr\S* \S+, \[%s(, #0x[0-9a-f]+)?\]$" % x, insn):
                return pre + "slot-load", mask + [l]
            if re.match(r"ldr\S* \S+, \[%s, x\d+, lsl #3\]$" % x, insn):
                return pre + "indexed-load", mask + [l]
            if re.match(r"st\S* \S+, \[%s(, #0x[0-9a-f]+)?\]$" % x, insn):
                return pre + "slot-store", mask + [l]
            if re.match(r"(add|mov|orr) ", insn):
                return pre + "base-derived", mask + [l]
            return pre + "other-use", mask + [l]
        if reg == "TPIDR_EL0":
            if re.match(r"and [xw]\d+, [xw]%d, #0xfff$" % rt, insn):
                return "cpu-number-low12", [l]
            if re.match(r"(ubfx|lsr|and|bfxil) ", insn):
                return "tpidr-field-extract", [l]
            return "tpidr-other-use", [l]
    return ("tsd-masked-no-use-in-window", mask) if mask else ("no-use-in-window", [])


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
        """(steps, decisive) for looking up `name` starting at library `path`.

        Steps are (kind, library, name-looked-up-there) in lookup order: "host" for a host library
        consulted (its exports are not known here), "reexport" for an export-trie entry that sends
        the lookup to another library, possibly under another name, and "image" for the closure image
        whose trie defines the name. A trie entry is decisive: dyld binds through it and does not try
        later re-exported libraries. A host library reached by searching re-exported libraries is not:
        if it lacks the name, the search goes on."""
        key = (name, path)
        if key in self.memo:
            return self.memo[key]
        if depth > 32:
            res = ([("too-deep", path, name)], True)
        elif path in self.host:
            res = ([("host", path, name)], False)
        elif path not in self.images:
            res = ([("missing", path, name)], False)
        else:
            img = self.images[path]
            deps = [dep_path(d["path"], path) for d in img.dylibs]
            e = self.exp(path).get(name)
            if e is not None and e["reexport"]:
                ordinal, other = e["reexport"]
                if 1 <= ordinal <= len(deps):
                    res = ([("reexport", path, name)] + self.search(other or name, deps[ordinal - 1], depth + 1)[0],
                           True)
                else:
                    res = ([("bad-reexport-ordinal", path, name)], True)
            elif e is not None:
                res = ([("image", path, name)], True)
            else:
                steps, res = [], None
                for d, dp in zip(img.dylibs, deps):
                    if d["kind"] != "reexport":
                        continue
                    sub, decisive = self.search(name, dp, depth + 1)
                    if decisive:
                        res = (steps + sub, True)
                        break
                    steps.extend(s for s in sub if s[0] == "host")
                if res is None:
                    res = (steps, False)
        self.memo[key] = res
        return res


def lookup_label(name, candidates):
    """The imported name, and the name a host is consulted under when a re-export renamed it."""
    renamed = sorted({n for _, n in candidates if n != name})
    return name if not renamed else "%s -> %s" % (name, " | ".join(renamed))


def host_surface(order, images, resolver):
    """Imports that only host libraries can satisfy ("required") and imports a host library is consulted
    for before the closure image that defines them ("host_or_closure"), grouped by the host libraries in
    lookup order. Each entry keeps the imported name, every (host, name) candidate, an example lookup
    chain and the importers."""
    groups = collections.defaultdict(lambda: {"required": {}, "host_or_closure": {}})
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
            steps, _ = resolver.search(name, deps[o - 1])
            candidates = [[s[1], s[2]] for s in steps if s[0] == "host"]
            provider = [steps[-1][1], steps[-1][2]] if steps and steps[-1][0] == "image" else None
            if not candidates:
                if provider is None:
                    unresolved.append({"image": p, "symbol": name, "weak": imp["weak"], "via": deps[o - 1],
                                       "steps": steps})
                continue
            hosts = " | ".join(dict.fromkeys(c[0] for c in candidates))
            kind = "host_or_closure" if provider else "required"
            entry = groups[hosts][kind].setdefault(lookup_label(name, candidates), {
                "imported_as": name, "candidates": candidates, "provider": provider, "chain": steps,
                "importers": set(), "weak_only": True, "variants": 0})
            if entry["candidates"] != candidates or entry["provider"] != provider:
                entry["variants"] += 1  # same label reached another way; the first chain is kept as the example
            entry["importers"].add(p)
            entry["weak_only"] = entry["weak_only"] and imp["weak"]
    surface = {}
    for hosts in sorted(groups):
        surface[hosts] = {kind: {label: dict(e, importers=len(e["importers"]))
                                 for label, e in sorted(groups[hosts][kind].items())}
                          for kind in ("required", "host_or_closure")}
    return surface, unresolved, dict(special), {k: sorted(set(v)) for k, v in dlopen.items()}


def host_coverage(surface, paths):
    """Compare the required host surface with built host libraries, matched by install name."""
    builds = load_host_builds(paths)
    return ({k: {kk: vv for kk, vv in b.items() if kk != "exports"} | {"exports": len(b["exports"])}
             for k, b in builds.items()}, coverage_from_builds(surface, builds))


def load_host_builds(paths):
    builds = {}
    for path in paths:
        with open(path, "rb") as f:
            data = f.read()
        img, _ = macho.arm64_image(data)
        install = (img.id_dylib or {}).get("path")
        builds[install] = {"file": os.path.abspath(path), "sha256": hashlib.sha256(data).hexdigest(),
                           "platform": (img.build or {}).get("platform"), "minos": (img.build or {}).get("minos"),
                           "exports": img.exports(),
                           "reexports_not_followed": [d["path"] for d in img.dylibs if d["kind"] == "reexport"]}
    return builds


def coverage_from_builds(surface, builds):
    out = {}
    for key, v in surface.items():
        hosts = key.split(" | ")
        if not all(h in builds for h in hosts):
            out[key] = {"status": "no build given for %s" % [h for h in hosts if h not in builds]}
            continue
        # an entry is satisfied when a candidate host build exports the name that host is consulted under
        exporting = lambda e: [[h, n] for h, n in e["candidates"] if n in builds[h]["exports"]]
        found = {label: exporting(e) for label, e in v["required"].items()}
        missing = {label: v["required"][label] for label, hit in found.items() if not hit}
        out[key] = {"required": len(v["required"]), "exported_by_build": len(v["required"]) - len(missing),
                    "missing": sorted(missing), "missing_non_weak": sorted(label for label, e in missing.items()
                                                                           if not e["weak_only"]),
                    "satisfied_by": {label: hit for label, hit in sorted(found.items()) if hit},
                    "build_would_shadow_closure": {label: {"provider": e["provider"], "host": exporting(e)}
                                                   for label, e in sorted(v["host_or_closure"].items())
                                                   if exporting(e)}}
    return out


def coverage_totals(surface, coverage):
    """Unique counts across lookup groups: imported names and (host, name) pairs, required and missing."""
    req, req_nw, miss, miss_nw, pairs_missing = set(), set(), set(), set(), set()
    for key, v in surface.items():
        cov = (coverage or {}).get(key, {})
        missing = set(cov.get("missing", []))
        for label, e in v["required"].items():
            req.add(e["imported_as"])
            if not e["weak_only"]:
                req_nw.add(e["imported_as"])
            if label in missing:
                miss.add(e["imported_as"])
                if not e["weak_only"]:
                    miss_nw.add(e["imported_as"])
                    pairs_missing.update(tuple(c) for c in e["candidates"])
    return {"required_imported_names": len(req), "required_non_weak": len(req_nw),
            "missing_imported_names": sorted(miss) if coverage else None,
            "missing_non_weak": sorted(miss_nw) if coverage else None,
            "missing_non_weak_count": len(miss_nw) if coverage else None,
            "missing_non_weak_host_names": sorted("%s:%s" % p for p in pairs_missing) if coverage else None}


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


# ---- input binding and qualification ------------------------------------------------------------
def check_extraction(ext, tree):
    """The extraction record must describe a complete, passing, receipt-pinned extraction of this tree."""
    reasons = []
    if ext.get("pass") is not True:
        reasons.append("the extraction record did not pass")
    if ext.get("kind") != "simruntime-extraction":
        reasons.append("not a complete extraction record (kind %r)" % ext.get("kind"))
    if ext.get("receipt_pinned") is not True:
        reasons.append("the extraction did not pin its receipt hash")
    if not ext.get("tree") or os.path.realpath(ext["tree"]) != os.path.realpath(tree):
        reasons.append("the extraction record is for %r, not %r" % (ext.get("tree"), tree))
    return {"ok": not reasons, "reasons": reasons}


def bind_closure(closure_path, ext, full_receipt_sha256=None):
    """closure.json must be the subset definition of the receipt that was extracted: an extra with
    these exact bytes of the receipt.json beside it, named by its subset scope, with that receipt
    being the extracted one and, when given, a subset of exactly the full acquisition checked."""
    closure_sha = sha256_file(closure_path)
    out = {"closure_sha256": closure_sha, "reasons": []}
    receipt_path = os.path.join(os.path.dirname(os.path.abspath(closure_path)), "receipt.json")
    if not os.path.isfile(receipt_path):
        out["reasons"].append("no receipt.json beside %s" % closure_path)
        out["bound"] = False
        return out
    out["receipt_sha256"] = sha256_file(receipt_path)
    if out["receipt_sha256"] != ext.get("receipt_sha256"):
        out["reasons"].append("the receipt beside the closure is not the extracted receipt")
    with open(receipt_path) as f:
        receipt = json.load(f)
    name = os.path.basename(closure_path)
    extras = [x for x in receipt.get("extras", []) if x.get("name") == name]
    if len(extras) != 1:
        out["reasons"].append("the receipt lists %d extras named %s" % (len(extras), name))
    elif extras[0].get("sha256") != closure_sha:
        out["reasons"].append("the closure bytes differ from the receipt's %s" % name)
    if (((receipt.get("scope") or {}).get("subset") or {}).get("closure") or {}).get("sha256") != closure_sha:
        out["reasons"].append("the receipt's subset scope does not name these closure bytes")
    if receipt.get("acquisition_id") != ext.get("acquisition_id") or \
            (receipt.get("manifest") or {}).get("sha256") != ext.get("manifest_sha256"):
        out["reasons"].append("the receipt's acquisition or manifest differs from the extraction record")
    if full_receipt_sha256 is not None:
        sub = receipt.get("subset_of") or {}
        if sub.get("receipt_sha256") != full_receipt_sha256 or sub.get("all_match") is not True:
            out["reasons"].append("the subset is not bound to the full acquisition %s" % full_receipt_sha256)
    out["bound"] = not out["reasons"]
    return out


def qualify(checks, mode):
    """Only qualification mode can qualify, and only when every check is exactly True. A check that
    did not run (None) is listed as not run and never counts as passed."""
    failed = sorted(k for k, v in checks.items() if v is False)
    not_run = sorted(k for k, v in checks.items() if v is not True and v is not False)
    qualified = mode == "qualification" and not failed and not not_run
    return {"mode": mode, "checks": checks, "failed": failed, "not_run": not_run, "qualified": qualified,
            "pass": qualified}


def exit_status(integrity):
    return 0 if integrity["qualified"] else (1 if integrity["failed"] else 2)


# ---- main -----------------------------------------------------------------------------------------
def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--tree", required=True, help="extracted simruntime bundle directory")
    ap.add_argument("--extraction", required=True, help="extraction.json written by verify_extract.py")
    ap.add_argument("--closure", help="closure.json recorded on the Mac")
    ap.add_argument("--full-transfer", help="full acquisition transfer; only receipt.json and manifest.jsonl.xz are read")
    ap.add_argument("--full-receipt-sha256")
    ap.add_argument("--helpers-header", help="Darling fork src/external/dyld/src/dyldSyscallInterface.h")
    ap.add_argument("--commpage-header", help="Darling fork src/external/xnu/osfmk/arm/cpu_capabilities.h")
    ap.add_argument("--host-build", action="append", default=[],
                    help="a built host library (Mach-O) to check against the required host surface")
    ap.add_argument("--objdump", required=True)
    ap.add_argument("--jobs", type=int, default=2)
    ap.add_argument("--out", required=True, help="new output directory")
    ap.add_argument("--analysis-only", action="store_true",
                    help="run without the qualification inputs; the result is never qualified (exit 2, or 1 "
                         "if a check fails)")
    args = ap.parse_args()
    if bool(args.full_transfer) != bool(args.full_receipt_sha256):
        raise SystemExit("--full-transfer and --full-receipt-sha256 go together")
    mode = "analysis-only" if args.analysis_only else "qualification"
    if mode == "qualification" and not (args.closure and args.full_transfer):
        raise SystemExit("qualification needs --closure, --full-transfer and --full-receipt-sha256; "
                         "use --analysis-only for an unqualified run")
    os.mkdir(args.out, 0o700)
    started = utc_now()
    with open(args.extraction) as f:
        ext = json.load(f)
    ext_check = check_extraction(ext, args.tree)
    closure_bind = bind_closure(args.closure, ext, args.full_receipt_sha256) if args.closure else None
    if mode == "qualification" and not (ext_check["ok"] and closure_bind["bound"]):
        integrity = qualify({"extraction_record": ext_check["ok"], "mac_closure_bound_to_receipt":
                             closure_bind["bound"]}, mode)
        with open(os.path.join(args.out, "static-gate.json"), "x") as f:
            json.dump({"schema": 1, "kind": "simruntime-static-gate", "started_utc": started,
                       "finished_utc": utc_now(), "tool": tool_identity(), "integrity": integrity,
                       "refused_before_analysis": True, "extraction_check": ext_check,
                       "closure_binding": closure_bind, "inputs": {"tree": os.path.abspath(args.tree),
                                                                   "extraction": os.path.abspath(args.extraction),
                                                                   "closure": os.path.abspath(args.closure)},
                       "execution": "none: no Apple binary was executed or modified"}, f, indent=1, sort_keys=True)
            f.write("\n")
        print(json.dumps({"integrity": integrity, "extraction_check": ext_check, "closure_binding": closure_bind},
                         indent=1))
        return exit_status(integrity)
    pool = multiprocessing.get_context("fork").Pool(args.jobs)  # forked before anything large is loaded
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
        if comparison["mac_closure_sha256"] != closure_bind["closure_sha256"]:
            closure_bind["reasons"].append("closure.json changed during the gate")
            closure_bind["bound"] = False
        comparison["bound_to_extracted_receipt"] = closure_bind["bound"]
        comparison["binding"] = closure_bind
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
    host_builds, coverage = host_coverage(surface, args.host_build) if args.host_build else (None, None)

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
            feat = FEATURE.get(name if cat == "sys" else name.split(" ", 1)[1].split("(")[0]) \
                if cat in ("sysreg", "pstate", "sys") else None
            if (cat == "sysreg" and name.split()[1] not in COUNT_ONLY) or cat == "pstate" or (
                    cat == "exception" and not name.startswith("brk")) or (
                    cat == "sys" and (feat or name.startswith("SYS #"))):
                site = {"image": p, "addr": addr, "category": cat, "kind": name, "rt": rt, "register_class": kind,
                        "in_data_in_code": dic, "section": "%s,%s" % (s["segname"], s["sectname"])}
                site.update(c.place(addr))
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
        s["unknown_neighbors"] = dis[s["image"]]["site_unknown_neighbors"].get(s["addr"])
        if s["in_data_in_code"]:
            s["class"] = "inside-data-in-code"
        elif w is None:
            s["class"] = "no-disassembly-at-site"
        elif s["unknown_neighbors"] >= 2:
            s["class"] = "likely-data (undecodable words within 32 bytes)"
        elif s["kind"] in ("mrs TPIDRRO_EL0", "mrs TPIDR_EL0"):
            s["class"], s["evidence"] = classify_site(w, s["addr"], s["kind"].split()[1], s["rt"])
        else:
            s["class"] = "listed"
        s["addr"] = "0x%x" % s["addr"]
    llvm_edges = []
    for p in order:
        mine = [[dep_path(d["path"], p), d["kind"]] for d in loaded[p].dylibs]
        theirs = [[dep_path(a, p), k] for a, k in dis[p]["llvm_dylibs"]]
        own = (loaded[p].id_dylib or {}).get("path")
        if own and theirs and theirs[0][0] == own:
            theirs = theirs[1:]  # llvm-objdump lists the image's own install name first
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
            used = sorted(set(res.get("slot_loads", {})) | set(res.get("slot_calls", {}))
                          | set(res.get("slot_addresses_formed", {})), key=str)
            helper_info["fork_header"] = {"path": os.path.abspath(args.helpers_header),
                                          "sha256": sha256_file(args.helpers_header), "slots": len(names),
                                          "highest_version": max(v for _, v in names), "unparsed_lines": unparsed}
            helper_info["slots_used"] = [
                {"slot": s, "name": names[s][0] if isinstance(s, int) and s < len(names) else None,
                 "fork_version_added": names[s][1] if isinstance(s, int) and s < len(names) else None,
                 "loads": res["slot_loads"].get(s, 0), "calls": res["slot_calls"].get(s, 0),
                 "addresses_formed": res["slot_addresses_formed"].get(s, 0),
                 "functions": res["slot_functions"].get(s, [])} for s in used]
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

    integrity = qualify({
        "extraction_record": ext_check["ok"],
        "mac_closure_bound_to_receipt": closure_bind["bound"] if closure_bind else None,
        "closure_complete": not fatal,
        "mac_closure_identical": comparison["identical"] if comparison else None,
        "full_manifest_binding": binding["pass"] if binding else None,
        "llvm_dylib_lists_agree": not llvm_edges,
        "all_images_valid": all(v["ok"] for v in validations),
        "objdump_ok": all(dis[p]["objdump_exit"] == 0 and dis[p]["llvm_dylibs_exit"] == 0 for p in order),
    }, mode)
    x18_hits = [dict(h, image=p, **{"class": "likely-data" if h["unknown_neighbors"] >= 2 else "code"})
                for p in order for h in dis[p]["x18"]]
    commpage = [dict(h, image=p) for p in order for h in dis[p]["commpage"]]
    mnem_total, mnem_images = collections.Counter(), collections.defaultdict(collections.Counter)
    for p in order:
        for k, v in dis[p]["mnemonics"].items():
            mnem_total[k] += v
            mnem_images[k][p] += v
    features = {}
    for feature, flag, rx in FEATURE_MNEMONICS + [("cssc", "cssc", None)]:
        keys = [k for k in mnem_total if (k.startswith("cssc:") if rx is None else rx.match(k))]
        if keys:
            imgs = collections.Counter()
            for k in keys:
                imgs.update(mnem_images[k])
            features[feature] = {"cpuinfo_flag": flag, "host_has_flag": flag in host_feats if flag else None,
                                 "count": sum(mnem_total[k] for k in keys), "mnemonics": {k: mnem_total[k] for k in keys},
                                 "images": dict(imgs.most_common())}
    after_branch = lambda h: bool(h.get("prev")) and h["prev"].split(" ", 1)[0] in ("b", "br", "ret", "braa", "brab")
    feature_hits = []
    for p in order:
        for h in dis[p]["feature_hits"]:
            cls = "likely-data" if h["unknown_neighbors"] >= 2 else (
                "after-unconditional-branch" if after_branch(h) else "code")
            feature_hits.append(dict(h, image=p, **{"class": cls}))
    for feature, flag, rx in FEATURE_MNEMONICS + [("cssc", "cssc", None)]:
        if feature in features:
            mine_hits = [h for h in feature_hits if (h["mnemonic"].startswith("cssc:") if rx is None
                                                     else rx.match(h["mnemonic"]))]
            features[feature]["by_class"] = dict(collections.Counter(h["class"] for h in mine_hits))
            features[feature]["code_by_image"] = dict(collections.Counter(
                h["image"] for h in mine_hits if h["class"] == "code").most_common())
            features[feature]["code_functions"] = dict(collections.Counter(
                "%s %s" % (h["image"].rsplit("/", 1)[-1], h["function"]) for h in mine_hits
                if h["class"] == "code").most_common(40))
    generic_sys = [dict(h, image=p, **{"class": "likely-data" if h["unknown_neighbors"] >= 2 else (
        "after-unconditional-branch" if after_branch(h) else "code")}) for p in order
                   for h in dis[p]["generic_system_encodings"]]
    for h in x18_hits:
        if h["class"] == "code" and after_branch(h):
            h["class"] = "after-unconditional-branch"
    commpage_names = {}
    if args.commpage_header:
        with open(args.commpage_header) as f:
            for m in COMMPAGE_DEFINE.finditer(f.read()):
                commpage_names.setdefault(int(m.group(2), 16), []).append(m.group(1))

    def commpage_name(ea):
        off = int(ea, 16) - COMMPAGE_BASE
        below = [o for o in commpage_names if o <= off]
        if off < 0 or not below:
            return None
        o = max(below)
        return "|".join(commpage_names[o]) + ("" if o == off else "+0x%x" % (off - o))

    llvm_sysregs = collections.Counter()
    for p in order:
        llvm_sysregs.update(dis[p]["sysreg_text"])
    mine = collections.Counter()
    for (c, n, k, d), cnt in totals.items():
        if c in ("sysreg", "pstate") and not d:
            mine[n] += cnt
    sysreg_crosscheck = {"decoder_outside_data_in_code": sum(mine.values()), "llvm_text": sum(llvm_sysregs.values()),
                         "differences": {n: [mine.get(n, 0), llvm_sysregs.get(n, 0)]
                                         for n in sorted(set(mine) | set(llvm_sysregs))
                                         if mine.get(n, 0) != llvm_sysregs.get(n, 0)}}
    summary = {
        "schema": 1, "kind": "simruntime-static-gate", "started_utc": started, "finished_utc": utc_now(),
        "tool": tool_identity(),
        "objdump": {"path": args.objdump, "sha256": sha256_file(args.objdump), "version": subprocess.run(
            [args.objdump, "--version"], stdout=subprocess.PIPE).stdout.decode().strip().splitlines()[:3]},
        "host": {"cpu_part": cpu_part, "features": sorted(host_feats), "kernel": os.uname().release},
        "inputs": {"mode": mode, "tree": os.path.abspath(args.tree), "extraction": os.path.abspath(args.extraction),
                   "extraction_check": ext_check,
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
        "host_builds": host_builds,
        "host_surface_totals": coverage_totals(surface, coverage),
        "host_build_coverage": {k: {kk: (len(vv) if isinstance(vv, (list, dict)) else vv) for kk, vv in v.items()}
                                for k, v in coverage.items()} if coverage else None,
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
        "sysreg_decoder_vs_llvm": sysreg_crosscheck,
        "feature_mnemonics": features,
        "x18": {"instructions_disassembled": sum(dis[p]["instructions"] for p in order), "hits": len(x18_hits),
                "by_class": dict(collections.Counter(h["class"] for h in x18_hits)),
                "code_hits": [{k: h[k] for k in ("image", "addr", "function", "insn", "unknown_neighbors", "prev",
                                                 "class")} for h in x18_hits if h["class"] != "likely-data"],
                "likely_data_by_image": dict(collections.Counter(h["image"] for h in x18_hits
                                                                 if h["class"] != "code"))},
        "commpage_accesses": {"hits": len(commpage),
                              "by_image": dict(collections.Counter(h["image"] for h in commpage).most_common()),
                              "by_address": [{"address": a, "count": c, "fork_header_name": commpage_name(a)}
                                             for a, c in sorted(collections.Counter(
                                                 h["effective_address"] for h in commpage).items())],
                              "fork_header": {"path": os.path.abspath(args.commpage_header),
                                              "sha256": sha256_file(args.commpage_header),
                                              "names": sum(len(v) for v in commpage_names.values())}
                              if args.commpage_header else None},
        "generic_system_encodings": generic_sys,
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
    dump("host-surface.json", {"surface": surface, "unresolved": unresolved, "host_builds": host_builds,
                               "coverage": coverage})
    dump("path-strings.json", strings)
    dump_lines("sites.jsonl", sites)
    dump_lines("x18.jsonl", x18_hits)
    dump_lines("feature-instructions.jsonl", feature_hits)
    dump_lines("commpage.jsonl", commpage)
    dump_lines("undecodable.jsonl", undecodable)
    dump_lines("validation.jsonl", validations)
    print(json.dumps({"integrity": integrity, "closure_images": len(order),
                      "host_abi_surface": summary["host_abi_surface"],
                      "host_build_coverage": summary["host_build_coverage"],
                      "host_surface_totals": {k: v for k, v in summary["host_surface_totals"].items()
                                              if not isinstance(v, list)},
                      "unresolved_non_weak": summary["imports"]["unresolved_non_weak"],
                      "sites": summary["sites"]["total"], "site_classes": summary["sites"]["by_kind_and_class"],
                      "x18": summary["x18"]["by_class"], "undecodable": summary["undecodable_words"]["by_class"],
                      "commpage_accesses": len(commpage), "sysreg_crosscheck": sysreg_crosscheck,
                      "features": {k: {"count": v["count"], "host_has_flag": v["host_has_flag"],
                                       "by_class": v.get("by_class")} for k, v in features.items()},
                      "generic_system_encodings": dict(collections.Counter(h["class"] for h in generic_sys)),
                      "helpers": {k: (helper_info or {}).get(k) for k in ("table_pointer_loads",
                                                                         "slots_beyond_fork_header")},
                      "out": args.out}, indent=1, default=str))
    return exit_status(integrity)


if __name__ == "__main__":
    sys.exit(main())
