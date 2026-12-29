#!/usr/bin/env python3
"""Frostline flmslc (lab 3 v45): Metal Shading Language source -> AIR-shaped LLVM 19 bitcode -> metallib, with upstream
clang only (Apache-2.0 WITH LLVM-exception) and our own prelude (gen_prelude.py). Serves MTLDevice newLibraryWithSource:
for the opt-in Indium layer through a source-hash cache. License: 0BSD (Frostline). No Apple file is read or produced.

  flmslc.py compile IN.metal OUT.metallib [-D NAME=VALUE ...]     one source
  flmslc.py serve CACHE_DIR --plugin SO                          compile requests the layer drops in CACHE_DIR/req
                                                                 (flmsl_service.py starts it with the kit's plugin)

Pipeline (each step is a separate tool so the IR can be inspected; --keep keeps the work dir):
 1. clang -E with the caller's preprocessor macros (MTLCompileOptions.preprocessorMacros); <metal_stdlib> is an empty stub
    so the prelude's macros (device, thread, ...) survive to step 3.
 2. entry points (vertex/fragment/kernel) and the stage structs they use are parsed from the preprocessed text; their
    [[attribute]]s are recorded and stripped; entry points become extern "C" __flmsl_<name>; vector constructors
    float4(...) become __msl::make<float4>(...). Binding indices, sizes and field offsets are left to clang to evaluate
    (extern "C" __constant globals), so enum-valued indices like [[buffer(idGlobalUBOIndex)]] need no evaluator here.
 3. clang-19 -x clcpp -cl-std=clc++2021 -target spir64 -include metal_prelude.h -O2 -> impl.ll
 4. an AIR entry wrapper per entry point (flattened stage_in, outputs as a literal struct) and the !air.vertex /
    !air.fragment / !air.kernel metadata Iridium reads, written as LLVM IR text.
 5. llvm-link + opt (internalize to the entry points, inline, flmsl-infer-as, O2), triple/datalayout set to AIR's.
 6. llvm-as-19 -> make-metallib.py (Indium's MTLB container writer).
"""
import contextlib, errno, fcntl, hashlib, json, os, re, resource, select, shutil, signal, stat, struct, subprocess, sys, tempfile, time

HERE = os.path.dirname(os.path.abspath(__file__))
CLANG = os.environ.get('FLMSL_CLANG', 'clang-19')
LLVM_LINK = os.environ.get('FLMSL_LLVM_LINK', 'llvm-link-19')
OPT = os.environ.get('FLMSL_OPT', 'opt-19')
LLVM_AS = os.environ.get('FLMSL_LLVM_AS', 'llvm-as-19')
PLUGIN = os.environ.get('FLMSL_PLUGIN', os.path.join(HERE, 'flmsl-plugin.so'))
PRELUDE = os.environ.get('FLMSL_PRELUDE', os.path.join(HERE, 'metal_prelude.h'))
STUBS = os.path.join(HERE, 'stub-include')
MAKE_METALLIB = os.environ.get('FLMSL_MAKE_METALLIB', os.path.join(HERE, 'make-metallib.py'))
AIR_DL = ('e-p:64:64:64-i1:8:8-i8:8:8-i16:16:16-i32:32:32-i64:64:64-f32:32:32-f64:64:64-v16:16:16-v24:32:32-v32:32:32-'
          'v48:64:64-v64:64:64-v96:128:128-v128:128:128-v192:256:256-v256:256:256-v512:512:512-v1024:1024:1024-n8:16:32')
STD_ATTRS = {'fallthrough', 'maybe_unused', 'nodiscard', 'likely', 'unlikely', 'noreturn', 'deprecated'}


class CompileError(Exception):
    pass

class UnsupportedThreadgroupMemory(CompileError):
    def __init__(self, functions, reason=None):
        self.functions = functions
        super().__init__((reason + ': ' if reason else 'threadgroup memory parameters are not supported yet: ') + ', '.join(functions))



class Transient(Exception):
    """A failure that says nothing about the source (a step timed out, was killed or ran out of memory, the disk was full, a
    tool is missing): serve() caches no .err for it, so a later request compiles again (review #1514 N1)."""


# serve() runs each request in a worker (_compile_isolated) with these limits; the developer CLI (compile) runs unlimited
STEP_TIMEOUT = 60           # seconds of wall time for one compiler step (clang, opt, llvm-link, ...)
REQUEST_TIMEOUT = 150       # seconds of wall time for one whole request in the worker (the Python passes included)
STEP_MEMORY = 4 << 30       # RLIMIT_AS of the worker and every compiler step it runs
LIMITED = False             # set in the worker: run() applies STEP_TIMEOUT
INCLUDE_ROOTS = None        # set in the worker: the only folders a source's #include may name (stub-include, the prelude's)
PCH = {}                    # set by serve(): {'-fms-extensions' among a compile's flags: the prelude precompiled for them}
_TRANSIENT_MARKS = ('PLEASE submit a bug report', 'LLVM ERROR: out of memory', 'std::bad_alloc', 'Cannot allocate memory',
                    'No space left on device', 'Disk quota exceeded', 'MemoryError', 'Stack dump:')


def run(cmd, check=True):
    """One compiler step. In the service worker it has STEP_TIMEOUT of wall time (then it is killed); a step killed by a
    signal or reporting a crash, out-of-memory or full disk is Transient, any other non-zero exit is a CompileError."""
    try:
        p = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    except OSError as e:
        raise Transient('%s: %s' % (os.path.basename(cmd[0]), e.strerror)) from None
    try:
        out, err = p.communicate(timeout=STEP_TIMEOUT if LIMITED else None)
    except subprocess.TimeoutExpired:
        p.kill(); p.wait()   # its own children share the worker's process group, which the service kills afterwards
        p.stdout.close(); p.stderr.close()
        raise Transient('%s timed out after %d s' % (os.path.basename(cmd[0]), STEP_TIMEOUT)) from None
    p = subprocess.CompletedProcess(cmd, p.returncode, out, err)
    if p.returncode and check:
        text = (p.stderr or p.stdout)[-6000:]
        if p.returncode < 0 or any(m in text for m in _TRANSIENT_MARKS):
            raise Transient(' '.join(cmd[:2]) + ' failed (%s):\n' % (('signal %d' % -p.returncode) if p.returncode < 0 else 'exit %d' % p.returncode) + text)
        raise CompileError(' '.join(cmd[:2]) + ' failed:\n' + text)
    return p


INCLUDE_DIRECTIVE = re.compile(r'^[ \t]*(?:#|%:|\?\?=)[ \t]*(?:include|include_next|import|embed)\b', re.M)


def _dep_paths(text):
    """The prerequisites of a make-style dependency file (clang -MD -MF)."""
    text = re.sub(r'\\\r?\n', ' ', text)
    target, _, deps = text.partition(': ')
    out, cur, i = [], '', 0
    while i < len(deps):
        ch = deps[i]
        if ch == '\\' and i + 1 < len(deps) and deps[i + 1] in ' #\\':
            cur += deps[i + 1]; i += 2; continue
        if ch == '$' and deps[i:i + 2] == '$$':
            cur += '$'; i += 2; continue
        if ch.isspace():
            if cur:
                out.append(cur); cur = ''
        else:
            cur += ch
        i += 1
    if cur:
        out.append(cur)
    return out


def check_includes(deps_file, work):
    """Every file the preprocessor read is a regular file under INCLUDE_ROOTS or the request's work folder: an #include of a
    FIFO, a device or any other host file is refused (review #1514 F2). The worker's Landlock domain already stops the open;
    this names the refusal and keeps the roots exact."""
    roots = [os.path.realpath(r) for r in (*INCLUDE_ROOTS, work)]
    try:
        with open(deps_file) as f:
            deps = _dep_paths(f.read())
    except OSError:
        raise CompileError('#include check: the preprocessor wrote no dependency list') from None
    for d in deps:
        real = os.path.realpath(os.path.join(work, d))
        try:
            regular = stat.S_ISREG(os.stat(real).st_mode)
        except OSError:
            regular = False
        if not regular or not any(real == r or real.startswith(r + os.sep) for r in roots):
            raise CompileError('#include of %r refused: only the Metal stub headers may be included' % d[-200:])


def refuse_include_directives(text):
    """The preprocessed text goes to clang a second time; a directive made by macro expansion (`#define H # include "x"`)
    would be obeyed there, so none may be left."""
    m = INCLUDE_DIRECTIVE.search(re.sub(r'\\\r?\n', '', text))
    if m:
        raise CompileError('#include refused: a preprocessing directive is left after preprocessing (%r)' % m.group(0).strip()[:80])


# ---------------------------------------------------------------- types
SCALARS = {'float': ('float', 4), 'half': ('half', 2), 'int': ('i32', 4), 'uint': ('i32', 4), 'short': ('i16', 2),
           'ushort': ('i16', 2), 'char': ('i8', 1), 'uchar': ('i8', 1), 'bool': ('i1', 1), 'long': ('i64', 8),
           'ulong': ('i64', 8), 'uint32_t': ('i32', 4), 'int32_t': ('i32', 4), 'uint16_t': ('i16', 2), 'int16_t': ('i16', 2),
           'uint8_t': ('i8', 1), 'int8_t': ('i8', 1)}
HALF_IS_FLOAT = True  # gen_prelude.py: half is computed as float
SHORT_IS_INT = True  # gen_prelude.py: short/ushort are computed as 32-bit integers
if HALF_IS_FLOAT:
    SCALARS['half'] = ('float', 4)
if SHORT_IS_INT:
    SCALARS['short'] = ('i32', 4); SCALARS['ushort'] = ('i32', 4); SCALARS['int16_t'] = ('i32', 4); SCALARS['uint16_t'] = ('i32', 4)
CANON = {'half': 'float' if HALF_IS_FLOAT else 'half', 'short': 'int' if SHORT_IS_INT else 'short', 'ushort': 'uint' if SHORT_IS_INT else 'ushort', 'uint32_t': 'uint', 'int32_t': 'int', 'uint16_t': 'ushort', 'int16_t': 'short', 'uint8_t': 'uchar', 'int8_t': 'char'}


def metal_type(t):
    t = re.sub(r'\b(metal|simd)::', '', t).strip()
    t = re.sub(r'^(?:vector|simd)_((?:float|half|int|uint|short|ushort|char|uchar|long|ulong|bool)[234])$', r'\1', t)
    m = re.fullmatch(r'(?:packed_)?([a-z0-9_]+?)([234])?', t)
    if not m or m.group(1) not in SCALARS:
        return None
    base, n = m.group(1), int(m.group(2) or 1)
    return CANON.get(base, base), n


def io_types(t):
    """(memory type in the struct, AIR interface type): a bool varying is an i8 in memory and a uint in the interface"""
    mt = metal_type(t)
    if mt and mt[0] == 'bool':
        return ('i8' if mt[1] == 1 else f'<{mt[1]} x i8>'), ('i32' if mt[1] == 1 else f'<{mt[1]} x i32>')
    lt = llvm_type(t)
    return lt, lt


def llvm_type(t):
    mt = metal_type(t)
    if not mt:
        raise CompileError('unsupported stage I/O type ' + t)
    s = SCALARS[mt[0]][0]
    return s if mt[1] == 1 else f'<{mt[1]} x {s}>'


def metal_name(t):
    mt = metal_type(t)
    if mt and mt[0] == 'bool':
        return 'uint' + ('' if mt[1] == 1 else str(mt[1]))
    return t if not mt else mt[0] + ('' if mt[1] == 1 else str(mt[1]))


# ---------------------------------------------------------------- source parsing
def match_close(s, i, o, c):
    d = 0
    for j in range(i, len(s)):
        if s[j] == o:
            d += 1
        elif s[j] == c:
            d -= 1
            if d == 0:
                return j
    raise CompileError('unbalanced ' + o)


def split_top(s, sep=','):
    out, d, cur, i = [], 0, '', 0
    while i < len(s):
        ch = s[i]
        if s.startswith('[[', i):
            j = s.index(']]', i) + 2
            cur += s[i:j]; i = j; continue
        if ch in '(<[{':
            d += 1
        elif ch in ')>]}':
            d -= 1
        if ch == sep and d == 0:
            out.append(cur); cur = ''
        else:
            cur += ch
        i += 1
    if cur.strip():
        out.append(cur)
    return out


ATTR_RE = re.compile(r'\[\[(.*?)\]\]', re.S)


ATTR_NAME_RE = re.compile(r'[A-Za-z_][\w:]*')


def attr_items(body):
    """lab 3 v77 L3-0392: the attributes of one [[...]], separated by commas or by white space. Skia's SkSL->MSL writes
    'user(locn0) flat' in one bracket, which Metal accepts; read as one item that matched nothing, so the stage struct
    had no attributes: its half fields got 16-bit storage and the entry wrapper stored a float4 into an 8-byte struct
    (the pass-through fragment returned undef: Flutter/Skia partial repaints drew transparent black, AppFlowy's empty
    page, MEASURED lab 3 v77), and 'flat' was lost. None when the text is not a plain attribute list."""
    out, i, n = [], 0, len(body)
    while True:
        while i < n and (body[i].isspace() or body[i] == ','):
            i += 1
        if i >= n:
            return out
        m = ATTR_NAME_RE.match(body, i)
        if not m:
            return None
        i = m.end()
        j = i
        while j < n and body[j].isspace():
            j += 1
        arg = None
        if j < n and body[j] == '(':
            try:
                e = match_close(body, j, '(', ')')
            except CompileError:
                return None
            arg, i = body[j + 1:e].strip(), e + 1
        out.append((m.group(0), arg))


def parse_attrs(text):
    """'x [[buffer(1), flat]]' -> ('x', [('buffer','1'), ('flat',None)]); 'x [[user(locn0) flat]]' likewise (L3-0392)"""
    attrs = []
    for m in ATTR_RE.finditer(text):
        items = attr_items(m.group(1))
        if items is not None:
            attrs.extend(items)
            continue
        for a in split_top(m.group(1)):
            a = a.strip()
            mm = re.fullmatch(r'([A-Za-z_][\w:]*)\s*(?:\((.*)\))?', a, re.S)
            if mm:
                attrs.append((mm.group(1), mm.group(2).strip() if mm.group(2) is not None else None))
    return ATTR_RE.sub(' ', text).strip(), attrs


def parse_decl(text):
    """'device const Foo& name' -> dict(type='Foo', quals=..., ref='&', name='name', array=None)"""
    text = ' '.join(text.split())
    m = re.fullmatch(r'(.*?)([&*]?)\s*([A-Za-z_]\w*)\s*(\[[^\]]*\])?', text)
    if not m:
        raise CompileError('cannot parse declaration: ' + text)
    pre, ref, name, arr = m.groups()
    words = pre.replace('&', ' ').replace('*', ' ').split()
    quals = [w for w in words if w in ('device', 'constant', 'const', 'thread', 'threadgroup', 'volatile')]
    ty = ' '.join(w for w in words if w not in quals)
    if '&' in pre or '*' in pre:
        ref = ref or ('&' if '&' in pre else '*')
    return dict(type=ty, quals=quals, ref=ref, name=name, array=arr)


def declarator_without_initializer(text):
    depth = 0
    for index, char in enumerate(text):
        if char in '[(': depth += 1
        elif char in '])': depth -= 1
        elif depth == 0 and char in '={': return text[:index].strip()
    return text.strip()

def find_structs(src):
    structs = {}
    for m in re.finditer(r'\bstruct\s+(?:alignas\s*\([^)]*\)\s*)?(?:([A-Za-z_]\w*)\s*)?\{', src):
        name = m.group(1)
        b = m.end() - 1
        e = match_close(src, b, '{', '}')
        names = [name] if name else []
        if re.search(r'\btypedef\s*$', src[:m.start()]):
            alias = re.match(r'\s*([A-Za-z_]\w*)\s*;', src[e + 1:])
            if alias:
                names.append(alias.group(1))
        if not names:
            continue
        body = src[b + 1:e]
        fields = []
        for f in split_top(body, ';'):
            f = f.strip()
            if not f or '(' in ATTR_RE.sub('', f) or f.startswith(('struct', 'union', 'enum', 'static', 'using', 'typedef')):
                continue
            decl, attrs = parse_attrs(f)
            first = None
            for part in split_top(decl):  # float a, b;
                part = part.strip()
                if not part:
                    continue
                if first is not None:
                    prefix = ' '.join(first['quals'] + [first['type']])
                    d = parse_decl(prefix + ' ' + declarator_without_initializer(part))
                    d['attrs'] = attrs; fields.append(d); continue
                d = parse_decl(declarator_without_initializer(part)); d['attrs'] = attrs; fields.append(d); first = d
        for name in names:
            structs.setdefault(name, fields)
    return structs


STAGES = ('vertex', 'fragment', 'kernel')


def find_entries(src):
    entries = []
    for m in re.finditer(r'\b(vertex|fragment|kernel)\b', src):
        rest = src[m.end():]
        mb = re.match(r'\s+((?:[A-Za-z_][\w:]*)(?:\s*<[^>]*>)?)\s+([A-Za-z_]\w*)\s*\(', rest)
        if mb and mb.group(1) not in STAGES:  # "kernel void f(" / "vertex Out f("
            ret, name = mb.group(1), mb.group(2)
            start = m.start(); kw = (m.start(), m.end())
            paren = m.end() + mb.end() - 1
        else:
            ma = re.match(r'\s+([A-Za-z_]\w*)\s*\(', rest)
            if not ma:
                continue
            # "Out vertex f(": the return type is the text before the keyword back to the previous ; } { or line start
            k = m.start()
            j = max(src.rfind(';', 0, k), src.rfind('}', 0, k), src.rfind('{', 0, k), src.rfind('\n\n', 0, k))
            ret = src[j + 1:k].strip()
            if not ret or ret.startswith('#') or not re.fullmatch(r'[\w:<>, ]+', ret):
                continue
            name = ma.group(1); start = j + 1 + (len(src[j + 1:k]) - len(src[j + 1:k].lstrip()))
            kw = (m.start(), m.end()); paren = m.end() + ma.end() - 1
        close = match_close(src, paren, '(', ')')
        params = []
        for p in split_top(src[paren + 1:close]):
            decl, attrs = parse_attrs(p)
            if decl.strip() in ('', 'void'):
                continue
            d = parse_decl(decl); d['attrs'] = attrs; params.append(d)
        entries.append(dict(stage=m.group(1), ret=ret, name=name, start=start, kw=kw, paren=paren, close=close, params=params))
    return entries


RESOURCE_ARRAY = re.compile(r'(?:::)?(?:metal::)?array\s*<\s*((?:(?:::)?metal::)?(?:(?:texture|depth)\w+\s*<[^<>]*>|sampler))\s*,\s*(\d+)\s*>\s*'
                            r'([A-Za-z_]\w*)\s*\[\[\s*(texture|sampler)\s*\(([^\[\]]*)\)\s*\]\]')


def resource_arrays(src):
    """webgl lane: an entry parameter `array<texture2d<float>, N> t [[texture(i)]]` (or of samplers; ANGLE binds every
    sampler array so, three.js's shadow maps) is N bindings from i, as in Metal: N parameters, and the array is a local
    of the same name at the start of the body."""
    for e in reversed(find_entries(src)):
        head = src[e['paren']:e['close']]
        found = list(RESOURCE_ARRAY.finditer(head))
        if not found:
            continue
        brace = src.find('{', e['close'])
        if brace < 0 or ';' in src[e['close']:brace]:
            continue   # a declaration without a body
        locals_, out, pos = [], [], 0
        for m in found:
            ty, count, name, kind, index = m.groups()
            if not 1 <= int(count) <= 16:
                raise CompileError(f'{e["name"]}: parameter {name} is an array of {count} {kind}s (1 to 16 are supported)')
            parts = [f'{name}__fl{k}' for k in range(int(count))]
            out.append(head[pos:m.start()])
            out.append(', '.join(f'{ty} {part} [[{kind}(({index}) + {k})]]' for k, part in enumerate(parts)))
            pos = m.end()
            locals_.append(f' metal::array<{ty}, {count}> {name} = {{{{{", ".join(parts)}}}}};')
        out.append(head[pos:])
        src = src[:e['paren']] + ''.join(out) + src[e['close']:brace + 1] + ''.join(locals_) + src[brace + 1:]
    return src


VEC_CTOR = re.compile(r'(?<![\w:.])(?:(?:::)?metal::)?(?:(?:vector|simd)_(?=(?:float|half|int|uint|short|ushort|char|uchar|long|ulong|bool)[234]\())?(float|half|int|uint|short|ushort|char|uchar|long|ulong|bool)([234])\(')


VEC_CAST = re.compile(r'(?<![\w:.])static_cast\s*<\s*(?:(?:::)?metal::)?(float|half|int|uint|short|ushort|char|uchar|long|ulong)([234])\s*>\s*\(')


TEMPLATE_HEAD = re.compile(r'\btemplate\s*<')
TYPE_PARAM = re.compile(r'^\s*(?:typename|class)\s*(?:\.\.\.\s*)?([A-Za-z_]\w*)\s*(?:=.*)?$', re.S)


def template_casts(s):
    """A functional cast to a template type parameter, T(x), is a conversion in MSL; when T is a vector, clang's own
    cast between same-size vectors reinterprets the bits (ANGLE's ANGLE_ftoi: X(clamp(y, ...)) with X = int2 became an
    OpBitcast of floats, lab 3 12-02). Inside each template's body such casts become ::__msl::tcast<T>(...), which
    converts vectors like a vector constructor and is T(...) for every other type."""
    edits = []
    for m in TEMPLATE_HEAD.finditer(s):
        close = match_close(s, m.end() - 1, '<', '>')
        names = [t.group(1) for t in (TYPE_PARAM.match(a) for a in split_top(s[m.end():close])) if t]
        brace, semi = s.find('{', close), s.find(';', close)
        if not names or brace < 0 or (0 <= semi < brace):
            continue
        end = match_close(s, brace, '{', '}')
        cast = re.compile(r'(?<![\w:.~>])(' + '|'.join(map(re.escape, names)) + r')\s*\(')
        for c in cast.finditer(s, brace, end):
            if re.search(r'\boperator\s*$', s[max(0, c.start() - 16):c.start()]):
                continue
            edits.append((c.start(), c.end(), f'::__msl::tcast<{c.group(1)}>('))
    out, pos = [], 0
    for a, b, txt in sorted(set(edits)):
        if a < pos:
            continue   # nested templates name the same cast once
        out.append(s[pos:a]); out.append(txt); pos = b
    out.append(s[pos:])
    return ''.join(out)


def rewrite(src, entries):
    """strip stage keywords and MSL attributes, rename entry points, rewrite vector constructors"""
    edits = []  # (start, end, text)
    for e in entries:
        edits.append((e['kw'][0], e['kw'][1], ''))
        # rename: the name sits right before the parameter list
        nm = re.search(r'([A-Za-z_]\w*)\s*$', src[:e['paren']])
        edits.append((nm.start(1), nm.end(1), '__flmsl_' + e['name']))
        edits.append((e['start'], e['start'], 'extern "C" '))
    out, pos = [], 0
    for s, t, txt in sorted(edits):
        out.append(src[pos:s]); out.append(txt); pos = t
    out.append(src[pos:])
    s = ''.join(out)

    def attr_sub(m):
        names = [a.strip().split('(')[0].strip() for a in split_top(m.group(1))]
        return m.group(0) if all(n in STD_ATTRS or n.startswith('clang::') for n in names) else ' '
    s = ATTR_RE.sub(attr_sub, s)
    s = VEC_CTOR.sub(lambda m: f'::__msl::make<{m.group(1)}{m.group(2)}>(', s)
    s = template_casts(s)
    # C++ cast syntax inside comments/string literals is data, not shader code.
    parts, pos = [], 0
    for token in _DIALECT_TOKENS.finditer(s):
        if token.group('quoted'):
            parts.append(VEC_CAST.sub(lambda m: f'::__msl::make<{m.group(1)}{m.group(2)}>(', s[pos:token.start()]))
            parts.append(token.group(0)); pos = token.end()
    parts.append(VEC_CAST.sub(lambda m: f'::__msl::make<{m.group(1)}{m.group(2)}>(', s[pos:]))
    s = ''.join(parts)
    return s


