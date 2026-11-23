#!/usr/bin/env python3
"""kit_verify.py verify (canon4.10): what an installed box launches from is what the kit and `frostline setup` made.

Checks, every `frostline up`/`test`: every kit file against stack/KIT-FILES.json (the kit recipe binds that list's
content digest); STATE/machine.json was derived for this kit; the runtime layer's receipt is the one setup recorded and its
inventory is the kit pin; every derived input's receipt is the kit pin (the composed runtime's is this machine's, recorded
by derive). Nothing outside FROSTLINE_HOME, FROSTLINE_STATE and FROSTLINE_CACHE is read.
"""
import hashlib, json, os, sys
from pathlib import Path

HOME = Path(os.environ.get('FROSTLINE_HOME') or Path(__file__).resolve().parents[2])
STATE = Path(os.environ.get('FROSTLINE_STATE') or '/var/lib/frostline')


def sha(p):
    h = hashlib.sha256()
    with open(p, 'rb') as f:
        for b in iter(lambda: f.read(1 << 22), b''):
            h.update(b)
    return h.hexdigest()


# lab 3 0224: a kit file whose stat fingerprint (device, inode, size, mtime_ns, ctime_ns) equals the one recorded when its
# content last matched the pin is not read again. Any write, rename-over, chmod or touch changes ctime (which only the
# kernel sets), so a changed file is always re-hashed. The record lives in the protected state root (0700, this user's),
# as canon's runtime-layer fast mode does for the runtime. MEASURED lab 3: every `up` hashed 1,308 files / 188 MB, 1.8 s
# with a warm page cache and up to ~5 s right after setup's first-touch-order eviction. FROSTLINE_KIT_VERIFY=deep hashes all.
STAT_CACHE = STATE / 'protected' / 'kit-verify' / 'stat.json'


def fingerprint(p):
    st = os.stat(p, follow_symlinks=False)
    return [st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns, st.st_mode]


def load_stat_cache(content):
    if os.environ.get('FROSTLINE_KIT_VERIFY') == 'deep':
        return {}
    try:
        d = STAT_CACHE.parent
        st = os.stat(d)
        if st.st_uid != os.getuid() or st.st_mode & 0o077:
            return {}
        c = json.loads(STAT_CACHE.read_text())
        return c['files'] if c.get('content_sha256') == content and c.get('home') == str(HOME) else {}
    except (OSError, ValueError, KeyError):
        return {}


def save_stat_cache(content, files):
    try:
        STAT_CACHE.parent.parent.mkdir(mode=0o700, exist_ok=True)
        STAT_CACHE.parent.mkdir(mode=0o700, exist_ok=True)
        tmp = STAT_CACHE.with_name('.stat.%d' % os.getpid())
        tmp.write_text(json.dumps({'content_sha256': content, 'home': str(HOME), 'files': files}))
        os.replace(tmp, STAT_CACHE)
    except OSError:
        pass


def runtime_catalog_problems(files: dict[str, str]) -> list[str]:
    prefix = "stack/runtimes/"
    root = HOME / prefix
    recorded = {name for name in files if name.startswith(prefix)}
    if not recorded and not root.exists() and "stack/tools/frostline_runtimes.py" not in files:
        return []
    present = {
        path.relative_to(HOME).as_posix()
        for path in [root / "runtime_descriptor.py", *root.glob("ios-*.json")]
        if path.is_file()
    }
    problems = ["not sealed: " + name for name in sorted(present - recorded)]
    if prefix + "runtime_descriptor.py" not in recorded or not any(
        Path(name).parent == Path(prefix) and Path(name).match("ios-*.json") for name in recorded
    ):
        problems.append("KIT-FILES.json is missing the runtime descriptor loader or catalog")
    return problems


