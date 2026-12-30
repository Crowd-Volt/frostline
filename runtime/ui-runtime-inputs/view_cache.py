"""lab 4 L4-0052: one authenticated resource view per content generation, mounted read-only into each launch prefix.

resource_view.install() rebuilt the view in every prefix: about 29,000 links, 821 addition copies, four pinned image
copies and the TextInputUI bundle, then re-validated all of it (MEASURED lab 4: 3.4 s warm, 5.2 s after a cache drop,
the largest remaining preparation stage). Nothing in it depends on the launch except the prefix path, and only through
the text of relative links, which climb out of <namespace>/dn-XXXXXXXX/p/runtime-resources. Every launch prefix has
that same shape, so a view built for one such prefix has byte-identical link text for every other.

  key        sha256 over the view source, every install() argument (input directories and receipt pins), the composed
             runtime root and its verified tree identity (verdicts runtime-before), the base layer verify key, the
             runtime additions receipt, and the prefix namespace. Any changed input selects another view.
  build      (miss) the unchanged resource_view.install() into a fresh build namespace <namespace>/dn-<random>/p, which
             includes its full after() validation at that location; then the tree is renamed into
             STATE/views/<key>/runtime-resources with its record (prefix paths written as the build prefix).
  mount      (every launch) bind mount, read-only, at <prefix>/runtime-resources, then checked in mountinfo (source
             root, read-only flag, target). The guest sees a real directory at the old path, both through the Darling
             host escape and through its bare /runtime-resources path; relative links resolve as in a per-launch view.
  record     the stored record with the build prefix replaced by the launch prefix (same length), marked reused. Its lists of tens of
             thousands of rows are read only when the launch ends (record-short.json, made at the first start on the view).
  background the full lstat tree identity of the stored view is compared with the identity recorded at build time;
             a difference calls the launch's revoke callback and removes the view. A view that this account may not remove (root's,
             in the shared store) is left aside instead: a note beside the views, and the next launch takes another one (passing).

Integrity. The view lives in the protected state root (outside every guest-writable root); the mount is read-only, so
guests cannot write, chmod or rename anything in it (EROFS) even though Landlock does not cover chmod/utime. What gets
past until the background check: a non-guest process of this user, or root, changing the stored view. When the mount
cannot be made (no privilege), the launch falls back to the per-launch install unchanged.

Installed launches send mount requests to the host supervisor on an inherited channel. The lab runner uses sudo mount.
"""
import contextlib
import hashlib
import stat
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import subprocess
import sys
import threading
import time

VERSION = 1
MOUNT = json.loads(os.environ.get('FROSTLINE_VIEW_MOUNT', '["sudo", "-n", "mount"]'))
UMOUNT = json.loads(os.environ.get('FROSTLINE_VIEW_UMOUNT', '["sudo", "-n", "umount", "-l"]'))
NAMESPACE = re.compile(r'dn-[0-9a-f]{8}')


def _sha(path):
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        for b in iter(lambda: f.read(1 << 20), b''):
            h.update(b)
    return h.hexdigest()


# lab 2 C15: the view's own identity tolerates other views' links to its shared inodes. A view holds hard links of sealed files
# (P116 framework executables, P102 base layer files, lab 2 L2-LS-0019 bundle files and C14 layer images): building any other
# generation links the same inodes again, which changes their ctime and link count, so every other stored view's background
# check failed and revoked the next launch that reused it (MEASURED lab 2 cv3/cv4/cv9: "resource view generation differs from its
# build identity", no app process; the following launch rebuilt the view and worked). For a regular file with more than one link
# the identity is (device, inode, size, mtime): a content write still changes it, another link does not. Everything else keeps
# the full lstat identity (ctime included). The kind enters the key, so views recorded with the old identity are rebuilt, not
# revoked.
IDENTITY_KIND = 'lstat-shared-inode-tolerant/3'   # /3: the device is device_token(st_dev); /2 views are rebuilt once
# lab 3 v73 (L3-0381): /2 = a symlink's identity is (device, inode, size, mtime) too, whatever its link count: its target text
# is fixed for the life of the inode (no write reaches it; replacing it is a new inode), and view reuse (L3-0380) hard-links one
# generation's symlink inodes into the next, which changes their ctime. Without this the donor view's own background check
# would revoke it at its next launch (as C15 found for shared regular files). The kind is in the key: /1 views are not reused
# as donors and are rebuilt once.