# Clang's __identifier operator makes a keyword an identifier with the SAME
# spelling. No generated symbol name can collide with a user's identifier.
# Inventory: llvmorg-19.1.1 TokenKinds.def/OpenCLImageTypes.def, classified in
# C++17 vs OpenCL C++2021; include keywords newly enabled by -fms-extensions.
with open(os.path.join(HERE, 'dialect-keywords.json')) as _f:
    _DIALECT_WORDS = json.load(_f)
_DIALECT_WORDS = set(_DIALECT_WORDS['opencl']) | set(_DIALECT_WORDS['ms_extensions'])
_DIALECT_TOKENS = re.compile(
    r'(?P<quoted>(?:u8|u|U|L)?R"(?P<delimiter>[^\s()\\]{0,16})\(.*?\)(?P=delimiter)"'
    r'|"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\'|/\*.*?\*/|//[^\n]*)'
    r'|(?<![\w\x80-\U0010ffff])(?P<word>[A-Za-z_]\w*)(?![\w\x80-\U0010ffff])', re.S)


def dialect_identifiers(source):
    if any(match['word'] == '__identifier' for match in _DIALECT_TOKENS.finditer(source)):
        raise CompileError("Metal identifier '__identifier' cannot be represented by the OpenCL identifier escape")
    return _DIALECT_TOKENS.sub(
        lambda match: '__identifier(' + match['word'] + ')'
        if match['word'] in _DIALECT_WORDS else match[0], source)


# <simd/simd.h> names the 16-bit vectors and matrices again: `typedef half2 simd_half2;`. The storage rewrites take such a
# spelling (also `simd::`) for the type it is a typedef of. These are ordinary identifiers, so a source that declares one
# of them as anything else loses it: the rewrites leave that name alone and the audit refuses it where it shapes memory.
_SIMD16_NAME = r'(?:(?:vector|simd)_(?:half|u?short)[234]|(?:matrix|simd)_half[234]x[234])'
_SIMD16_TYPEDEF = re.compile(r'\btypedef\s+((?:half|u?short)[234]|half[234]x[234])\s+((?:vector|simd|matrix)_\1)\s*;')
_SIMD16_USING = re.compile(r'\busing\s+::\s*' + _SIMD16_NAME + r'\s*;')
# the optional simd.h part in front of a built-in 16-bit spelling; _sub16 checks the whole name
_SIMD = r'(?P<simd>(?:::\s*)?(?:simd\s*::\s*)?(?:vector|simd|matrix)_)?'
_METAL = r'(?:metal\s*::\s*(?!(?:vector|simd|matrix)_))?'
_QUALIFIER_WORDS = {'const', 'volatile', 'constant', 'device', 'thread', 'threadgroup', 'threadgroup_imageblock', 'ray_data',
                    'object_data', 'static', 'constexpr', 'inline', 'extern', 'mutable', 'signed', 'unsigned', 'restrict',
                    '__restrict'}


_BEFORE_EXPRESSION = ('return', 'case', 'else', 'do', 'sizeof', 'alignof')


def _without_simd_header(masked):
    """`masked` without simd.h's own declarations of its 16-bit names."""
    blank = lambda m: re.sub(r'[^\n]', ' ', m[0])
    return _SIMD16_USING.sub(blank, _SIMD16_TYPEDEF.sub(blank, masked))


def _declares(masked, name):
    """Whether `name` may be declared in `masked` (as a type, variable, member, parameter, enumerator ...). It reads
    tokens, so it answers yes whenever the tokens around an occurrence could be a declaration."""
    token = re.compile(r'(?:[A-Za-z_]\w*|\.\.\.|::|\S)\s*$')
    for m in re.finditer(r'\b' + name + r'\b', masked):
        at = m.start()
        while True:
            before = token.search(masked, max(0, at - 200), at)
            prev = before[0].strip() if before else ''
            if prev not in _QUALIFIER_WORDS:
                break
            at = before.start()
        if prev in ('struct', 'union', 'class', 'enum', 'typename', 'using'):
            return True
        if re.search(r'\busing\s+(?!namespace\b)(?:[A-Za-z_]\w*\s*::\s*)+$', masked[max(0, m.start() - 200):m.start()]):
            return True
        if not re.match(r'\s*(?:[;=,()\[\]{}>]|:(?!:)|(?:__attribute__|alignas|asm|__asm__)\b)', masked[m.end():m.end() + 200]):
            continue
        after = masked[m.end():m.end() + 200].lstrip()
        if after.startswith('('):
            # `int name(5);` declares it; after anything else `name(` constructs or converts
            if re.fullmatch(r'[A-Za-z_]\w*', prev) and prev not in _BEFORE_EXPRESSION:
                return True
            continue
        if prev == '(':
            opener = token.search(masked, max(0, before.start() - 200), before.start())
            word = opener[0].strip() if opener else ''
            if re.fullmatch(r'[A-Za-z_]\w*', word) and word not in _BEFORE_EXPRESSION:
                return True
            if word not in ('sizeof', 'alignof', '<') and re.match(r'\)\s*[;=\[]', after):
                return True   # `int *(name) = 0;`: no cast ends here
        elif prev == ',' and after.startswith('>') or prev in ('*', '&', '>', ',', '{', '}', ')', '[', ']', '...'):
            return True
        elif re.fullmatch(r'[A-Za-z_]\w*', prev) and prev not in _BEFORE_EXPRESSION:
            return True
    return False


def simd16_names(src):
    """The simd.h 16-bit names that, in this source, mean only what simd.h declares them as."""
    masked = _mask_code(src)
    names = {m.group(2) for m in _SIMD16_TYPEDEF.finditer(masked) if re.fullmatch(_SIMD16_NAME, m.group(2))}
    rest = _without_simd_header(masked)
    return frozenset(n for n in names if not _declares(rest, n))


def _is_16bit(match, simd16):
    """A match of a 16-bit spelling counts when it is the built-in name, or one of `simd16`."""
    return not match['simd'] or re.sub(r'.*::\s*', '', match['simd']) + match['type'] in simd16


def _sub16(pattern, replace, text, simd16):
    return pattern.sub(lambda m: replace(m) if _is_16bit(m, simd16) else m[0], text)


def _builtin_16bit_type(ty, simd16):
    """A field's type with simd.h's 16-bit names read as the types they are typedefs of. For classifying only: the
    source keeps its spelling."""
    return re.sub(r'(?<![\w:])' + _SIMD + r'(?P<type>(?:half|u?short)[234](?:x[234])?)\b',
                  lambda m: m['type'] if _is_16bit(m, simd16) else m[0], ty)


HALF_FIELD = re.compile(r'^(?P<lead>\s*(?:const\s+)?)' + _SIMD + r'(?P<type>half(?P<n>[234]?))(?=\s+[A-Za-z_])')
HALF_ARRAY = re.compile(r'\barray<\s*' + _SIMD + r'(?P<type>half(?P<n>[234]?))\s*,')
HALF_MATRIX_FIELD = re.compile(r'^(?P<lead>\s*(?:const\s+)?)' + _SIMD + r'(?P<type>half(?P<c>[234])x(?P<r>[234]))(?=\s+[A-Za-z_])')   # Metal: C columns of halfR
HALF_MATRIX_ARRAY = re.compile(r'\barray<\s*' + _SIMD + r'(?P<type>half(?P<c>[234])x(?P<r>[234]))\s*,')
PACKED_HALF_FIELD = re.compile(r'^(\s*(?:const\s+)?)packed_half([234])(?=\s+[A-Za-z_])')   # lab 3 v131



def name_typedef_records(src):
    """lab 3 v121: `typedef struct { ... } Name;` (C headers shared with Swift: Metal Sketch Dojo's Light, Material) becomes
    `typedef struct Name { ... } Name;`, so record_copy_declarations can give it constructors (an unnamed class cannot
    declare one). Valid C++: a typedef may name its own class. Layout and every use of Name are unchanged."""
    edits = []
    for m in re.finditer(r'\btypedef\s+struct\s*((?:alignas\s*\([^)]*\)\s*)?)\{', src):
        end = match_close(src, m.end() - 1, '{', '}')
        alias = re.match(r'\s*([A-Za-z_]\w*)\s*;', src[end + 1:])
        if alias:
            # `typedef struct{` has no space to keep the name apart from the keyword
            edits.append((m.end() - 1, ('' if src[m.end() - 2].isspace() else ' ') + alias.group(1) + ' '))
    for at, text in reversed(edits):
        src = src[:at] + text + src[at:]
    return src


def record_copy_declarations(src):
    """Keep plain MSL records copyable from both constant and thread storage.

    OpenCL C++ can infer the implicit record copy constructor's address space
    from its first use, leaving a later thread copy unable to bind. Explicitly
    defaulted constructors retain C++17 aggregate initialization and layout.
    Records with methods/constructors keep their own copy semantics.
    """
    src = name_typedef_records(src)
    edits = []
    for m in re.finditer(r'\bstruct\s+(?:alignas\s*\([^)]*\)\s*)?([A-Za-z_]\w*)\s*\{', src):
        end = match_close(src, m.end() - 1, '{', '}')
        body = ATTR_RE.sub('', src[m.end():end])
        if '(' in body:
            continue
        name = m[1]
        declarations = f' {name}() = default; {name}(const {name}&) = default; {name}(const constant {name}&) = default; '
        if re.search(r'\b(?:struct|union|class)\b', body):
            if not re.search(r'\b(?:struct|union)\s*\{', body):
                continue
            # lab 3 v115: a nested anonymous struct/union (SceneKit's scn_light) has no constructor of its own, so the
            # defaulted constant copy cannot be formed: copy the bytes. The record stops being an aggregate.
            # metal-batch 12-06: one constant-size memcpy, not a byte loop. A loop over a record too large to unroll (scn_light,
            # 256 bytes) stores at a run-time byte offset into the local, which SROA cannot split and Iridium refuses
            # ("getelementptr steps past a local or constant object"): SceneKit's commonprofile_frag was left out and no
            # lit model drew. The memcpy is what clang emits for a defaulted copy; SROA splits it into typed loads.
            declarations = (f' {name}() = default; {name}(const {name}&) = default; {name}(const constant {name}& o) {{ '
                            f'__builtin_memcpy(this, &o, sizeof({name})); }} ')
        # A valid aggregate with const fields can have an unused deleted default
        # constructor. That is generated-code diagnostics, not a shader warning.
        pragma = lambda message: '_Pragma(' + json.dumps(message) + ') '
        edits.append((end, pragma('clang diagnostic push')
                      + pragma('clang diagnostic ignored "-Wdefaulted-function-deleted"')
                      + declarations + pragma('clang diagnostic pop')))

    for at, text in reversed(edits):
        src = src[:at] + text + src[at:]
    return src


ASSIGNED = re.compile(r'\s*(?:[-+*/%&|^]|<<|>>)?=(?!=)')


def half_storage(src, structs, simd16=None):
    """lab 3 v55 L3-0307: half/halfN fields (and array<halfN, K>) of structs that are not stage in/out get Metal's 16-bit
    storage (::__msl::hstoreN), so buffer blocks keep Metal's field offsets while half is computed as float. Field
    declarations only (no member functions); stage structs (any field with an attribute) are left alone."""
    if not HALF_IS_FLOAT:
        return src
    simd16 = simd16_names(src) if simd16 is None else simd16
    io = {n for n, fields in structs.items() if any(f.get('attrs') for f in fields)}
    edits = []
    for m in re.finditer(r'\bstruct\s+(?:alignas\s*\([^)]*\)\s*)?(?:([A-Za-z_]\w*)\s*)?\{', src):
        b = m.end() - 1
        e = match_close(src, b, '{', '}')
        names = [m.group(1)] if m.group(1) else []
        if re.search(r'\btypedef\s*$', src[:m.start()]):
            alias = re.match(r'\s*([A-Za-z_]\w*)\s*;', src[e + 1:])
            if alias:
                names.append(alias.group(1))
        if any(name in io for name in names):
            continue
        pos = b + 1
        for piece in split_top(src[b + 1:e], ';'):
            start = src.find(piece, pos, e + 1) if piece else -1
            if start < 0:
                break
            pos = start + len(piece)
            if '(' in piece or piece.strip().startswith(('struct', 'union', 'enum', 'static', 'using', 'typedef')):
                continue
            new = _sub16(HALF_MATRIX_FIELD, lambda h: f'{h["lead"]}::__msl::hmat{h["c"]}x{h["r"]}', piece, simd16)
            new = _sub16(HALF_MATRIX_ARRAY, lambda h: f'array<::__msl::hmat{h["c"]}x{h["r"]},', new, simd16)
            new = _sub16(HALF_FIELD, lambda h: f'{h["lead"]}::__msl::hstore{h["n"] or 1}', new, simd16)
            new = _sub16(HALF_ARRAY, lambda h: f'array<::__msl::hstore{h["n"] or 1},', new, simd16)
            new = PACKED_HALF_FIELD.sub(lambda h: f'{h.group(1)}::__msl::phstore{h.group(2)}', new)   # lab 3 v131
            if new != piece:
                edits.append((start, pos, new))
    out, p = [], 0
    for a, z, txt in edits:
        out.append(src[p:a]); out.append(txt); p = z
    out.append(src[p:])
    out = ''.join(out)
    # reads of a scalar/vector half field go through __f() (the float value): `u->c.xy`, `x * u->d` then compile as on a half.
    # Names that are also fields of another struct with another type are left to the conversion operator.
    is_half = lambda f: re.fullmatch(r'(?:const\s+)?(?:packed_)?half[234]?', _builtin_16bit_type(f['type'] or '', simd16))
    other = {f['name'] for fields in structs.values() for f in fields if not is_half(f) or f.get('array')}
    other |= {f['name'] for n in io for f in structs[n]}
    names = sorted({f['name'] for n, fields in structs.items() if n not in io for f in fields
                    if is_half(f) and not f.get('array')} - other)
    if names:
        out = re.sub(
            r'(->|\.)(\s*)(' + '|'.join(map(re.escape, names)) + r')\b(?!\s*\()',
            lambda h: h.group(0) if ASSIGNED.match(out, h.end()) else h.group(0) + '.__f()',
            out,
        )
    return out



SHORT_FIELD = re.compile(r'^(?P<lead>\s*(?:const\s+)?)' + _SIMD + r'(?P<type>(?P<u>u?)short(?P<n>[234]?))(?=\s+[A-Za-z_])')   # lab 3 v136
SHORT_ARRAY = re.compile(r'\barray<\s*' + _SIMD + r'(?P<type>(?P<u>u?)short(?P<n>[234]?))\s*,')
SHORT_TYPE = re.compile(r'(?:const\s+)?u?short([234]?)')
SHORT_ARRAY_TYPE = re.compile(r'(?:const\s+)?array<\s*u?short([234])\s*,.*>')


def short_fields(src, structs, simd16=None):
    """lab 3 v136: short/ushort/shortN/ushortN fields (C arrays and array<> too) of structs that are not stage in/out get
    Metal's 16-bit storage (::__msl::s16storeN / u16storeN), as half_storage does for half: short is computed as int
    (SHORT_IS_INT), so `short2 pos_scale[2]` took 16 bytes and MapLibre's SymbolInstance (44 bytes in Metal) was read as 88.
    Reads of a vector field, or of an element of a vector array field, go through __f() (the 32-bit vector)."""
    if not SHORT_IS_INT:
        return src
    simd16 = simd16_names(src) if simd16 is None else simd16
    io = {n for n, fields in structs.items() if any(f.get('attrs') for f in fields)}
    edits = []
    for m in re.finditer(r'\bstruct\s+(?:alignas\s*\([^)]*\)\s*)?(?:([A-Za-z_]\w*)\s*)?\{', src):
        b = m.end() - 1
        e = match_close(src, b, '{', '}')
        names = [m.group(1)] if m.group(1) else []
        if re.search(r'\btypedef\s*$', src[:m.start()]):
            alias = re.match(r'\s*([A-Za-z_]\w*)\s*;', src[e + 1:])
            if alias:
                names.append(alias.group(1))
        if any(name in io for name in names):
            continue
        pos = b + 1
        for piece in split_top(src[b + 1:e], ';'):
            start = src.find(piece, pos, e + 1) if piece else -1
            if start < 0:
                break
            pos = start + len(piece)
            if '(' in piece or piece.strip().startswith(('struct', 'union', 'enum', 'static', 'using', 'typedef')):
                continue
            new = _sub16(SHORT_FIELD, lambda h: f'{h["lead"]}::__msl::{h["u"] or "s"}16store{h["n"]}', piece, simd16)
            new = _sub16(SHORT_ARRAY, lambda h: f'array<::__msl::{h["u"] or "s"}16store{h["n"]},', new, simd16)
            if new != piece:
                edits.append((start, pos, new))
    if not edits:
        return src
    out, p = [], 0
    for a, z, txt in edits:
        out.append(src[p:a]); out.append(txt); p = z
    out.append(src[p:])
    out = ''.join(out)
    plain = [(n, f) for n, fields in structs.items() if n not in io for f in fields]
    plain_type = lambda f: _builtin_16bit_type(f['type'] or '', simd16)
    vec = lambda f: re.fullmatch(r'(?:const\s+)?u?short[234]', plain_type(f))
    arr = lambda f: (vec(f) and f.get('array')) or SHORT_ARRAY_TYPE.fullmatch(plain_type(f))
    other_v = {f['name'] for fields in structs.values() for f in fields if not (vec(f) and not f.get('array'))}
    other_v |= {f['name'] for n in io for f in structs[n]}
    other_a = {f['name'] for fields in structs.values() for f in fields if not arr(f)} | {f['name'] for n in io for f in structs[n]}
    vnames = sorted({f['name'] for _, f in plain if vec(f) and not f.get('array')} - other_v)
    anames = sorted({f['name'] for _, f in plain if arr(f)} - other_a)
    res = []
    p = 0
    pat = r'(->|\.)(\s*)(' + '|'.join(map(re.escape, vnames + anames)) + r')\b(?!\s*\()' if vnames or anames else None
    for h in re.finditer(pat, out) if pat else ():
        end = h.end()
        if h.group(3) in anames:
            q = end
            while q < len(out) and out[q].isspace():
                q += 1
            if q >= len(out) or out[q] != '[':
                continue
            end = match_close(out, q, '[', ']') + 1
        if ASSIGNED.match(out, end):
            continue
        res.append(out[p:end]); res.append('.__f()'); p = end
    res.append(out[p:])
    return ''.join(res)


SHORT_POINTER = re.compile(r'\b(?P<lead>(?:device|constant|threadgroup)\s+(?:(?:const|volatile)\s+)*)' + _METAL + _SIMD
                           + r'(?P<type>(?P<u>u?)short(?P<n>[234]?))(?=\s*(?:(?:const|volatile)\s*)*[*&])')


def short_storage(src, simd16=None):
    """lab 3 v131: pointers/references to short/ushort (scalar and vector) in device, constant or threadgroup memory
    point at 16-bit storage (::__msl::s16storeN / u16storeN, converting to and from int / uint), so indexing keeps
    Metal's 16-bit stride while short is computed as int (SHORT_IS_INT)."""
    if not SHORT_IS_INT:
        return src
    simd16 = simd16_names(src) if simd16 is None else simd16
    return _sub16(SHORT_POINTER, lambda m: m['lead'] + '::__msl::' + (m['u'] or 's') + '16store' + m['n'], src, simd16)

HALF_POINTER = re.compile(r'\b(?P<lead>(?:device|constant|threadgroup)\s+(?:(?:const|volatile)\s+)*)' + _METAL + _SIMD
                          + r'(?P<type>(?P<packed>packed_)?half(?P<n>[234]?))(?=\s*(?:(?:const|volatile)\s*)*[*&])')


HALF_MATRIX_POINTER = re.compile(r'\b(?P<lead>(?:device|constant)\s+(?:(?:const|volatile)\s+)*)' + _METAL + _SIMD
                                 + r'(?P<type>half(?P<c>[234])x(?P<r>[234]))(?=\s*(?:(?:const|volatile)\s*)*[*&])')


def half_pointers(src, simd16=None):
    """Pointers and references to half, halfN or packed_halfN in device, constant or threadgroup memory point at 16-bit
    storage (::__msl::hstoreN / phstoreN), as short_storage does for short: half is computed as float, so a
    `device const half *` was read with a 4-byte stride."""
    if not HALF_IS_FLOAT:
        return src
    simd16 = simd16_names(src) if simd16 is None else simd16
    src = _sub16(HALF_MATRIX_POINTER, lambda m: f'{m["lead"]}::__msl::hmat{m["c"]}x{m["r"]}', src, simd16)
    return _sub16(HALF_POINTER, lambda m: m['lead'] + '::__msl::' + ('phstore' if m['packed'] and m['n'] else 'hstore') + (m['n'] or '1'), src, simd16)


# a 16-bit type's name -> its Metal (size, alignment); the computed types are 32-bit, so sizeof would report twice Metal's
NARROW_SIZE = re.compile(r'\b(?P<op>sizeof|alignof)\s*\(\s*' + _METAL + _SIMD
                         + r'(?P<type>(?P<packed>packed_)?(?P<base>half|u?short)(?P<n>[234]?)(?P<rows>x[234])?)\s*\)')


def narrow_sizes(src, simd16=None):
    simd16 = simd16_names(src) if simd16 is None else simd16

    def size(m):
        op, packed, base, n, rows = m.group('op', 'packed', 'base', 'n', 'rows')
        if base == 'half' and not HALF_IS_FLOAT or base != 'half' and not SHORT_IS_INT:
            return m.group(0)
        if rows:   # halfCxR: C columns, each a halfR (MSL table 2.5)
            if packed or base != 'half' or not n:
                return m.group(0)
            column = 2 * (4 if rows == 'x3' else int(rows[1]))
            return f'((size_t){column if op == "alignof" else column * int(n)})'
        lanes = int(n or 1)
        if op == 'alignof' and packed:
            return '((size_t)2)'
        return f'((size_t){2 * (lanes if packed or lanes != 3 else 4)})'
    return _sub16(NARROW_SIZE, size, src, simd16)


def _strip_attr_parens(text):
    """Remove `alignas(...)` and `__attribute__((...))` with arbitrarily nested parentheses."""
    out, pos = [], 0
    for m in re.finditer(r'\b(?:alignas|__attribute__)\s*\(', text):
        if m.start() < pos:
            continue
        out.append(text[pos:m.start()])
        end = match_close(text, m.end() - 1, '(', ')')
        out.append(' ')
        pos = end + 1
    out.append(text[pos:])
    return ''.join(out)


_WIDENED_NARROW_PAT = r'(?:packed_)?(?:half[234]?|u?short[234]?)|half[234]x[234]|(?:vector|simd)_(?:half|u?short)[234]|(?:matrix|simd)_half[234]x[234]'
_WIDENED_NARROW_RE = re.compile(r'\b(?:' + _WIDENED_NARROW_PAT + r')\b')
# prelude names that are 16-bit in Metal with no 16-bit word in the source: the MSL table 6.6 half constants (macros the
# prelude defines after preprocessing) and the unpack functions that return halfN
_HIDDEN_HALF_RE = re.compile(r'\b(?:M_(?:E|LOG2E|LOG10E|LN2|LN10|PI|PI_2|PI_4|1_PI|2_PI|2_SQRTPI|SQRT2|SQRT1_2)_H'
                             r'|unpack_[su]norm(?:4x8|2x16)_to_half)\b')
