#!/usr/bin/env python3
"""Frostline shader census (lab 3 v137). License: 0BSD (Frostline).

Finds a whole class of Metal-layer gaps at once instead of one app at a time: every Metal shader the apps on our boxes ship
(metallibs in .app bundles), compile at run time (MSL source strings in their binaries, the layer's flmsl caches and the
pass log's source dumps) goes through the same three steps the layer takes, and the failures are ranked by signature.

  shadercorpus.py inventory --box NAME --root DIR [--root DIR ...] [--out FILE]     (runs ON a box; read-only but for
          ~/.cache/flshc/msl/<sha>.metal, the MSL strings it cut out of binaries)
  shadercorpus.py pack FILE_OF_PATHS                                                (runs ON a box; tar stream to stdout,
          members named <sha256>.<ext>)
  shadercorpus.py ingest STORE                                                      (tar stream on stdin -> STORE/blobs)
  shadercorpus.py pull --config BOXES.json --store-ssh 'ssh census-box' --store STORE   (from a box that reaches all)
  shadercorpus.py run --store STORE --tool SHCENSUS --flmslc FLMSLC.py --helper HELPER.metallib [--jobs N]
          [--indium-src DIR] [--budget-s 1500]                                     (the census box: lavapipe)
  shadercorpus.py report --store STORE [--out CENSUS.md]

Per shader (one Metal function of one library):
  1 compile   MSL source only: flmslc (the layer's runtime compiler) -> metallib
  2 translate Iridium, one function at a time (shcensus translate)
  3 validate  spirv-val --target-env vulkan1.3 (lavapipe's API level; FLSHC_SPIRV_ENV overrides)
  4 pipeline  an Indium pipeline on lavapipe (shcensus pipeline): kernels alone; a vertex function with the census
              fragment and a vertex descriptor of the natural format of each input; a fragment function with the census
              vertex function and one colour attachment per output
A crash in steps 2 or 4 is recorded against the function that was running, and the tool restarts after it.

Results are cached by (shader sha, toolchain receipt): a toolchain change re-runs everything, a new app only its shaders.
"""
import argparse, collections, concurrent.futures as cf, datetime, glob, hashlib, io, json, mmap, os, plistlib, re
import shutil, struct, subprocess, sys, tarfile, tempfile, time

HERE = os.path.dirname(os.path.abspath(__file__))
PRUNE = {'node_modules', '.yarn-cache', '.git', 'runtimes', 'views', 'RuntimeRoot', 'runtime-resources', 'dyld-builder-spike',
         '.cache', 'proc', 'sys', '.npm', '.cargo', '.rustup', 'site-packages', 'DerivedData-index'}
MSL_ENTRY = re.compile(rb'\b(vertex|fragment|kernel)\s+[A-Za-z_][\w:<>, ]*\s+[A-Za-z_]\w*\s*\(')


def now():
    return datetime.datetime.now(datetime.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def sha256_file(p):
    h = hashlib.sha256()
    with open(p, 'rb') as f:
        for b in iter(lambda: f.read(1 << 20), b''):
            h.update(b)
    return h.hexdigest()


# ------------------------------------------------------------------------------------------------------------- inventory
def bundle_id(app):
    try:
        with open(os.path.join(app, 'Info.plist'), 'rb') as f:
            return plistlib.load(f).get('CFBundleIdentifier') or os.path.basename(app)
    except Exception:
        return os.path.basename(app)


# Control bytes other than tab and the line breaks: no source text holds one.
NOT_SOURCE = re.compile(rb'[\x00-\x08\x0e-\x1f]')


def source_around(data, i):
    """(start, end) of the text around data[i] in a binary: bounded by NULs and by any other byte source cannot hold,
    since a program kept with its length has no NUL and the next blob follows at once (LOVE's SPIR-V)."""
    start = data.rfind(b'\0', 0, i) + 1
    for m in NOT_SOURCE.finditer(data, start, i):
        start = m.end()
    m = NOT_SOURCE.search(data, i)
    return start, m.start() if m else len(data)


def msl_strings(path, cache_dir, limit=64 << 20):
    """MSL programs stored as text in a Mach-O (MapLibre, Rive, ...): each run of source text around a
    `metal_stdlib` include. Only strings with an entry point are kept; fragments MapLibre composes at run time are not
    programs on their own (the run-time caches below carry the composed ones)."""
    out = []
    try:
        sz = os.path.getsize(path)
        if sz < 4096 or sz > 400 << 20:
            return out
        with open(path, 'rb') as f:
            if f.read(4) not in (b'\xcf\xfa\xed\xfe', b'\xca\xfe\xba\xbe', b'\xbe\xba\xfe\xca'):
                return out
            mm = mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ)
        try:
            pos = 0
            seen = set()
            while True:
                i = mm.find(b'metal_stdlib', pos)
                if i < 0:
                    break
                s, e = source_around(mm, i)
                pos = e + 1
                if e - s > limit or (s, e) in seen:
                    continue
                seen.add((s, e))
                text = mm[s:e]
                if not MSL_ENTRY.search(text):
                    continue
                h = hashlib.sha256(text).hexdigest()
                os.makedirs(cache_dir, exist_ok=True)
                dst = os.path.join(cache_dir, h + '.metal')
                if not os.path.exists(dst):
                    with open(dst, 'wb') as o:
                        o.write(text)
                out.append((h, dst, len(text)))
        finally:
            mm.close()
    except (OSError, ValueError):
        pass
    return out