_VERDICTS_MODULE = []


def _device_token(dev):
    """coldstart: the persisted view identity names the file system by verdicts.device_token (the UUID-derived statfs id on ext4),
    not by st_dev, which a reboot that enumerates the disks in another order changes (MEASURED the board VM: the stored view was
    revoked by its own background check on every such boot, and the next launch rebuilt 81k entries)."""
    if not _VERDICTS_MODULE:
        import importlib.util
        spec = importlib.util.spec_from_file_location('runtime_verdicts_view', Path(__file__).with_name('verdicts.py'))
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        _VERDICTS_MODULE.append(module)
    return _VERDICTS_MODULE[0].device_token(dev)


def _link_tolerant(tree_identity):
    def identity(root):
        base, n = tree_identity(root)   # its local-file-system and mount checks
        if base is None:
            return base, n
        root = os.path.realpath(root)
        h = hashlib.sha256()
        s = os.lstat(root)
        h.update(('.\0%o\0%r\n' % (s.st_mode, (_device_token(s.st_dev), s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns))).encode())
        count = 0
        stack = ['']
        while stack:
            rel = stack.pop()
            with os.scandir(os.path.join(root, rel) if rel else root) as it:
                items = sorted((e.name, e) for e in it)
            for name, e in items:
                p = rel + '/' + name if rel else name
                st = e.stat(follow_symlinks=False)
                if st.st_dev != s.st_dev:
                    return None, 0
                shared = (stat.S_ISREG(st.st_mode) and st.st_nlink > 1) or stat.S_ISLNK(st.st_mode)   # lab 3 v73 (L3-0381)
                ident = (_device_token(st.st_dev), st.st_ino, st.st_size, st.st_mtime_ns) + (() if shared else (st.st_ctime_ns,))
                h.update(('%s\0%o\0%r\n' % (p, st.st_mode, ident)).encode('utf-8', 'surrogateescape'))
                count += 1
                if stat.S_ISDIR(st.st_mode):
                    stack.append(p)
        return h.hexdigest(), count
    return identity


# lab 3 v73 (L3-0380): view reuse. A kit update gives a new view key (new runtime additions or view code) but most of the 81k
# entries are the same links as in the previous generation. The donor is the newest other stored generation of this namespace
# and identity kind (a small donor.json beside its record; generations built before this have none and are never donors).
# Its links are read with 64 threads in inode order (MEASURED cold: 68k links 1.5 s + walk 1.2 s; one thread 19 s), which also
# leaves their blocks cached for after()'s read-back of the new view.
REUSE_ENV = 'FROSTLINE_VIEW_REUSE'
DONOR_THREADS = 64


# A view in the shared store is root's and mounted read-only into the account's views, so the rename that puts a wrong one away fails there.
# The launch leaves this note instead, and the next one takes another view.
ASIDE = '.aside-%s.json'   # beside the views: this one did not pass, as it stood then (key, its record's file, both identities)
CHECK_DELAY_S = 20.0   # after a start, when the phone is up: the check of its view
MOST_OTHERS = 2   # views built in place of one, 2 GB each. When none of the three passes, another one is no way out


def _record_stamp(view):
    """which file the view's record is, or None without one. Whoever repairs a view or builds it again writes its record anew."""
    try:
        s = os.lstat(view / 'record.json')
    except OSError:
        return None
    return [s.st_ino, s.st_size, s.st_mtime_ns]


def _aside(views, view_key):
    """the note about the view as it is there now, or None: a view that is gone, or whose record is a new one, is not the one that was left"""
    try:
        note = json.loads((views / (ASIDE % view_key)).read_text())
        stamp = _record_stamp(views / view_key)
        return note if stamp is not None and stamp == note['record'] else None
    except (OSError, ValueError, TypeError, KeyError):
        return None