# the 16-bit storage the rewrites above produce: a source that has one mentioned a 16-bit type
_NARROW_STORE_RE = re.compile(r'\b__msl\s*::\s*(?:p?hstore|hmat|[su]16store)')


def _mask_code(src):
    return _DIALECT_TOKENS.sub(lambda m: re.sub(r'[^\n]', ' ', m[0]) if m.group('quoted') else m[0], src)


def _brace_depths(masked):
    depths = [0] * (len(masked) + 1)
    d = 0
    for i, ch in enumerate(masked):
        depths[i] = d
        if ch == '{':
            d += 1
        elif ch == '}':
            d = max(0, d - 1)
    depths[len(masked)] = d
    return depths


def _scan_stmt_end(masked, start):
    """Return (end_semicolon_index, saw_brace) for a typedef/using statement, or (-1, saw_brace)."""
    i, n = start, len(masked)
    paren = angle = brace = 0
    saw_brace = False
    while i < n:
        ch = masked[i]
        if ch == '(':
            paren += 1
        elif ch == ')':
            paren = max(0, paren - 1)
        elif ch == '{':
            brace += 1
            saw_brace = True
        elif ch == '}':
            brace = max(0, brace - 1)
        elif ch == '<' and paren == 0 and brace == 0:
            angle += 1
        elif ch == '>' and paren == 0 and brace == 0 and angle > 0:
            angle -= 1
        elif ch == ';' and paren == 0 and brace == 0 and angle == 0:
            return i, saw_brace
        i += 1
    return -1, saw_brace


_TEXTURE_ARGS = re.compile(r'\b((?:texture(?:1d|2d|3d|cube)|depth(?:2d|cube))(?:_ms)?(?:_array)?|texture_buffer)\s*<[^<>]*>')
_MEM_SPACE = r'(?:device|constant|threadgroup|threadgroup_imageblock|ray_data|object_data)'
_CV = r'(?:const|volatile|signed|unsigned|restrict|__restrict)'
# `typename a::b<c<d>>::` before a name
_NS = (r'(?:(?:typename\s+)?(?:::)?\s*(?:(?:template\s+)?[A-Za-z_]\w*\s*'
       r'(?:<[^<>;{}]*(?:<[^<>;{}]*(?:<[^<>;{}]*>)?[^<>;{}]*>[^<>;{}]*)*>\s*)?::\s*)*)')


def _drop_textures(text):
    """texture2d<half> and friends name a channel type, not a memory layout."""
    return _TEXTURE_ARGS.sub(r'\1 ', text)


def _alternation(pat, names):
    return '(?:' + '|'.join([pat, *map(re.escape, sorted(names))] if pat else map(re.escape, sorted(names))) + r')\b'


def narrow_alias_names(masked, pat=_WIDENED_NARROW_PAT, seed=()):
    """Names that a typedef, using or enum base gives to something that mentions a 16-bit type (or another such name).
    Nothing is expanded or renamed: the audit only refuses these names where memory is laid out from them."""
    defs = []   # (declared names, text they are defined from)
    for m in re.finditer(r'\b(typedef|using)\b', masked):
        end, _ = _scan_stmt_end(masked, m.end())
        stmt = masked[m.end():end if end >= 0 else len(masked)]
        if re.match(r'\s*(?:(?:const|volatile)\s+)*(?:struct|union|class|enum)\b[^;()]*\{', stmt):
            continue   # a record definition: its fields are audited
        if m.group(1) == 'using':
            u = re.match(r'\s*([A-Za-z_]\w*)\s*(?:\[\[.*?\]\]\s*)?=(.*)', stmt, re.S)
            if u:
                defs.append(([u.group(1)], u.group(2)))
            continue
        decl = _strip_attr_parens(re.sub(r'\[\[.*?\]\]', ' ', stmt, flags=re.S))
        declared = re.findall(r'\(\s*(?:[A-Za-z_]\w*\s*::\s*)?[*&]+\s*(?:const\s+)?([A-Za-z_]\w*)', decl)
        declared = declared or re.findall(r'\(\s*([A-Za-z_]\w*)\s*\)\s*\(', decl)   # typedef R (Name)(...)
        if not declared:
            flat = decl
            while True:   # `typedef half (H);` declares H: parentheses around a name alone are dropped
                flat, n = re.subn(r'<[^<>]*>|\[[^\[\]]*\]', ' ', flat)
                flat, k = re.subn(r'\(\s*([A-Za-z_]\w*)\s*\)(?!\s*\()', r' \1 ', flat)
                if not n + k:
                    break
            for part in split_top(flat, ','):
                ids = re.findall(r'[A-Za-z_]\w*', part.split('(')[0])
                if ids:
                    declared.append(ids[-1])
        defs.append((declared, stmt))
    for m in re.finditer(r'\benum\s+(?:(?:class|struct)\s+)?([A-Za-z_]\w*)\s*:(?!:)([^{;]+)', masked):
        defs.append(([m.group(1)], m.group(2)))
    names = set(seed)
    while True:
        one = re.compile(r'\b' + _alternation(pat, names))
        more = {n for declared, text in defs if one.search(_drop_textures(text)) for n in declared} - names
        more = {n for n in more if not (pat and re.fullmatch(pat, n))}
        if not more:
            return names
        names |= more


def _paren_depth(masked):
    depths, d = [], 0
    for ch in masked:
        if ch == ')':
            d -= 1
        depths.append(d)
        if ch == '(':
            d += 1
    return depths


def _template_args(masked, lt):
    """The text between the '<' at lt and its '>', or None where '<' reads as a comparison."""
    i, depth, paren = lt + 1, 1, 0
    while i < len(masked):
        ch = masked[i]
        if ch in ';{}':
            return None
        if ch == '(':
            paren += 1
        elif ch == ')':
            if paren == 0:
                return None
            paren -= 1
        elif paren == 0:
            if ch in '&|' and masked[i:i + 2] in ('&&', '||'):
                return None
            if ch == '<':
                depth += 1
            elif ch == '>':
                depth -= 1
                if depth == 0:
                    return masked[lt + 1:i]
        i += 1
    return None


def memory_uses(masked, name, ignore_templates=()):
    """Where the type pattern `name` shapes memory outside a record body: (reason, text) pairs. `masked` has no comments,
    strings or texture channel arguments."""
    # `enum E` names an enum again; an alias template's arguments follow its name
    t = r'(?:\benum\s+)?' + _NS + name + r'(?:\s*<[^<>;{}]*(?:<[^<>;{}]*>[^<>;{}]*)*>)?'
    cv = r'(?:\s*\b' + _CV + r'\b)*'
    space = r'\b' + _MEM_SPACE + r'\b'
    prefix = space + cv + r'\s*(?<![\w])' + t + cv
    postfix = r'(?<![\w])' + t + cv + r'\s*' + space + cv
    for rx in (prefix, postfix):
        m = re.search(rx + r'\s*(?:[*&]|\(\s*[*&])', masked)
        if m:
            yield 'memory pointer/reference', m.group(0)
    m = re.search(r'\(\s*(?:\b' + _CV + r'\b\s*)*' + t + cv + r'\s*\*(?:\s|\*|\bconst\b)*\)', masked)
    if m:
        yield 'pointer cast', m.group(0)
    depths = None
    for rx in (prefix, postfix):
        for m in re.finditer(rx + r'\s*(?:\b[A-Za-z_]\w*\s*)?\[(?!\[)', masked):
            depths = depths or _paren_depth(masked)
            if depths[m.start()] > 0:
                yield 'array parameter', m.group(0)
    m = re.search(r'\b(?:sizeof|alignof)\s*\(\s*(?:\b' + _CV + r'\b\s*)*(?<![\w])' + t, masked)
    if m:
        yield 'sizeof/alignof', m.group(0)
    word = re.compile(r'\b' + name)
    values = {'static_cast', 'const_cast', 'reinterpret_cast', 'as_type'}
    skip = {'if', 'else', 'for', 'while', 'switch', 'case', 'return', 'do', 'sizeof', 'alignof', 'operator', 'template'}
    for tm in re.finditer(r'(?<![\w])([A-Za-z_]\w*)\s*<', masked):
        tname = tm.group(1)
        if tname in skip or tname in ignore_templates:
            continue
        if tname == 'make' and masked[:tm.start()].rstrip().endswith('::__msl::'):
            continue
        args = _template_args(masked, tm.end() - 1)
        if args is None:
            continue
        for nm in word.finditer(args):
            after = args[nm.end():].lstrip()
            if tname in values:
                # a cast to a value is arithmetic; a cast to a pointer or reference outside thread memory is a layout
                if re.match(r'(?:const\s*|volatile\s*)*[*&]', after) and not re.search(r'\bthread\b', args):
                    yield 'pointer cast', f'{tname}<{args}>'
            elif not after.startswith('('):
                yield 'template argument', f'{tname}<{args}>'
    for tm in re.finditer(r'\btemplate\s*<', masked):
        args = _template_args(masked, tm.end() - 1)
        for param in split_top(args or '', ','):
            if '=' in param and word.search(param.split('=', 1)[1]):
                yield 'template default argument', param


def _records(masked):
    """Every struct/class/union definition: (kind, name or None, '{', '}'), whatever stands between the keyword and the
    brace (final, [[attributes]], alignas, __attribute__, specialisation arguments, a base clause)."""
    for m in re.finditer(r'\b(struct|class|union)\b', masked):
        if re.search(r'\benum\s*$', masked[:m.start()]):
            continue
        i, name, n = m.end(), None, len(masked)
        while i < n:
            if masked[i].isspace():
                i += 1
            elif masked.startswith('[[', i):
                i = masked.index(']]', i) + 2
            elif (a := re.compile(r'(?:alignas|__attribute__|__declspec)\s*\(').match(masked, i)):
                i = match_close(masked, a.end() - 1, '(', ')') + 1
            elif (w := re.compile(r'[A-Za-z_]\w*').match(masked, i)):
                if w.group(0) != 'final':
                    name = w.group(0)
                i = w.end()
            elif masked.startswith('::', i):
                i += 2
            elif masked[i] == '<':
                args = _template_args(masked, i)
                if args is None:
                    break
                i += len(args) + 2
            elif masked[i] == ':':
                while i < n and masked[i] not in '{;':
                    i += 1
                break
            else:
                break
        if i < n and masked[i] == '{':
            yield m.group(1), name, i, match_close(masked, i, '{', '}')


def _parenthesised_declarator(masked, start, paren, record):
    """Whether the '(' at `paren`, in the member declaration begun at `start`, wraps a declarator (`half (a);`) and not a
    parameter list: only a type stands before it (or the ',' of a declarator list), only a name (with array bounds) is
    inside, and it is not `record`'s constructor."""
    end = match_close(masked, paren, '(', ')')
    if not re.fullmatch(r'[\s()*&]*[A-Za-z_]\w*[\s()]*(?:\[[^\[\]]*\][\s()]*)*', masked[paren + 1:end]):
        return False
    if not re.match(r'\s*(?:[;,={\[]|__attribute__\b|alignas\b)', masked[end + 1:]):
        return False
    head = re.sub(r'\b_Pragma\s*\([^()]*\)|\[\[.*?\]\]|\b(?:public|private|protected)\s*:(?!:)', ' ',
                  _strip_attr_parens(masked[start:paren]), flags=re.S)
    head = re.sub(r'\b(?:' + '|'.join(_QUALIFIER_WORDS) + r'|typename)\b', ' ', head).strip()
    if head.rstrip('*& \t\n').endswith(','):
        return True
    kind = re.fullmatch(r'(?:::\s*)?(?:[A-Za-z_]\w*\s*::\s*)*([A-Za-z_]\w*)(?:\s*<.*>(?:\s*::\s*[A-Za-z_]\w*)*)?[\s*&]*', head, re.S)
    return bool(kind) and kind.group(1) != record


def _data_members(masked, b, e, record=None):
    """The member declarations of the record body between b and e that are data: member functions (whose bodies need no
    ';' after them) are left out, so the field that follows one is seen."""
    i = start = b + 1
    function = initialised = False
    while i < e:
        ch = masked[i]
        if ch == ';':
            if not function:
                yield masked[start:i]
            start, function, initialised = i + 1, False, False
        elif ch == '=':
            initialised = True
        elif (t := re.compile(r'(?<![\w])template\s*<').match(masked, i)):
            args = _template_args(masked, t.end() - 1)   # a member template's defaults are not initialisers
            if args is None:
                raise CompileError('cannot read a member template of a record')
            i = t.end() + len(args)
        elif ch == '(':
            before = re.search(r'([A-Za-z_]\w*)\s*$', masked[start:i])
            if (not initialised and not (before and before.group(1) in ('alignas', '__attribute__', 'decltype', '__typeof__', '_Pragma', 'sizeof'))
                    and not masked[i + 1:].lstrip().startswith(('*', '&'))
                    and not _parenthesised_declarator(masked, start, i, record)):
                function = True
            i = match_close(masked, i, '(', ')')
        elif ch == '[':
            i = match_close(masked, i, '[', ']')
        elif ch == 'o' and re.compile(r'operator\b').match(masked, i) and not (masked[i - 1].isalnum() or masked[i - 1] == '_'):
            function = True
        elif ch == '{':
            i = match_close(masked, i, '{', '}')
            if function and not masked[i + 1:].lstrip().startswith((',', '{')):
                start, function, initialised = i + 1, False, False
        i += 1
    if not function and masked[start:e].strip():
        yield masked[start:e]


def _field_text(piece):
    """A data member's declaration without access labels and generated pragmas; None for what is not layout."""
    p = re.sub(r'\b_Pragma\s*\([^()]*\)', ' ', piece).strip()
    p = re.sub(r'^(?:(?:public|private|protected)\s*:(?!:)\s*)+', '', p)
    if not p or re.match(r'(?:using|typedef|friend|static|static_assert|template)\b', p):
        return None
    if re.match(r'enum\b[^{]*\{', p):
        head, rest = p.split('{', 1)
        declarators = rest.rsplit('}', 1)[-1].strip()
        if not declarators:
            return None
        p = f'{head} {declarators}'   # `enum F : short { Z } z;` is a field too
    elif re.match(r'(?:struct|union|class|enum)\b', p) and ('{' in p or re.fullmatch(
            r'(?:enum(?:\s+(?:class|struct))?|struct|union|class)\s+[A-Za-z_]\w*\s*(?::(?!:)[\w:\s]+)?', p)):
        return None   # a nested definition or declaration; `enum E a;` is a field
    return re.sub(r'\[\[.*?\]\]', ' ', _strip_attr_parens(declarator_without_initializer(p)), flags=re.S)


def _without_simd_declarators(field):
    """A field's text without simd.h 16-bit names that name the member (`int vector_half2;`) and so are not its type."""
    return re.sub(r'(?P<before>\w\s+|[>*&\],]\s*)\b' + _SIMD16_NAME + r'\b(?=\s*(?:\[[^\[\]]*\]\s*)*(?:,|:(?!:)|$))',
                  lambda m: m['before'], field)


def refuse_unsupported_narrow(metal_body, structs):
    """After the 16-bit rewrites: refuse a surviving 16-bit type, or a typedef/using name for one, where it would lay
    memory out as 32-bit float/int. This reads tokens and only ever refuses; it covers the shapes below, not every way
    C++ can name a type (a template parameter deduced from a 16-bit value is not seen)."""
    if not (HALF_IS_FLOAT or SHORT_IS_INT):
        return
    masked = _drop_textures(_mask_code(metal_body))
    aliases = set()
    written = _without_simd_header(masked)
    if _WIDENED_NARROW_RE.search(written) or _HIDDEN_HALF_RE.search(written) or _NARROW_STORE_RE.search(written):
        # a decltype can name a 16-bit type with none of these words in it: where it shapes memory it is refused
        out, pos = [], 0
        for m in re.finditer(r'\b(?:decltype|__decltype|__typeof__|__typeof)\s*\(', masked):
            if m.start() < pos:
                continue
            end = match_close(masked, m.end() - 1, '(', ')')
            out.append(masked[pos:m.start()]); out.append(' __flmsl_decltype '); pos = end + 1
        out.append(masked[pos:])
        masked = ''.join(out)
        if pos:
            aliases.add('__flmsl_decltype')
    aliases = narrow_alias_names(masked, seed=aliases)
    narrow = _alternation(_WIDENED_NARROW_PAT, aliases)
    word = re.compile(r'\b' + narrow)

    def what(found):
        if _WIDENED_NARROW_RE.search(found):
            return '16-bit'
        used = sorted(a for a in aliases if re.search(r'\b' + re.escape(a) + r'\b', found))
        return f'16-bit type alias ({", ".join(used)})'

    for reason, found in memory_uses(masked, narrow):
        raise CompileError(f'unsupported {what(found)} {reason}: {" ".join(found.split())[:120]}')

    records = []   # (kind, names, [field text])
    for kind, name, b, e in _records(masked):
        names = {name} if name else set()
        alias = re.match(r'\s*([A-Za-z_]\w*)\s*;', masked[e + 1:])
        head = masked[:b]
        if alias and re.search(r'\btypedef\b[^;{}()]*$', head):
            names.add(alias.group(1))
        records.append((kind, names, [f for f in map(_field_text, _data_members(masked, b, e, name)) if f]))

    # A stage struct (fields with attributes, and no [[id(n)]] of an argument buffer) computes half as float: it is not
    # memory. One that is also used as memory has no layout that serves both.
    attributed = {n for n, fields in structs.items() if any(f.get('attrs') for f in fields)}
    stage = {n for n in attributed if not any(key == 'id' for f in structs[n] for key, _ in f.get('attrs') or ())}
    while True:
        lost = set()
        for n in stage:
            also = {n} | narrow_alias_names(masked, re.escape(n))
            one = _alternation('', also)
            if (next(memory_uses(masked, one, ignore_templates=('mesh', 'patch_control_point')), None)
                    or any(re.search(r'\b' + one, f) for _, names, fields in records if not names & stage for f in fields)):
                lost.add(n)
        if not lost:
            break
        stage -= lost

    for kind, names, fields in records:
        if kind == 'struct' and names & stage:
            continue
        for f in fields:
            m = word.search(_without_simd_declarators(f))
            if m:
                raise CompileError(f'unsupported {what(f)} field in {kind} {sorted(names)[0] if names else "<anonymous>"}: {" ".join(f.split())[:120]}')


def strip_type(t):
    return ' '.join(w for w in t.split() if w not in ('const', 'device', 'constant', 'thread', 'threadgroup'))


# MSL type of a function constant -> the 16-bit types the source cannot name (prelude), and the AIR type of its global,
# which Iridium sizes the supplied bytes by (so it is Metal's width, not the widened compute type)
FC_TYPES = {'bool': 'i8', 'char': 'i8', 'uchar': 'i8', 'int8_t': 'i8', 'uint8_t': 'i8', 'short': 'i16', 'ushort': 'i16', 'int16_t': 'i16',
            'uint16_t': 'i16', 'int': 'i32', 'uint': 'i32', 'int32_t': 'i32', 'uint32_t': 'i32', 'long': 'i64', 'ulong': 'i64',
            'int64_t': 'i64', 'uint64_t': 'i64', 'half': 'half', 'float': 'float'}
FC_STORAGE = {'bool': 'uchar', 'short': '__msl_real_short', 'int16_t': '__msl_real_short', 'ushort': '__msl_real_ushort',
              'uint16_t': '__msl_real_ushort', 'half': '__msl_real_half'}
FC_DECL = re.compile(r'\b(?:const\s+)?constant\s+(?:const\s+)?(' + '|'.join(FC_TYPES) + r')\s+([A-Za-z_]\w*)\s*'
                     r'\[\[\s*function_constant\s*\(([^\[\]]*)\)\s*\]\]\s*;')


def function_constants(src):
    """`constant T name [[function_constant(i)]];` becomes an external global in Metal's width plus a derived
    `constant T name = (T)__flmsl_fc_name;` global so clang handles all lexical scoping and shadowing natively,
    and is_function_constant_defined(name) becomes the AIR intrinsic over that external global.
    Returns the source and [(name, llvm type, index expression)]."""
    masked = _mask_code(src)
    depths = _brace_depths(masked)
    found = []
    seen = set()
    edits = []

    for m in FC_DECL.finditer(masked):
        ty, name, index = m.groups()
        if depths[m.start()] != 0:
            raise CompileError(f'function_constant {name} must be declared at file scope')
        if name in seen:
            raise CompileError(f'duplicate function_constant {name}')
        seen.add(name)
        found.append((name, FC_TYPES[ty], index.strip()))
        # bool storage is uchar so the static initializer normalizes any non-zero byte via `icmp ne i8, 0`
        init = f'((bool)(__flmsl_fc_{name} != 0))' if ty == 'bool' else f'(({ty})__flmsl_fc_{name})'
        repl = (f'extern constant {FC_STORAGE.get(ty, ty)} __flmsl_fc_{name};\n'
                f'constant {ty} {name} __asm__("__flmsl_fcv_{name}") = {init};\n')
        edits.append((m.start(), m.end(), repl))

    if edits:
        out, pos = [], 0
        for a, b, txt in edits:
            out.append(src[pos:a]); out.append(txt); pos = b
        out.append(src[pos:])
        src = ''.join(out)
        masked = _mask_code(src)
        depths = _brace_depths(masked)

    # Refuse unsupported [[function_constant(...)]] declarations outside parameter lists (entry params are refused in plan()).
    paren = 0
    for i, ch in enumerate(masked):
        if ch == '(':
            paren += 1
        elif ch == ')':
            paren = max(0, paren - 1)
        elif ch == '[' and masked[i:i + 2] == '[[' and paren == 0:
            end = masked.find(']]', i + 2)
            attrs = masked[i + 2:end] if end >= 0 else ''
            # webgl lane: [[sample_mask, function_constant(x)]] on an output member is that output's guard (plan)
            if re.search(r'\bfunction_constant\b', attrs) and not re.search(r'\bsample_mask\b', attrs):
                raise CompileError('unsupported function_constant declaration')

    if not found:
        return src, found

    # is_function_constant_defined(name) takes the derived global's address as written, so clang does the name lookup;
    # bind_function_constant_queries then points each query at the constant's external global in the IR.
    return FC_QUERY + src, found


FC_QUERY = ('extern "C" bool __flmsl_fc_defined(const constant void*) __asm__("air.is_function_constant_defined");\n'
            'namespace metal { template<class T> __attribute__((always_inline)) inline bool '
            'is_function_constant_defined(const constant T& c) { return __flmsl_fc_defined(&c); } }\n'
            'using metal::is_function_constant_defined;\n')
_FC_CALL = re.compile(r'(\bcall\b[^\n]*?@air\.is_function_constant_defined\()([^\n]*?)(\)(?:\s*#\d+)?[^\n()]*)$', re.M)


def bind_function_constant_queries(ir, constants):
    """Each air.is_function_constant_defined call must name a function constant's derived global; it is replaced by the
    external global Iridium knows. Anything else (a local or parameter that hides the constant) is refused."""
    derived = {f'@__flmsl_fcv_{name}': f'@__flmsl_fc_{name}' for name, _, _ in constants}

    def bind(m):
        operand = re.search(r'(@[\w.$]+)\s*$', m.group(2))
        if not operand or operand.group(1) not in derived:
            raise CompileError('is_function_constant_defined needs the name of a function constant')
        return f'{m.group(1)}ptr addrspace(2) noundef {derived[operand.group(1)]}{m.group(3)}'
    ir, bound = _FC_CALL.subn(bind, ir)
    queries = [l for l in ir.splitlines() if '@air.is_function_constant_defined' in l and not l.startswith('declare ')]
    if len(queries) != bound:
        raise CompileError('cannot read an is_function_constant_defined query in the compiled module')
    return ir