def scan_app(app, box, items, cache_dir):
    bid = bundle_id(app)
    for dp, dns, fns in os.walk(app):
        dns[:] = [d for d in dns if d not in PRUNE]
        for fn in fns:
            p = os.path.join(dp, fn)
            if os.path.islink(p):
                continue
            if fn.startswith('._'):   # macOS AppleDouble metadata, not a file of the app
                continue
            if fn.endswith('.metallib'):
                try:
                    items.append(dict(kind='metallib', origin='bundle', sha=sha256_file(p), size=os.path.getsize(p), path=p,
                                      app=bid, box=box))
                except OSError:
                    pass
            elif '.' not in fn or fn.endswith('.dylib'):
                for h, dst, n in msl_strings(p, cache_dir):
                    items.append(dict(kind='msl', origin='binary-string', sha=h, size=n, path=dst, app=bid, box=box,
                                      binary=os.path.relpath(p, app)))


def cmd_inventory(a):
    cache_dir = os.path.expanduser('~/.cache/flshc/msl')
    items, apps, t0 = [], set(), time.time()
    for root in a.root:
        root = os.path.expanduser(root)
        for dp, dns, fns in os.walk(root):
            if time.time() - t0 > a.budget_s:
                print(f'inventory: budget {a.budget_s}s reached in {dp}', file=sys.stderr)
                break
            base = os.path.basename(dp)
            if base.endswith('.app'):
                real = os.path.realpath(dp)
                if real not in apps:
                    apps.add(real)
                    scan_app(dp, a.box, items, cache_dir)
                dns[:] = []
                continue
            dns[:] = [d for d in dns if d not in PRUNE and not d.startswith('.revoked-')]
            # run-time shaders: the layer's flmsl caches (compiled libraries; sources only beside errors) and the
            # pass log's source dumps (<log>.src-<hash>.metal)
            # (#1514: the cache is $FROSTLINE_STATE/flmsl/<receipt>; tmp/flmsl-* are the old, guest-writable caches)
            if base.startswith('flmsl-') or (os.path.basename(os.path.dirname(dp)) == 'flmsl' and re.fullmatch(r'[0-9a-f]{12}', base)):
                for fn in fns:
                    p = os.path.join(dp, fn)
                    kind = 'metallib' if fn.endswith('.metallib') else 'msl' if fn.endswith('.metal') else None
                    if kind:
                        it = dict(kind=kind, origin='runtime-cache', sha=sha256_file(p), size=os.path.getsize(p),
                                  path=p, app='runtime:' + a.box, box=a.box)
                        # lab 3 v138: the macros the app passed (MTLCompileOptions.preprocessorMacros); without them a
                        # source such as llama.cpp's (#if GGML_METAL_EMBED_LIBRARY) fails here on a branch the app never took
                        mp = p[:-len('.metal')] + '.macros.json' if kind == 'msl' else None
                        if mp and os.path.exists(mp):
                            try:
                                it['macros'] = json.load(open(mp))
                            except ValueError:
                                pass
                        items.append(it)
            for fn in fns:
                if '.src-' in fn and fn.endswith('.metal'):
                    p = os.path.join(dp, fn)
                    items.append(dict(kind='msl', origin='passlog-src', sha=sha256_file(p), size=os.path.getsize(p), path=p,
                                      app='runtime:' + a.box, box=a.box))
                elif 'passlog' in fn and fn.endswith('.txt'):
                    p = os.path.join(dp, fn)
                    items.append(dict(kind='passlog', origin='passlog', sha=sha256_file(p), size=os.path.getsize(p), path=p,
                                      app='runtime:' + a.box, box=a.box))
    out = open(a.out, 'w') if a.out else sys.stdout
    for it in items:
        out.write(json.dumps(it) + '\n')
    print(f'inventory: box={a.box} apps={len(apps)} items={len(items)} s={time.time() - t0:.0f}', file=sys.stderr)


EXT = {'metallib': '.metallib', 'msl': '.metal', 'passlog': '.passlog.txt'}


def cmd_pack(a):
    want = [json.loads(l) for l in open(a.list)]
    with tarfile.open(fileobj=sys.stdout.buffer, mode='w|') as tf:
        for it in want:
            try:
                tf.add(it['path'], arcname=it['sha'] + EXT[it['kind']], recursive=False)
            except OSError as e:
                print(f'pack: skip {it["path"]}: {e}', file=sys.stderr)


def cmd_ingest(a):
    blobs = os.path.join(a.store, 'blobs')
    os.makedirs(blobs, exist_ok=True)
    n = 0
    with tarfile.open(fileobj=sys.stdin.buffer, mode='r|') as tf:
        for m in tf:
            if not m.isfile() or not re.fullmatch(r'[0-9a-f]{64}\.(metallib|metal|passlog\.txt)', m.name):
                continue
            data = tf.extractfile(m).read()
            if hashlib.sha256(data).hexdigest() != m.name.split('.')[0]:
                print(f'ingest: sha mismatch {m.name}', file=sys.stderr)
                continue
            with open(os.path.join(blobs, m.name), 'wb') as o:
                o.write(data)
            n += 1
    print(f'ingest: {n} blobs', file=sys.stderr)


