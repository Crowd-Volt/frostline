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
  record     the stored record with the build prefix replaced by the launch prefix (same length), marked reused.
  background the full lstat tree identity of the stored view is compared with the identity recorded at build time;
             a difference calls the launch's revoke callback and removes the view.

Integrity. The view lives in the protected state root (outside every guest-writable root); the mount is read-only, so
guests cannot write, chmod or rename anything in it (EROFS) even though Landlock does not cover chmod/utime. What gets
past until the background check: a non-guest process of this user, or root, changing the stored view. When the mount
cannot be made (no privilege), the launch falls back to the per-launch install unchanged.

STOPGAP: the mount is made with `sudo -n mount` (FROSTLINE_VIEW_MOUNT overrides the command), the same privileged path
as the lab's private tmpfs prefix (L4-0039). Remove when the launch supervisor's private mount namespace owns it
(canon4.11): it should bind the view when it creates the prefix and drop it with the namespace.
"""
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
IDENTITY_KIND = 'lstat-shared-inode-tolerant/1'


def _link_tolerant(tree_identity):
    def identity(root):
        base, n = tree_identity(root)   # its local-file-system and mount checks
        if base is None:
            return base, n
        root = os.path.realpath(root)
        h = hashlib.sha256()
        s = os.lstat(root)
        h.update(('.\0%o\0%r\n' % (s.st_mode, (s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns))).encode())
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
                shared = stat.S_ISREG(st.st_mode) and st.st_nlink > 1
                ident = (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns) + (() if shared else (st.st_ctime_ns,))
                h.update(('%s\0%o\0%r\n' % (p, st.st_mode, ident)).encode('utf-8', 'surrogateescape'))
                count += 1
                if stat.S_ISDIR(st.st_mode):
                    stack.append(p)
        return h.hexdigest(), count
    return identity


def key(view_source, install_args, runtime_root, runtime_tree_identity, base_key, additions_receipt, prefix):
    namespace = Path(prefix).parent.parent
    doc = {'version': VERSION, 'view_source': _sha(view_source),
           'install': {k: (str(v) if isinstance(v, Path) else v) for k, v in sorted(install_args.items())},
           'runtime_root': str(runtime_root), 'runtime_tree': runtime_tree_identity, 'base_key': base_key,
           'additions_receipt': additions_receipt, 'namespace': str(namespace), 'identity': IDENTITY_KIND}   # lab 2 C15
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


def _mount(view, target):
    subprocess.run(MOUNT + ['--bind', '-o', 'ro', str(view), str(target)], check=True, timeout=30,
                   stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    entry = _mountinfo_entry(target)
    view_dev = os.stat(view).st_dev
    assert entry is not None, 'view mount missing'
    assert 'ro' in entry[5].split(','), 'view mount is not read-only'
    assert os.stat(target).st_ino == os.stat(view).st_ino and os.stat(target).st_dev == view_dev, 'view mount names another tree'
    return {'mount_id': entry[0], 'root': entry[3].replace('\\040', ' '), 'target': str(target), 'options': entry[5]}


def unmount(target):
    subprocess.run(UMOUNT + [str(target)], timeout=30, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def install(resource_view, install_args, prefix, state_dir, view_key, key_doc, tree_identity, revoke=None):
    """(record, info): the generation's view mounted at prefix/runtime-resources; builds it on a miss."""
    t0 = time.monotonic()
    tree_identity = _link_tolerant(tree_identity)   # lab 2 C15
    prefix = Path(prefix)
    views = Path(state_dir) / 'views'
    views.mkdir(mode=0o700, exist_ok=True)
    home = views / view_key
    info = {'key': view_key, 'state': None}
    if not (home / 'record.json').is_file():
        namespace = prefix.parent.parent
        build_ns = namespace / ('dn-' + secrets.token_hex(4))
        build_ns.mkdir(mode=0o700)
        try:
            build_prefix = build_ns / 'p'
            build_prefix.mkdir(mode=0o700)
            r = resource_view.install(**dict(install_args, prefix=str(build_prefix)))
            identity, entries = tree_identity(build_prefix / 'runtime-resources')
            assert identity is not None, 'view tree identity unavailable'
            staging = views / ('.build-%s-%s' % (view_key[:16], secrets.token_hex(4)))
            staging.mkdir(mode=0o700)
            os.rename(build_prefix / 'runtime-resources', staging / 'runtime-resources')
            moved, _ = tree_identity(staging / 'runtime-resources')
            (staging / 'record.json').write_text(json.dumps({'build_prefix': str(build_prefix), 'record': r, 'key': key_doc,
                                                            'identity': moved, 'entries': entries, 'built': time.time()}))
            try:
                os.rename(staging, home)
                info['state'] = 'built'
            except OSError:   # a concurrent launch published the same generation first
                shutil.rmtree(staging, ignore_errors=True)
                info['state'] = 'built-concurrently'
        finally:
            shutil.rmtree(build_ns, ignore_errors=True)
        info['build_s'] = round(time.monotonic() - t0, 3)
    stored = json.loads((home / 'record.json').read_text())
    build_prefix = stored['build_prefix']
    assert len(build_prefix) == len(str(prefix)) and Path(build_prefix).parent.parent == prefix.parent.parent, \
        'view built for another prefix shape'
    target = prefix / 'runtime-resources'
    target.mkdir(mode=0o700)
    info['mount'] = _mount(home / 'runtime-resources', target)
    text = json.dumps(stored['record']).replace(build_prefix + '/', str(prefix) + '/')
    record = dict(json.loads(text), view_generation={'key': view_key, 'home': str(home), 'mount': info['mount'],
                                                   'identity': stored['identity'], 'entries': stored['entries']})
    info['state'] = info['state'] or 'reused'
    info['seconds'] = round(time.monotonic() - t0, 3)
    info['background'] = _background_check(home, stored, tree_identity, revoke)
    return record, info


def _background_check(home, stored, tree_identity, revoke):
    status = {'state': 'scheduled', 'delay_s': float(os.environ.get('FROSTLINE_VIEW_CHECK_DELAY_S', 20))}

    def run():
        time.sleep(status['delay_s'])
        t0 = time.monotonic()
        try:
            identity, _ = tree_identity(home / 'runtime-resources')
        except OSError as error:
            identity = 'error: %r' % (error,)
        status['seconds'] = round(time.monotonic() - t0, 2)
        print('frostline-integrity resource-view ' + json.dumps({'confirmed': identity == stored['identity'], 'seconds': status['seconds']}),
              file=sys.stderr, flush=True)
        if identity == stored['identity']:
            status['state'] = 'confirmed'
            return
        status.update(state='revoked', identity=identity)
        try:
            os.rename(home, home.with_name('.revoked-%s-%d' % (home.name, int(time.time()))))
        except OSError:
            pass
        if revoke is not None:
            revoke('resource view generation differs from its build identity')
    threading.Thread(target=run, name='resource-view-check', daemon=True).start()
    return status