def _leave_aside(home, stamp, expected, found, why):
    """Written whole under its own name, so two launches that find the same leave one note. It never fails the check that calls it."""
    note = {'view': home.name, 'at': time.time(), 'record': stamp, 'identity': expected, 'found': found, 'why': why}
    tmp = home.with_name((ASIDE % home.name) + '.' + secrets.token_hex(4))
    try:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
        with os.fdopen(fd, 'w') as out:
            out.write(json.dumps(note))
        os.replace(tmp, home.with_name(ASIDE % home.name))
    except OSError as error:
        note['error'] = repr(error)
    print('frostline-integrity view-left-aside ' + json.dumps({k: note.get(k) for k in ('view', 'why', 'error')}), file=sys.stderr, flush=True)


def passing(state_dir, view_key, key_doc):
    """(key, key document, views left aside): the view that this launch takes. For one that did not pass its check and that this account could
    not put away, it is another of the same inputs under a key of its own, the same for every launch: the first that is there and was not left
    aside (so a repaired one again), else the first that is not there, which install() builds."""
    views, aside, there, free = Path(state_dir) / 'views', [], [], []
    for _ in range(1 + MOST_OTHERS):
        if _record_stamp(views / view_key) is None:
            free.append((view_key, key_doc))
        elif _aside(views, view_key) is None:
            there.append((view_key, key_doc))
            break
        else:
            aside.append(view_key)
        key_doc = dict(key_doc, instead_of=view_key)
        view_key = hashlib.sha256(json.dumps(key_doc, sort_keys=True).encode()).hexdigest()
    return (*(there + free or [(view_key, key_doc)])[0], aside)


def _look_again(views, aside, tree_identity):
    """Of the views left aside: one whose files are as its record says again loses its note, so the next launch takes it."""
    for view_key in aside:
        note = _aside(views, view_key)
        try:
            right = note is not None and tree_identity(views / view_key / 'runtime-resources')[0] == note['identity']
            if note is None or right:
                os.unlink(views / (ASIDE % view_key))
        except OSError:   # gone, or not readable now: the note stays
            continue


def _look_later(views, aside, tree_identity):
    """A start that takes none of the stored views looks at those left aside when its own check would have run: nobody else would, and views that
    are right again stayed aside for good (root removes only what it finds wrong)."""
    def run():
        time.sleep(CHECK_DELAY_S)
        _look_again(views, aside, tree_identity)
    threading.Thread(target=run, name='resource-view-check', daemon=True).start()


def _donor(views, view_key, key_doc):
    best = None
    for p in views.iterdir():
        if p.name == view_key or not re.fullmatch(r'[0-9a-f]{64}', p.name) or _aside(views, p.name) is not None:
            continue
        try:
            d = json.loads((p / 'donor.json').read_text())
        except (OSError, ValueError):
            continue
        k = d.get('key') or {}
        if k.get('identity') != IDENTITY_KIND or k.get('namespace') != key_doc['namespace'] or \
                not (p / 'runtime-resources').is_dir() or not (p / 'record.json').is_file():
            continue
        score = (k.get('runtime_tree') == key_doc['runtime_tree'], k.get('base_key') == key_doc['base_key'], d.get('built') or 0)
        if best is None or score > best[0]:
            best = (score, p)
    return best[1] if best else None