def cmd_pull(a):
    """From a box that reaches every corpus box: run the inventory there, copy blobs the store lacks, upload the
    inventory. BOXES.json: [{"name": ..., "ssh": ["ssh", "host"], "roots": [...], "local": false}]"""
    cfg = json.load(open(a.config))
    me = open(os.path.abspath(__file__), 'rb').read()
    store_ssh = a.store_ssh.split() if a.store_ssh else None

    def on_store(cmd, data=None):
        argv = (store_ssh + [cmd]) if store_ssh else ['bash', '-c', cmd]
        return subprocess.run(argv, input=data, capture_output=True, timeout=1800)

    on_store(f'mkdir -p {a.store}/blobs ~/.cache/flshc && cat > ~/.cache/flshc/shadercorpus.py', me)
    have = set(os.path.basename(x).split('.')[0] for x in on_store(f'ls {a.store}/blobs').stdout.decode().split())
    for box in cfg:
        t0 = time.time()
        ssh = box['ssh']
        run = (lambda cmd, data=None: subprocess.run(ssh + [cmd], input=data, capture_output=True, timeout=1800))
        if box.get('same_as_store'):
            run = (lambda cmd, data=None: on_store(cmd, data))
        r = run('mkdir -p ~/.cache/flshc && cat > ~/.cache/flshc/shadercorpus.py', me)
        if r.returncode:
            print(f'pull: {box["name"]}: cannot reach ({r.stderr.decode()[-200:]})', file=sys.stderr)
            continue
        roots = ' '.join(f'--root {r_}' for r_ in box['roots'])
        r = run(f'nice -n 19 ionice -c3 python3 ~/.cache/flshc/shadercorpus.py inventory --box {box["name"]} {roots} '
                f'--budget-s {box.get("budget_s", 600)}')
        inv = r.stdout
        items = [json.loads(l) for l in inv.decode().splitlines() if l.strip()]
        missing, seen = [], set()
        for it in items:
            if it['sha'] not in have and it['sha'] not in seen:
                seen.add(it['sha'])
                missing.append(it)
        if missing:
            run('cat > ~/.cache/flshc/want.jsonl', ''.join(json.dumps(i) + '\n' for i in missing).encode())
            argv_pack = ssh + ['python3 ~/.cache/flshc/shadercorpus.py pack ~/.cache/flshc/want.jsonl'] if not box.get('same_as_store') \
                else store_ssh + ['python3 ~/.cache/flshc/shadercorpus.py pack ~/.cache/flshc/want.jsonl']
            p1 = subprocess.Popen(argv_pack, stdout=subprocess.PIPE)
            p2 = subprocess.run(store_ssh + [f'python3 ~/.cache/flshc/shadercorpus.py ingest {a.store}'], stdin=p1.stdout,
                                capture_output=True, timeout=3600)
            p1.wait()
            have |= seen
        on_store(f'cat > {a.store}/inventory-{box["name"]}.jsonl', inv)
        print(f'pull: {box["name"]}: {len(items)} items, {len(missing)} new blobs, {time.time() - t0:.0f}s '
              f'({r.stderr.decode().strip().splitlines()[-1:]})', file=sys.stderr)