# ---------------------------------------------------------------- AIR wrapper generation
class Gen:
    def __init__(self):
        self.evals = []  # (global, C++ expression)
        self.md = []
        self.member_layouts = {}
        self.constants = []  # function constants: (name, llvm type, eval global of the index)
        self.guards = {}     # [[function_constant(expr)]] on a sample-mask output -> extern "C" int symbol()

    def ev(self, expr):
        g = f'__flmsl_e{len(self.evals)}'
        self.evals.append((g, expr))
        return g

    def guard(self, expr):
        if expr not in self.guards:
            self.guards[expr] = f'__flmsl_guard{len(self.guards)}'
        return self.guards[expr]

    def guard_source(self):
        return ''.join(f'extern "C" int {g}() {{ return ({x}) ? 1 : 0; }}\n' for x, g in self.guards.items())

    def mdnode(self, body):
        self.md.append(body)
        return f'!{len(self.md) - 1 + self.mdbase}'


def validate_new_depth_channel(match, entry):
    if match.group(1) in ('depthcube', 'depth2d_array', 'depthcube_array') and match.group(2) != 'float':
        raise CompileError(f'{entry}: {match.group(1)} channel {match.group(2)} is not supported; requires float')


def texel_name(t):
    """a texture's element type as the compiled code holds it: half is float, short/ushort are int/uint (lab 3 v115:
    SceneKit's texture1d<ushort>; Iridium has no ushort sample type)"""
    return CANON.get(t, t) if t in ('half', 'short', 'ushort') else t


def _buffer_arg(ty, asp, loc, name, access, gen):
    """Build one air.buffer metadata descriptor keeping the un-widened Metal type name for reflection_type_name."""
    base = re.sub(r'\b(metal|simd)::', '', ty)
    # an untyped buffer (`device void *`, MoltenVK's index kernels): sizeof(void) does not compile, so size and alignment 1
    untyped = re.fullmatch(r'(?:const\s+)?void', base.strip())
    return dict(kind='buffer', ty=f'ptr addrspace({asp})', asp=asp, loc=gen.ev(loc), size=gen.ev('1' if untyped else f'sizeof({ty})'),
                align=gen.ev('1' if untyped else f'alignof({ty})'), tname=base, name=name, access=access)


def resource_param(e, an, ty, quals, name, gen):
    """the AIR argument for one [[buffer]], [[texture]] or [[sampler]] declaration"""
    if 'buffer' in an:
        asp = 2 if 'constant' in quals else 1
        return _buffer_arg(ty, asp, an['buffer'], name, 'air.read' if 'const' in quals else 'air.read_write', gen)
    if 'texture' in an:
        m = re.fullmatch(r'(?:metal::)?(\w+)\s*<\s*(\w+)\s*(?:,\s*(?:metal::)?(?:access::)?(\w+)\s*)?>', ty)
        if not m:
            raise CompileError(f'{e["name"]}: unsupported texture type {ty}')
        validate_new_depth_channel(m, e['name'])
        acc = m.group(3) or 'sample'
        return dict(kind='texture', ty='ptr addrspace(1)', loc=gen.ev(an['texture']),
                    tname=f'{m.group(1)}<{texel_name(m.group(2))}, {acc}>', name=name, access=acc)
    if 'sampler' in an:
        return dict(kind='sampler', ty='ptr addrspace(2)', attrs='nonnull', loc=gen.ev(an['sampler']), tname='sampler', name=name)
    raise CompileError(f'{e["name"]}: {name} is not a resource')


def buffer_members(ty, structs, gen, seen=()):
    """Describe declared members; clang evaluates offsets and physical storage sizes."""
    if ty not in structs or ty in seen:
        return []
    if ty in gen.member_layouts:
        return gen.member_layouts[ty]
    members = []
    gen.member_layouts[ty] = members
    for field in structs[ty]:
        name = field['name']
        member_type = strip_type(field['type']) + (field.get('ref') or '')
        array = bool(field.get('array'))
        unsized = bool(re.fullmatch(r'\[\s*\]', field.get('array') or ''))
        match = re.fullmatch(r'(?:metal::)?array\s*<(.*)>', member_type)
        if match:
            element = split_top(match[1])
            if len(element) == 2:
                member_type = element[0].strip()
                array = True
        # Qualified unevaluated names avoid half_storage's member-read conversion.
        ctype = f'decltype({ty}::{name})'
        element_size = f'sizeof((*( {ctype} *)0)[0])' if array else f'sizeof({ctype})'
        members.append(dict(name=name, type=member_type,
                            offset=gen.ev(f'__builtin_offsetof({ty}, {name})'), size=gen.ev(element_size),
                            count=gen.ev(f'sizeof({ctype}) / ({element_size})') if array and not unsized else None,
                            members=buffer_members(member_type, structs, gen, seen + (ty,))))
    return members


def reflection_type_name(ty, size):
    """Use physical Frostline precision when half/short computation widens storage."""
    ty = re.sub(r'\b(metal|simd)::', '', ty).strip()
    ty = re.sub(r'^(?:(?:vector|simd)_((?:float|half|int|uint|short|ushort|char|uchar|long|ulong|bool)[234])|(?:matrix|simd)_((?:float|half)[234]x[234]))$', lambda m: m.group(1) or m.group(2), ty)
    match = re.fullmatch(r'(packed_)?([a-z0-9_]+?)([234])?', ty)
    if match and match[2] in SCALARS:
        prefix, base, width = match[1] or '', match[2], match[3] or ''
        if base == 'int16_t':
            base = 'short'
        elif base == 'uint16_t':
            base = 'ushort'
        if base == 'half':
            count = int(width or 1)
            half_size = 2 * (4 if count == 3 and not prefix else count)
            base = 'half' if size == half_size else 'float'
        elif base in ('short', 'ushort'):   # lab 3 v136: 16-bit storage of short fields (short_fields)
            count = int(width or 1)
            base = base if size == 2 * (4 if count == 3 else count) else CANON[base]
        else:
            while CANON.get(base, base) != base:
                base = CANON[base]
        return prefix + base + width
    matrix = re.fullmatch(r'half([234])x([234])', ty)
    if matrix:
        columns, rows = map(int, matrix.groups())
        half_size = columns * (4 if rows == 3 else rows) * 2
        return ty if size == half_size else 'float' + ty[4:]
    return ty


def refuse_namespaced_threadgroup(source):
    """Refuse unsupported namespace layouts before generating out-of-scope probes."""
    masked = _DIALECT_TOKENS.sub(
        lambda m: re.sub(r'[^\n]', ' ', m[0]) if m.group('quoted') else m[0], source)
    ranges = []
    for namespace in re.finditer(r'\bnamespace(?:\s+[\w:]+)?\s*\{', masked):
        begin = namespace.end()-1
        ranges.append((begin, match_close(masked, begin, '{', '}')))
    if not ranges or not re.search(r'\bthreadgroup\b', masked):
        return
    entries = find_entries(source)
    inside = lambda position: any(begin < position < end for begin, end in ranges)
    scoped, plain = set(), set()
    for declaration in re.finditer(r'\bstruct\s+(?:alignas\s*\([^)]*\)\s*)?(\w+)\s*\{', masked):
        (scoped if inside(declaration.start()) else plain).add(declaration[1])
    for entry in entries:
        params = [p for p in entry['params'] if 'threadgroup' in p['quals']]
        for param in params:
            ty = strip_type(param['type'])
            if inside(entry['kw'][0]) or '::' in re.sub(r'\bmetal::', '', ty) or (ty in scoped and ty not in plain):
                raise UnsupportedThreadgroupMemory([e['name'] for e in entries],
                    f'namespace threadgroup types are unsupported ({param["name"]}, kernel {entry["name"]})')


def workgroup_aliases(source):
    aliases = {}
    for match in re.finditer(r'\btypedef\s+([^;{}]+?)\s+(\w+)\s*(\[[^\]]*\])?\s*;', source):
        aliases[match[2]] = dict(type=match[1], array=match[3])
    for match in re.finditer(r'\busing\s+(\w+)\s*=\s*([^;]+);', source):
        aliases[match[1]] = dict(type=match[2], array=None)
    return aliases


def threadgroup_shape(ty, structs, aliases, seen=()):
    """Only fixed, recursively known storage types have a source-derived extent."""
    ty = re.sub(r'\bmetal::', '', strip_type(ty))
    if ty in seen:
        return 'recursive type ' + ty
    if metal_type(ty) or re.fullmatch(r'(?:float|half)[234]x[234]', ty):
        return None
    array = re.fullmatch(r'array\s*<(.*)>', ty)
    if array:
        parts = split_top(array[1])
        if len(parts) == 2 and re.fullmatch(r'0[uUlL]*', parts[1].strip()):
            return 'zero-length threadgroup array'
        if len(parts) == 2 and parts[1].strip():
            return threadgroup_shape(parts[0].strip(), structs, aliases, seen + (ty,))
    fields = structs.get(ty)
    if fields is None:
        alias = aliases.get(ty)
        if not alias:
            return 'unknown storage type ' + ty
        fields = [alias]
    for field in fields:
        name = field.get('name', ty)
        if field.get('ref'):
            return 'pointer/reference member ' + name
        if field.get('array') and re.fullmatch(r'\[\s*\]', field['array']):
            return 'unsized array member ' + name
        nested = threadgroup_shape(field['type'], structs, aliases, seen + (ty,))
        if nested:
            return nested
    return None


def workgroup_probes(entries):
    """Clang types/layouts come from extern declarations, without constructing T."""
    lines = []
    for entry in entries:
        for item in entry['workgroup']:
            probe, ty = item['probe'], item['source_type']
            lines.append(f'extern "C" {{ extern device {ty} {probe}; device {ty}* {probe}_keep() {{ return &{probe}; }} }}')
    return '\n'.join(lines)


def extract_workgroup_types(ll, entries, vals):
    for entry in entries:
        slots = set()
        for item in entry['workgroup']:
            probe = item['probe']
            match = re.search(r'^@' + probe + r' = external .*?addrspace\(1\) global (.*), align (\d+)\s*$', ll, re.M)
            if not match:
                raise CompileError(entry['name'] + ': cannot recover threadgroup type ' + item['name'])
            item['llvm_type'] = match[1]
            slot, size, align = (vals[item[key]] for key in ('slot', 'size', 'align'))
            if slot < 0 or slot > 0xffffffff or slot in slots:
                raise UnsupportedThreadgroupMemory([e['name'] for e in entries], f'invalid or duplicate threadgroup slot {slot} ({item["name"]}, kernel {entry["name"]})')
            if size <= 0 or size > 0xffffffff or align <= 0 or align & (align - 1):
                raise UnsupportedThreadgroupMemory([e['name'] for e in entries], f'unsized threadgroup parameter {item["name"]} (kernel {entry["name"]})')
            slots.add(slot)
            ll = ll[:match.start()] + ll[match.end():]
            ll = re.sub(r'^define [^\n]*@' + probe + r'_keep\([^\n]*\{\n.*?^}\n', '', ll, flags=re.M | re.S)
    return ll


def implicit_slots(e, structs):
    """MSL: a buffer, texture or sampler parameter declared without an index attribute takes the lowest index of its class
    that no other parameter of the entry names, in declaration order. SceneKit's commonprofile_vert/_frag leave several
    (scn_commonprofile, u_shadowKernel, u_*Texture/Sampler) to this and bind them by name through pipeline reflection.
    -> {id(param): (class, index text)}"""
    explicit = {'buffer': [], 'texture': [], 'sampler': []}
    implicit = []
    for p in e['params']:
        an = dict(p['attrs'])
        ty = strip_type(p['type'])
        for k in explicit:
            if k in an:
                explicit[k].append(an[k])
        if not an and not p['ref'] and ty in structs and structs[ty] and \
                all(any(k in dict(f['attrs']) for k in explicit) for f in structs[ty]):   # resources passed by value
            for f in structs[ty]:
                fa = dict(f['attrs'])
                for k in explicit:
                    if k in fa:
                        explicit[k].append(fa[k])
            continue
        if an or 'threadgroup' in p['quals']:
            continue
        if re.match(r'(?:metal::)?(?:texture|depth)\w*\s*<', ty):
            implicit.append((p, 'texture'))
        elif ty in ('sampler', 'metal::sampler'):
            implicit.append((p, 'sampler'))
        elif ('constant' in p['quals'] or 'device' in p['quals']) and p['ref'] in ('&', '*'):
            implicit.append((p, 'buffer'))
    out = {}
    for k, used in explicit.items():
        mine = [p for p, c in implicit if c == k]
        if not mine:
            continue
        try:
            taken = {int(x, 0) for x in used}
        except ValueError:
            raise CompileError(f'{e["name"]}: implicit [[{k}]] index next to a non-literal explicit one ({", ".join(used)})')
        n = 0
        for p in mine:
            while n in taken:
                n += 1
            out[id(p)] = (k, str(n))
            n += 1
    return out


# the compute built-ins Iridium reads as AIR parameters of the same name
COMPUTE_BUILTINS = ('thread_position_in_grid', 'thread_position_in_threadgroup', 'threadgroup_position_in_grid', 'thread_index_in_threadgroup',
                    'threads_per_grid', 'threads_per_threadgroup', 'threadgroups_per_grid', 'dispatch_threads_per_threadgroup',
                    'thread_index_in_simdgroup', 'threads_per_simdgroup', 'simdgroup_index_in_threadgroup', 'simdgroups_per_threadgroup')


def plan(entries, structs, gen, aliases=None):
    """decide each entry's AIR parameters; numbers needing clang (indices, sizes, offsets) become eval globals"""
    for e in entries:
        e['air'] = []      # AIR params: dict(kind, ty(llvm), meta(list), src=...)
        e['bind'] = []     # how each impl param is fed: ('direct', airidx) | ('struct', size_g, [(off_g, llty, airidx)]) | ('byvalptr', airidx)
        e['workgroup'] = []
        workgroup_params = [p for p in e['params'] if 'threadgroup' in p['quals']]
        explicit = sum('threadgroup' in dict(p['attrs']) for p in workgroup_params)
        if 0 < explicit < len(workgroup_params):
            raise UnsupportedThreadgroupMemory([entry['name'] for entry in entries],
                f'mixed explicit and implicit threadgroup slots (kernel {e["name"]})')
        implicit = implicit_slots(e, structs)
        for parameter_index, p in enumerate(e['params']):
            an = dict(p['attrs'])
            if 'function_constant' in an:
                raise CompileError(f'{e["name"]}: function_constant attribute on parameter {p["name"]} is not supported')
            ty = strip_type(p['type'])
            if id(p) in implicit:
                k, n = implicit[id(p)]
                an[k] = n
            if 'threadgroup' in p['quals']:
                # the slot an unindexed parameter takes: its place among the entry's threadgroup parameters
                slot = an.get('threadgroup') or str(sum('threadgroup' in q['quals'] for q in e['params'][:parameter_index]))
                reason = None
                if e['stage'] != 'kernel':
                    reason = 'threadgroup storage requires a kernel'
                elif p['ref'] not in ('&', '*') or p.get('array'):
                    reason = 'threadgroup array parameter has no known allocation extent'
                elif set(an) - {'threadgroup'}:
                    reason = 'unsupported threadgroup parameter attributes'
                elif p['ref'] == '*':
                    # its length is the host's setThreadgroupMemoryLength:atIndex:, so it is an AIR threadgroup argument
                    # (a buffer in address space 3), which Iridium sizes per dispatch
                    idx = len(e['air'])
                    e['air'].append(_buffer_arg(ty, 3, slot, p['name'], 'air.read_write', gen))
                    e['bind'].append(('direct', idx))
                    continue
                else:
                    reason = threadgroup_shape(ty, structs, aliases or {})
                if reason:
                    raise UnsupportedThreadgroupMemory([entry['name'] for entry in entries], f'{reason} ({p["name"]}, kernel {e["name"]})')
                symbol = f'__flmsl_workgroup_{e["name"]}_{parameter_index}'
                item = dict(symbol=symbol, probe=symbol + '_type', source_type=ty, name=p['name'],
                            parameter_index=parameter_index, slot=gen.ev(slot),
                            size=gen.ev(f'sizeof({ty})'), align=gen.ev(f'alignof({ty})'))
                e['workgroup'].append(item)
                e['bind'].append(('threadgroup', item))
            elif 'stage_in' in an:
                fields = structs.get(ty)
                if fields is None:
                    raise CompileError(f'{e["name"]}: stage_in struct {ty} not found')
                parts = []
                for f in fields:
                    fa = dict(f['attrs'])
                    mty, lt = io_types(f['type'])
                    off = gen.ev(f'__builtin_offsetof({ty}, {f["name"]})')
                    idx = len(e['air'])
                    if e['stage'] == 'vertex':
                        if 'attribute' not in fa:
                            raise CompileError(f'{e["name"]}: stage_in field {f["name"]} has no [[attribute]]')
                        e['air'].append(dict(kind='vertex_input', ty=lt, loc=gen.ev(fa['attribute']), tname=metal_name(f['type']), name=f['name']))
                    else:
                        if 'position' in fa:
                            e['air'].append(dict(kind='position', ty=lt, tname=metal_name(f['type']), name=f['name']))
                        else:
                            interp = ['air.flat'] if 'flat' in fa else (['air.center', 'air.no_perspective'] if 'center_no_perspective' in fa
                                                                    else ['air.centroid', 'air.perspective'] if 'centroid_perspective' in fa
                                                                    else ['air.center', 'air.perspective'])
                            e['air'].append(dict(kind='fragment_input', ty=lt, interp=interp, tname=metal_name(f['type']), name=f['name'],
                                                 user=fa.get('user')))
                    parts.append((off, lt, idx, mty))
                e['bind'].append(('struct', gen.ev(f'sizeof({ty})'), gen.ev(f'alignof({ty})'), parts))
            elif not an and ty in structs and structs[ty] and all(any(k in dict(f['attrs']) for k in ('texture', 'sampler', 'buffer')) for f in structs[ty]):
                # a struct of resources passed by value: Metal flattens it into one argument per member
                parts = []
                for f in structs[ty]:
                    idx = len(e['air'])
                    a = resource_param(e, dict(f['attrs']), strip_type(f['type']), f['quals'], f['name'], gen)
                    e['air'].append(a)
                    parts.append((gen.ev(f'__builtin_offsetof({ty}, {f["name"]})'), a['ty'], idx, a['ty']))
                e['bind'].append(('struct', gen.ev(f'sizeof({ty})'), gen.ev(f'alignof({ty})'), parts))
            elif 'buffer' in an:
                asp = 2 if 'constant' in p['quals'] else 1
                idx = len(e['air'])
                e['air'].append(_buffer_arg(ty, asp, an['buffer'], p['name'],
                                            'air.read' if 'const' in p['quals'] else 'air.read_write', gen))
                e['bind'].append(('direct', idx))
            elif 'texture' in an:
                idx = len(e['air'])
                m = re.fullmatch(r'(?:metal::)?(\w+)\s*<\s*(\w+)\s*(?:,\s*(?:metal::)?(?:access::)?(\w+)\s*)?>', ty)
                if not m:
                    raise CompileError(f'{e["name"]}: unsupported texture type {ty}')
                validate_new_depth_channel(m, e['name'])
                acc = m.group(3) or 'sample'
                e['air'].append(dict(kind='texture', ty='ptr addrspace(1)', loc=gen.ev(an['texture']), tname=f'{m.group(1)}<{texel_name(m.group(2))}, {acc}>',
                                     name=p['name'], access=acc))
                e['bind'].append(('byvalptr', idx))
            elif 'sampler' in an:
                idx = len(e['air'])
                e['air'].append(dict(kind='sampler', ty='ptr addrspace(2)', attrs='nonnull', loc=gen.ev(an['sampler']), tname='sampler', name=p['name']))
                e['bind'].append(('byvalptr', idx))
            elif 'color' in an and e['stage'] == 'fragment':
                # framebuffer fetch: the value render target n holds at this fragment (raster_order_group is implied)
                idx = len(e['air'])
                e['air'].append(dict(kind='render_target_in', ty=llvm_type(ty), loc=gen.ev(an['color'] or '0'), tname=metal_name(ty), name=p['name']))
                e['bind'].append(('direct', idx))
            else:
                # lab 3 v131: point_coord (a point sprite's [0,1] coordinate; Iridium 0050 reads air.point_coord): an app's map-3d stars
                # webgl lane: ANGLE's vertex functions take [[base_instance]] (gl_InstanceID = instance_id - base_instance) and
                # [[base_vertex]]; its fragment functions [[sample_mask]] (coverage in: AIR air.sample_mask_in) and [[sample_id]]
                builtin = next((k for k in ('vertex_id', 'instance_id', 'base_instance', 'base_vertex', 'front_facing', 'position',
                                            'point_coord', 'sample_id', 'sample_mask') + COMPUTE_BUILTINS if k in an), None)
                if not builtin:
                    raise CompileError(f'{e["name"]}: parameter {p["name"]} has no supported attribute {p["attrs"]}')
                if builtin == 'sample_mask':
                    builtin = 'sample_mask_in'
                idx = len(e['air'])
                e['air'].append(dict(kind=builtin, ty=llvm_type(ty), tname=metal_name(ty), name=p['name']))
                e['bind'].append(('direct', idx))
        # outputs
        rt = strip_type(e['ret'])
        e['outs'] = []
        if rt == 'void':
            pass
        elif rt in structs:
            for f in structs[rt]:
                fa = dict(f['attrs'])
                mty, aty = io_types(f['type'])
                o = dict(ty=aty, mty=mty, tname=metal_name(f['type']), name=f['name'], off=gen.ev(f'__builtin_offsetof({rt}, {f["name"]})'))
                if e['stage'] == 'vertex':
                    o['kind'] = 'position' if 'position' in fa else ('point_size' if 'point_size' in fa else 'vertex_output')
                    o['user'] = fa.get('user')
                else:
                    if 'color' in fa:
                        o['kind'] = 'render_target'; o['loc'] = gen.ev(fa['color'] or '0')
                    elif 'depth' in fa:
                        o['kind'] = 'depth'
                    elif 'sample_mask' in fa:
                        # webgl lane: ANGLE's ANGLE_metal_SampleMask [[sample_mask, function_constant(ANGLESampleMaskWriteEnabled)]].
                        # The output exists only while its constant holds; the pipeline's constants are known only to Iridium,
                        # so the wrapper writes all ones (coverage unchanged) when it does not: the same pixels as no output.
                        o['kind'] = 'sample_mask'
                        if fa.get('function_constant'):
                            o['guard'] = gen.guard(fa['function_constant'])
                    else:
                        raise CompileError(f'{e["name"]}: fragment output field {f["name"]} has no [[color]]')
                e['outs'].append(o)
            e['retstruct'] = rt
        else:
            k = 'position' if e['stage'] == 'vertex' else 'render_target'
            e['outs'].append(dict(ty=llvm_type(rt), tname=metal_name(rt), name='output', kind=k, loc=None))
            e['retstruct'] = None

    # Append reflection queries after the existing ABI queries, preserving their order.
    for entry in entries:
        for argument in entry['air']:
            if argument['kind'] == 'buffer':
                argument['members'] = buffer_members(argument['tname'], structs, gen)


def parse_impl(ll, entries):
    vals = dict((m.group(1), int(m.group(2))) for m in
                re.finditer(r'^@(__flmsl_e\d+) = .*?constant i\d+ (-?\d+)', ll, re.M))
    for e in entries:
        m = re.search(r'^define [^@]*@__flmsl_' + re.escape(e['name']) + r'\((.*)\) .*\{$', ll, re.M)
        if not m:
            raise CompileError('impl function for ' + e['name'] + ' not in clang output')
        hdr = m.group(0)
        pre = hdr[len('define '):hdr.index(' @__flmsl_')]
        pre = re.sub(r'\b(dso_local|spir_func|local_unnamed_addr|noundef|internal|zeroext|signext|hidden|noalias)\b|nofpclass\([^)]*\)|range\([^)]*\)', ' ', pre)
        e['impl_ret'] = ' '.join(pre.split()) or 'void'
        e['impl_params'] = [p.strip() for p in split_top(m.group(1))]
    return vals