def verify(read_only: bool = False):
    kf = json.loads((HOME / 'stack/KIT-FILES.json').read_text())
    problems = runtime_catalog_problems(kf['files'])
    recipe = json.loads((HOME / 'stack/core.json').read_text())
    if hashlib.sha256(json.dumps(kf['files'], sort_keys=True).encode()).hexdigest() != kf['content_sha256']:
        problems.append('KIT-FILES.json content digest differs')
    if recipe['kit']['recipe_content_sha256'] != kf['content_sha256']:
        problems.append('stack/core.json names another kit')
    cache, fresh, hashed = load_stat_cache(kf['content_sha256']), {}, 0
    for rel, digest in kf['files'].items():
        try:
            fp = fingerprint(HOME / rel)
            if cache.get(rel) == [digest] + fp:
                fresh[rel] = cache[rel]
                continue
            hashed += 1
            if sha(HOME / rel) != digest:
                problems.append('differs: ' + rel)
            elif fingerprint(HOME / rel) == fp:   # unchanged while it was read
                fresh[rel] = [digest] + fp
        except OSError as e:
            problems.append('missing: %s (%s)' % (rel, e.strerror))
    if not problems and hashed and not read_only:
        save_stat_cache(kf['content_sha256'], fresh)
    m = STATE / 'machine.json'
    if not m.is_file():
        problems.append('no %s: run `frostline setup` (it derives this machine\'s inputs)' % m)
    else:
        mj = json.loads(m.read_text())
        if mj.get('kit_recipe_sha256') != kf['content_sha256']:
            problems.append('machine.json was derived for kit %s (recipe %s), this kit is %s (recipe %s): run `frostline setup --derive`'
                            % (mj.get('kit_version'), (mj.get('kit_recipe_sha256') or '?')[:12], recipe.get('version'), kf['content_sha256'][:12]))
        rb = mj['runtime_base']
        try:
            if sha(Path(rb['path']) / 'receipt.json') != rb['receipt_sha256']:
                problems.append('runtime layer receipt changed since setup')
        except OSError as e:
            problems.append('runtime layer missing: %s' % e)
        want = recipe['runtime_base']   # canon4.11 H13: the runtime generation by name
        if rb['inventory_sha256'] != want['inventory_sha256']:
            problems.append('runtime generation mismatch: this kit needs iOS %s (%s) generation %s, %s holds generation %s: run `frostline setup`'
                            % (want.get('runtime_version'), want.get('runtime_build'), want['inventory_sha256'][:12], rb['path'], rb['inventory_sha256'][:12]))
        gen = mj.get('generation') or {}
        if gen and (gen.get('runtime_build') != want.get('runtime_build') or gen.get('inventory_sha256') != want['inventory_sha256']):
            problems.append('machine.json generation record differs from the kit pin: run `frostline setup --derive`')
        for name, pin in recipe['derived'].items():
            d = mj['derived'].get(name)
            if d is None:
                if name != 'additions-xct':
                    problems.append('derived input missing: ' + name)
                continue
            if name == 'additions-xct' and (d.get('xctest') or {}).get('form') == 'derived':
                pin = d['receipt_sha256']   # lab 3 v58: another Xcode's XCTest files, receipt made by derive on this machine
            try:
                if sha(Path(d['path']) / 'receipt.json') != pin:
                    problems.append('derived input differs from the kit pin: ' + name)
            except OSError:
                problems.append('derived input missing: ' + name)
        rt = mj['derived'].get('runtime')
        if not rt or sha(Path(rt['path']) / 'receipt.json') != rt['receipt_sha256']:
            problems.append('derived composed runtime receipt differs')
    for p in problems[:40]:
        print('kit verify: ' + p)
    rbw = recipe['runtime_base']
    print('kit verify: %s (%d kit files, %d hashed; kit %s, runtime iOS %s %s generation %s)' % ('FAILED' if problems else 'OK', len(kf['files']), hashed,
          recipe.get('version'), rbw.get('runtime_version'), rbw.get('runtime_build'), rbw['inventory_sha256'][:12]))
    return 1 if problems else 0


if __name__ == '__main__':
    args = sys.argv[1:]
    sys.exit(verify(read_only='--read-only' in args) if args in (['verify'], ['verify', '--read-only']) else 2)