# ------------------------------------------------------------------------------------------------------- SPIR-V reflect
def spv_interface(path):
    """Location-decorated Input/Output variables of the entry point: {('in'|'out', loc): (base 'f'|'i'|'u', n)} and
    whether FragDepth is written."""
    w = open(path, 'rb').read()
    if len(w) < 20:
        return {}, False
    words = struct.unpack('<%dI' % (len(w) // 4), w[:len(w) // 4 * 4])
    i = 5
    loc, builtin, types, ptrs, vars_ = {}, {}, {}, {}, []
    while i < len(words):
        op, n = words[i] & 0xffff, words[i] >> 16
        if n == 0:
            break
        a = words[i + 1:i + n]
        if op == 71 and len(a) >= 3 and a[1] == 30:
            loc[a[0]] = a[2]
        elif op == 71 and len(a) >= 3 and a[1] == 11:
            builtin[a[0]] = a[2]
        elif op == 22:
            types[a[0]] = ('f', 1)
        elif op == 21:
            types[a[0]] = ('i' if a[2] else 'u', 1)
        elif op == 20:
            types[a[0]] = ('u', 1)
        elif op == 23 and a[1] in types:
            types[a[0]] = (types[a[1]][0], a[2])
        elif op == 32:
            ptrs[a[0]] = (a[1], a[2])
        elif op == 59:
            vars_.append((a[1], a[0], a[2]))
        i += n
    res, depth = {}, False
    for vid, ptype, sc in vars_:
        if sc not in (1, 3):
            continue
        if vid in builtin:
            depth |= sc == 3 and builtin[vid] == 22
            continue
        if vid in loc and ptype in ptrs and ptrs[ptype][1] in types:
            res[('in' if sc == 1 else 'out', loc[vid])] = types[ptrs[ptype][1]]
    return res, depth


VFMT = {('f', 1): 'Float', ('f', 2): 'Float2', ('f', 3): 'Float3', ('f', 4): 'Float4', ('i', 1): 'Int', ('i', 2): 'Int2',
        ('i', 3): 'Int3', ('i', 4): 'Int4', ('u', 1): 'UInt', ('u', 2): 'UInt2', ('u', 3): 'UInt3', ('u', 4): 'UInt4'}
PFMT = {'f': 'RGBA8Unorm', 'i': 'RGBA32Sint', 'u': 'RGBA32Uint'}


# ------------------------------------------------------------------------------------------------------- signatures
def signature(stage, msg):
    m = msg or ''
    m = re.sub(r'/[\w./+-]+', '<path>', m)
    m = re.sub(r'\b\w+: parameter \w+ ', 'FN: parameter _ ', m)          # flmslc: '<kernel>: parameter <name> has no ...'
    m = re.sub(r'\b(llvm\.[a-z_]+(?:\.[a-z_]+)*?)\.(?:[pvi]\d+[\w.]*|f\d+[\w.]*)\b', r'\1.*', m)   # llvm.umin.i8 -> llvm.umin.*
    m = re.sub(r'\b(air\.[a-z_.]+?)\.(?:[uisf]\.)?(?:[iuf]\d+|v\d+[a-z]\d+)\b', r'\1.*', m)
    if stage != 'compile':   # a compile error's quoted name is the class (a missing prelude function or header)
        m = re.sub(r"'[^']*'", "'_'", m)
    else:
        m = re.sub(r"'([^']{0,60})[^']*'", r"'\1'", m)
    m = re.sub(r'%[\w.]+', '%_', m)
    m = re.sub(r'0x[0-9a-fA-F]+', 'N', m)
    m = re.sub(r'\b\d+\b', 'N', m)
    m = re.sub(r'\b(__flmsl_|_Z)\w+', 'FN', m)
    m = re.sub(r'\s+', ' ', m).strip()
    return f'{stage}: {m[:180]}'


def compile_error(err):
    """flmslc's failure as '<exception class>: <first clang error line or the message>' (the traceback is noise)"""
    lines = err.splitlines()
    exc = ''
    for i in range(len(lines) - 1, -1, -1):
        m = re.match(r'^(?:\w+\.)*(\w*(?:Error|Exception|Memory)): ?(.*)', lines[i])
        if m:
            exc = m.group(1)
            msg = m.group(2)
            rest = lines[i + 1:]
            break
    else:
        msg, rest = (lines[-1] if lines else ''), []
    clang = [l for l in lines if re.search(r'(^|: )(fatal )?error: ', l) and not l.startswith('Traceback')]
    if clang:
        msg = re.sub(r'^.*?((fatal )?error: )', r'\1', clang[0])
    elif not msg and rest:
        msg = rest[0]
    if exc == 'UnsupportedThreadgroupMemory':
        msg = re.sub(r'\(.*', '', msg)
    return f'{exc or "error"}: {msg.strip()}'[:400]


def first_error(text):
    for l in text.splitlines():
        if 'error' in l.lower():
            return l.strip()
    lines = [l for l in text.splitlines() if l.strip()]
    return lines[0].strip() if lines else ''


# ------------------------------------------------------------------------------------------------------- run
def run_tool(argv, timeout, env):
    try:
        p = subprocess.run(argv, capture_output=True, text=True, timeout=timeout, env=env)
        return p.returncode, p.stdout, p.stderr
    except subprocess.TimeoutExpired as e:
        return 'timeout', (e.stdout or b'').decode(errors='replace') if isinstance(e.stdout, bytes) else (e.stdout or ''), ''


def census_metallib(lib, tool, helper, env, work, timeout=120):
    """-> list of per-function results"""
    out = {}
    order = []
    spvdir = os.path.join(work, 'spv')
    os.makedirs(spvdir, exist_ok=True)
    start = 1
    for _attempt in range(64):
        rc, so, se = run_tool([tool, 'translate', lib, spvdir, '--from', str(start)], timeout, env)
        cur = None
        for l in so.splitlines():
            p = l.split(' ', 3)
            if p[0] == 'BEGIN':
                cur = int(p[1])
                order.append(cur)
                out[cur] = dict(k=cur, type=p[2], name=p[3] if len(p) > 3 else '', args=[])
            elif p[0] == 'SKIP':
                out[int(p[1])]['stage'] = 'skip'
                cur = None
            elif p[0] == 'OK':
                out[int(p[1])]['stage'] = 'translated'
                cur = None
            elif p[0] == 'FAIL':
                out[int(p[1])].update(stage='fail', step='translate', error=l.split(' ', 2)[2] if len(l.split(' ', 2)) > 2 else '')
                cur = None
            elif p[0] == 'ARG':
                q = l.split(' ', 4)
                out[int(q[1])]['args'].append([q[2], q[4] if len(q) > 4 else ''])
            elif p[0] == 'FATAL':
                return [dict(k=0, type='library', name='', stage='fail', step='load', error=l[6:])]
        if cur is not None:  # crashed or timed out inside function cur
            out[cur].update(stage='fail', step='translate',
                            error=f'crash ({rc if rc != "timeout" else "timeout"}) ' + first_error(se)[:200])
            start = cur + 1
            continue
        if rc not in (0,) and not out:
            return [dict(k=0, type='library', name='', stage='fail', step='load', error=f'rc={rc} ' + first_error(se)[:300])]
        break
    # validate + reflect
    spec = []
    for k in order:
        r = out[k]
        if r.get('stage') != 'translated':
            continue
        spv = os.path.join(spvdir, f'{k}.spv')
        v = subprocess.run(['spirv-val', '--target-env', os.environ.get('FLSHC_SPIRV_ENV', 'vulkan1.3'), spv], capture_output=True, text=True)
        if v.returncode:
            r.update(stage='fail', step='spirv-val', error=first_error(v.stderr or v.stdout)[:400])
            continue
        r['stage'] = 'validated'
        iface, depth = spv_interface(spv)
        r['inputs'] = sorted(f'{l}:{b}{n}' for (d, l), (b, n) in iface.items() if d == 'in')
        attrs = ','.join(f'{l}:{VFMT.get((b, n), "Float4")}' for (d, l), (b, n) in sorted(iface.items()) if d == 'in')
        outs = ','.join(f'{l}:{PFMT[b]}' for (d, l), (b, n) in sorted(iface.items()) if d == 'out')
        if r['type'] in ('vertex', 'fragment', 'kernel'):
            spec.append(f'{k} {r["type"]} {r["name"]} | {attrs} | {outs} | {1 if depth else 0}')
    if spec:
        sp = os.path.join(work, 'spec')
        open(sp, 'w').write('\n'.join(spec) + '\n')
        start = 1
        for _attempt in range(64):
            rc, so, se = run_tool([tool, 'pipeline', lib, helper, sp, '--from', str(start)], timeout, env)
            cur = None
            for l in so.splitlines():
                p = l.split(' ', 2)
                if p[0] == 'PBEGIN':
                    cur = int(p[1])
                elif p[0] == 'POK':
                    out[int(p[1])]['stage'] = 'ok'
                    cur = None
                elif p[0] == 'PFAIL':
                    out[int(p[1])].update(stage='fail', step='pipeline', error=p[2] if len(p) > 2 else '')
                    cur = None
            if cur is not None:
                out[cur].update(stage='fail', step='pipeline', error=f'crash ({rc}) ' + first_error(se)[:200])
                start = cur + 1
                continue
            if rc != 0 and not any(out[k].get('stage') == 'ok' for k in order):
                for k in order:
                    if out[k].get('stage') == 'validated':
                        out[k].update(stage='fail', step='pipeline', error=f'rc={rc} ' + first_error(se)[:300])
            break
    return [out[k] for k in order]


def census_one(job):
    sha, kind, path, cfg, macros = job
    t0 = time.time()
    res = dict(sha=sha, kind=kind)
    with tempfile.TemporaryDirectory(prefix='flshc-') as work:
        lib = path
        if kind == 'msl':
            src = open(path, 'rb').read().decode('utf-8', 'replace')
            if not MSL_ENTRY.search(src.encode()):
                res.update(compile='not-a-program', functions=[], s=0)
                return res
            env = dict(os.environ, FLMSL_PLUGIN=cfg['plugin'])
            lib = os.path.join(work, 'src.metallib')
            defines = [x for k, v in sorted((macros or {}).items()) for x in ('-D', f'{k}={v}')]
            p = subprocess.run([sys.executable, '-B', cfg['flmslc'], 'compile', path, lib] + defines, capture_output=True, text=True,
                               env=env, timeout=300)
            if p.returncode or not os.path.exists(lib):
                res.update(compile='fail', error=compile_error(p.stderr or p.stdout), functions=[], s=round(time.time() - t0, 2))
                return res
            res['compile'] = 'ok'
        res['functions'] = census_metallib(lib, cfg['tool'], cfg['helper'], cfg['env'], work)
    res['s'] = round(time.time() - t0, 2)
    return res


def receipt(cfg):
    h = hashlib.sha256()
    # lab 3 v138: the whole flmslc folder (metal_prelude.h, gen_prelude.py, ...): a prelude change re-runs every source
    msl = os.path.dirname(cfg['flmslc'])
    prelude = sorted(os.path.join(msl, f) for f in os.listdir(msl) if f.endswith(('.py', '.h', '.json', '.cpp')))
    for p in (cfg['tool'], cfg['helper'], cfg['flmslc'], cfg['plugin'], os.path.abspath(__file__)) + tuple(cfg.get('libs', ())) + tuple(prelude):
        if p and os.path.exists(p):
            h.update(open(p, 'rb').read())
    return h.hexdigest()[:12]


def load_inventory(store):
    inv = collections.defaultdict(list)
    for f in sorted(glob.glob(os.path.join(store, 'inventory-*.jsonl'))):
        for l in open(f):
            if l.strip():
                it = json.loads(l)
                inv[it['sha']].append(it)
    return inv


def cmd_run(a):
    t0 = time.time()
    tool = os.path.abspath(a.tool)
    libdir = os.path.dirname(os.path.realpath(a.lib_dir)) if a.lib_dir else None
    cfg = dict(tool=tool, helper=os.path.abspath(a.helper), flmslc=os.path.abspath(a.flmslc), plugin=os.path.abspath(a.plugin),
               libs=[os.path.join(a.lib_dir, x) for x in ('libindium.so', 'libiridium.so')] if a.lib_dir else [])
    cfg['env'] = dict(os.environ, VK_ICD_FILENAMES=a.icd, OS_ACTIVITY_MODE='disable')
    rc_ = receipt(cfg)
    inv = load_inventory(a.store)
    cache_dir = os.path.join(a.store, 'results', rc_)
    os.makedirs(cache_dir, exist_ok=True)
    jobs = []
    for sha, its in inv.items():
        kind = its[0]['kind']
        if kind == 'passlog':
            continue
        blob = os.path.join(a.store, 'blobs', sha + EXT[kind])
        if not os.path.exists(blob) or os.path.exists(os.path.join(cache_dir, sha + '.json')):
            continue
        macros = next((it['macros'] for it in its if it.get('macros')), None)
        jobs.append((sha, kind, blob, cfg, macros))
    jobs.sort(key=lambda j: -os.path.getsize(j[2]))  # big libraries first
    done = skipped = 0
    with cf.ProcessPoolExecutor(a.jobs) as ex:
        futs = {ex.submit(census_one, j): j for j in jobs}
        for f in cf.as_completed(futs):
            j = futs[f]
            try:
                r = f.result()
            except Exception as e:
                r = dict(sha=j[0], kind=j[1], functions=[], compile='fail', error=f'census error: {e}'[:400])
            json.dump(r, open(os.path.join(cache_dir, j[0] + '.json'), 'w'))
            done += 1
            if time.time() - t0 > a.budget_s:
                skipped = len(jobs) - done
                print(f'run: budget {a.budget_s}s reached; {skipped} left for the next run', file=sys.stderr)
                ex.shutdown(wait=False, cancel_futures=True)
                break
    meta = dict(receipt=rc_, utc=now(), wall_s=round(time.time() - t0), new=done, left=skipped, jobs=a.jobs,
                indium_src=a.indium_src, toolchain=dict(tool=cfg['tool'], flmslc=cfg['flmslc']))
    json.dump(meta, open(os.path.join(a.store, 'last-run.json'), 'w'), indent=1)
    # lab 3 v138: every run in order, so `diff` can compare a night with the one before
    with open(os.path.join(a.store, 'runs.jsonl'), 'a') as f:
        f.write(json.dumps(meta, sort_keys=True) + '\n')
    print(f'RUN DONE receipt={rc_} new={done} left={skipped} wall_s={meta["wall_s"]}')


# ------------------------------------------------------------------------------------------------------- coverage
def enum_values(src, name):
    m = re.search(r'enum class ' + name + r'\b[^{]*\{(.*?)\};', src, re.S)
    vals = []
    if m:
        for n, v in re.findall(r'^\s*(\w+)\s*=\s*(\d+)', m.group(1), re.M):
            vals.append((n, int(v)))
    return vals


def coverage(indium_src):
    """What Metal defines (Indium's public enums mirror MTLPixelFormat / MTLVertexFormat / MTLTextureType value for
    value) vs what Indium maps to Vulkan, and which AIR texture types Iridium translates."""
    if not indium_src or not os.path.isdir(indium_src):
        return None
    types = open(os.path.join(indium_src, 'include/indium/types.hpp')).read()
    priv = open(os.path.join(indium_src, 'private-include/indium/types.private.hpp')).read()
    cov = {}
    for enum, fn_hint in (('PixelFormat', 'VK_FORMAT_'), ('VertexFormat', 'VK_FORMAT_')):
        vals = enum_values(types, enum)
        mapped = set()
        for n, vk in re.findall(r'case ' + enum + r'::(\w+):\s*return\s+(VK_FORMAT_\w+)', priv):
            if vk != 'VK_FORMAT_UNDEFINED':
                mapped.add(n)
        cov[enum] = [(n, v, n in mapped) for n, v in vals if n != 'Invalid']
    tex = enum_values(types, 'TextureType')
    tsrc = ''
    for f in glob.glob(os.path.join(indium_src, 'src/indium/*.cpp')) + [os.path.join(indium_src, 'private-include/indium/types.private.hpp')]:
        tsrc += open(f).read()
    cov['TextureType'] = [(n, v, bool(re.search(r'case TextureType::' + n + r'\b', tsrc))) for n, v in tex]
    air = open(os.path.join(indium_src, 'src/iridium/air.cpp')).read()
    kinds = sorted(set(re.findall(r'"((?:texture|depth)[a-z0-9_]*)', air)))
    cov['IridiumTextureNames'] = kinds
    return cov


METAL_TEXTURE_NAMES = ['texture1d', 'texture1d_array', 'texture2d', 'texture2d_array', 'texture2d_ms', 'texture2d_ms_array',
                       'texture3d', 'texturecube', 'texturecube_array', 'texture_buffer', 'depth2d', 'depth2d_array',
                       'depth2d_ms', 'depth2d_ms_array', 'depthcube', 'depthcube_array']


# ------------------------------------------------------------------------------------------------------- report
def cmd_report(a):
    meta = json.load(open(os.path.join(a.store, 'last-run.json')))
    cache_dir = os.path.join(a.store, 'results', meta['receipt'])
    inv = load_inventory(a.store)
    results = {}
    for f in glob.glob(os.path.join(cache_dir, '*.json')):
        r = json.load(open(f))
        results[r['sha']] = r
    sigs = collections.defaultdict(lambda: dict(shaders=set(), apps=set(), libs=set(), example=None))
    tot = collections.Counter()
    tex_used = collections.defaultdict(set)
    vin_used = collections.defaultdict(set)
    app_stats = collections.defaultdict(collections.Counter)
    for sha, its in inv.items():
        if its[0]['kind'] == 'passlog':
            continue
        r = results.get(sha)
        apps = sorted(set(i['app'] for i in its))
        if r is None:
            tot['not-run'] += 1
            continue
        if r.get('compile') == 'not-a-program':
            tot['msl-fragment'] += 1
            continue
        if r.get('compile') == 'fail':
            s = signature('compile', r.get('error', ''))
            sigs[s]['shaders'].add(sha + ':src')
            sigs[s]['apps'].update(apps)
            sigs[s]['libs'].add(sha)
            sigs[s]['example'] = sigs[s]['example'] or (its[0]['path'], r.get('error', ''))
            tot['fn-fail'] += 1
            for ap in apps:
                app_stats[ap]['fail'] += 1
            continue
        for fn in r.get('functions', []):
            key = f'{sha}:{fn.get("name")}'
            for kind_, tn in fn.get('args', []):
                if kind_ == 'texture':
                    base = re.match(r'(\w+)', tn)
                    if base:
                        for ap in apps:
                            tex_used[base.group(1)].add(ap)
            for inp in fn.get('inputs', []) if fn.get('type') == 'vertex' else []:
                for ap in apps:
                    vin_used[inp.split(':', 1)[1]].add(ap)
            st = fn.get('stage')
            if st == 'skip':
                tot['fn-skip'] += 1
                continue
            if st == 'ok':
                tot['fn-ok'] += 1
                for ap in apps:
                    app_stats[ap]['ok'] += 1
                continue
            tot['fn-fail'] += 1
            for ap in apps:
                app_stats[ap]['fail'] += 1
            s = signature(fn.get('step', '?'), fn.get('error', ''))
            sigs[s]['shaders'].add(key)
            sigs[s]['apps'].update(apps)
            sigs[s]['libs'].add(sha)
            sigs[s]['example'] = sigs[s]['example'] or (f'{its[0]["path"]} :: {fn.get("name")}', fn.get('error', ''))
    # run-time formats from pass logs
    vfmt_rt, pfmt_rt = collections.defaultdict(set), collections.defaultdict(set)
    for sha, its in inv.items():
        if its[0]['kind'] != 'passlog':
            continue
        p = os.path.join(a.store, 'blobs', sha + EXT['passlog'])
        if not os.path.exists(p):
            continue
        t = open(p, errors='replace').read()
        for v in set(re.findall(r'\ba\d+:fmt(\d+)@', t)):
            vfmt_rt[int(v)].add(its[0]['app'])
        for v in set(re.findall(r'\bt\d+=0x[0-9a-f]+:f(\d+):', t)):
            pfmt_rt[int(v)].add(its[0]['app'])
    ranked = sorted(sigs.items(), key=lambda kv: (-len(kv[1]['apps']), -len(kv[1]['shaders'])))
    L = []
    L.append(f'# Shader census ({meta["utc"]})\n')
    L.append(f'Toolchain receipt `{meta["receipt"]}` (shcensus + Indium/Iridium host build + flmslc + helper). Run: {meta["wall_s"]} s '
             f'wall for {meta["new"]} new libraries/sources, {meta["jobs"]} jobs, {meta["left"]} left for the next run. '
             f'Steps per function: flmslc (MSL sources) -> Iridium -> spirv-val (vulkan1.3) -> Indium pipeline on lavapipe.\n')
    boxes = collections.Counter(i['box'] for its in inv.values() for i in its)
    apps_all = set(i['app'] for its in inv.values() for i in its if not i['app'].startswith('runtime:'))
    kinds = collections.Counter((its[0]['kind'], its[0]['origin']) for its in inv.values())
    L.append(f'Corpus: {len(inv)} unique items from {len(apps_all)} apps on {len(boxes)} boxes '
             f'({", ".join(f"{k}: {v}" for k, v in sorted(boxes.items()))}); '
             + ', '.join(f'{k[0]}/{k[1]} {v}' for k, v in sorted(kinds.items())) + '.\n')
    L.append(f'Functions: **{tot["fn-ok"]} pass all steps, {tot["fn-fail"]} fail**, {tot["fn-skip"]} skipped (not vertex/fragment/kernel: '
             f'visible/stitchable/CoreImage), {tot["msl-fragment"]} MSL strings that are not whole programs, {tot["not-run"]} not run yet.\n')
    L.append('## Failure signatures, ranked by apps then shaders\n')
    L.append('| # | signature | apps | shaders | libraries | example |')
    L.append('|---|---|---|---|---|---|')
    for i, (s, d) in enumerate(ranked, 1):
        ex = d['example'] or ('', '')
        apps_s = ', '.join(sorted(d['apps'])[:6]) + (f' +{len(d["apps"]) - 6}' if len(d['apps']) > 6 else '')
        L.append(f'| {i} | `{s.replace("|", "/")}` | {len(d["apps"])}: {apps_s} | {len(d["shaders"])} | {len(d["libs"])} | '
                 f'`{os.path.basename(str(ex[0]))[:90]}` |')
    L.append('\n## Apps with failing shaders\n')
    L.append('| app | functions ok | functions failing |')
    L.append('|---|---|---|')
    for ap, c in sorted(app_stats.items(), key=lambda kv: (-kv[1]['fail'], kv[0])):
        if c['fail']:
            L.append(f'| {ap} | {c["ok"]} | {c["fail"]} |')
    cov = coverage(a.indium_src)
    if cov:
        L.append('\n## Coverage: what Metal defines vs what Indium/Iridium implement\n')
        L.append('Defined = Indium\'s public enums, which mirror the Metal enums value for value. Implemented = Indium maps the '
                 'value to a Vulkan format / view type. Used = seen in the corpus: texture types from shader arguments '
                 '(static), vertex and pixel formats from pass-log lines (run time, only runs with the pass log on).\n')
        for enum, used in (('VertexFormat', vfmt_rt), ('PixelFormat', pfmt_rt), ('TextureType', None)):
            rows = cov[enum]
            miss = [r for r in rows if not r[2]]
            L.append(f'### {enum}: {len(rows) - len(miss)} of {len(rows)} implemented\n')
            L.append('| value | name | implemented | used by |')
            L.append('|---|---|---|---|')
            for n, v, ok in rows:
                u = sorted(used.get(v, ())) if used is not None else []
                if ok and not u:
                    continue
                L.append(f'| {v} | {n} | {"yes" if ok else "**no**"} | {", ".join(u[:5]) if u else ""} |')
            L.append(f'\n({len(rows) - len(miss)} implemented and unused rows not listed.)\n')
        L.append('### Shader texture types (AIR argument types)\n')
        L.append('| type | Iridium names it | used by (apps) |')
        L.append('|---|---|---|')
        names = set(cov['IridiumTextureNames'])
        for t in METAL_TEXTURE_NAMES:
            u = sorted(tex_used.get(t, ()))
            L.append(f'| {t} | {"yes" if t in names else "**no**"} | {len(u)}: {", ".join(u[:5])} |')
        other = sorted(set(tex_used) - set(METAL_TEXTURE_NAMES))
        if other:
            L.append(f'\nOther argument type names seen: {", ".join(other)}\n')
        L.append('\n### Vertex stage inputs (shader-side types after Iridium)\n')
        L.append('| type | apps |')
        L.append('|---|---|')
        for t, u in sorted(vin_used.items(), key=lambda kv: -len(kv[1])):
            L.append(f'| {t} | {len(u)} |')
    text = '\n'.join(L) + '\n'
    if a.out:
        open(a.out, 'w').write(text)
    else:
        sys.stdout.write(text)
    json.dump(dict(meta=meta, totals=tot, signatures=[dict(sig=s, apps=sorted(d['apps']), shaders=len(d['shaders']),
                                                         libs=len(d['libs'])) for s, d in ranked]),
              open(os.path.join(a.store, 'report.json'), 'w'), indent=1)
    print(f'REPORT pass={tot["fn-ok"]} fail={tot["fn-fail"]} signatures={len(ranked)}', file=sys.stderr)


def function_states(store, receipt, inv):
    """(sha, function) -> (ok?, signature, apps) for one receipt's results"""
    out = {}
    for f in glob.glob(os.path.join(store, 'results', receipt, '*.json')):
        r = json.load(open(f))
        apps = sorted({it.get('app', '?') for it in inv.get(r['sha'], [])})
        if r.get('compile') == 'fail':
            out[(r['sha'], '<compile>')] = (False, signature('compile', r.get('error') or ''), apps)
            continue
        for fn in r.get('functions', []):
            if fn.get('stage') in ('ok', 'fail'):
                ok = fn['stage'] == 'ok'
                out[(r['sha'], fn.get('name'))] = (ok, '' if ok else signature(fn.get('step') or '', fn.get('error') or ''), apps)
    return out


def cmd_diff(a):
    """lab 3 v138: what changed between two census runs (default: the last run against the run before it with another
    receipt): one first line for the nightly report, then the functions recovered and broken, by app and signature"""
    runs = [json.loads(l) for l in open(os.path.join(a.store, 'runs.jsonl'))] if os.path.exists(os.path.join(a.store, 'runs.jsonl')) else []
    to = a.to or (runs[-1]['receipt'] if runs else None)
    frm = a.frm or next((r['receipt'] for r in reversed(runs) if r['receipt'] != to), None)
    if not to or not frm:
        print('CENSUS DIFF none: fewer than two runs with different receipts'); return
    inv = load_inventory(a.store)
    A, B = function_states(a.store, frm, inv), function_states(a.store, to, inv)
    pa, pb = sum(v[0] for v in A.values()), sum(v[0] for v in B.values())
    fa, fb = sum(not v[0] for v in A.values()), sum(not v[0] for v in B.values())
    rec = [k for k in B if B[k][0] and k in A and not A[k][0]]
    brk = [k for k in B if not B[k][0] and k in A and A[k][0]]
    new = [k for k in B if k not in A]
    when = {r['receipt']: r.get('utc', '?') for r in runs}
    apps_rec = collections.Counter(app for k in rec for app in B[k][2])
    apps_brk = collections.Counter(app for k in brk for app in B[k][2])
    print(f'CENSUS DIFF {frm} ({when.get(frm, "?")}) -> {to} ({when.get(to, "?")}): pass {pa} -> {pb} ({pb - pa:+d}), '
          f'fail {fa} -> {fb} ({fb - fa:+d}); recovered {len(rec)} functions in {len(apps_rec)} apps, broken {len(brk)} '
          f'in {len(apps_brk)} apps, new {len(new)}')
    if apps_rec: print('recovered by app: ' + ', '.join(f'{k} {v}' for k, v in apps_rec.most_common()))
    if apps_brk: print('BROKEN by app: ' + ', '.join(f'{k} {v}' for k, v in apps_brk.most_common()))
    moved = collections.Counter((A[k][1], B[k][1]) for k in B if k in A and not A[k][0] and not B[k][0] and A[k][1] != B[k][1])
    for (x, y), n in moved.most_common(8): print(f'moved {n}: {x[:90]} -> {y[:90]}')
    for k in brk[:20]: print(f'broken: {k[0][:12]} {k[1]}: {B[k][1][:140]}')


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sp = ap.add_subparsers(dest='cmd', required=True)
    p = sp.add_parser('inventory'); p.add_argument('--box', required=True); p.add_argument('--root', action='append', required=True)
    p.add_argument('--out'); p.add_argument('--budget-s', type=int, default=600)
    p = sp.add_parser('pack'); p.add_argument('list')
    p = sp.add_parser('ingest'); p.add_argument('store')
    p = sp.add_parser('pull'); p.add_argument('--config', required=True); p.add_argument('--store', required=True)
    p.add_argument('--store-ssh', default='')
    p = sp.add_parser('run'); p.add_argument('--store', required=True); p.add_argument('--tool', required=True)
    p.add_argument('--helper', required=True); p.add_argument('--flmslc', required=True); p.add_argument('--plugin', required=True)
    p.add_argument('--lib-dir', help='the Indium host build (libindium.so, libiridium.so): part of the receipt')
    p.add_argument('--indium-src'); p.add_argument('--icd', default='/usr/share/vulkan/icd.d/lvp_icd.json')
    p.add_argument('--jobs', type=int, default=max(1, (os.cpu_count() or 2) - 2)); p.add_argument('--budget-s', type=int, default=1500)
    p = sp.add_parser('report'); p.add_argument('--store', required=True); p.add_argument('--out'); p.add_argument('--indium-src')
    p = sp.add_parser('diff'); p.add_argument('--store', required=True); p.add_argument('--from', dest='frm'); p.add_argument('--to')
    a = ap.parse_args()
    dict(inventory=cmd_inventory, pack=cmd_pack, ingest=cmd_ingest, pull=cmd_pull, run=cmd_run, report=cmd_report, diff=cmd_diff)[a.cmd](a)


if __name__ == '__main__':
    main()