def _guarded_output(o, j):
    """webgl lane: an output that exists only while its function constant holds: its value, else all ones (a sample mask that
    leaves coverage unchanged)"""
    if not o.get('guard'):
        return []
    if o['ty'] != 'i32':
        raise CompileError(f'output {o["name"]}: a function-constant guard on a {o["ty"]} output is not supported')
    return [f'  %o{j}c = call spir_func i32 @{o["guard"]}()', f'  %o{j}h = icmp ne i32 %o{j}c, 0',
            f'  %o{j}g = select i1 %o{j}h, i32 %o{j}, i32 -1']


def gen_wrappers(entries, vals, gen):
    V = lambda g: vals[g]
    lines, roots = [], {'vertex': [], 'fragment': [], 'kernel': []}
    workgroup_nodes = []
    for e in entries:
        air = e['air']
        tg_slots = set()
        for item in e['workgroup']:
            slot = V(item['slot'])
            if slot < 0 or slot > 30 or slot in tg_slots:
                raise UnsupportedThreadgroupMemory([entry['name'] for entry in entries],
                    f'invalid or duplicate threadgroup slot {slot} ({item["name"]}, kernel {e["name"]})')
            tg_slots.add(slot)
        for a in air:
            if a['kind'] == 'buffer' and a['asp'] == 3:
                slot = V(a['loc'])
                if slot < 0 or slot > 30 or slot in tg_slots:
                    raise UnsupportedThreadgroupMemory([entry['name'] for entry in entries],
                        f'invalid or duplicate threadgroup slot {slot} ({a["name"]}, kernel {e["name"]})')
                tg_slots.add(slot)
        for item in e['workgroup']:
            symbol = item['symbol']
            lines.append(f'@{symbol} = internal addrspace(3) global {item["llvm_type"]} undef, align {V(item["align"])}')
            workgroup_nodes.append(gen.mdnode(f'!{{ptr @{e["name"]}, i32 {item["parameter_index"]}, i32 {V(item["slot"])}, i32 {V(item["size"])}, i32 {V(item["align"])}, !"{symbol}", !"{item["name"]}"}}'))
        outs = e['outs']
        if outs and e['retstruct'] is not None:
            rty = '{ ' + ', '.join(o['ty'] for o in outs) + ' }'
        elif outs:
            rty = outs[0]['ty']
        else:
            rty = 'void'
        args = ', '.join(f'{a["ty"]} {a.get("attrs", "")} %a{i}'.replace('  ', ' ') for i, a in enumerate(air))
        b = [f'define {rty} @{e["name"]}({args}) #900 {{', 'entry:']
        ip = list(e['impl_params'])
        callargs = []
        sret = None
        if ip and 'sret(' in ip[0]:
            st = re.search(r'sret\(([^)]*)\)', ip[0]).group(1)
            sret = '%ret'
            b.append(f'  %ret = alloca {st}, align 16')
            callargs.append(f'ptr sret({st}) %ret')
            ip = ip[1:]
        if len(ip) != len(e['bind']):
            raise CompileError(f'{e["name"]}: impl takes {len(ip)} parameters, {len(e["bind"])} expected: {ip}')
        for k, (bind, pty) in enumerate(zip(e['bind'], ip)):
            ptyt = re.match(r'(ptr(?: addrspace\(\d+\))?|<\d+ x \w+>|\{[^}]*\}|[\w.%]+)', pty).group(1)
            if bind[0] == 'threadgroup':
                symbol = bind[1]['symbol']
                if ptyt == 'ptr addrspace(3)':
                    callargs.append(f'ptr addrspace(3) @{symbol}')
                elif ptyt == 'ptr addrspace(4)':
                    b.append(f'  %wg{k} = addrspacecast ptr addrspace(3) @{symbol} to ptr addrspace(4)')
                    callargs.append(f'ptr addrspace(4) %wg{k}')
                else:
                    raise CompileError(f'{e["name"]}: unsupported threadgroup reference ABI {pty}')
            elif bind[0] == 'struct':
                size, align, parts = V(bind[1]), V(bind[2]), bind[3]
                b.append(f'  %s{k} = alloca [{size} x i8], align {max(align, 4)}')
                for j, (off, lt, ai, mty) in enumerate(parts):
                    b.append(f'  %s{k}f{j} = getelementptr inbounds i8, ptr %s{k}, i64 {V(off)}')
                    if mty != lt:
                        b.append(f'  %s{k}b{j} = icmp ne {lt} %a{ai}, zeroinitializer')
                        b.append(f'  %s{k}c{j} = zext {"i1" if lt == "i32" else lt.replace("i32", "i1")} %s{k}b{j} to {mty}')
                        b.append(f'  store {mty} %s{k}c{j}, ptr %s{k}f{j}')
                    else:
                        b.append(f'  store {lt} %a{ai}, ptr %s{k}f{j}')
                if not pty.startswith('ptr'):
                    raise CompileError(f'{e["name"]}: stage_in struct passed as {pty}')
                byv = re.search(r'byval\(([^)]*)\)', pty)
                callargs.append(f'ptr byval({byv.group(1)}) %s{k}' if byv else f'ptr %s{k}')
            elif bind[0] == 'byvalptr':
                a = air[bind[1]]
                byv = re.search(r'byval\(([^)]*)\)', pty)
                if byv:
                    b.append(f'  %r{k} = alloca {byv.group(1)}, align 8')
                    b.append(f'  store {a["ty"]} %a{bind[1]}, ptr %r{k}')
                    callargs.append(f'ptr byval({byv.group(1)}) %r{k}')
                elif ptyt == a['ty']:
                    callargs.append(f'{a["ty"]} %a{bind[1]}')
                else:
                    raise CompileError(f'{e["name"]}: resource parameter passed as {pty}')
            else:
                a = air[bind[1]]
                if ptyt != a['ty']:
                    # a builtin declared narrower/wider than its AIR value, or a buffer reference in another space
                    raise CompileError(f'{e["name"]}: parameter {k} is {pty}, AIR gives {a["ty"]}')
                callargs.append(f'{a["ty"]} %a{bind[1]}')
        cr = e['impl_ret']
        if sret:
            b.append(f'  call spir_func void @__flmsl_{e["name"]}({", ".join(callargs)})')
            if e['retstruct'] is None:
                raise CompileError(f'{e["name"]}: sret for a non-struct return')
            cur = 'undef'
            for j, o in enumerate(outs):
                b.append(f'  %o{j}p = getelementptr inbounds i8, ptr %ret, i64 {V(o["off"])}')
                if o.get('mty', o['ty']) != o['ty']:
                    b.append(f'  %o{j}m = load {o["mty"]}, ptr %o{j}p')
                    b.append(f'  %o{j} = zext {o["mty"]} %o{j}m to {o["ty"]}')
                else:
                    b.append(f'  %o{j} = load {o["ty"]}, ptr %o{j}p')
                b.extend(_guarded_output(o, j))
                b.append(f'  %v{j} = insertvalue {rty} {cur}, {o["ty"]} %o{j}{"g" if o.get("guard") else ""}, {j}')
                cur = f'%v{j}'
            b.append(f'  ret {rty} {cur}')
        elif rty == 'void':
            b.append(f'  call spir_func void @__flmsl_{e["name"]}({", ".join(callargs)})')
            b.append('  ret void')
        elif e['retstruct'] is not None:
            b.append(f'  %r = call spir_func {cr} @__flmsl_{e["name"]}({", ".join(callargs)})')
            cur = 'undef'
            for j, o in enumerate(outs):
                b.append(f'  %o{j} = extractvalue {cr} %r, {j}')
                b.extend(_guarded_output(o, j))
                b.append(f'  %v{j} = insertvalue {rty} {cur}, {o["ty"]} %o{j}{"g" if o.get("guard") else ""}, {j}')
                cur = f'%v{j}'
            b.append(f'  ret {rty} {cur}')
        else:
            b.append(f'  %r = call spir_func {cr} @__flmsl_{e["name"]}({", ".join(callargs)})')
            b.append(f'  ret {rty} %r')
        b.append('}')
        decl_params = ', '.join(re.sub(r'\s+%[\w.]+$', '', q) for q in e['impl_params'])
        lines.append(f'declare spir_func {e["impl_ret"]} @__flmsl_{e["name"]}({decl_params})')
        lines += b
        # metadata
        onodes = []
        for o in outs:
            nm = f'!"air.arg_type_name", !"{o["tname"]}", !"air.arg_name", !"{o["name"]}"'
            if o['kind'] == 'position':
                onodes.append(gen.mdnode(f'!{{!"air.position", {nm}}}'))
            elif o['kind'] == 'vertex_output':
                u = f'user({o["user"]})' if o.get('user') else f'generated({o["name"]})'
                onodes.append(gen.mdnode(f'!{{!"air.vertex_output", !"{u}", {nm}}}'))
            elif o['kind'] == 'point_size':
                onodes.append(gen.mdnode(f'!{{!"air.point_size", {nm}}}'))
            elif o['kind'] == 'render_target':
                loc = V(o['loc']) if o.get('loc') else 0
                onodes.append(gen.mdnode(f'!{{!"air.render_target", i32 {loc}, i32 0, {nm}}}'))
            elif o['kind'] == 'depth':
                onodes.append(gen.mdnode(f'!{{!"air.depth", !"air.depth_qualifier", !"air.any", {nm}}}'))
            elif o['kind'] == 'sample_mask':
                onodes.append(gen.mdnode(f'!{{!"air.sample_mask", {nm}}}'))
        pnodes = []
        for i, a in enumerate(air):
            nm = f'!"air.arg_type_name", !"{a["tname"]}", !"air.arg_name", !"{a["name"]}"'
            k = a['kind']
            if k == 'vertex_input':
                pnodes.append(gen.mdnode(f'!{{i32 {i}, !"air.vertex_input", !"air.location_index", i32 {V(a["loc"])}, i32 1, {nm}}}'))
            elif k == 'buffer':
                def member_node(members):
                    fields = []
                    for member in members:
                        size = V(member['size'])
                        count = V(member['count']) if member['count'] else 0
                        offset = V(member['offset'])
                        if any(value < 0 or value > 0xffffffff for value in (offset, size, count)):
                            raise CompileError('buffer reflection layout exceeds AIR i32 metadata range')
                        typename = reflection_type_name(member['type'], size)
                        fields.extend([f'i32 {offset}', f'i32 {size}', f'i32 {count}',
                                       f'!"{typename}"', f'!"{member["name"]}"'])
                        if member['members']:
                            fields.extend(['!"air.struct_type_info"', member_node(member['members'])])
                    return gen.mdnode('!{' + ', '.join(fields) + '}')
                members = a.get('members', [])
                reflection = '!"air.struct_type_info", ' + member_node(members) + ', ' if members else ''
                bsize = V(a['size'])
                btname = reflection_type_name(a['tname'], bsize)
                bnm = f'!"air.arg_type_name", !"{btname}", !"air.arg_name", !"{a["name"]}"'
                pnodes.append(gen.mdnode(f'!{{i32 {i}, !"air.buffer", !"air.location_index", i32 {V(a["loc"])}, i32 1, !"{a["access"]}", '
                                         f'!"air.address_space", i32 {a["asp"]}, !"air.arg_type_size", i32 {bsize}, '
                                         f'!"air.arg_type_align_size", i32 {V(a["align"])}, {reflection}{bnm}}}'))
            elif k == 'texture':
                pnodes.append(gen.mdnode(f'!{{i32 {i}, !"air.texture", !"air.location_index", i32 {V(a["loc"])}, i32 1, '
                                         f'!"air.{a["access"]}", {nm}}}'))
            elif k == 'sampler':
                pnodes.append(gen.mdnode(f'!{{i32 {i}, !"air.sampler", !"air.location_index", i32 {V(a["loc"])}, i32 1, {nm}}}'))
            elif k == 'position':
                pnodes.append(gen.mdnode(f'!{{i32 {i}, !"air.position", !"air.center", !"air.no_perspective", {nm}}}'))
            elif k == 'render_target_in':
                pnodes.append(gen.mdnode(f'!{{i32 {i}, !"air.render_target", i32 {V(a["loc"])}, {nm}}}'))
            elif k == 'fragment_input':
                u = f'user({a["user"]})' if a.get('user') else f'generated({a["name"]})'
                interp = ', '.join(f'!"{x}"' for x in a['interp'])
                pnodes.append(gen.mdnode(f'!{{i32 {i}, !"air.fragment_input", !"{u}", {interp}, {nm}}}'))
            else:
                pnodes.append(gen.mdnode(f'!{{i32 {i}, !"air.{k}", {nm}}}'))
        root = gen.mdnode(f'!{{ptr @{e["name"]}, !{{{", ".join(onodes)}}}, !{{{", ".join(pnodes)}}}}}')
        roots[e['stage']].append(root)
    lines.extend(f'declare spir_func i32 @{g}()' for g in gen.guards.values())
    constant_nodes = []
    for name, ty, index in gen.constants:
        symbol = f'__flmsl_fc_{name}'
        lines.append(f'@{symbol} = addrspace(2) externally_initialized constant {ty} {"0.0" if ty in ("float", "half") else "0"}')
        constant_nodes.append(gen.mdnode(f'!{{ptr addrspace(2) @{symbol}, !"{ty}", !"{name}", i32 {V(index)}}}'))
    lines.append('attributes #900 = { nounwind }')
    named = [f'!air.{s} = !{{{", ".join(r)}}}' for s, r in roots.items() if r]
    if constant_nodes:
        named.append('!air.function_constants = !{' + ', '.join(constant_nodes) + '}')
    if workgroup_nodes:
        named.append('!flmsl.threadgroup = !{' + ', '.join(workgroup_nodes) + '}')
    named.append(f'!air.version = !{{{gen.mdnode("!{i32 2, i32 6, i32 0}")}}}')
    named.append(f'!air.language_version = !{{{gen.mdnode("!{!\"Metal\", i32 3, i32 0, i32 0}")}}}')
    mds = [f'!{gen.mdbase + i} = {m}' for i, m in enumerate(gen.md)]
    return '\n'.join(lines + named + mds) + '\n'


def _inline_resource_wrappers(ir):
    """MSL resource objects are compile-time wrappers, not integer ABI values."""
    groups = {int(number): attrs for number, attrs in re.findall(r'^attributes #(\d+) = \{([^\n]*)\}', ir, re.M)}
    next_group = max(groups, default=-1) + 1
    additions = []
    lines = []
    for line in ir.splitlines():
        if line.startswith('define ') and re.search(r'byval\(%"?struct\.metal::(?:texture|sampler)', line):
            group = re.search(r'#(\d+)', line)
            attrs = groups.get(int(group[1]), '') if group else ''
            if 'alwaysinline' not in attrs:
                attrs = re.sub(r'\b(?:noinline|optnone)\b', '', attrs)
                additions.append(f'attributes #{next_group} = {{{attrs} alwaysinline }}')
                if group:
                    line = line[:group.start()] + f'#{next_group}' + line[group.end():]
                else:
                    line = line.rsplit('{', 1)[0] + f'#{next_group} {{'
                next_group += 1
        lines.append(line)
    return '\n'.join(lines + additions) + '\n' if additions else ir


def workgroup_geps(ir):
    """One unrepresentable address view preserves only its own function."""
    types = dict(re.findall(r'^(%[^ ]+) = type (.*)$', ir, re.M))
    globals = {'@' + name: ty for name, ty in re.findall(
        r'^@(__flmsl_workgroup_[\w.]+) = .*addrspace\(3\) global (.*) undef, align \d+', ir, re.M)}
    if not globals:
        return ir
    def rebuild(match):
        original = match.group(0)
        try:
            return _workgroup_function(original, types, globals)
        except CompileError:
            return original
    return re.sub(r'^define [^\n]*\{\n.*?^}\n?', rebuild, ir, flags=re.M | re.S)


def _workgroup_function(ir, types, globals):
    """Retain typed subobject paths that opaque-pointer optimization erases."""
    def child(ty, index):
        body = types.get(ty, ty).strip()
        if body.startswith('{'):
            return split_top(body[1:-1])[int(index.split()[-1])].strip(), 'i32 0'
        array = re.fullmatch(r'[\[<]\d+ x (.*)[\]>]', body)
        if array:
            return array[1], 'i64 0'
        raise CompileError(function + ': cannot recover typed threadgroup subobject of ' + ty)

    def path(ty, target):
        indices, seen = [], set()
        while ty != target and ty not in seen:
            seen.add(ty)
            ty, index = child(ty, 'i32 0')
            indices.append(index)
        if ty != target:
            raise CompileError(function + ': unsupported threadgroup reinterpretation as ' + target)
        return indices

    result, pointers, number, function = [], dict(globals), 0, '<module>'
    for line in ir.splitlines():
        if line.startswith('define '):
            function = re.search(r'@([^ (]+)', line)[1];pointers = dict(globals)
        gep = re.search(r'(%[\w.]+) = (getelementptr(?: inbounds)?) (.+?), ptr addrspace\(3\) ([@%][\w.]+), (.*)', line)
        if gep and gep[4] in pointers:
            original = pointers[gep[4]]
            operands = [x.strip() for x in split_top(gep[5])]
            # Preserve any trailing instruction metadata, which is not an index.
            indices = [x for x in operands if not x.startswith('!')]
            extra = path(original, gep[3])
            if extra:
                if not re.fullmatch(r'i\d+ 0', indices[0]):
                    raise CompileError(function + ': unsupported threadgroup pointer arithmetic')
                operands = [operands[0], *extra, *operands[1:]]
                indices = [indices[0], *extra, *indices[1:]]
                line = '  ' + gep[1] + ' = ' + gep[2] + ' ' + original + ', ptr addrspace(3) ' + gep[4] + ', ' + ', '.join(operands)
            pointed = original
            for index in indices[1:]:
                pointed, _ = child(pointed, index)
            pointers[gep[1]] = pointed
        memory = re.search(r'\b(load|store)\s+(?:atomic\s+)?(?:volatile\s+)?(.*)', line)
        operands = split_top(memory[2]) if memory else []
        pointer = re.fullmatch(r'ptr addrspace\(3\) ([@%][\w.]+)', operands[1].strip()) if len(operands)>1 else None
        if memory and pointer and pointer[1] in pointers:
            rest = memory[2]
            if rest[0] in '[<{':
                closing = {'[':']', '<':'>', '{':'}'}[rest[0]]
                value_type = rest[:match_close(rest, 0, rest[0], closing) + 1]
            else:
                value_type = re.match(r'[^ ,]+', rest)[0]
            original = pointers[pointer[1]]
            indices = path(original, value_type)
            if indices:
                while '%flmsl_wg_access_' + str(number) in ir: number += 1
                temporary = '%flmsl_wg_access_' + str(number);number += 1
                result.append('  ' + temporary + ' = getelementptr inbounds ' + original + ', ' + pointer[0] + ', i64 0, ' + ', '.join(indices))
                start = line.index(operands[1].strip()) + pointer.start(1)
                line = line[:start] + temporary + line[start+len(pointer[1]):]
                pointers[temporary] = value_type
        result.append(line)
    return '\n'.join(result) + '\n'


_TBITS = {'half': 16, 'float': 32, 'double': 64, 'i8': 8, 'i16': 16, 'i32': 32, 'i64': 64}


def wide_int_lanes(ir):
    """lab 3 v131: LLVM's InstCombine reads neighbouring lanes of a vector as one wide integer: `bitcast <4 x float> %v to i128`,
    `lshr i128 %w, 32`, `trunc i128 %s to i64`, `bitcast i64 %t to <2 x float>` (lanes 1-2; a shader that uses `v.y` and `v.z`
    of one loaded float4: an app's map-3d stars). Iridium has no 128-bit integers (`unsupported integer constant width
    128`), so the whole function was left out. Rewritten as the lane extract it is: shufflevector / extractelement of %v."""
    lines = ir.split('\n')
    defs = {}
    for i, l in enumerate(lines):
        m = re.match(r'\s+(%[\w.]+) = ', l)
        if m:
            defs[m.group(1)] = i
    def uses(name, start, end):
        pat = re.compile(re.escape(name) + r'(?![\w.])')
        return sum(len(pat.findall(lines[k])) for k in range(start, end)) - 1
    def fend(i):
        k = i
        while k < len(lines) and lines[k] != '}':
            k += 1
        return k
    drop, changed = set(), False
    for i, l in enumerate(lines):
        m = re.match(r'\s+(%[\w.]+) = bitcast <(\d+) x (\w+)> (%[\w.]+) to i(\d+)$', l)
        if not m or m.group(3) not in _TBITS:
            continue
        a, n, t, v, w = m.group(1), int(m.group(2)), m.group(3), m.group(4), int(m.group(5))
        tb = _TBITS[t]
        if n * tb != w or w <= 64:
            continue
        end = fend(i)
        shift, cur, chain = 0, a, [i]
        nxt = [k for k in range(i + 1, end) if re.search(re.escape(cur) + r'(?![\w.])', lines[k])]
        if len(nxt) != 1:
            continue
        k = nxt[0]
        ms = re.match(r'\s+(%%[\w.]+) = lshr (?:exact )?i%d %s, (\d+)$' % (w, re.escape(cur)), lines[k])
        if ms:
            shift, cur = int(ms.group(2)), ms.group(1); chain.append(k)
            nxt = [q for q in range(k + 1, end) if re.search(re.escape(cur) + r'(?![\w.])', lines[q])]
            if len(nxt) != 1:
                continue
            k = nxt[0]
        mt = re.match(r'\s+(%%[\w.]+) = trunc i%d %s to i(\d+)$' % (w, re.escape(cur)), lines[k])
        if not mt or shift % tb:
            continue
        c, kb = mt.group(1), int(mt.group(2))
        if kb % tb or shift + kb > w:
            continue
        first, lanes = shift // tb, kb // tb
        ind = re.match(r'(\s+)', lines[k]).group(1)
        lane = f'%flmsl.lane{i}'
        if lanes == 1:
            ext = f'{ind}{lane} = extractelement <{n} x {t}> {v}, i64 {first}'
            sub = t
        else:
            mask = ', '.join(f'i32 {first + j}' for j in range(lanes))
            ext = f'{ind}{lane} = shufflevector <{n} x {t}> {v}, <{n} x {t}> poison, <{lanes} x i32> <{mask}>'
            sub = f'<{lanes} x {t}>'
        cast = f'{ind}{c} = bitcast {sub} {lane} to i{kb}' if sub != f'i{kb}' else f'{ind}{c} = add i{kb} {lane}, 0'
        lines[k] = ext + '\n' + cast
        drop.update(chain)
        changed = True
    if not changed:
        return ir
    return '\n'.join(l for i, l in enumerate(lines) if i not in drop)

# lab 3 v131: no memset/memcpy formed from loops. O2's loop-idiom pass turns a zeroing loop over a device buffer
# (`for (i < n) bins[i] = 0u`, an app's globe_select) into llvm.memset.p1 with a run-time length, which Iridium
# cannot translate (the whole entry point was left out); a shader gains nothing from it. Copies of fixed-size locals
# that clang itself emits stay memcpy/memset (Iridium 0049 lowers those).
NO_LOOP_IDIOM = ['-disable-loop-idiom-memset', '-disable-loop-idiom-memcpy']
NO_LOOP_IDIOM_CLANG = [x for f in NO_LOOP_IDIOM for x in ('-mllvm', f)]
# clang's code generation flags (compile_msl), which the precompiled prelude is built with too (prepare_pch)
CODEGEN = ['-x', 'clcpp', '-cl-std=clc++2021', '-target', 'spir64', '-Xclang', '-cl-ext=+cl_khr_fp16', '-cl-no-stdinc',
           '-cl-single-precision-constant', '-cl-fast-relaxed-math', '-O2', *NO_LOOP_IDIOM_CLANG, '-Wno-everything']