def _donor_links(root):
    from concurrent.futures import ThreadPoolExecutor
    root = str(root)
    cut = len(root) + 1
    links, stack = [], [root]
    while stack:
        d = stack.pop()
        with os.scandir(d) as it:
            for e in it:
                if e.is_symlink():
                    links.append((e.inode(), e.path))
                elif e.is_dir(follow_symlinks=False):
                    stack.append(e.path)
    links.sort()
    out = {}

    def read(chunk):
        got = []
        for _, p in chunk:
            try:
                got.append((p[cut:], os.readlink(p)))
            except OSError:
                pass
        return got
    n = DONOR_THREADS
    with ThreadPoolExecutor(n) as pool:
        for got in pool.map(read, [links[i * len(links) // n:(i + 1) * len(links) // n] for i in range(n)]):
            out.update(got)
    return out


def _kinds(root):
    """lab 3 v73 (L3-0382): relative path -> ('l', target) | ('d',) | ('h', dev, ino) (a regular file with other links: a file of
    the composed runtime or base layer) | ('f',) (a single-link copy). Link targets come from donor_links when given."""
    root = str(root)
    cut = len(root) + 1
    out, stack = {}, [root]
    while stack:
        d = stack.pop()
        with os.scandir(d) as it:
            for e in it:
                rel = e.path[cut:]
                if e.is_symlink():
                    out[rel] = ('l',)
                elif e.is_dir(follow_symlinks=False):
                    out[rel] = ('d',)
                    stack.append(e.path)
                else:
                    s = e.stat(follow_symlinks=False)
                    out[rel] = ('h', s.st_dev, s.st_ino) if s.st_nlink > 1 else ('f',)
    return out


def _lineage(new_root, donor, donor_links, new_links, key_doc, folders):
    """the delta between a view built with a donor and that donor, by what the dyld cache's alias walk depends on: the tree's
    shape (directories, links and their text), the files shared with the runtime (device, inode), and where single-link copies
    are (their bytes are checked per cached image by the carry's digest test). Links are compared by their whole text
    (resource_view.whole_texts), so the folder links (`folders`) are no part of it."""
    a, b = ({rel: kind for rel, kind in _kinds(top).items() if rel.partition('/')[0] != folders}
            for top in (new_root, donor / 'runtime-resources'))
    for rel, kind in a.items():
        if kind[0] == 'l':
            a[rel] = ('l', new_links.get(rel))
    for rel, kind in b.items():
        if kind[0] == 'l':
            b[rel] = ('l', donor_links.get(rel))
    changed = [r for r in set(a) | set(b) if a.get(r) != b.get(r)]
    kinds = {r: {(a.get(r) or ('-',))[0], (b.get(r) or ('-',))[0]} for r in changed}
    structure = [r for r in changed if kinds[r] & {'l', 'd'}]
    hard = [r for r in changed if not kinds[r] & {'l', 'd'} and 'h' in kinds[r]]
    files = sorted(set(changed) - set(structure) - set(hard))
    dk = json.loads((donor / 'donor.json').read_text()).get('key') or {}
    return {'donor': donor.name, 'same_runtime': all(dk.get(k) == key_doc.get(k) for k in ('runtime_root', 'runtime_tree', 'base_key')),
            'entries': len(a), 'structure': len(structure), 'structure_sample': sorted(structure)[:5], 'hard': len(hard),
            'files': files[:5000], 'files_n': len(files)}


def _view_pins(view_source, install_args):
    """The digest of the runtime pins that the view's verifiers read (runtime_pins.py beside resource_view.py), or '' before them: the rows of
    the runtime that the view's inputs name in their receipts, which the verifiers look up by the same name."""
    p = Path(view_source).with_name('runtime_pins.py')
    if not p.is_file():
        return ''
    inputs = [v for k, v in install_args.items() if (k == 'directory' or k.endswith('_directory')) and v is not None]
    builds = sorted({str(json.loads((Path(d) / 'receipt.json').read_text()).get('runtime_build')) for d in inputs})
    import importlib.util
    spec = importlib.util.spec_from_file_location('frostline_runtime_pins_vc', p)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m.pins_digest_of(builds)


def _numbered(state_dir):
    """{'device': its name} where the file system of the views has only a device number (xfs), which a restart can change: a view recorded
    under another number does not pass its check, 20 s into a start that is up by then. With the number in the key that start finds no view
    and builds one, and the old one serves again when the number comes back. {} where the name lasts, so those keys stay as they were. ZFS
    has a lasting name too, but views recorded before it was used hold the number: their keys are not to be found."""
    views = Path(state_dir) / 'views'
    try:
        token = _device_token(os.stat(views if views.is_dir() else state_dir).st_dev)
    except OSError:
        return {}
    return {} if isinstance(token, str) and not token.startswith('zfs:') else {'device': token}


def key(view_source, install_args, runtime_root, runtime_tree_identity, base_key, additions_receipt, prefix, state_dir=None):
    namespace = Path(prefix).parent.parent
    doc = {'version': VERSION, 'view_source': _sha(view_source), 'view_pins': _view_pins(view_source, install_args),   # #1255 review R7
           'install': {k: (str(v) if isinstance(v, Path) else v) for k, v in sorted(install_args.items())},
           'runtime_root': str(runtime_root), 'runtime_tree': runtime_tree_identity, 'base_key': base_key,
           'additions_receipt': additions_receipt, 'namespace': str(namespace), 'identity': IDENTITY_KIND,   # lab 2 C15
           **(_numbered(state_dir) if state_dir is not None else {})}
    return hashlib.sha256(json.dumps(doc, sort_keys=True).encode()).hexdigest(), doc


def eligible(prefix):
    p = Path(prefix)
    return p.name == 'p' and bool(NAMESPACE.fullmatch(p.parent.name))


def _mountinfo_entry(target):
    target = os.path.realpath(target)
    found = None
    with open('/proc/self/mountinfo') as f:
        for line in f:
            fields = line.split()
            if fields[4].replace('\\040', ' ') == target:
                found = fields   # the last one is on top
    return found


def _mount(view, target, channel=None):
    subprocess.run(MOUNT + ['--bind', '-o', 'ro', str(view), str(target)], check=True, timeout=30,
                   stdin=channel, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    entry = _mountinfo_entry(target)
    view_dev = os.stat(view).st_dev
    assert entry is not None, 'view mount missing'
    assert 'ro' in entry[5].split(','), 'view mount is not read-only'
    assert os.stat(target).st_ino == os.stat(view).st_ino and os.stat(target).st_dev == view_dev, 'view mount names another tree'
    return {'mount_id': entry[0], 'root': entry[3].replace('\\040', ' '), 'target': str(target), 'options': entry[5]}


def mount_stable(home, stable, channel=None):
    """(mount info, state, reason): the shared stable root of this view generation (lab 2 L2-LS-0020).
    state is 'reused' when `stable` already shows `home`, 'mounted' after a new read-only bind, and 'fallback' when the mount
    helper refused it: another generation's view still holds the stable path (a stable root outlives its devices, and the
    helper never lets a launch replace a view that others may use). The caller then keeps its own private root for this
    launch instead of failing (reason says why). After any failure the mount table is read again: a bind that is there and
    shows `home` (the helper died after attaching it) is reported as mounted, never as a fallback."""
    stable = Path(stable)

    def shows_home():
        entry = _mountinfo_entry(stable) if stable.exists() else None
        if entry is not None and os.stat(stable).st_ino == os.stat(home).st_ino:
            return entry
        return None

    entry = _mountinfo_entry(stable) if stable.exists() else None
    if entry is not None and os.stat(stable).st_ino == os.stat(home).st_ino:
        return {'mount_id': entry[0], 'options': entry[5]}, 'reused', None
    if entry is not None:
        unmount(stable, channel)   # allowed on the lab route; a launch is refused it on an installed kit (the mount below decides)
    stable.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(stable.parent.parent, 0o700)
    try:
        return _mount(home, stable, channel), 'mounted', None
    except (subprocess.CalledProcessError, AssertionError, OSError, subprocess.TimeoutExpired) as e:
        present = shows_home()
        if present is not None:
            return {'mount_id': present[0], 'root': present[3].replace('\\040', ' '), 'target': str(stable), 'options': present[5]}, 'mounted', None
        if isinstance(e, subprocess.CalledProcessError):
            tail = (e.stderr or b'').decode('utf-8', 'replace').strip().splitlines()[-1:] or ['']
            return None, 'fallback', 'the mount helper refused rc %s: %s' % (e.returncode, tail[0][:200])
        return None, 'fallback', 'the stable view mount failed: %r' % (e,)


def unmount(target, channel=None):
    subprocess.run(UMOUNT + [str(target)], timeout=30, stdin=channel, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


SHORT = 'record-short.json'   # beside record.json, made once for a view: its record without the long lists, and the name of the file that has them
_HEAD = re.compile(r'\{"build_prefix": "([^"\\]+)", "record": \{')
_TAIL = re.compile(r', "identity": "([^"\\]+)", "entries": (\d+), "built": ([0-9.]+)\}\Z')


def _ends(home):
    """(build prefix, built, identity, entries) from the first and the last bytes of record.json, or None when it is not written as install() and
    frostline_store.refresh_view_identity write it. The first two name the build: the identity is a new one when root takes the view over, the
    lists in the record stay the same."""
    with open(home / 'record.json', 'rb') as f:
        head = _HEAD.match(f.read(4096).decode('latin-1'))
        f.seek(max(0, f.seek(0, os.SEEK_END) - 4096))
        tail = _TAIL.search(f.read().decode('latin-1'))
    return (head[1], tail[3], tail[1], int(tail[2])) if head and tail else None


def _short(home, long):
    """the stored view as install() needs it, without its lists of thousands of rows, or None. MEASURED: they are 46.5 of the 49.4 MB of
    record.json; each boot of a phone read them, wrote them, read them again and wrote a file of its own for resource_view.after(): 0.56 s."""
    try:
        ends = _ends(home)
        doc = json.loads((home / SHORT).read_text())
        if ends is None or doc['of'] != list(ends[:2]) or doc['long'] != [sorted(long[0]), long[1]]:
            return None
        path = home / doc['lists']['name']
        if path.parent != home or os.lstat(path).st_size != doc['lists']['bytes']:
            return None
    except (OSError, ValueError, TypeError, KeyError):
        return None
    return {'build_prefix': ends[0], 'identity': ends[2], 'entries': ends[3], 'record': doc['record'], 'lists': dict(doc['lists'], path=str(path))}


def _make_short(home, stored, long):
    """SHORT and the file of its lists for the next start. A view of the shared store is read-only here: one without them stays as it is."""
    keys, least = long
    try:
        ends = _ends(home)
        if ends is None or ends[0] != stored['build_prefix'] or ends[1] != json.dumps(stored['built']):
            return
        big = {k: v for k, v in stored['record'].items() if k in keys and isinstance(v, list) and len(v) >= least}
        name = 'record-lists-%s.json' % secrets.token_hex(4)
        fd = os.open(home / name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
        try:
            with os.fdopen(fd, 'wb') as out:
                data = json.dumps(big, separators=(',', ':')).encode()
                out.write(data)
            doc = {'of': list(ends[:2]), 'long': [sorted(keys), least], 'record': {k: v for k, v in stored['record'].items() if k not in big},
                   'lists': {'name': name, 'sha256': hashlib.sha256(data).hexdigest(), 'bytes': len(data), 'keys': {k: len(v) for k, v in big.items()}}}
            fd = os.open(home / (name + '.new'), os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
            with os.fdopen(fd, 'w') as out:
                out.write(json.dumps(doc))
            if (home / SHORT).exists() and _short(home, long) is None:   # for another choice of lists
                os.replace(home / (name + '.new'), home / SHORT)
            else:
                os.link(home / (name + '.new'), home / SHORT)   # the first of two starts at once names its lists, the other takes its own away
                os.unlink(home / (name + '.new'))
        except OSError:
            for left in (name, name + '.new'):
                with contextlib.suppress(OSError):
                    os.unlink(home / left)
    except OSError:
        return


def install(resource_view, install_args, prefix, state_dir, view_key, key_doc, tree_identity, revoke=None, reuse=True, read_only=False, channel=None,
            aside=(), long=None):
    """(record, info): the generation's view mounted at prefix/runtime-resources. Read-only callers require an existing generation.
    aside: the views this one stands in for (passing). long: (keys, N), the caller reads the record's lists under those keys only once the launch
    ends: a stored one of N rows or more stays in its file (record['spilled_lists']: path, sha256, bytes, keys, and what to put for the build's
    own prefix)."""
    t0 = time.monotonic()
    if len(aside) > MOST_OTHERS:   # the caller builds this launch's own view, which no check looks at again
        if not read_only:
            _look_later(Path(state_dir) / 'views', aside, _link_tolerant(tree_identity))
        raise OSError('%d stored views in a row did not pass their check' % len(aside))
    tree_identity = _link_tolerant(tree_identity)   # lab 2 C15
    prefix = Path(prefix)
    views = Path(state_dir) / 'views'
    if not read_only:
        views.mkdir(mode=0o700, exist_ok=True)
    home = views / view_key
    info = {'key': view_key, 'state': None, **({'left_aside': list(aside)} if aside else {})}
    if not (home / 'record.json').is_file():
        if read_only:
            raise FileNotFoundError('no existing generation for the overlay launch')
        namespace = prefix.parent.parent
        spare = os.environ.get('FROSTLINE_VIEW_BUILD_NS', '')   # a device tree's: its own build folder the host showed it
        spare = Path(spare) if spare and Path(spare).parent == namespace else None
        build_ns = spare or namespace / ('dn-' + secrets.token_hex(4))
        # the same folder on the views' own mount (protected/views/.ns-*), where the build moves from: a rename stays on one mount
        same = os.environ.get('FROSTLINE_VIEW_BUILD_HOME', '') if spare else ''
        moves = Path(same) if same and Path(same).parent == views and Path(same).name.startswith('.ns-') else None
        if spare is None:
            build_ns.mkdir(mode=0o700)
        try:
            build_prefix = build_ns / 'p'
            build_prefix.mkdir(mode=0o700)
            d = None
            donor = _donor(views, view_key, key_doc) if reuse and os.environ.get(REUSE_ENV, '1') != '0' else None   # lab 3 v73 (L3-0380)
            if donor is not None and hasattr(resource_view, 'LINK_DONOR'):
                t_donor = time.monotonic()
                try:
                    resource_view.LINK_DONOR = {'root': str(donor / 'runtime-resources'), 'links': _donor_links(donor / 'runtime-resources'),
                                                'cut': len(str(build_prefix / 'runtime-resources')) + 1, 'linked': 0, 'new': 0, 'failed': 0}
                except OSError as error:
                    info['reuse'] = {'state': 'donor-unreadable', 'from': donor.name, 'error': repr(error)[:200]}
                else:
                    info['reuse'] = {'from': donor.name, 'donor_links': len(resource_view.LINK_DONOR['links']),
                                     'read_s': round(time.monotonic() - t_donor, 2)}
            try:
                r = resource_view.install(**dict(install_args, prefix=str(build_prefix)))
            finally:
                d = getattr(resource_view, 'LINK_DONOR', None)
                if d is not None:
                    info['reuse'].update(state='reused', linked=d['linked'], new=d['new'], failed=d['failed'])
                    resource_view.LINK_DONOR = None
            lineage = None
            if d is not None:   # lab 3 v73 (L3-0382)
                t_lin = time.monotonic()
                try:
                    new_links = {x['relative']: x['target'] for k in ('symlinks', 'base_layer_links', 'base_layer_symlinks') for x in r.get(k, [])}
                    for rel, kind in _kinds(build_prefix / 'runtime-resources').items():
                        if kind[0] == 'l' and rel not in new_links:
                            new_links[rel] = os.readlink(build_prefix / 'runtime-resources' / rel)
                    lineage = _lineage(build_prefix / 'runtime-resources', donor, resource_view.whole_texts(d['links']), new_links, key_doc,
                                       resource_view.FOLDERS)
                    info['reuse'].update(lineage_s=round(time.monotonic() - t_lin, 2), structure=lineage['structure'], hard=lineage['hard'],
                                         files=lineage['files_n'])
                except (OSError, ValueError) as error:
                    info['reuse']['lineage_error'] = repr(error)[:200]
            identity, entries = tree_identity(build_prefix / 'runtime-resources')
            assert identity is not None, 'view tree identity unavailable'
            staging = views / ('.build-%s-%s' % (view_key[:16], secrets.token_hex(4)))
            staging.mkdir(mode=0o700)
            built_at = build_prefix
            if moves is not None and os.path.samestat(os.stat(moves / 'p'), os.stat(build_prefix)):
                built_at = moves / 'p'
            os.rename(built_at / 'runtime-resources', staging / 'runtime-resources')
            moved, _ = tree_identity(staging / 'runtime-resources')
            built = time.time()
            (staging / 'record.json').write_text(json.dumps({'build_prefix': str(build_prefix), 'record': r, 'key': key_doc,
                                                            'identity': moved, 'entries': entries, 'built': built}))
            # lab 3 v73 (L3-0380): what a later build needs to pick this generation as its donor, without parsing the record
            (staging / 'donor.json').write_text(json.dumps({'key': key_doc, 'built': built, 'entries': entries,
                                                           'reuse': info.get('reuse')}))
            if lineage is not None:   # lab 3 v73 (L3-0382): read by dyld_cache.carry through the view record's home
                (staging / 'lineage.json').write_text(json.dumps(lineage))
            try:
                os.rename(staging, home)
                info['state'] = 'built'
            except OSError:   # a concurrent launch published the same generation first
                shutil.rmtree(staging, ignore_errors=True)
                info['state'] = 'built-concurrently'
        finally:
            shutil.rmtree(build_ns / 'p' if spare else build_ns, ignore_errors=True)
        info['build_s'] = round(time.monotonic() - t0, 3)
    stamp = _record_stamp(home)
    stored = _short(home, long) if long else None
    if stored is None:
        stored = json.loads((home / 'record.json').read_text())
        if long and not read_only:
            _make_short(home, stored, long)
    if not read_only:
        try:   # canon4.34: the view GC (stack/tools/frostline_views.py) keeps views used recently and by the last kits
            (home / '.used').touch()
        except OSError:
            pass
    build_prefix = stored['build_prefix']
    assert len(build_prefix) == len(str(prefix)) and Path(build_prefix).parent.parent == prefix.parent.parent, \
        'view built for another prefix shape'
    target = prefix / 'runtime-resources'
    target.mkdir(mode=0o700)
    info['mount'] = _mount(home / 'runtime-resources', target, channel)
    text = json.dumps(stored['record']).replace(build_prefix + '/', str(prefix) + '/')
    record = dict(json.loads(text), view_generation={'key': view_key, 'home': str(home), 'mount': info['mount'],
                                                   'identity': stored['identity'], 'entries': stored['entries']})
    if 'lists' in stored:
        lists = stored['lists']
        record['spilled_lists'] = {'path': lists['path'], 'sha256': lists['sha256'], 'bytes': lists['bytes'], 'keys': lists['keys'],
                                   'prefix': [build_prefix + '/', str(prefix) + '/']}
    tui = getattr(resource_view, 'textinputui', None)
    if tui is not None and 'textinputui_bundle' in record:   # its copies' ctime as mounted: a publish moved it after the build
        record['textinputui_bundle'] = tui.launched(record['textinputui_bundle'])
    info['state'] = info['state'] or 'reused'
    info['seconds'] = round(time.monotonic() - t0, 3)
    info['background'] = _background_check(home, stored['identity'], tree_identity, revoke, read_only=read_only, stamp=stamp, aside=aside)
    return record, info


def _background_check(home, expected_identity, tree_identity, revoke, *, read_only=False, stamp=None, aside=()):
    # lab 2 t174: the identity alone, not the whole stored record (46 MB of JSON, ~150 MiB decoded) for the 20 s the check waits
    status = {'state': 'scheduled', 'delay_s': CHECK_DELAY_S}

    def run():
        time.sleep(status['delay_s'])
        t0 = time.monotonic()
        try:
            identity, _ = tree_identity(home / 'runtime-resources')
        except OSError as error:
            identity = 'error: %r' % (error,)
        status['seconds'] = round(time.monotonic() - t0, 2)
        print('frostline-integrity resource-view ' + json.dumps({'confirmed': identity == expected_identity, 'seconds': status['seconds']}),
              file=sys.stderr, flush=True)
        if identity == expected_identity:
            status['state'] = 'confirmed'
            if not read_only:
                _look_again(home.parent, aside, tree_identity)
            return
        status.update(state='revoked', identity=identity)
        if not read_only:
            try:
                os.rename(home, home.with_name('.revoked-%s-%d' % (home.name, int(time.time()))))
            except OSError as error:
                _leave_aside(home, stamp, expected_identity, identity, repr(error))
        if revoke is not None:
            revoke('resource view generation differs from its build identity')
    threading.Thread(target=run, name='resource-view-check', daemon=True).start()
    return status
