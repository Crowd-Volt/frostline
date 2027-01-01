#!/usr/bin/env python3
"""kit_verify.py verify (canon4.10): what an installed box launches from is what the kit and `frostline setup` made.

Checks, every `frostline up`/`test`: every kit file against stack/KIT-FILES.json (the kit recipe binds that list's
content digest); STATE/machine.json was derived for this kit; the runtime layer's receipt is the one setup recorded and its
inventory is the kit pin; every derived input's receipt is the kit pin (the composed runtime's is this machine's, recorded
by derive). Nothing outside FROSTLINE_HOME, FROSTLINE_STATE and FROSTLINE_CACHE is read.
"""
import hashlib, json, os, sys, time
from pathlib import Path

HOME = Path(os.environ.get('FROSTLINE_HOME') or Path(__file__).resolve().parents[2])
STATE = Path(os.environ.get('FROSTLINE_STATE') or os.path.expanduser('~/.local/state/frostline'))


def sha(p):
    h = hashlib.sha256()
    with open(p, 'rb') as f:
        for b in iter(lambda: f.read(1 << 22), b''):
            h.update(b)
    return h.hexdigest()


# lab 3 0224: a kit file whose stat fingerprint (device token, inode, size, mtime_ns, ctime_ns) equals the one recorded when its
# content last matched the pin is not read again. Any write, rename-over, chmod or touch changes ctime (which only the
# kernel sets), so a changed file is always re-hashed. The record lives in the protected state root (0700, this user's),
# as canon's runtime-layer fast mode does for the runtime. MEASURED lab 3: every `up` hashed 1,308 files / 188 MB, 1.8 s
# with a warm page cache and up to ~5 s right after setup's first-touch-order eviction. FROSTLINE_KIT_VERIFY=deep hashes all.
STAT_CACHE = STATE / 'protected' / 'kit-verify' / 'stat.json'


# coldstart: the stat record names the file system, not the device number. A reboot that enumerates the disks in another order
# renumbers st_dev (MEASURED on a board lab: 4 of 8 boots), which re-hashed all 1,308 kit files (188 MB) on the first start.
# The naming is the statfs f_fsid of ext2/3/4, btrfs and f2fs (derived from the file system's UUID) and of ZFS (the dataset's own id);
# any other file system keeps the device number. This is a copy of ui-runtime-inputs/verdicts.py device_token on purpose: the verifier must not execute a kit
# file before it has checked every kit file (verdicts.py included), so it stays stdlib-only and loads nothing from the kit.
# test_kit_verify_device_token.py holds the two copies to the same answers.
STABLE_FSID = frozenset({'ext2', 'ext3', 'ext4', 'btrfs', 'f2fs', 'zfs'})
TOKEN_TTL_S = 30.0
_TOKENS: dict = {}   # st_dev -> (token, monotonic time resolved)


def _mount_points() -> dict:
    """(major, minor) -> (mount point, file system type) from /proc/self/mountinfo (the first mount of each device)."""
    import re
    out = {}
    try:
        with open('/proc/self/mountinfo') as f:
            for line in f:
                left, _, right = line.partition(' - ')
                fields = left.split()
                major, minor = fields[2].split(':')
                point = re.sub(r'\\([0-7]{3})', lambda m: chr(int(m.group(1), 8)), fields[4])   # octal-escaped space, tab, newline, backslash
                out.setdefault((int(major), int(minor)), (point, right.split()[0]))
    except (OSError, IndexError, ValueError):
        pass
    return out


def device_token(dev: int) -> int | str:
    """A name for the file system holding st_dev that survives a reboot; the raw device number when none exists."""
    hit = _TOKENS.get(dev)
    now = time.monotonic()
    if hit is not None and now - hit[1] < TOKEN_TTL_S:
        return hit[0]
    token: int | str = dev
    where = _mount_points().get((os.major(dev), os.minor(dev)))
    if where is not None and where[1] in STABLE_FSID:
        try:
            if os.stat(where[0]).st_dev == dev:   # the mount point still shows this device (not covered by another mount)
                fsid = os.statvfs(where[0]).f_fsid
                if fsid:
                    token = f'{where[1]}:{fsid:x}'
        except OSError:
            pass
    _TOKENS[dev] = (token, now)
    return token


def fingerprint(p):
    st = os.lstat(p)
    return [device_token(st.st_dev), st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns, st.st_mode]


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
    home = str(HOME)
    for rel, digest in kf['files'].items():   # every start passes here 2,000 times and more: no Path for each
        path = os.path.join(home, rel)
        try:
            fp = fingerprint(path)
            if cache.get(rel) == [digest, *fp]:
                fresh[rel] = cache[rel]
                continue
            hashed += 1
            if sha(path) != digest:
                problems.append('differs: ' + rel)
            elif fingerprint(path) == fp:   # unchanged while it was read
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
        # REVIEW-2198 R3: the transfer receipt launch reads hashes as the kit says (derive/TOKENS.json, a kit file, when it ships
        # tokenised) and as machine.json recorded
        xr, tr, toks = mj['derived'].get('runtime-transfer'), 'infra/runtime-transfer/receipt.json', HOME / 'derive/TOKENS.json'
        try:   # TOKENS.json counts only as the kit file it is (listed, so checked above): a planted one names nothing
            pin = json.loads(toks.read_text())['files'].get(tr, {}).get('sha256') if 'derive/TOKENS.json' in kf['files'] else None
            if (got := sha(Path(xr['path']) / 'receipt.json')) != (pin or kf['files'][tr]) or got != xr['receipt_sha256']:
                problems.append('derived runtime transfer receipt differs from the kit pin')
        except (OSError, KeyError, TypeError, ValueError, AttributeError):
            problems.append('derived runtime transfer receipt missing')
    for p in problems[:40]:
        print('kit verify: ' + p)
    rbw = recipe['runtime_base']
    print('kit verify: %s (%d kit files, %d hashed; kit %s, runtime iOS %s %s generation %s)' % ('FAILED' if problems else 'OK', len(kf['files']), hashed,
          recipe.get('version'), rbw.get('runtime_version'), rbw.get('runtime_build'), rbw['inventory_sha256'][:12]))
    return 1 if problems else 0


if __name__ == '__main__':
    args = sys.argv[1:]
    sys.exit(verify(read_only='--read-only' in args) if args in (['verify'], ['verify', '--read-only']) else 2)