def promote_global_ctors(ir):
    """Iridium 0005 executes functions in section "air.static_init" and ignores @llvm.global_ctors.
    Move every surviving ctor from @llvm.global_ctors into section "air.static_init" and strip the ctor list.
    Refuse rather than silently dropping a ctor if parsing or section attachment fails."""
    ctors = []

    def collect(match):
        line = match.group(0)
        count_m = re.search(r'\[\s*(\d+)\s+x\b', line)
        if not count_m:
            raise CompileError(f'promote_global_ctors: unrecognized @llvm.global_ctors declaration: {line.strip()[:120]}')
        expected = int(count_m.group(1))
        if expected == 0 or 'zeroinitializer' in line:
            return ''
        entries = re.findall(
            r'\{\s*i32\s+\d+\s*,\s*ptr\s+(null|@(?:[A-Za-z0-9_.$]+|"[^"]+"))\s*,\s*ptr\s+([^}]+?)\s*\}',
            line,
        )
        if len(entries) != expected:
            raise CompileError(f'promote_global_ctors: expected {expected} ctor entries, parsed {len(entries)}')
        for fn, data in entries:
            if data.strip() != 'null':
                raise CompileError(f'promote_global_ctors: comdat/associated global ctor data ({data.strip()}) is unsupported')
            if fn != 'null':
                ctors.append(fn[1:])
        return ''

    ir = re.sub(r'^@llvm\.global_ctors\s*=\s*appending global [^\n]*\n?', collect, ir, flags=re.M)
    if '@llvm.global_ctors' in ir:
        raise CompileError('promote_global_ctors: unsupported @llvm.global_ctors form survived')
    if not ctors:
        return ir
    for name in dict.fromkeys(ctors):
        pat = re.compile(r'^(define\b[^\n]*@' + re.escape(name) + r'\([^\n]*?)(?=\s*(?:![A-Za-z_]|section\b|\{))', re.M)
        attached = [False]

        def attach(m):
            head = m.group(1)
            line_end = ir.find('\n', m.start())
            line = ir[m.start():line_end if line_end >= 0 else len(ir)]
            sec = re.search(r'\bsection\s+"([^"]*)"', line)
            if sec:
                if sec.group(1) != 'air.static_init':
                    raise CompileError(f'promote_global_ctors: ctor @{name} already has section "{sec.group(1)}"')
                attached[0] = True
                return head
            attached[0] = True
            return head + ' section "air.static_init"'

        ir, n = pat.subn(attach, ir, count=1)
        if n != 1 or not attached[0]:
            raise CompileError(f'promote_global_ctors: could not attach section "air.static_init" to @{name}')
        verify = re.search(r'^define\b[^\n]*@' + re.escape(name) + r'\([^\n]*section "air\.static_init"[^\n]*$', ir, re.M)
        if not verify:
            raise CompileError(f'promote_global_ctors: section "air.static_init" missing after rewrite for @{name}')
    return ir


def _finish_module(w, entries, inline_resources=False):
    linked = open(f'{w}/linked.ll').read()
    lowered = _inline_resource_wrappers(linked) if inline_resources else linked
    if lowered != linked:
        open(f'{w}/linked.ll', 'w').write(lowered)
    names = ','.join(e['name'] for e in entries)
    # lab 3 v55 L3-0307: lower-switch last. O2 turns if-chains and small loops over an int into `switch` (RN Skia's
    # palette loop `for k < 5: if (k == i0)`, `if (mode == 1) ... else if (mode == 2)`), and Iridium translates no switch
    # (only br): every switch took its default. Lowered, they are compare-and-branch trees Iridium structures.
    optimized = run([OPT, f'-load-pass-plugin={PLUGIN}', f'-internalize-public-api-list={names}', *NO_LOOP_IDIOM,
         '-passes=flmsl-depth-comparison-results,flmsl-resource-helpers,internalize,globaldce,always-inline,default<O2>,function(flmsl-infer-as),function(flmsl-ptr-offsets),default<O2>,function(lower-switch),function(flmsl-word-locals),function(sroa),globaldce,function(flmsl-wg-constants),flmsl-resource-audit',
         '-S', f'{w}/linked.ll', '-o', f'{w}/opt.ll'])
    # Preserve the compiler's named provenance diagnostics without surfacing
    # opt's preexisting missing-SPIR-target-machine notice on every shader.
    for line in optimized.stderr.splitlines():
        if line.startswith('flmslc: warning:'):
            print(line, file=sys.stderr)
    out = open(f'{w}/opt.ll').read()
    out = promote_global_ctors(out)
    out = workgroup_geps(out)
    out = wide_int_lanes(out)   # lab 3 v131: no i128 lane reads for Iridium
    out = out.replace('spir_func ', '').replace('spir_kernel ', '')
    out = re.sub(r'^\s*call void @llvm\.lifetime\.(?:start|end)\.[^\n]*\n', '', out, flags=re.M)
    # clang emits invariant.start/end markers for static initializers (derived function constants); pure optimizer hints
    out = re.sub(r'^\s*(?:%[\w.]+\s*=\s*)?(?:tail )?call [^\n]*@llvm\.invariant\.(?:start|end)\.[^\n]*\n', '', out, flags=re.M)
    # lab 3 v131: alias-scope markers the inliner leaves (no code; Iridium translates no call to them)
    out = re.sub(r'^\s*(?:tail )?call void @llvm\.experimental\.noalias\.scope\.decl\([^\n]*\n', '', out, flags=re.M)
    out = re.sub(r'^target datalayout = .*$', f'target datalayout = "{AIR_DL}"', out, flags=re.M)
    out = re.sub(r'^target triple = .*$', 'target triple = "air64-apple-macosx14.0.0"', out, flags=re.M)
    open(f'{w}/air.ll', 'w').write(out)
    run([LLVM_AS, f'{w}/air.ll', '-o', f'{w}/out.air'])
    run([sys.executable, '-I', MAKE_METALLIB, f'{w}/out.air', f'{w}/out.metallib',
         *[f'{e["stage"]}:{e["name"]}' for e in entries]])


class CompileOptions:
    """Opt-in build-driver configuration; omitted options preserve the runtime pipeline."""
    def __init__(self, *, source_path=None, preprocessor_flags=(), warnings=(), dependencies=(), diagnostics=None,
                 language_version='300', line_markers=False, math_mode='fast', fp32_functions='fast', source_warning_errors=True):
        self.source_path = os.path.abspath(source_path) if source_path else None
        self.preprocessor_flags = tuple(preprocessor_flags)
        self.warnings = tuple(warnings)
        self.source_warning_errors = source_warning_errors
        self.dependencies = tuple(dependencies)
        self.diagnostics = os.path.abspath(diagnostics) if diagnostics else None
        self.language_version = str(language_version)
        self.line_markers = line_markers
        self.math_mode = math_mode
        self.fp32_functions = fp32_functions
        if self.language_version not in ('100','110','120','200','210','220','230','240','300','310','320','400','410'):
            raise CompileError('unsupported Metal language version ' + self.language_version)
        if math_mode not in ('fast', 'safe') or fp32_functions not in ('fast', 'precise'):
            raise CompileError('unsupported Metal math policy')


def use_pch(command):
    """The prelude precompiled for COMMAND's flags (prepare_pch) in place of its -include: clang then reads the prelude's
    declarations instead of parsing its 260 KB again (lab 5 12-16: 140 ms of a 190 ms clang step, the same IR)."""
    pch, at = PCH.get('-fms-extensions' in command), command.index('-include')
    if pch and command[at + 1] == PRELUDE:
        command[at:at + 2] = ['-include-pch', pch]


def drop_pch(command, error):
    """A precompiled prelude clang refuses (another clang, a changed prelude) gives way to the -include it replaced."""
    if '-include-pch' not in command:
        return False
    at = command.index('-include-pch')
    if command[at + 1] not in str(error) and 'precompiled' not in str(error):
        return False
    command[at:at + 2] = ['-include', PRELUDE]
    return True


def drop_redefinitions(path, command):
    """half is computed as float (HALF_IS_FLOAT), so a source's half and float overloads of one function (SceneKit:
    sq(half)/sq(float), srgb_to_linear, texture2DProj(texture2d<half>) ...) become one signature. clang names each
    later twin ('redefinition of'); its definition is blanked (line count kept) and the first one serves both.
    Returns the number dropped (0: nothing clang called a redefinition)."""
    check = [a for a in command if a not in ('-S', '-emit-llvm')]
    at = check.index('-o'); del check[at:at + 2]
    check[1:1] = ['-fsyntax-only', '-ferror-limit=0']
    r = run(check, check=False)
    sites = sorted({(int(l), int(c)) for l, c in re.findall(re.escape(path) + r":(\d+):(\d+): error: redefinition of '\w+'", r.stderr)},
                   reverse=True)
    if not sites:
        return 0
    text = open(path).read()
    starts = [0] + [i + 1 for i, ch in enumerate(text) if ch == '\n']
    for line, col in sites:
        pos = starts[line - 1] + col - 1
        paren = text.find('(', pos)
        depth, i = 0, paren
        while i < len(text):
            depth += text[i] == '('; depth -= text[i] == ')'
            if depth == 0: break
            i += 1
        brace = text.find('{', i)
        if paren < 0 or brace < 0 or text[i + 1:brace].strip() not in ('', 'const'):
            continue   # a redefined variable or type, not a function body: left for clang to report
        depth, j = 0, brace
        while j < len(text):
            depth += text[j] == '{'; depth -= text[j] == '}'
            if depth == 0: break
            j += 1
        a = starts[line - 1]
        while True:   # its template header(s): `template <class U>` on the lines above
            prev = text.rfind('\n', 0, max(a - 1, 0)) + 1
            if a == 0 or not re.fullmatch(r'\s*template\s*<[^<>]*(?:<[^<>]*>[^<>]*)*>\s*', text[prev:a]):
                break
            a = prev
        text = text[:a] + re.sub(r'[^\n]', ' ', text[a:j + 1]) + text[j + 1:]
    open(path, 'w').write(text)
    return len(sites)


_ADDRESS_SPACE = re.compile(r'\b__(?:private|global|local|constant|generic)\b')
_SCOPE = re.compile(r'\b(?:\w+::)+')   # 'metal::float4x4' names the same type as 'float4x4'
_LINE_MARKER = re.compile(rb'^[ \t]*#[ \t]*(?:line[ \t]+)?\d+(?:[ \t]+"[^"\n]*")?[^\n]*$', re.M)


def unify_conditional_operands(path, command):
    """Metal accepts `c ? rvalue : lvalue` on one class type (SPIRV-Cross's spvInverse3x3 ends with
    `return (det != 0.0f) ? (adj * (1.0f / det)) : m;`); clang's C++ for OpenCL refuses it, because the lvalue carries an
    address space and the prvalue does not ('float3x3' and '__private float3x3'). Only on that error, with both types the
    same apart from address spaces and exactly one of them carrying one (two lvalues in different address spaces stay an
    error: wrapping them would turn an assignable result into a temporary), each operand clang names is wrapped in
    __flmsl_rvalue((...)) (the prelude's copy to an unqualified prvalue); the line count is kept. Returns the number of
    conditionals rewritten (0: nothing to do)."""
    data = open(path, 'rb').read()
    # clang reports presumed locations after a line marker (the build path keeps them): check a copy without the markers,
    # whose physical lines are the same
    plain = path + '.check.metal'
    open(plain, 'wb').write(_LINE_MARKER.sub(b'', data))
    check = [plain if a == path else a for a in command if a not in ('-S', '-emit-llvm')]
    at = check.index('-o'); del check[at:at + 2]
    if '--serialize-diagnostics' in check:
        at = check.index('--serialize-diagnostics'); del check[at:at + 2]
    check[1:1] = ['-fsyntax-only', '-ferror-limit=0', '-fdiagnostics-print-source-range-info']
    r = run(check, check=False)
    os.unlink(plain)
    span = r'\{(\d+):(\d+)-(\d+):(\d+)\}'
    sites = set(re.findall(re.escape(plain) + r':\d+:\d+:' + span + span +
                           r": error: incompatible operand types \('([^']*)' and '([^']*)'\)", r.stderr))
    starts = [0] + [i + 1 for i, ch in enumerate(data) if ch == 0x0A]   # clang columns count bytes
    offset = lambda line, col: starts[int(line) - 1] + int(col) - 1
    inserts, count = [], 0
    for site in sites:
        a, b = (' '.join(_SCOPE.sub(' ', _ADDRESS_SPACE.sub(' ', t)).split()) for t in site[8:])
        if a != b or bool(_ADDRESS_SPACE.search(site[8])) == bool(_ADDRESS_SPACE.search(site[9])) or '*' in a or '&' in a:
            continue   # a real type mismatch, two lvalues, or a pointer's address space: left for clang to report
        for k in (0, 4):   # each operand's range: first token start to one past the last token's end
            inserts += [(offset(site[k], site[k + 1]), 1, b'__flmsl_rvalue(('), (offset(site[k + 2], site[k + 3]), 0, b'))')]
        count += 1
    # from the end, so earlier offsets stay valid; at one offset a closing `))` goes before an opening `__flmsl_rvalue((`
    for at, _, piece in sorted(inserts, key=lambda x: (x[0], x[1]), reverse=True):
        data = data[:at] + piece + data[at:]
    if count:
        open(path, 'wb').write(data)
    return count

_FLOAT_LITERAL = re.compile(r'(?<![\w.])((?:\d+\.\d*|\.\d+)(?:[eE][+-]?\d+)?|\d+[eE][+-]?\d+)(?![\w.])')
_QUOTED = re.compile(r'("(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\')')


def float_literals(text):
    """lab 3 v118: an unsuffixed decimal floating literal is a float in MSL (there is no double). clang's
    -cl-single-precision-constant misses literals in function-template instantiations (SceneKit's
    dual_paraboloid_from_cartesian<float>: `dir.xy /= abs(dir.z) + 1.0` is float2 /= double, an error), so the suffix is
    written out. String and character literals, hex floats and already-suffixed literals are left alone.
    FLMSL_FLOAT_LITERALS=0 = off."""
    if os.environ.get('FLMSL_FLOAT_LITERALS') == '0':
        return text
    parts = _QUOTED.split(text)
    return ''.join(p if i % 2 else _FLOAT_LITERAL.sub(r'\1f', p) for i, p in enumerate(parts))


def narrow_layouts(code, structs, simd16=None):
    """Give 16-bit fields, pointers and sizeof/alignof Metal's layout (half and short are computed as 32-bit)."""
    simd16 = simd16_names(code) if simd16 is None else simd16
    code = short_fields(half_storage(code, structs, simd16), structs, simd16)   # lab 3 v136: short_fields
    code = short_storage(code, simd16)   # lab 3 v131
    return narrow_sizes(half_pointers(code, simd16), simd16)


def compile_msl(src, macros=None, keep=None, object_only=False, standalone=None, options=None):
    t = {}
    t0 = time.time()
    w = keep or tempfile.mkdtemp(prefix='flmslc-')
    os.makedirs(w, exist_ok=True)
    diagnostic_source = None
    preprocessing_diagnostics = None
    try:
        open(f'{w}/in.metal', 'w').write(src)
        dflags = []
        for k, v in sorted((macros or {}).items()):
            dflags.append(f'-D{k}={v}' if v not in (None, '') else f'-D{k}')
        if options is None:
            deps = ['-MD', '-MF', f'{w}/pre.d'] if INCLUDE_ROOTS is not None else []
            pre = run([CLANG, '-E', '-P', '-x', 'c++', '-std=c++17', '-nostdinc', '-I', STUBS, '-D__METAL_VERSION__=300',
                       '-D__METAL__=1', *deps, *dflags, f'{w}/in.metal']).stdout
            if INCLUDE_ROOTS is not None:
                check_includes(f'{w}/pre.d', w)
                refuse_include_directives(pre)
        else:
            source_path = options.source_path or f'{w}/in.metal'
            if options.source_path and open(source_path).read() != src:
                raise CompileError('source_path contents differ from supplied source')
            command = [CLANG, '-E', *([] if options.line_markers else ['-P']), '-x', 'c++', '-std=c++17', '-nostdinc',
                       '-D__METAL_VERSION__=' + options.language_version, '-D__METAL__=1', *dflags,
                       *options.preprocessor_flags, '-I', STUBS, *options.dependencies, *options.warnings]
            if options.diagnostics:
                diagnostic_source = f'{w}/preprocess.dia'
                preprocessing_diagnostics = diagnostic_source
                command += ['--serialize-diagnostics', diagnostic_source]
            result = run([*command, source_path])
            if result.stderr: sys.stderr.write(result.stderr)
            pre = result.stdout
        t['preprocess'] = time.time() - t0
        # GNU attributes on entry points (Rive exports its entry points with visibility("default")) carry nothing AIR needs
        pre = re.sub(r'__attribute__\s*\(\(\s*visibility\s*\(\s*"[^"]*"\s*\)\s*\)\)', ' ', pre)
        pre = float_literals(pre)
        pre, constants = function_constants(pre)
        if constants and object_only:
            raise CompileError('function constants need a whole library (-c cannot specialise them)')
        refuse_namespaced_threadgroup(pre)
        pre = resource_arrays(pre)
        structs = find_structs(pre)
        entries = find_entries(pre)
        if not entries and not object_only:
            raise CompileError('no vertex, fragment or kernel function')
        gen = Gen()
        plan(entries, structs, gen, workgroup_aliases(pre))
        gen.constants = [(name, ty, gen.ev(index)) for name, ty, index in constants]
        declared = rewrite(pre, entries)
        body = record_copy_declarations(declared) + '\n' + gen.guard_source()
        escape_identifiers = dialect_identifiers(body) != body
        storage = 'constant' if escape_identifiers else '__constant'
        evaluations = '\n'.join(f'extern "C" {storage} long {g} = (long)({x});' for g, x in gen.evals)
        if options is not None:
            evaluations = '#pragma clang diagnostic push\n#pragma clang diagnostic ignored "-Weverything"\n' + evaluations + '\n#pragma clang diagnostic pop'
        body += '\n' + evaluations + '\n' + (workgroup_probes(entries) + '\n' if any(e['workgroup'] for e in entries) else '')
        t1 = time.time()
        # 16-bit half/short struct fields, pointers, and Metal sizeof/alignof. Refuse rather than silently falling
        # back to 32-bit float/int layouts when a source uses a construct the 16-bit storage wrappers do not support.
        # which simd.h names count is read from the author's declarations: the generated layout globals repeat field names
        simd16 = simd16_names(declared)
        metal_body = narrow_layouts(body, structs, simd16)
        # the audit reads the author's declarations, without the copy constructors and layout globals generated above
        refuse_unsupported_narrow(narrow_layouts(declared, structs, simd16), structs)
        text = dialect_identifiers(metal_body) if escape_identifiers else metal_body
        open(f'{w}/rewritten.metal', 'w').write(text)
        command = [CLANG, *CODEGEN, '-include', PRELUDE, '-S', '-emit-llvm', f'{w}/rewritten.metal', '-o', f'{w}/impl.ll']
        if options is not None:
            command.remove('-Wno-everything')
            command[command.index(PRELUDE)] = os.path.basename(PRELUDE)
            source_warnings = list(options.warnings)
            if not options.source_warning_errors:
                source_warnings = [flag for flag in source_warnings if flag != '-Werror' and not flag.startswith('-Werror=')] + ['-Wno-error']
            command[1:1] = ['-isystem', os.path.dirname(PRELUDE), '-Wno-unknown-attributes', *source_warnings]
            if options.math_mode == 'safe' or options.fp32_functions == 'precise': command.remove('-cl-fast-relaxed-math')
            if options.diagnostics:
                diagnostic_source = f'{w}/source.dia'
                command[1:1] = ['--serialize-diagnostics', diagnostic_source]
        if escape_identifiers: command[1:1] = ['-fms-extensions']
        if re.search(r'\breverse_bits\b', pre):
            # Preserve native short types solely for overload diagnostics. No IR
            # from this check is used: normal code generation still widens short.
            check = command[:]
            check.remove('-S'); check.remove('-emit-llvm')
            at = check.index('-o'); del check[at:at+2]
            if '--serialize-diagnostics' in check:
                at = check.index('--serialize-diagnostics'); del check[at:at+2]
            check[1:1] = ['-fsyntax-only', '-DFLMSL_REVERSE_BITS_TYPECHECK=1']
            for _round in range(4):
                try:
                    run(check)
                    break
                except CompileError as error:
                    if 'reverse_bits: 16-bit source arguments are not supported' in str(error):
                        raise
                    # lab 3 v118 (Fox 2): the check sees the half/float twins (srgb_to_linear ...) the compile below
                    # merges; merge them here first, as that loop does, instead of failing the whole library
                    if 'redefinition of' in str(error) and _round < 3 and drop_redefinitions(f'{w}/rewritten.metal', command):
                        t['redefinitions_dropped'] = t.get('redefinitions_dropped', 0) + 1
                        continue
                    # lab 3 v118: native 16-bit types also break things unrelated to reverse_bits (SceneKit's
                    # texture3d<ushort>/texture1d<ushort> exist only as the widened uint forms); those are not this
                    # check's question, and the compile below reports any real error
                    if 'reverse_bits' not in str(error):
                        t['reverse_bits_check'] = 'inconclusive'
                        break
                    raise CompileError('reverse_bits: cannot verify source integer width before short widening\n' + str(error)) from error
        use_pch(command)
        first_error = None
        for _round in range(4):
            try:
                result = run(command)
                break
            except CompileError as error:
                if drop_pch(command, error):
                    t['pch'] = 'refused'
                    continue
                first_error = first_error or error
                # a source that still fails after these repairs reports the compiler's original error
                if _round < 3 and 'redefinition of' in str(error) and drop_redefinitions(f'{w}/rewritten.metal', command):
                    t['redefinitions_dropped'] = t.get('redefinitions_dropped', 0) + 1
                    continue
                if _round < 3 and 'incompatible operand types' in str(error):
                    unified = unify_conditional_operands(f'{w}/rewritten.metal', command)
                    if unified:
                        t['conditionals_unified'] = t.get('conditionals_unified', 0) + unified
                        continue
                raise first_error
        if options is not None and result.stderr: sys.stderr.write(result.stderr)
        t['half_storage'] = 'none' if metal_body == body else 'metal'
        t['clang'] = time.time() - t1
        ll = open(f'{w}/impl.ll').read()
        if constants:
            ll = bind_function_constant_queries(ll, constants)
            open(f'{w}/impl.ll', 'w').write(ll)
        vals = parse_impl(ll, entries)
        if any(e['workgroup'] for e in entries):
            ll = extract_workgroup_types(ll, entries, vals)
            open(f'{w}/impl.ll', 'w').write(ll)
        hdr = ll.split('\n', 4)
        mdmax = max([int(x) for x in re.findall(r'^!(\d+) = ', ll, re.M)] or [0])
        gen.mdbase = mdmax + 1000
        wr = gen_wrappers(entries, vals, gen)
        dl = re.search(r'^target datalayout = .*$', ll, re.M).group(0)
        tr = re.search(r'^target triple = .*$', ll, re.M).group(0)
        types = '\n'.join(re.findall(r'^%[^ ]+ = type .*$', ll, re.M))
        open(f'{w}/wrap.ll', 'w').write(f'{dl}\n{tr}\n{types}\n' + wr)
        t2 = time.time()
        run([LLVM_LINK, '-S', f'{w}/impl.ll', f'{w}/wrap.ll', '-o', f'{w}/linked.ll'])
        if object_only:
            linked = open(f'{w}/linked.ll').read()
            for name, expr in gen.evals:
                linked = re.sub(r'^@' + re.escape(name) + r' = [^\n]*\n', '', linked, flags=re.M)
            # Constant storage belongs to its source module, as in standalone libraries.
            # Explicit external constant declarations remain unresolved; global-symbol
            # export/import is not part of this object API.
            def local_constant(match):
                line = match.group(0)
                if re.search(r' = (?:external|internal|private)\b', line):
                    return line
                return re.sub(r' = (?:dso_local )?', ' = internal ', line, count=1)
            linked = re.sub(r'^@[^\n]+ = [^\n]*addrspace\(2\) (?:global|constant) [^\n]*$', local_constant, linked, flags=re.M)
            open(f'{w}/object.ll', 'w').write(linked)
            run([LLVM_AS, f'{w}/object.ll', '-o', f'{w}/object.air'])
            if standalone and entries:
                _finish_module(w, entries)
                shutil.copyfile(f'{w}/out.metallib', standalone)
            t['total'] = time.time() - t0
            return open(f'{w}/object.air', 'rb').read(), t, [(e['stage'], e['name']) for e in entries]
        _finish_module(w, entries)
        t['link_opt'] = time.time() - t2
        t['total'] = time.time() - t0
        return open(f'{w}/out.metallib', 'rb').read(), t, [(e['stage'], e['name']) for e in entries]
    finally:
        # Publish one diagnostic file: preprocessing on failure, otherwise the
        # authoritative user compilation (including the chosen half-storage form).
        if options is not None and options.diagnostics and diagnostic_source and os.path.isfile(diagnostic_source):
            os.makedirs(os.path.dirname(options.diagnostics), exist_ok=True)
            inputs = [path for path in (preprocessing_diagnostics, diagnostic_source) if path and os.path.isfile(path)]
            inputs = list(dict.fromkeys(inputs))
            if len(inputs) > 1:
                merger = os.environ.get('FLMSL_DIAG_MERGER', os.path.join(os.path.dirname(__file__), 'merge-diagnostics'))
                merged = f'{w}/merged.dia'
                run([merger, merged, *inputs])
                shutil.copyfile(merged, options.diagnostics)
            else:
                shutil.copyfile(diagnostic_source, options.diagnostics)
        if not keep:
            shutil.rmtree(w, ignore_errors=True)


def link_msl_objects(modules, entries, keep=None):
    """Link source objects before internalizing helpers and lowering generic addresses."""
    if not entries:
        raise CompileError('linked library has no vertex, fragment or kernel entry points')
    names = [name for stage, name in entries]
    if len(names) != len(set(names)):
        raise CompileError('duplicate Metal entry point')
    w = keep or tempfile.mkdtemp(prefix='flmslc-link-')
    os.makedirs(w, exist_ok=True)
    try:
        inputs = []
        for index, data in enumerate(modules):
            path = os.path.join(w, f'source{index}.air')
            open(path, 'wb').write(data)
            inputs.append(path)
        run([LLVM_LINK, '-S', *inputs, '-o', f'{w}/linked.ll'])
        _finish_module(w, [dict(stage=stage, name=name) for stage, name in entries], inline_resources=True)
        undefined = run(['llvm-nm-19', '--undefined-only', f'{w}/out.air']).stdout
        symbols = [line.split()[-1] for line in undefined.splitlines() if line.split()]
        unresolved = [symbol for symbol in symbols if not symbol.startswith(('air.', 'llvm.'))]
        if unresolved:
            raise CompileError('unresolved external Metal functions: ' + ', '.join(unresolved))
        return open(f'{w}/out.metallib', 'rb').read()
    finally:
        if not keep:
            shutil.rmtree(w, ignore_errors=True)


def cache_key(src, macros, opts):
    h = hashlib.sha256()
    h.update(src.encode()); h.update(b'\0')
    h.update(json.dumps(sorted((macros or {}).items())).encode()); h.update(b'\0')
    h.update(json.dumps(opts or {}, sort_keys=True).encode())
    return h.hexdigest()


def _load_watch_module():
    """Load canon/stack/tools/frostline_watch.py (repo or installed kit layout), or None."""
    return _load_tool('frostline_watch')


def _load_tool(name):
    """Load canon/stack/tools/NAME.py (repo or installed kit layout), or None."""
    import importlib.util
    here = os.path.abspath(__file__)
    p3 = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(here))))
    p4 = os.path.dirname(p3)
    cands = [os.path.join(p3, 'canon', 'stack', 'tools', name + '.py'),
             os.path.join(p4, 'stack', 'tools', name + '.py')]
    if os.environ.get('FROSTLINE_HOME'):
        cands.insert(0, os.path.join(os.environ['FROSTLINE_HOME'], 'stack', 'tools', name + '.py'))
    for cand in cands:
        if os.path.isfile(cand):
            try:
                spec = importlib.util.spec_from_file_location(name + '_msl', cand)
                mod = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(mod)
                return mod
            except Exception:
                pass
    return None


REQUEST_NAME = re.compile(r'([0-9a-f]{64})\.json')
MACRO_NAME = re.compile(r'[A-Za-z_][A-Za-z0-9_]*')
MAX_REQUEST = 16 << 20   # bytes of one request file (ANGLE's largest WebGL programs are well under 1 MB of MSL)
_DIR = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC


def request_key(source, macros):
    """The layer's key (FLIndiumMetal.mm fl_msl_key): SHA-256 of the UTF-8 source, then "\n<name>=<value>" per macro, sorted."""
    return hashlib.sha256(source.encode('utf-8') + b''.join(('\n%s=%s' % (k, macros[k])).encode('utf-8') for k in sorted(macros))).hexdigest()


def _private_dir(name, dir_fd=None, create=False):
    """A pinned descriptor for a real directory (never a followed link) that this user owns and nobody else may write."""
    if create:
        try:
            os.mkdir(name, 0o700, dir_fd=dir_fd)
        except FileExistsError:
            pass
    fd = os.open(name, _DIR, dir_fd=dir_fd)
    st = os.fstat(fd)
    if st.st_uid != os.geteuid() or st.st_mode & 0o022:
        os.close(fd)
        raise PermissionError('%s: not a private directory of uid %d (owner %d, mode %o)' % (name, os.geteuid(), st.st_uid, st.st_mode & 0o7777))
    return fd


def _write_at(dir_fd, name, data):
    """name in the pinned directory gets data: a fresh O_EXCL|O_NOFOLLOW temp file, then rename (which replaces a link, never
    follows it)."""
    tmp = '.%s.%d.tmp' % (name, os.getpid())
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC
    try:
        fd = os.open(tmp, flags, 0o644, dir_fd=dir_fd)
    except FileExistsError:   # a leftover (or a planted link): removed, never written through
        os.unlink(tmp, dir_fd=dir_fd)
        fd = os.open(tmp, flags, 0o644, dir_fd=dir_fd)
    try:
        view = memoryview(data.encode() if isinstance(data, str) else data)
        while view:
            view = view[os.write(fd, view):]
    except BaseException:
        os.close(fd); os.unlink(tmp, dir_fd=dir_fd)
        raise
    os.close(fd)
    os.rename(tmp, name, src_dir_fd=dir_fd, dst_dir_fd=dir_fd)


MAX_LIBRARY = 64 << 20   # the largest compiled library a worker may hand the service (review #1514 r2): more is a compile error


class BadMacros(ValueError):
    """The request is named by its own key but a macro name is not an identifier: safe to answer with <key>.err."""


def read_request_bytes(req_fd, name):
    """The bytes of one request in the guest-writable req/ folder: a regular file (no link, FIFO or device) of at most
    MAX_REQUEST bytes, read once through one descriptor."""
    if not REQUEST_NAME.fullmatch(name):
        raise ValueError('not a request name')
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, dir_fd=req_fd)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_size > MAX_REQUEST:
            raise ValueError('not a regular file of at most %d bytes' % MAX_REQUEST)
        chunks, left = [], MAX_REQUEST + 1
        while left > 0:
            b = os.read(fd, min(left, 1 << 20))
            if not b:
                break
            chunks.append(b); left -= len(b)
    finally:
        os.close(fd)
    data = b''.join(chunks)
    if len(data) > MAX_REQUEST:
        raise ValueError('request larger than %d bytes' % MAX_REQUEST)
    return data


def parse_request(name, data):
    """Untrusted request bytes -> (key, source, macros): {"source": str, "macros": {identifier: str}} whose key is the file's
    name. Raises ValueError (BadMacros when only a macro name is wrong) for anything else; RecursionError and MemoryError are
    the caller's to catch. Strict UTF-8 (what the layer writes), then json.loads: both linear in the input. The service runs it
    only in the compile worker, under its limits (_worker, review #1514 r2)."""
    m = REQUEST_NAME.fullmatch(name)
    if not m:
        raise ValueError('not a request name')
    r = json.loads(data.decode('utf-8'))
    if not isinstance(r, dict) or not isinstance(r.get('source'), str):
        raise ValueError('expected JSON object with string "source"')
    macros = r.get('macros') or {}
    if not isinstance(macros, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in macros.items()):
        raise ValueError('"macros" must map identifiers to strings')
    if request_key(r['source'], macros) != m.group(1):
        raise ValueError('the request name is not the key of its source and macros')
    if not all(MACRO_NAME.fullmatch(k) for k in macros):
        raise BadMacros('"macros" must map identifiers to strings')
    return m.group(1), r['source'], macros


def read_request(req_fd, name):
    """One request from the guest-writable req/ folder, as untrusted input. -> (key, source, macros)"""
    return parse_request(name, read_request_bytes(req_fd, name))


# ---------------------------------------------------------------- the service's compile worker (review #1514 F2)
_LL_READ = (1 << 2) | (1 << 3)                       # LANDLOCK_ACCESS_FS_READ_FILE | READ_DIR
_LL_WRITE = (1 << 1) | sum(1 << b for b in range(4, 13))   # WRITE_FILE, REMOVE_*, MAKE_* (ABI 1)


def _landlock(reads, writes):
    """Put this process (and everything it runs) in a Landlock domain that may read only under `reads` and write only under
    `writes` (plus /dev/null). Linux asm-generic syscall numbers (the same on aarch64 and x86_64). Raises OSError."""
    import ctypes
    libc = ctypes.CDLL(None, use_errno=True)
    libc.syscall.restype = ctypes.c_long

    def call(n, *args):
        rc = libc.syscall(ctypes.c_long(n), *args)
        if rc < 0:
            e = ctypes.get_errno(); raise OSError(e, 'Landlock: ' + os.strerror(e))
        return rc
    abi = call(444, None, ctypes.c_size_t(0), ctypes.c_uint(1))
    write = _LL_WRITE | ((1 << 13) if abi >= 2 else 0) | ((1 << 14) if abi >= 3 else 0)
    handled = _LL_READ | write
    # ABI 4: TCP bind and connect handled with no rule, so a compile has no network. ABI 6: scoped, so it can signal no process
    # and reach no abstract unix socket outside its own domain (review #1514 r2; source_guard.py scopes the guest the same way).
    fields = [handled] + ([(1 << 0) | (1 << 1)] if abi >= 4 else []) + ([(1 << 0) | (1 << 1)] if abi >= 6 else [])
    attr = ctypes.create_string_buffer(struct.pack('=' + 'Q' * len(fields), *fields))
    rules = call(444, ctypes.byref(attr), ctypes.c_size_t(8 * len(fields)), ctypes.c_uint(0))
    try:
        grants = [(p, _LL_READ) for p in reads] + [(p, _LL_READ | write) for p in writes] + [('/dev/null', (1 << 1) | (1 << 2))]
        for path, rights in grants:
            try:
                fd = os.open(path, os.O_PATH | os.O_CLOEXEC)
            except FileNotFoundError:
                continue
            try:
                if not stat.S_ISDIR(os.fstat(fd).st_mode):
                    rights &= (1 << 1) | (1 << 2) | ((1 << 14) if abi >= 3 else 0)   # file rules take file rights only
                call(445, ctypes.c_int(rules), ctypes.c_uint(1), ctypes.byref(ctypes.create_string_buffer(struct.pack('=Qi', rights, fd))), ctypes.c_uint(0))
            finally:
                os.close(fd)
        if libc.prctl(38, 1, 0, 0, 0):   # PR_SET_NO_NEW_PRIVS
            e = ctypes.get_errno(); raise OSError(e, 'no_new_privs: ' + os.strerror(e))
        call(446, ctypes.c_int(rules), ctypes.c_uint(0))
    finally:
        os.close(rules)
    return abi


# SEC-2147 A1: Landlock mediates no connect to a pathname unix socket (its ABI 6 scope is abstract sockets only) and no UDP or
# netlink, so a worker a hostile shader took over could still talk to the host's services (MEASURED 12-04: the user and system
# D-Bus sockets from a plain shell; in a live service's namespace journal, resolved, uuidd and the device's own sockets). A
# compiler needs no socket: the calls that make or use one, and io_uring (which makes sockets itself), answer EPERM. So do the
# other ways to talk to the host that Landlock leaves open: System V IPC, the kernel keyrings, unshare and setns.
# The refused calls, per machine: socket socketpair bind listen accept accept4 connect sendto sendmsg sendmmsg recvmsg
# recvmmsg io_uring_setup; msgget msgctl msgrcv msgsnd semget semctl semtimedop semop shmget shmctl shmat; add_key
# request_key keyctl unshare setns; and what Landlock leaves open on any file of the user's, which no compiler needs:
# fchmod fchmodat fchmodat2 fchown fchownat utimensat and the six calls that set or remove an extended attribute
# (x86_64 also: chmod chown lchown utime utimes futimesat).
# Every call numbered _NEW_CALLS or higher answers ENOSYS, as a kernel without it would: the newer ones do the
# same by other names (setxattrat sets an ACL, which is a chmod; removexattrat; file_setattr), and the next kernel's are
# unknown here. The C library and the compilers fall back to the older calls.
_SECCOMP = {  # machine: (AUDIT_ARCH, the refused calls, clone)
    'aarch64': (0xC00000B7, (198, 199, 200, 201, 202, 242, 203, 206, 211, 269, 212, 243, 425,
                             186, 187, 188, 189, 190, 191, 192, 193, 194, 195, 196, 217, 218, 219, 97, 268,
                             52, 53, 452, 55, 54, 88, 5, 6, 7, 14, 15, 16), 220),
    'x86_64': (0xC000003E, (41, 53, 49, 50, 43, 288, 42, 44, 46, 307, 47, 299, 425,
                            68, 71, 70, 69, 64, 66, 220, 65, 29, 31, 30, 248, 249, 250, 272, 308,
                            91, 268, 452, 93, 260, 280, 188, 189, 190, 197, 198, 199, 90, 92, 94, 132, 235, 261), 56),
}
_CLONE3 = 435                  # its flags are in memory, which a filter cannot read: ENOSYS, so the C library uses clone
_CLONE_NAMESPACES = 0x7E020000   # CLONE_NEWNS | NEWCGROUP | NEWUTS | NEWIPC | NEWUSER | NEWPID | NEWNET
_NEW_CALLS = 463                 # setxattrat (Linux 6.13), the first call past those weighed; one number on both machines


def _socket_filter(machine):
    """The seccomp program of _no_sockets as (code, jt, jf, k) rows: another architecture's call (or x86_64's x32 form),
    each listed call and a clone that makes a namespace answer EPERM, clone3 and every call from _NEW_CALLS up answer
    ENOSYS, everything else runs."""
    arch, calls, clone = _SECCOMP[machine]
    load, equal, at_least, any_bit, ret = 0x20, 0x15, 0x35, 0x45, 0x06   # BPF_LD|W|ABS, BPF_JMP|JEQ/JGE/JSET|K, BPF_RET|K
    deny, allow = (ret, 0, 0, 0x00050000 | errno.EPERM), (ret, 0, 0, 0x7FFF0000)   # SECCOMP_RET_ERRNO, SECCOMP_RET_ALLOW
    rows = [(load, 0, 0, 4), (equal, 1, 0, arch), deny, (load, 0, 0, 0)]   # seccomp_data: arch at 4, nr at 0
    if machine == 'x86_64':
        rows += [(at_least, 0, 1, 0x40000000), deny]
    absent = (ret, 0, 0, 0x00050000 | errno.ENOSYS)
    rows += [(at_least, 0, 1, _NEW_CALLS), absent, (equal, 0, 1, _CLONE3), absent]
    rows += [(equal, 0, 4, clone), (load, 0, 0, 16), (any_bit, 0, 1, _CLONE_NAMESPACES), deny, allow]   # args[0]: the flags
    for nr in calls:
        rows += [(equal, 0, 1, nr), deny]
    return rows + [allow]


def _no_sockets():
    """Put this process (and everything it runs) under _socket_filter; no_new_privs is set already (_landlock). Raises OSError,
    also on a machine with no table, so a worker never compiles without it."""
    import ctypes
    machine = os.uname().machine
    if machine not in _SECCOMP:
        raise OSError('seccomp: no socket filter for %s' % machine)
    rows = _socket_filter(machine)

    class Instruction(ctypes.Structure):
        _fields_ = [('code', ctypes.c_ushort), ('jt', ctypes.c_ubyte), ('jf', ctypes.c_ubyte), ('k', ctypes.c_uint32)]

    class Program(ctypes.Structure):
        _fields_ = [('len', ctypes.c_ushort), ('filter', ctypes.POINTER(Instruction))]
    program = Program(len(rows), (Instruction * len(rows))(*(Instruction(*row) for row in rows)))
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.prctl(22, ctypes.c_ulong(2), ctypes.byref(program), ctypes.c_ulong(0), ctypes.c_ulong(0)):   # PR_SET_SECCOMP, filter
        e = ctypes.get_errno(); raise OSError(e, 'seccomp: ' + os.strerror(e))


def sandbox_roots(scratch):
    """What a compile may read: the toolchain (system /usr, each tool's own install prefix, the dynamic loader cache), this
    folder (stub headers, prelude, make-metallib.py), the kit plugin's folder, the precompiled prelude's (CACHE/pch, host space
    like every result) and the request scratch. Nothing in /dev
    (except /dev/null), /proc, the state, the guest's folders or the user's home. It may write only the scratch."""
    reads = {'/usr', '/etc/ld.so.cache', HERE, os.path.dirname(os.path.abspath(PLUGIN)), *map(os.path.dirname, PCH.values())}
    for tool in (CLANG, LLVM_LINK, OPT, LLVM_AS, 'llvm-nm-19', sys.executable):
        found = shutil.which(tool)
        if found:
            reads.add(os.path.dirname(os.path.dirname(os.path.realpath(found))))
    return sorted(reads), [scratch]


WORKER_FILE_CAP = 256 << 20   # the largest file a worker or a compiler step may write (SEC-2148): far past any step's output


def _close_others(keep):
    """Close every descriptor above stderr but KEEP: the filter refuses new sockets, not the use of one a worker was handed,
    so a worker holds nothing of the service's."""
    for fd in [int(n) for n in os.listdir('/proc/self/fd')]:
        if fd > 2 and fd != keep:
            with contextlib.suppress(OSError):   # the listing's own descriptor is gone already
                os.close(fd)


def _confine(scratch, keep):
    """In a forked child of the service: its own process group, no descriptor of the service's but KEEP, the limits (no file
    past WORKER_FILE_CAP, STEP_MEMORY, CPU time), Landlock (sandbox_roots: it writes only SCRATCH), no socket, STEP_TIMEOUT."""
    global LIMITED
    os.setpgid(0, 0)
    _close_others(keep)
    tempfile.tempdir = os.environ['TMPDIR'] = scratch
    resource.setrlimit(resource.RLIMIT_FSIZE, (WORKER_FILE_CAP, WORKER_FILE_CAP))
    resource.setrlimit(resource.RLIMIT_AS, (STEP_MEMORY, STEP_MEMORY))
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    resource.setrlimit(resource.RLIMIT_CPU, (REQUEST_TIMEOUT + 10, REQUEST_TIMEOUT + 10))
    reads, writes = sandbox_roots(scratch)
    _landlock(reads, writes)
    _no_sockets()
    LIMITED = True


def _worker(name, data, scratch, out_fd):
    """In the forked worker: limits, Landlock, then the request is parsed (parse_request) and compiled, and one JSON header
    line plus its payload goes to out_fd. Head status: ok (payload: the library), error (payload: the .metal and .macros.json
    texts, sizes in the head, empty when larger than MAX_REQUEST together), badmacros, badreq (the request is refused),
    transient (says nothing about the source)."""
    global INCLUDE_ROOTS
    payload = b''
    try:
        _confine(scratch, out_fd)
        INCLUDE_ROOTS = (STUBS, os.path.dirname(os.path.abspath(PRELUDE)))
        try:
            key, source, macros = parse_request(name, data)
        except BadMacros as ex:
            head = {'status': 'badmacros', 'message': str(ex)}
        except Exception as ex:   # untrusted input: RecursionError, UnicodeDecodeError, JSON errors, a key that is not its name
            head = {'status': 'badreq', 'message': '%s: %s' % (type(ex).__name__, str(ex)[:200])}
        else:
            try:
                lib, t, ents = compile_msl(source, macros)
                if len(lib) > MAX_LIBRARY:
                    raise CompileError('the compiled library is larger than %d bytes' % MAX_LIBRARY)
                payload = lib
                head = {'status': 'ok', 'key': key, 'bytes': len(lib),
                        't': {k: round(v * 1000) if isinstance(v, float) else v for k, v in t.items()}, 'entries': ents}
            except CompileError as ex:
                metal, mj = source.encode('utf-8', 'surrogatepass'), json.dumps(macros, sort_keys=True).encode()
                payload = metal + mj if len(metal) + len(mj) <= MAX_REQUEST else b''
                head = {'status': 'error', 'key': key, 'message': str(ex)[:65536],
                        'sizes': [len(metal), len(mj)] if payload else [0, 0], 'source_bytes': len(source)}
    except BaseException as ex:   # Transient, OSError, MemoryError, ...: says nothing about the source
        payload, head = b'', {'status': 'transient', 'message': '%s: %s' % (type(ex).__name__, str(ex)[:4000])}
    try:
        view = memoryview(json.dumps(head).encode() + b'\n' + payload)
        while view:
            view = view[os.write(out_fd, view):]
    finally:
        os._exit(0)


MAX_WORKER_OUTPUT = MAX_LIBRARY + MAX_REQUEST + (1 << 20)   # a payload and its head; more: the worker is killed (transient)
MAX_HEAD = 1 << 20   # the head line, which the service parses: past a compile error's message however it is escaped (SEC-2148 B2)


def _compile_isolated(name, data, scratch):
    """Parse and compile one untrusted request (NAME, its bytes DATA) in a forked worker: its own process group, RLIMIT_AS, a
    Landlock domain that reads only the toolchain and writes only the scratch (no signal outside it), no descriptor of the
    service's, no socket at all (_no_sockets), no file past WORKER_FILE_CAP, STEP_TIMEOUT per step and REQUEST_TIMEOUT in
    all (then the group is killed). The service reads at most MAX_WORKER_OUTPUT from it, and parses a head of at most MAX_HEAD.
    -> (status, payload, head): ('ok', lib bytes, head) | ('error', message, head; head['metal'] and head['macros_json']
    when sent) | ('badmacros' | 'badreq' | 'transient', message, head)"""
    r, w = os.pipe()
    pid = os.fork()
    if pid == 0:
        _worker(name, data, scratch, w)
    os.close(w)
    chunks, got, deadline, timed_out, too_big = [], 0, time.monotonic() + REQUEST_TIMEOUT, False, False
    try:
        try:
            os.setpgid(pid, pid)   # also done in the worker; whichever runs first
        except OSError:
            pass
        while True:
            left = deadline - time.monotonic()
            if left <= 0:
                timed_out = True
                break
            ready, _, _ = select.select([r], [], [], left)
            if ready:
                b = os.read(r, min(1 << 20, MAX_WORKER_OUTPUT + 1 - got))
                if not b:
                    break
                chunks.append(b)
                got += len(b)
                if got > MAX_WORKER_OUTPUT:
                    too_big = True
                    break
    finally:
        os.close(r)
        try:
            os.killpg(pid, signal.SIGKILL)   # the worker and any step it left behind
        except OSError:
            pass
        _, status = os.waitpid(pid, 0)
    if timed_out:
        return 'transient', 'request timed out after %d s' % REQUEST_TIMEOUT, {}
    if too_big:
        return 'transient', 'the compile worker sent more than %d bytes' % MAX_WORKER_OUTPUT, {}
    out = b''.join(chunks)
    head_line, nl, payload = out.partition(b'\n')
    if len(head_line) > MAX_HEAD:
        return 'transient', 'the compile worker sent a head of more than %d bytes' % MAX_HEAD, {}
    try:
        head = json.loads(head_line) if nl else None
    except ValueError:
        head = None
    if not isinstance(head, dict) or head.get('status') not in ('ok', 'error', 'badmacros', 'badreq', 'transient'):
        return 'transient', 'the compile worker ended without a result (wait status %d)' % status, {}
    if head['status'] in ('ok', 'error') and head.get('key') != name[:64]:
        return 'transient', 'the compile worker answered for another key', {}
    if head['status'] == 'ok':
        if head.get('bytes') != len(payload) or len(payload) > MAX_LIBRARY:
            return 'transient', 'the compile worker sent %d of %s bytes' % (len(payload), head.get('bytes')), {}
        return 'ok', payload, head
    if head['status'] == 'error':
        sizes = head.get('sizes')
        if not (isinstance(sizes, list) and len(sizes) == 2 and all(isinstance(n, int) and n >= 0 for n in sizes) and sum(sizes) == len(payload)):
            return 'transient', 'the compile worker sent a malformed error', {}
        if sizes[0] or sizes[1]:
            head['metal'], head['macros_json'] = payload[:sizes[0]], payload[sizes[0]:]
    return head['status'], str(head.get('message')), head


def _log(log, text):
    """One serve.log line; a failed log write (full disk) never stops the service. Past LOG_CAP the log starts over."""
    with contextlib.suppress(Exception):
        if os.fstat(log.fileno()).st_size > LOG_CAP:
            os.ftruncate(log.fileno(), 0)   # opened O_APPEND: the next line starts at 0
    try:
        log.write(f'{time.strftime("%FT%T")} {text}\n')
    except Exception:
        pass


CACHE_CAP = 512 << 20   # SEC-2147 A2: disk bytes of results a cache is kept to (shared: see _trim); a page can ask for any number
CACHE_KEYS = 16384      # and the keys (at most three files each): millions of tiny ones would fill inodes and stall the service
LOG_CAP = 8 << 20       # serve.log starts over past this
RESULT_NAME = re.compile(r'([0-9a-f]{64})\.(?:metallib|err|metal|macros\.json|json)')   # .json: an ok key's request (prewarm)
_BLOCK = 4096           # the least a result file is charged (SEC-2148 B1): its block on disk
RESCAN = 256            # the keys (or an eighth of either cap) written between two scans of a cache far from its caps: another
_usage = {}             # service may share it. The cache served, as of the last scan plus since: bytes, keys; written, written_keys


def _charge(size):
    return max(1, (size + _BLOCK - 1) // _BLOCK) * _BLOCK


def _trim(cache_fd, log, sizes):
    """Make room for one key's result files of SIZES bytes: when they would take the cache past CACHE_CAP bytes on disk or
    CACHE_KEYS keys, whole keys leave it, the longest-written first, down to seven eighths of both, so that the folder is
    read again only after many more results. A key that leaves is compiled again when it is next asked for.
    Services sharing a cache do not see each other's results until they read the folder again, so N of them can take it to
    CACHE_CAP + (N - 1) * CACHE_CAP // 8 bytes and CACHE_KEYS + (N - 1) * min(RESCAN, CACHE_KEYS // 8) keys, plus the
    results being written at that moment."""
    incoming = sum(map(_charge, sizes))
    if (_usage and _usage['written'] + incoming <= CACHE_CAP // 8 and _usage['written_keys'] < min(RESCAN, CACHE_KEYS // 8)
            and _usage['bytes'] + incoming <= CACHE_CAP and _usage['keys'] < CACHE_KEYS):
        for name, more in (('bytes', incoming), ('written', incoming), ('keys', 1), ('written_keys', 1)):
            _usage[name] += more
        return
    keys = {}
    for name in os.listdir(cache_fd):
        m = RESULT_NAME.fullmatch(name)
        if not m:
            continue
        try:
            st = os.stat(name, dir_fd=cache_fd, follow_symlinks=False)
        except OSError:
            continue
        row = keys.setdefault(m.group(1), [0, 0, []])
        row[0], row[1] = max(row[0], st.st_mtime_ns), row[1] + max(_charge(st.st_size), st.st_blocks * 512)
        row[2].append(name)
    total, count, gone = sum(row[1] for row in keys.values()), len(keys), 0
    if total + incoming > CACHE_CAP or count >= CACHE_KEYS:
        for _written, size, names in sorted(keys.values()):
            if total + incoming <= CACHE_CAP - CACHE_CAP // 8 and count < CACHE_KEYS - CACHE_KEYS // 8:
                break
            for name in names:
                try:
                    os.unlink(name, dir_fd=cache_fd)
                except OSError:
                    pass
            total, count, gone = total - size, count - 1, gone + 1
    _usage.update(bytes=total + incoming, keys=count + 1, written=0, written_keys=0)
    if gone:
        _log(log, f'TRIM {gone} keys left the cache')


def _results(cache_fd, log, key, files):
    """Write each (name, data) through the pinned cache descriptor; the first failure is logged and the rest skipped (the
    layer then waits and fails, and a later request retries), never fatal."""
    try:
        _trim(cache_fd, log, [len(data) for _, data in files])
    except Exception as ex:
        _usage.clear()
        _log(log, f'TRIMFAIL {str(ex)[:200]!r}')
    for name, data in files:
        try:
            _write_at(cache_fd, name, data)
        except Exception as ex:
            _log(log, f'WRITEFAIL {key[:16]} {name[64:]} {str(ex)[:200]!r}')
            return False
    return True


STALE_SCRATCH = 4 * REQUEST_TIMEOUT   # a scratch this old belongs to no running request (its service was killed)


def _remove_tree(path):
    """Remove PATH and all under it, however a worker taken over shaped it: no recursion and two descriptors
    at any depth (a folder's folders move up to PATH before it goes), no link followed, and every folder made 0700 before
    it is opened."""
    if not stat.S_ISDIR(os.lstat(path).st_mode):
        os.unlink(path)
        return
    os.chmod(path, 0o700)
    top = os.open(path, _DIR)
    try:
        pending = os.listdir(top)
        while pending:
            name = pending.pop()
            if not stat.S_ISDIR(os.stat(name, dir_fd=top, follow_symlinks=False).st_mode):
                os.unlink(name, dir_fd=top)
                continue
            os.chmod(name, 0o700, dir_fd=top)
            folder = os.open(name, _DIR, dir_fd=top)
            try:
                for child in os.listdir(folder):
                    if not stat.S_ISDIR(os.stat(child, dir_fd=folder, follow_symlinks=False).st_mode):
                        os.unlink(child, dir_fd=folder)
                        continue
                    os.chmod(child, 0o700, dir_fd=folder)
                    up = '.up-' + os.urandom(8).hex()
                    os.rename(child, up, src_dir_fd=folder, dst_dir_fd=top)
                    pending.append(up)
            finally:
                os.close(folder)
            os.rmdir(name, dir_fd=top)
    finally:
        os.close(top)
    os.rmdir(path)


def _drop_scratch(path, log):
    """Remove one request's scratch (_remove_tree). What cannot be removed is logged, never fatal."""
    try:
        _remove_tree(path)
    except Exception as ex:
        _log(log, f'SCRATCH left {os.path.basename(path)[:80]!r} {type(ex).__name__}: {str(ex)[:200]!r}')


def _sweep_scratch(scratch, log):
    """The scratch a killed service left behind in CACHE/tmp. Nothing there stops the service."""
    try:
        with os.scandir(scratch) as entries:
            found = list(entries)
    except OSError as ex:
        _log(log, f'SCRATCH unread {str(ex)[:200]!r}')
        return
    for entry in found:
        with contextlib.suppress(OSError):   # gone meanwhile: another service swept it
            if time.time() - entry.stat(follow_symlinks=False).st_mtime >= STALE_SCRATCH:
                _drop_scratch(entry.path, log)


def _claim(req_fd, name):
    """Remove a request from req/ before it is parsed or compiled, so a request that crashes or hangs a compile is never
    replayed by a later service (review #1514 F1). False: it could not be removed (a directory). None: it was already gone
    (another service on the same cache claimed it first; that one compiles it)."""
    try:
        os.unlink(name, dir_fd=req_fd)
        return True
    except FileNotFoundError:
        return None
    except OSError:
        return False


@contextlib.contextmanager
def _at_work(log):
    """A lock on the service's own serve.log while it has a request: a claimed request is this service's alone, whichever phone asked, so
    the core does not put its phone to sleep meanwhile (adapters/hostfacts/sharedwork_linux.go looks for this lock). Shared: the services of
    all phones write one log, and none waits for another. A log that cannot be locked, now or at all, stops nothing."""
    with contextlib.suppress(OSError, ValueError, AttributeError):
        fcntl.flock(log.fileno(), fcntl.LOCK_SH | fcntl.LOCK_NB)
    try:
        yield
    finally:
        with contextlib.suppress(OSError, ValueError, AttributeError):
            fcntl.flock(log.fileno(), fcntl.LOCK_UN)   # a compile worker's copy of the descriptor does not keep it


def serve_one(cache_fd, req_fd, log, f, scratch):
    """One request file. Never raises for anything the request does. -> True if it was claimed (removed from req/)."""
    with _at_work(log):   # from before the claim
        return _serve_one(cache_fd, req_fd, log, f, scratch)


def _serve_one(cache_fd, req_fd, log, f, scratch):
    t0 = time.time()
    try:
        data = read_request_bytes(req_fd, f)
    except Exception as ex:
        claimed = _claim(req_fd, f)
        _log(log, f'BADREQ {f[:16]} {str(ex)[:200]!r}')
        return claimed is not False
    claimed = _claim(req_fd, f)
    if claimed is None:
        _log(log, f'TAKEN {f[:16]} another service claimed it first')
        return True
    if not claimed:
        _log(log, f'BADREQ {f[:16]} could not be removed')
        return False
    _serve_data(cache_fd, log, f, data, scratch, t0)
    return True


def _serve_data(cache_fd, log, f, data, scratch, t0, how='ok'):
    """Compile one request's bytes DATA (named F) in a worker and write its result; an ok key keeps its request beside the
    library (<key>.json), which the next compiler receipt's cache compiles before the app asks (prewarm)."""
    key = f[:64]
    try:
        own = tempfile.mkdtemp(prefix='r-', dir=scratch)   # this request's alone: all its worker may write (SEC-2148)
        try:
            status, payload, head = _compile_isolated(f, data, own)
        finally:
            _drop_scratch(own, log)
    except Exception as ex:   # fork/pipe failure: the host is short of something, not the source's fault
        status, payload, head = 'transient', '%s: %s' % (type(ex).__name__, ex), {}
    ms = round((time.time() - t0) * 1000)
    if status == 'ok':
        if _results(cache_fd, log, key, [(key + '.metallib', payload), (key + '.json', data)]):
            _log(log, f'{how} {key[:16]} {len(data)}B {len(payload)}B {json.dumps(head.get("t", {}))} {head.get("entries")}')
    elif status == 'error':   # a compile error is a property of the source: cached, with what replays it offline
        # lab 3 v115: and its macros, so `flmslc.py compile KEY.metal OUT -D ...` replays the failure offline
        files = [(key + '.metal', head['metal']), (key + '.macros.json', head['macros_json'])] if 'metal' in head else []
        if _results(cache_fd, log, key, files + [(key + '.err', payload)]):
            _log(log, f'FAIL {key[:16]} {ms}ms {payload[:300]!r}')
    elif status == 'badmacros':   # named by its own key: a fast failure for the layer, no poisoning of another key
        _results(cache_fd, log, key, [(key + '.err', payload)])
        _log(log, f'BADREQ {f[:16]} {payload[:200]!r}')
    elif status == 'badreq':   # untrusted input: dropped, and no result is written for it
        _log(log, f'BADREQ {f[:16]} {payload[:200]!r}')
    else:   # killed, timed out, out of memory, disk full: no .err, so the next request for this source compiles again
        _log(log, f'TRANSIENT {key[:16]} {ms}ms {payload[:300]!r}')


PREWARM_KEYS = 512   # the most a new cache compiles ahead: the last-written requests of the newest other receipt's cache
RECEIPT_NAME = re.compile(r'[0-9a-f]{12}')


def prewarm_list(cache):
    """A new compiler receipt (every kit that changes the compiler) starts with an empty cache, and the app waits for every
    library it asks for: CV's event page asks for 17 in a row as its checkout sheet first appears, past the sheet's ~2.2 s
    open budget (12-16). So a service compiles, while req/ is idle, what the newest other cache of this state compiled:
    the requests kept beside its libraries (<key>.json), oldest first, the order the apps asked for them.
    -> (a pinned descriptor of that cache, names) or (None, [])."""
    parent, own = os.path.split(os.path.abspath(cache))
    try:
        others = [e for e in os.scandir(parent) if RECEIPT_NAME.fullmatch(e.name) and e.name != own and e.is_dir(follow_symlinks=False)]
        source = max(others, key=lambda e: e.stat(follow_symlinks=False).st_mtime_ns, default=None)
        if source is None:
            return None, []
        fd = _private_dir(source.path)
    except OSError:
        return None, []
    found = []
    with contextlib.suppress(OSError):
        for name in filter(REQUEST_NAME.fullmatch, os.listdir(fd)):
            with contextlib.suppress(OSError):   # gone meanwhile: trimmed
                found.append((os.stat(name, dir_fd=fd, follow_symlinks=False).st_mtime_ns, name))
    return fd, [name for _, name in sorted(found)[-PREWARM_KEYS:]]


def prewarm_one(cache_fd, source_fd, log, name, scratch):
    """Compile one request of the other cache (prewarm_list) unless this cache has its result, or another service sharing
    it took the key (an O_EXCL mark in CACHE/tmp, swept with the scratch). Read like a request, compiled in a worker."""
    key = name[:64]
    for done in (key + '.metallib', key + '.err'):
        with contextlib.suppress(FileNotFoundError):
            os.stat(done, dir_fd=cache_fd, follow_symlinks=False)
            return
    try:
        os.close(os.open(os.path.join(scratch, 'warm-' + key), os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600))
        data = read_request_bytes(source_fd, name)
    except (OSError, ValueError):
        return
    _serve_data(cache_fd, log, name, data, scratch, time.time(), 'warm')


def prepare_pch(cache, cache_fd, scratch, log):
    """The prelude precompiled once per cache for each flag set a served compile uses (CODEGEN, with and without
    -fms-extensions): CACHE/pch/<hash of the flags and the clang and prelude files>.pch, which use_pch puts in place of the
    -include. Built from kit files only, by clang in a child confined as a request's worker is, and written like a result.
    A cold cache (each new compiler receipt) otherwise parses the prelude in every compile while the app waits for its
    library (CV relist 12-16: 17 compiles in a row during a sheet's first presentation). A failure is logged, never fatal."""
    PCH.clear()
    files = [os.path.realpath(shutil.which(CLANG) or CLANG), PRELUDE]
    with contextlib.suppress(OSError):   # no clang: the compiles report it
        files += [[s.st_size, s.st_mtime_ns] for s in map(os.stat, files)]
    pch_fd = _private_dir('pch', cache_fd, create=True)
    try:
        for ms in (False, True):
            argv = [CLANG, *(['-fms-extensions'] if ms else []), *CODEGEN, '-c', '-Xclang', '-emit-pch', PRELUDE, '-o']
            name = hashlib.sha256(json.dumps([files, argv]).encode()).hexdigest()[:16] + '.pch'
            with contextlib.suppress(FileNotFoundError):
                if stat.S_ISREG(os.stat(name, dir_fd=pch_fd, follow_symlinks=False).st_mode):
                    PCH[ms] = os.path.join(cache, 'pch', name)
                    continue
            t0, own = time.time(), tempfile.mkdtemp(prefix='pch-', dir=scratch)
            try:
                _write_at(pch_fd, name, _confined_output(argv + [os.path.join(own, 'prelude.pch')], own))
                PCH[ms] = os.path.join(cache, 'pch', name)
                _log(log, f'PCH {name} {round((time.time() - t0) * 1000)}ms')
            except Exception as ex:
                _log(log, f'PCHFAIL {name} {type(ex).__name__}: {str(ex)[:200]!r}')
            finally:
                _drop_scratch(own, log)
    finally:
        os.close(pch_fd)


def _confined_output(argv, scratch):
    """ARGV (which writes its last argument, in SCRATCH) run by a forked child under _confine -> the bytes it wrote."""
    pid = os.fork()
    if pid == 0:
        code = 1
        with contextlib.suppress(BaseException):
            _confine(scratch, -1)
            run(argv)
            code = 0
        os._exit(code)
    _, status = os.waitpid(pid, 0)
    if status:
        raise Transient('%s ended with wait status %d' % (os.path.basename(argv[0]), status))
    with open(os.open(argv[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC), 'rb') as f:
        return f.read(WORKER_FILE_CAP)


SLEEP_AFTER = 60   # seconds without a request or a compile ahead after which a service sleeps


def _sleep(cache, plugin):
    """An idle service holds 20 MiB for each phone. So it hands its place to the kit's Go helper (frostline-resident
    msl-hold, 1.3 MiB, the same PID), which waits for a request and execs back into `serve ... --woken KEY`. Returns only
    when that cannot be, and why not: whatever goes wrong here, the service goes on awake. Nothing is carried over: a service
    with work left does not sleep."""
    try:
        fr = _load_tool('frostline_resident')
        if fr is None:
            return 'no helper'
        sys.path.append(os.path.dirname(fr.__file__))   # -I: it reads the kit's other tools when it judges the machine's setting
        return fr.park_box_off() or fr.park('msl-hold', {'cache': os.path.abspath(cache)},
                                            [sys.executable, '-B', '-I', os.path.abspath(__file__), 'serve', cache, '--plugin', plugin])
    except Exception as ex:
        return f'{type(ex).__name__}: {str(ex)[:200]}'


def serve(cache, plugin, woken=None, sleeps=True):
    """compile CACHE/req/<key>.json {source, macros} -> CACHE/<key>.metallib (or <key>.err). CACHE is host-owned; only req/
    is guest-writable (flmsl_service.py), so every request is untrusted: it is read once (read_request_bytes), removed from
    req/ before it is parsed, then parsed (parse_request) and compiled in a limited, sandboxed worker (_compile_isolated).
    Every write goes through a pinned descriptor of CACHE with O_NOFOLLOW (_write_at). Each request's compiler scratch is its
    own folder in CACHE/tmp, removed after it.
    Nothing a request does stops the service. WOKEN: the key of the request it was woken for (_sleep)."""
    global PLUGIN
    PLUGIN = plugin
    cache_fd = _private_dir(cache)
    req_fd = _private_dir('req', cache_fd, create=True)
    tmp_fd = _private_dir('tmp', cache_fd, create=True)
    os.close(tmp_fd)
    scratch = os.path.join(cache, 'tmp')
    tempfile.tempdir = os.environ['TMPDIR'] = scratch
    log_fd = os.open('serve.log', os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o644, dir_fd=cache_fd)
    log = os.fdopen(log_fd, 'a', buffering=1)
    _log(log, f'serve pid={os.getpid()}')
    _usage.clear()
    _sweep_scratch(scratch, log)
    prepare_pch(cache, cache_fd, scratch, log)
    source_fd, warm = prewarm_list(cache) if woken is None else (None, [])   # it slept: nothing was left to compile ahead
    if warm:
        _log(log, f'PREWARM {len(warm)} requests')
    wm = _load_watch_module()
    watch = wm.PathWatch([(os.path.join(cache, 'req'), wm.IN_CREATE | wm.IN_MOVED_TO)]) if wm is not None else None
    stuck = {}   # name -> inode of a request that could not be removed: skipped until it changes
    idle_from = time.monotonic()
    try:
        while True:
            if watch is not None:
                watch.drain()
            try:
                jobs = sorted(f for f in os.listdir(req_fd) if REQUEST_NAME.fullmatch(f))
            except OSError:
                jobs = []
            processed = 0
            for f in jobs:
                try:
                    ino = os.stat(f, dir_fd=req_fd, follow_symlinks=False).st_ino
                except OSError:
                    continue
                if stuck.get(f) == ino:
                    continue
                try:
                    claimed = serve_one(cache_fd, req_fd, log, f, scratch)
                except Exception as ex:   # a bug of ours: logged, the request skipped, the service goes on
                    _log(log, f'ERROR {f[:16]} {type(ex).__name__}: {str(ex)[:200]!r}')
                    claimed = _claim(req_fd, f) is not False
                if claimed:
                    processed += 1
                else:
                    stuck[f] = ino
            if woken:   # the helper's mark (mslhold.go) has done its work
                with contextlib.suppress(OSError):
                    os.unlink(os.path.join(scratch, 'wake-' + woken))
                woken = None
            if processed > 0:
                idle_from = time.monotonic()
                continue
            if warm:   # req/ is idle
                prewarm_one(cache_fd, source_fd, log, warm.pop(0), scratch)
                idle_from = time.monotonic()
                continue
            if sleeps and not stuck and time.monotonic() - idle_from >= SLEEP_AFTER:
                _log(log, f'AWAKE stays: {_sleep(cache, plugin)}')
                sleeps = False
            if watch is not None:
                left = idle_from + SLEEP_AFTER - time.monotonic() if sleeps and not stuck else 5.0
                watch.wait(armed_timeout=min(5.0, max(0.05, left)), unarmed_timeout=0.5)
            else:
                time.sleep(0.05)
    finally:
        if watch is not None:
            watch.close()
        log.close()
        os.close(req_fd)
        os.close(cache_fd)
        if source_fd is not None:
            os.close(source_fd)


def main(a):
    if a[:1] == ['compile']:
        src = open(a[1]).read()
        macros = {}
        rest = a[3:]
        keep = None
        while rest:
            x = rest.pop(0)
            if x == '-D':
                kv = rest.pop(0); k, _, v = kv.partition('='); macros[k] = v
            elif x == '--keep':
                keep = rest.pop(0)
        lib, t, ents = compile_msl(src, macros, keep)
        open(a[2], 'wb').write(lib)
        print(json.dumps(dict(bytes=len(lib), ms={k: round(v * 1000) if isinstance(v, float) else v for k, v in t.items()}, entries=ents)))
    elif a[:1] == ['serve'] and len(a) == 4 and a[2] == '--plugin':
        serve(a[1], a[3])   # flmsl_service.start: the kit's verified plugin, never FLMSL_PLUGIN
    elif a[:1] == ['serve'] and len(a) == 6 and a[2] == '--plugin' and a[4] == '--woken' and re.fullmatch('[0-9a-f]{64}', a[5]):
        serve(a[1], a[3], woken=a[5])   # back from _sleep
    elif a[:1] == ['serve'] and len(a) == 6 and a[2] == '--plugin' and a[4] == '--awake':
        print('flmslc: the service stays awake: %s' % a[5], file=sys.stderr, flush=True)
        serve(a[1], a[3], woken='', sleeps=False)
    else:
        sys.exit(__doc__)


if __name__ == '__main__':
    main(sys.argv[1:])
