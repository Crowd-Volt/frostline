"""frostline_compare.py: `frostline compare`, comparing two builds of an app with the same flow or recipe.

Two modes:
- Zero-config app bundles (Swift/UIKit/SwiftUI/Flutter/any .app, no `.frostline/project.yaml` required):
    frostline compare --base-app Base.app --head-app Head.app --flow login.yaml
    frostline compare --base-app Base.app --head-app Head.app --recipe open-feed
- Git refs (uses `dev --ref`, `relaunch --clear-state`, and `recipe`/`flow`):
    frostline compare --base REF --head REF --recipe NAME

It runs as you through the installed client and adds no privilege. The base runs twice (A1, A2) and the head once (B);
what differs between A1 and A2 is noise and is left out of A against B (labels that moved, and pixels that changed, grown by 2 points).

Exit codes (as `flow`): 0 same, or every change approved, or --report-only; 41 changed; 11 the flow or recipe failed;
40 infrastructure; 2 usage (including a refusal because a ref-mode head changes native code).
"""
import errno
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import tempfile
import time
from pathlib import Path

import frostline_compare_images as IMG
import frostline_lookdiff as LD

SAME, CHANGED, APPROVED, UNSTABLE, RECIPE_FAILED, INFRA = 'same', 'changed', 'approved', 'unstable', 'recipe-failed', 'infra-failed'
EXIT = {SAME: 0, APPROVED: 0, CHANGED: 41, UNSTABLE: 41, RECIPE_FAILED: 11, INFRA: 40}
MAX_OUT_BYTES = 25 << 20
MAX_BUNDLE_FILES = 50000
MAX_BUNDLE_BYTES = 2 << 30
MAX_STAGE_BYTES = 2 << 30   # aggregate cap across all staged inputs (base app + head app + flow tree); override with --max-stage-mb
MAX_BUNDLE_DEPTH = 64
MAX_FLOW_BYTES = 1 << 20
FLOW_STAGE_BYTES = 64 << 20
FLOW_STAGE_FILES = 10000
FLOW_STAGE_DEPTH = 32
NOISE_GROW = 2
NATIVE_PATHS = ('ios/', 'android/', 'app.json', 'app.config.', 'Podfile', 'eas.json')
DEP_KEYS = ('dependencies', 'devDependencies')
MASKS = ('status-bar', 'home-indicator')


class CompareError(Exception):
    def __init__(self, kind, message, code=2, **extra):
        super().__init__(message)
        self.kind, self.message, self.code, self.extra = kind, message, code, extra


def parse(rest):
    """the options of `compare` from the words after it"""
    o = {'base': None, 'head': None, 'base_app': None, 'head_app': None, 'recipe': None, 'flow': None,
         'app': None, 'backend': None, 'out': None, 'approve': None, 'report_only': False,
         'pixels': 'measured', 'trust_source': [], 'head_ready': None, 'json': False, 'deadline': None,
         'max_stage_bytes': None}
    values = {'--base': 'base', '--head': 'head', '--base-app': 'base_app', '--head-app': 'head_app',
              '--recipe': 'recipe', '--flow': 'flow', '--app': 'app', '--backend': 'backend', '--out': 'out',
              '--approve': 'approve', '--pixels': 'pixels', '--trust-source': 'trust_source', '--deadline': 'deadline',
              '--timeout': 'deadline', '--head-ready': 'head_ready', '--max-stage-mb': 'max_stage_mb'}
    k = 0
    while k < len(rest):
        name, eq, val = rest[k].partition('=')
        if name == '--report-only' and not eq:
            o['report_only'] = True
        elif name in values:
            if not eq:
                k += 1
                val = rest[k] if k < len(rest) else ''
            if not val:
                raise CompareError('usage', '%s needs a value' % name)
            if name == '--trust-source':   # repeatable: the base and the head are two commits
                o['trust_source'].append(val.lower())
            elif name == '--max-stage-mb':
                try:
                    mb = float(val)
                except ValueError:
                    mb = -1
                if not mb > 0:
                    raise CompareError('usage', '--max-stage-mb takes a positive number of MiB')
                o['max_stage_bytes'] = int(mb * (1 << 20))
            else:
                o[values[name]] = val
        else:
            raise CompareError('usage', 'compare has no option %s' % rest[k])
        k += 1
    if o['deadline'] is not None:
        try:
            o['deadline'] = float(o['deadline'])
        except ValueError:
            o['deadline'] = -1
        if not o['deadline'] > 0:
            raise CompareError('usage', '--deadline takes a number of wall seconds')
    has_ref = bool(o['base'] or o['head'])
    has_app = bool(o['base_app'] or o['head_app'])
    if has_ref and has_app:
        raise CompareError('usage', 'compare takes either --base REF --head REF or --base-app PATH.app --head-app PATH.app (not mixed)')
    if has_app:
        if not (o['base_app'] and o['head_app']):
            raise CompareError('usage', 'compare needs both --base-app PATH.app and --head-app PATH.app')
        if o['app']:
            raise CompareError('usage', '--app cannot be combined with --base-app / --head-app')
        if o['backend']:
            raise CompareError('usage', '--backend applies to ref compare (--base/--head), not --base-app / --head-app')
        if o['trust_source']:
            raise CompareError('usage', '--trust-source applies to ref compare (--base/--head), not --base-app / --head-app')
    elif not (o['base'] and o['head']):
        raise CompareError('usage', 'compare needs --base REF --head REF (or --base-app PATH.app --head-app PATH.app) and --recipe NAME (or --flow FILE.yaml)')
    if o['recipe'] and o['flow']:
        raise CompareError('usage', 'give either --recipe NAME or --flow FILE.yaml, not both')
    if not (o['recipe'] or o['flow']):
        raise CompareError('usage', 'compare needs --recipe NAME or --flow FILE.yaml')
    if o['pixels'] not in ('measured', 'off'):
        raise CompareError('usage', '--pixels takes measured or off (pinned comes with the pinned clock)')
    if o['recipe'] and not re.fullmatch(r'[A-Za-z0-9._-]{1,64}', o['recipe']):
        raise CompareError('usage', '--recipe takes the name of a recipe (frostline recipe list)')
    if o['flow'] and ('\0' in o['flow'] or o['flow'].startswith('-') or not o['flow'].endswith(('.yaml', '.yml'))):
        raise CompareError('usage', '--flow takes a .yaml or .yml flow file')
    return o


# ---------------------------------------------------------------------------------------------- safe bundle & flow paths

def _anchor_path(raw_path, flag, cwd=None):
    if not isinstance(raw_path, str) or not raw_path or '\0' in raw_path or raw_path.startswith('-'):
        raise CompareError('usage', '%s must be a valid path' % flag)
    cleaned = raw_path.rstrip('/') or '/'
    expanded = Path(cleaned).expanduser()
    if '..' in expanded.parts:
        raise CompareError('usage', '%s must not contain .. (%s)' % (flag, raw_path))
    if expanded.is_absolute():
        return expanded
    base = Path(cwd or os.getcwd()).resolve()
    return base / expanded


def _open_no_symlinks(path, flag):
    """Open PATH walking every component with O_NOFOLLOW (matches frostline_client_main.open_source)."""
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC
    parent_flags = os.O_PATH | os.O_NOFOLLOW | os.O_DIRECTORY | os.O_CLOEXEC
    if not path.is_absolute() or '..' in path.parts:
        raise CompareError('usage', '%s must be an absolute physical path without .. (%s)' % (flag, path))
    fd = os.open('/', parent_flags)
    try:
        for part in path.parts[1:-1]:
            try:
                child = os.open(part, parent_flags, dir_fd=fd)
            except OSError as e:
                if e.errno in (errno.ELOOP, errno.ENOTDIR):
                    raise CompareError('usage', '%s must be a physical path without symbolic links: %s' % (flag, path)) from None
                raise CompareError('usage', '%s cannot be accessed (%s): %s' % (flag, path, e.strerror or e)) from None
            os.close(fd)
            fd = child
        try:
            return os.open(path.name or '.', flags, dir_fd=fd)
        except OSError as e:
            if e.errno in (errno.ELOOP, errno.ENOTDIR):
                raise CompareError('usage', '%s must be a physical path without symbolic links: %s' % (flag, path)) from None
            raise CompareError('usage', '%s cannot be read (%s): %s' % (flag, path, e.strerror or e)) from None
    finally:
        os.close(fd)


def _walk_bundle_fd(root_fd, bundle_name, flag, raw_path, dst_dir=None, *, budget=None, stats=None):
    """Validate and optionally snapshot a .app bundle using descriptor-based traversal from root_fd."""
    st = os.fstat(root_fd)
    if not stat.S_ISDIR(st.st_mode):
        raise CompareError('usage', '%s must be a .app bundle directory (not a file): %s' % (flag, raw_path))
    try:
        pfd = os.open('Info.plist', os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, dir_fd=root_fd)
    except OSError as e:
        if e.errno in (errno.ELOOP, errno.ENOTDIR):
            raise CompareError('usage', '%s Info.plist must be a regular file, not a symbolic link: %s' % (flag, raw_path)) from None
        raise CompareError('usage', '%s is not a valid .app bundle (missing Info.plist): %s' % (flag, raw_path)) from None
    try:
        if not stat.S_ISREG(os.fstat(pfd).st_mode):
            raise CompareError('usage', '%s Info.plist must be a regular file: %s' % (flag, raw_path))
    finally:
        os.close(pfd)

    if dst_dir is not None:
        dst_dir.mkdir(mode=0o755)

    h = hashlib.sha256()
    counts = [0, 0]   # [entries, bytes]
    open_flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC

    def walk(dfd, rel_dir, target_dir, depth):
        if depth > MAX_BUNDLE_DEPTH:
            raise CompareError('usage', '%s exceeds maximum directory depth (%d)' % (flag, MAX_BUNDLE_DEPTH))
        with os.scandir(dfd) as it:
            entries = sorted(it, key=lambda e: e.name)
        for entry in entries:
            counts[0] += 1
            if counts[0] > MAX_BUNDLE_FILES:
                raise CompareError('usage', '%s exceeds the %d entry limit for a .app bundle' % (flag, MAX_BUNDLE_FILES))
            rel = Path(entry.name) if rel_dir == Path('.') else rel_dir / entry.name
            dst_entry = (target_dir / entry.name) if target_dir is not None else None
            if entry.is_symlink():
                try:
                    link_target = os.readlink(entry.name, dir_fd=dfd)
                except OSError as e:
                    raise CompareError('usage', '%s cannot read link %s: %s' % (flag, rel, e.strerror or e)) from None
                rel_in_bundle = bundle_name / rel
                resolved_norm = Path(os.path.normpath(rel_in_bundle.parent / link_target))
                if Path(link_target).is_absolute() or not resolved_norm.is_relative_to(bundle_name):
                    raise CompareError('usage', '%s contains a symbolic link escaping the .app bundle: %s -> %s' % (flag, rel, link_target))
                h.update(('L %s -> %s\n' % (rel, link_target)).encode())
                if dst_entry is not None:
                    os.symlink(link_target, dst_entry)
                continue
            try:
                child_fd = os.open(entry.name, open_flags, dir_fd=dfd)
            except OSError as e:
                if e.errno in (errno.ELOOP, errno.ENOTDIR):
                    raise CompareError('usage', '%s changed to a symbolic link during validation: %s' % (flag, rel)) from None
                raise CompareError('usage', '%s cannot read %s: %s' % (flag, rel, e.strerror or e)) from None
            try:
                cst = os.fstat(child_fd)
                if stat.S_ISDIR(cst.st_mode):
                    h.update(('D %s\n' % rel).encode())
                    if dst_entry is not None:
                        dst_entry.mkdir(mode=0o755)
                    walk(child_fd, rel, dst_entry, depth + 1)
                elif stat.S_ISREG(cst.st_mode):
                    fh = hashlib.sha256()
                    out_f = None
                    try:
                        if dst_entry is not None:
                            out_fd = os.open(str(dst_entry), os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC,
                                             0o644 | (cst.st_mode & 0o111))
                            out_f = os.fdopen(out_fd, 'wb')
                        while True:
                            chunk = os.read(child_fd, 1 << 20)
                            if not chunk:
                                break
                            counts[1] += len(chunk)
                            if counts[1] > MAX_BUNDLE_BYTES:
                                raise CompareError('usage', '%s exceeds the %d MiB bundle size limit' % (flag, MAX_BUNDLE_BYTES >> 20))
                            if budget is not None:
                                budget[0] += len(chunk)
                                if budget[0] > budget[1]:
                                    raise CompareError('usage', 'staged compare inputs exceed the %d bytes total staging limit; pass --max-stage-mb MB to raise the cap' % budget[1])
                            fh.update(chunk)
                            if out_f is not None:
                                out_f.write(chunk)
                    finally:
                        if out_f is not None:
                            out_f.close()
                    after = os.fstat(child_fd)
                    if (after.st_size, after.st_mtime_ns, after.st_ctime_ns) != (cst.st_size, cst.st_mtime_ns, cst.st_ctime_ns):
                        raise CompareError('usage', '%s changed while snapshotting %s' % (flag, rel))
                    h.update(('F %s %d %s\n' % (rel, cst.st_size, fh.hexdigest())).encode())
                else:
                    raise CompareError('usage', '%s contains a special file: %s' % (flag, rel))
            finally:
                os.close(child_fd)

    walk(root_fd, Path('.'), dst_dir, 0)
    if stats is not None:
        stats['bytes'] = counts[1]
    return h.hexdigest()[:16]


def validate_app_bundle(raw_path, flag, cwd=None):
    """Validate a simulator .app bundle via descriptor-based traversal; return (abs_path, content_fingerprint)."""
    target = _anchor_path(raw_path, flag, cwd)
    if not target.name.endswith('.app') or len(target.name) <= 4:
        raise CompareError('usage', '%s must be a .app bundle directory (got %s)' % (flag, raw_path))
    root_fd = _open_no_symlinks(target, flag)
    try:
        fp = _walk_bundle_fd(root_fd, Path(target.name), flag, raw_path, dst_dir=None)
    finally:
        os.close(root_fd)
    return str(target), fp


def _plan_app_bundle(raw_path, flag, cwd=None):
    """Validate and measure a .app bundle's total regular-file bytes without writing anything."""
    target = _anchor_path(raw_path, flag, cwd)
    if not target.name.endswith('.app') or len(target.name) <= 4:
        raise CompareError('usage', '%s must be a .app bundle directory (got %s)' % (flag, raw_path))
    stats = {'bytes': 0}
    root_fd = _open_no_symlinks(target, flag)
    try:
        _walk_bundle_fd(root_fd, Path(target.name), flag, raw_path, dst_dir=None, stats=stats)
    finally:
        os.close(root_fd)
    return target, stats['bytes']


def snapshot_app_bundle(raw_path, flag, stage_dir, cwd=None, *, budget=None):
    """Pin and snapshot a .app bundle once from a single descriptor walk; return (orig_path, snap_path, content_fingerprint)."""
    target = _anchor_path(raw_path, flag, cwd)
    if not target.name.endswith('.app') or len(target.name) <= 4:
        raise CompareError('usage', '%s must be a .app bundle directory (got %s)' % (flag, raw_path))
    stage_parent = Path(stage_dir)
    stage_parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    snap_bundle = stage_parent / target.name
    root_fd = _open_no_symlinks(target, flag)
    try:
        fp = _walk_bundle_fd(root_fd, Path(target.name), flag, raw_path, dst_dir=snap_bundle, budget=budget)
    finally:
        os.close(root_fd)
    return str(target), str(snap_bundle), fp


def _copy_flow_tree_fd(src_fd, dst_dir, *, skip_names=frozenset(), skip_paths=frozenset(), src_root=None, budget=None):
    """Copy (or measure when dst_dir is None) a bounded tree of regular files/directories from an open dir_fd without following symlinks."""
    counts = [0, 0]   # [entries, bytes]
    open_flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC

    def walk(dfd, rel_dir, out_dir, depth):
        if depth > FLOW_STAGE_DEPTH:
            raise CompareError('usage', '--flow tree exceeds depth limit (%d)' % FLOW_STAGE_DEPTH)
        if out_dir is not None:
            out_dir.mkdir(mode=0o755, exist_ok=True)
        with os.scandir(dfd) as it:
            entries = sorted(it, key=lambda e: e.name)
        for entry in entries:
            if entry.name in skip_names or entry.name.endswith('.app'):
                continue
            rel = Path(entry.name) if rel_dir == Path('.') else rel_dir / entry.name
            if src_root is not None and str(src_root / rel) in skip_paths:
                continue
            if entry.is_symlink():
                continue
            counts[0] += 1
            if counts[0] > FLOW_STAGE_FILES:
                raise CompareError('usage', '--flow tree exceeds %d file limit' % FLOW_STAGE_FILES)
            try:
                cfd = os.open(entry.name, open_flags, dir_fd=dfd)
            except OSError:
                continue
            try:
                cst = os.fstat(cfd)
                dst_entry = (out_dir / entry.name) if out_dir is not None else None
                if stat.S_ISDIR(cst.st_mode):
                    walk(cfd, rel, dst_entry, depth + 1)
                elif stat.S_ISREG(cst.st_mode):
                    if not (cst.st_mode & 0o044):
                        continue
                    if dst_entry is None:
                        counts[1] += cst.st_size
                        if counts[1] > FLOW_STAGE_BYTES:
                            raise CompareError('usage', '--flow tree exceeds %d MiB limit' % (FLOW_STAGE_BYTES >> 20))
                        continue
                    out_fd = os.open(str(dst_entry), os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW | os.O_CLOEXEC, 0o644)
                    with os.fdopen(out_fd, 'wb') as out_f:
                        while True:
                            chunk = os.read(cfd, 1 << 20)
                            if not chunk:
                                break
                            counts[1] += len(chunk)
                            if counts[1] > FLOW_STAGE_BYTES:
                                raise CompareError('usage', '--flow tree exceeds %d MiB limit' % (FLOW_STAGE_BYTES >> 20))
                            if budget is not None:
                                budget[0] += len(chunk)
                                if budget[0] > budget[1]:
                                    raise CompareError('usage', 'staged compare inputs exceed the %d bytes total staging limit; pass --max-stage-mb MB to raise the cap' % budget[1])
                            out_f.write(chunk)
            finally:
                os.close(cfd)

    walk(src_fd, Path('.'), dst_dir, 0)
    return counts[1]


def _flow_tree_root(target, data):
    home = Path.home().resolve()
    maestro_root = next((p for p in target.parents if p.name == '.maestro'), None)
    if maestro_root and maestro_root != Path('/') and maestro_root != home and maestro_root not in home.parents:
        return maestro_root
    if b'runFlow' in data:
        parent = target.parent
        if parent not in (Path('/'), home, Path('/tmp'), Path('/dev/shm')) and parent not in home.parents:
            return parent
    return None


def _plan_flow_input(raw_path, cwd=None, skip_paths=()):
    """Validate and measure a flow file (and its .maestro/runFlow tree) without writing anything."""
    target = _anchor_path(raw_path, '--flow', cwd)
    if target.suffix not in ('.yaml', '.yml'):
        raise CompareError('usage', '--flow takes a .yaml or .yml file (got %s)' % raw_path)
    fd = _open_no_symlinks(target, '--flow')
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise CompareError('usage', '--flow must be a regular file: %s' % raw_path)
        if st.st_size > MAX_FLOW_BYTES:
            raise CompareError('usage', '--flow file exceeds %d bytes: %s' % (MAX_FLOW_BYTES, raw_path))
        data = b''
        while True:
            chunk = os.read(fd, 1 << 20)
            if not chunk:
                break
            data += chunk
            if len(data) > MAX_FLOW_BYTES:
                raise CompareError('usage', '--flow file exceeds %d bytes: %s' % (MAX_FLOW_BYTES, raw_path))
    finally:
        os.close(fd)
    tree_root = _flow_tree_root(target, data)
    total = len(data)
    if tree_root is not None:
        tfd = _open_no_symlinks(tree_root, '--flow')
        try:
            total = max(total, _copy_flow_tree_fd(tfd, None, skip_names=frozenset({'.git'}),
                                                  skip_paths=frozenset(skip_paths), src_root=tree_root))
        finally:
            os.close(tfd)
    return target, tree_root, total


def _prepare_stage_parent(input_roots, planned_bytes, stage_cap):
    """Check aggregate staging budget, reject TMPDIR inside any input tree, and verify free stage space before copying."""
    if planned_bytes > stage_cap:
        cap_mb = stage_cap / float(1 << 20)
        need_mb = planned_bytes / float(1 << 20)
        raise CompareError(
            'usage',
            'staged compare inputs total %d bytes (%.2f MiB), exceeding the %d bytes (%.2f MiB) staging limit; '
            'pass --max-stage-mb MB to raise the cap' % (planned_bytes, need_mb, stage_cap, cap_mb),
        )
    try:
        tmp_parent = Path(tempfile.gettempdir()).resolve()
    except OSError as e:
        raise CompareError('infra', 'cannot resolve compare staging directory: %s' % (e.strerror or e), code=40) from None
    for inp in input_roots:
        resolved_inp = Path(inp).resolve()
        if tmp_parent == resolved_inp or tmp_parent.is_relative_to(resolved_inp):
            raise CompareError(
                'usage',
                'refusing to stage compare inputs inside an input tree (TMPDIR=%s is inside %s); '
                'set TMPDIR to a private directory outside the inputs' % (tmp_parent, resolved_inp),
            )
    if planned_bytes > 0 and hasattr(os, 'statvfs'):
        try:
            stvfs = os.statvfs(str(tmp_parent))
            free_bytes = stvfs.f_bavail * stvfs.f_frsize
        except OSError as e:
            raise CompareError('infra', 'cannot check free space in stage directory %s: %s' % (tmp_parent, e.strerror or e), code=40) from None
        if free_bytes < planned_bytes:
            raise CompareError(
                'infra',
                'insufficient space in stage directory %s (%d MiB free, need %d MiB)' % (
                    tmp_parent, free_bytes >> 20, (planned_bytes + (1 << 20) - 1) >> 20),
                code=40,
            )
    return tmp_parent


def validate_flow_file(raw_path, cwd=None):
    """Validate a .yaml/.yml flow file without following symlinks; return its absolute path."""
    target = _anchor_path(raw_path, '--flow', cwd)
    if target.suffix not in ('.yaml', '.yml'):
        raise CompareError('usage', '--flow takes a .yaml or .yml file (got %s)' % raw_path)
    fd = _open_no_symlinks(target, '--flow')
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise CompareError('usage', '--flow must be a regular file: %s' % raw_path)
        if st.st_size > MAX_FLOW_BYTES:
            raise CompareError('usage', '--flow file exceeds %d bytes: %s' % (MAX_FLOW_BYTES, raw_path))
    finally:
        os.close(fd)
    return str(target)


def snapshot_flow_input(raw_path, stage_dir, cwd=None, skip_paths=(), *, budget=None):
    """Pin and snapshot a validated flow file (and its .maestro/runFlow tree when applicable) once."""
    target = _anchor_path(raw_path, '--flow', cwd)
    if target.suffix not in ('.yaml', '.yml'):
        raise CompareError('usage', '--flow takes a .yaml or .yml file (got %s)' % raw_path)
    fd = _open_no_symlinks(target, '--flow')
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise CompareError('usage', '--flow must be a regular file: %s' % raw_path)
        if st.st_size > MAX_FLOW_BYTES:
            raise CompareError('usage', '--flow file exceeds %d bytes: %s' % (MAX_FLOW_BYTES, raw_path))
        data = b''
        while True:
            chunk = os.read(fd, 1 << 20)
            if not chunk:
                break
            data += chunk
            if len(data) > MAX_FLOW_BYTES:
                raise CompareError('usage', '--flow file exceeds %d bytes: %s' % (MAX_FLOW_BYTES, raw_path))
        after = os.fstat(fd)
        if (after.st_size, after.st_mtime_ns, after.st_ctime_ns) != (st.st_size, st.st_mtime_ns, st.st_ctime_ns):
            raise CompareError('usage', '--flow file changed during validation: %s' % raw_path)
    finally:
        os.close(fd)

    flow_stage = Path(stage_dir) / 'flow'
    flow_stage.mkdir(mode=0o700, parents=True, exist_ok=True)
    tree_root = _flow_tree_root(target, data)

    if tree_root is not None:
        rel_target = target.relative_to(tree_root)
        tfd = _open_no_symlinks(tree_root, '--flow')
        try:
            _copy_flow_tree_fd(tfd, flow_stage, skip_names=frozenset({'.git'}),
                               skip_paths=frozenset(skip_paths), src_root=tree_root, budget=budget)
        finally:
            os.close(tfd)
        snap_flow = flow_stage / rel_target
        snap_flow.parent.mkdir(mode=0o755, parents=True, exist_ok=True)
    else:
        if budget is not None:
            budget[0] += len(data)
            if budget[0] > budget[1]:
                raise CompareError('usage', 'staged compare inputs exceed the %d bytes total staging limit; pass --max-stage-mb MB to raise the cap' % budget[1])
        snap_flow = flow_stage / target.name

    out_fd = os.open(str(snap_flow), os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW | os.O_CLOEXEC, 0o644)
    with os.fdopen(out_fd, 'wb') as out_f:
        out_f.write(data)
    return str(target), str(snap_flow)


# ---------------------------------------------------------------------------------------------- refs and native changes

def git(args, cwd=None):
    p = subprocess.run(['git'] + args, capture_output=True, text=True, cwd=cwd, timeout=60)
    if p.returncode != 0:
        raise CompareError('usage', 'git %s: %s' % (' '.join(args[:2]), (p.stderr or p.stdout).strip()[:200]))
    return p.stdout


def resolve(ref, cwd=None):
    if not re.fullmatch(r'[A-Za-z0-9._/@^~-]{1,200}', ref) or ref.startswith('-'):
        raise CompareError('usage', 'a ref is a branch, a tag or a commit id (got %r)' % ref[:60])
    return git(['rev-parse', '--verify', ref + '^{commit}'], cwd).strip()


def package_deps(sha, cwd=None):
    try:
        data = json.loads(git(['show', '%s:package.json' % sha], cwd))
    except (CompareError, ValueError):
        return {}
    return {k: v for key in DEP_KEYS for k, v in (data.get(key) or {}).items()}


def native_changes(base_sha, head_sha, cwd=None):
    """what the head changes that a JavaScript-only compare would not run: native paths, and added, removed or re-versioned packages
    (it cannot know which have native code, so every changed one is listed and counts)"""
    names = git(['diff', '--name-only', base_sha, head_sha], cwd).splitlines()
    native = [n for n in names if any(n.startswith(p) or os.path.basename(n).startswith(p) for p in NATIVE_PATHS)]
    a, b = package_deps(base_sha, cwd), package_deps(head_sha, cwd)
    deps = sorted(k for k in set(a) | set(b) if a.get(k) != b.get(k))
    return native, deps


# ---------------------------------------------------------------------------------------------- reading a pass

def read_pass(directory):
    """{n: {'png': bytes, 'meta': {...}, 'labels': [{label, x, y}]}} from DIRECTORY/observe"""
    out = {}
    obs = Path(directory) / 'observe'
    for j in sorted(obs.glob('*.json')) if obs.is_dir() else ():
        try:
            meta = json.loads(j.read_text())
            png = j.with_suffix('.png').read_bytes()
        except (OSError, ValueError):
            continue
        labels = [{'label': r.get('label') or '<%s>' % r.get('role'), 'x': float(r['c'][0]), 'y': float(r['c'][1])}
                  for r in meta.get('rows', []) if r.get('c')]
        out[int(meta['n'])] = {'png': png, 'meta': meta, 'labels': labels}
    return out


def grow(regions, w, h, by=NOISE_GROW):
    return [{'x': max(0, g['x'] - by), 'y': max(0, g['y'] - by), 'w': min(w, g['x'] + g['w'] + by) - max(0, g['x'] - by),
             'h': min(h, g['y'] + g['h'] + by) - max(0, g['y'] - by)} for g in regions]


def mask_list(boxes):
    return [('noise', (g['x'], g['y'], g['w'], g['h'])) for g in boxes]


def tree_change(diff, noise_labels):
    """the rows added, removed or moved between A and B, except labels that were already unstable between A1 and A2"""
    shapes = {shape(x) for x in noise_labels if re.search(r'\d', x)}   # a label that carried a number and was unstable: any other value of it is too

    def keep(names):
        return [x for x in names if re.sub(r' x\d+$', '', x) not in noise_labels and shape(re.sub(r' x\d+$', '', x)) not in shapes]
    moved = [m for m in diff['moved'] if m['label'] not in noise_labels]
    return {'added': keep(diff['added']), 'removed': keep(diff['removed']), 'moved': moved}


def noise_label_set(diff):
    return {re.sub(r' x\d+$', '', x) for x in diff['added'] + diff['removed']} | {m['label'] for m in diff['moved']}


def shape(label):
    """a label with its numbers blanked: 'clock 20:42:09' and 'clock 20:42:11' are one thing that changes (a clock, a count, a price)"""
    return re.sub(r'\d+', '#', label)


def compare_steps(a1, a2, b, pixels='measured', masks=('status-bar', 'home-indicator')):
    """per step (the steps B ran, and any A1 had): tree and pixel changes of A1 against B, noise left out"""
    base_masks = LD.parse_masks(list(masks))
    steps, noise_steps = [], 0
    for n in sorted(set(a1) | set(b)):
        row = {'n': n, 'cmd': (b.get(n) or a1.get(n))['meta'].get('cmd'), 'tree': {'added': [], 'removed': [], 'moved': []}, 'pixels': None}
        if n not in a1 or n not in b:
            row.update(verdict=CHANGED, why='the step ran on %s only' % ('the head' if n in b else 'the base'))
            steps.append(row)
            continue
        x, y = a1[n], b[n]
        noise_l, noise_boxes = set(), []
        if n in a2:
            d12 = LD.diff_labels(x['labels'], a2[n]['labels'], base_masks)
            noise_l = noise_label_set(d12)
        row['tree'] = tree_change(LD.diff_labels(x['labels'], y['labels'], base_masks), noise_l)
        if pixels == 'measured':
            dx, dy = LD.decode_png(x['png']), LD.decode_png(y['png'])
            if not dx or not dy or dx[:2] != dy[:2]:
                row['pixels'] = {'comparable': False, 'why': 'a picture cannot be read or the sizes differ'}
            else:
                w, h = dx[0], dx[1]
                if n in a2 and (d2 := LD.decode_png(a2[n]['png'])) and d2[:2] == (w, h):
                    noise_boxes = grow(LD.diff_regions(dx[2], d2[2], w, h, base_masks)['regions'], w, h)
                dd = LD.diff_regions(dx[2], dy[2], w, h, base_masks + mask_list(noise_boxes))
                row['pixels'] = {'comparable': True, 'changed_pct': dd['changed_pct'], 'regions': dd['regions'], 'noise_regions': len(noise_boxes),
                                'noise_pct': round(100.0 * min(1.0, sum(g['w'] * g['h'] for g in noise_boxes) / float(w * h)), 2)}
                row['_rgba'] = (w, h, dx[2], dy[2])
        if noise_l or noise_boxes:
            noise_steps += 1
        changed = bool(row['tree']['added'] or row['tree']['removed'] or row['tree']['moved'] or (row['pixels'] or {}).get('regions'))
        row['verdict'] = CHANGED if changed else SAME
        steps.append(row)
    return steps, noise_steps


# ---------------------------------------------------------------------------------------------- approval

def load_approvals(path):
    """[{step, region?, labels?}] from a JSON or YAML file naming the changes a reviewer accepted"""
    try:
        text = Path(path).read_text()
        try:
            data = json.loads(text)
        except ValueError:
            import yaml
            data = yaml.safe_load(text)
    except (OSError, Exception) as e:   # an unreadable file is a usage error, not a pass
        raise CompareError('usage', '--approve: cannot read %s (%s)' % (path, str(e)[:100])) from None
    items = data.get('approve') if isinstance(data, dict) else data
    if not isinstance(items, list) or not all(isinstance(i, dict) and isinstance(i.get('step'), int) for i in items):
        raise CompareError('usage', '--approve takes a list of {step: N, region: [x,y,w,h], labels: [...]} (region and labels optional)')
    return items


def inside(g, box):
    x, y, w, h = box
    return g['x'] >= x and g['y'] >= y and g['x'] + g['w'] <= x + w and g['y'] + g['h'] <= y + h


def approve(step, items):
    """True when every change of the step is covered: no region/labels in an item covers the whole step"""
    mine = [i for i in items if i['step'] == step['n']]
    if not mine:
        return False
    if any(not i.get('region') and not i.get('labels') for i in mine):
        return True
    regions = [i['region'] for i in mine if i.get('region')]
    labels = {l for i in mine for l in i.get('labels') or []}
    ok = all(any(inside(g, r) for r in regions) for g in (step['pixels'] or {}).get('regions', []))
    t = step['tree']
    names = [re.sub(r' x\d+$', '', x) for x in t['added'] + t['removed']] + [m['label'] for m in t['moved']]
    return ok and all(n in labels for n in names)


# ---------------------------------------------------------------------------------------------- result and files

def write_files(out, steps, header):
    out = Path(out)
    tiles = []
    total = 0
    for s in steps:
        rgba = s.pop('_rgba', None)
        d = out / 'steps' / ('%02d' % s['n'])
        d.mkdir(parents=True, exist_ok=True)
        (d / 'tree.txt').write_text('\n'.join(['+ ' + x for x in s['tree']['added']] + ['- ' + x for x in s['tree']['removed']] +
                                              ['~ %s %s -> %s' % (m['label'], m['from'], m['to']) for m in s['tree']['moved']]) + '\n')
        if rgba and s['verdict'] != SAME:
            w, h, old, new = rgba
            files = {'base.png': IMG.write_png(w, h, old), 'head.png': IMG.write_png(w, h, new)}
            diff = IMG.diff_picture(old, new, w, h, s['pixels']['regions'])
            files['diff.png'] = IMG.write_png(w, h, diff)
            sw, sh, sbs = IMG.side_by_side([old, new, diff], w, h)
            files['side-by-side.png'] = IMG.write_png(sw, sh, sbs)
            for name, data in files.items():
                (d / name).write_bytes(data)
                total += len(data)
        if rgba:
            w, h, old, new = rgba
            tw, th, pair = IMG.side_by_side([old, new], w, h)
            tiles.append(IMG.shrink(pair, tw, th, 4))
    sheet = IMG.contact_sheet(tiles)
    if sheet:
        (out / 'contact-sheet.png').write_bytes(sheet)
        total += len(sheet)
    return total


def report_lines(res):
    target_kind = 'flow' if res.get('flow') else 'recipe'
    target_name = Path(res['flow']).name if res.get('flow') else res.get('recipe')
    lines = ['frostline compare %s (%s) -> %s (%s) with %s %s: %s' % (res['base']['ref'], res['base']['sha'][:8], res['head']['ref'],
                                                                       res['head']['sha'][:8], target_kind, target_name, res['verdict'].upper())]
    if res.get('noise', {}).get('steps_unstable'):
        lines.append('noise: %d step(s) differed between the two base runs and were left out where they differ' % res['noise']['steps_unstable'])
    bad = [s for s in res.get('steps', []) if s['verdict'] in (CHANGED, APPROVED)]
    for s in bad[:20]:
        t = s['tree']
        what = []
        if t['added']:
            what.append('added %s' % ', '.join(t['added'][:3]))
        if t['removed']:
            what.append('removed %s' % ', '.join(t['removed'][:3]))
        if t['moved']:
            what.append('moved %s' % ', '.join(m['label'] for m in t['moved'][:3]))
        px = (s.get('pixels') or {})
        if px.get('regions'):
            what.append('%d pixel region(s), %.2f%% of the screen' % (len(px['regions']), px['changed_pct']))
        if s.get('why'):
            what.append(s['why'])
        lines.append('step %d (%s) %s: %s' % (s['n'], s.get('cmd'), s['verdict'], '; '.join(what) or 'changed'))
    if len(bad) > 20:
        lines.append('... %d more changed steps (result.json)' % (len(bad) - 20))
    if res.get('error'):
        lines.append(res['error'])
    if res.get('next'):
        lines.append('next: ' + res['next'])
    return lines[:30]


# ---------------------------------------------------------------------------------------------- the run

def default_out(o, base_sha, head_sha):
    raw_name = o.get('recipe') or (Path(o['flow']).stem if o.get('flow') else 'compare')
    safe_name = re.sub(r'[^A-Za-z0-9._-]+', '-', raw_name).strip('-') or 'compare'
    return 'frostline-compare-%s-%s-%s' % (safe_name[:64], base_sha[:7], head_sha[:7])


def trust_flags(o, sha):
    """`dev --trust-source COMMIT` for the pass whose ref is that commit: every --trust-source of compare names one commit (a prefix is enough)"""
    return ['--trust-source', sha] if sha and any(sha.startswith(t) for t in o.get('trust_source') or []) else []


def _run_target(o, cli, d, label, ref, flow_path=None, include_app=False):
    if flow_path:
        cmd = ['flow', flow_path, '--output', str(d), '--observe']
        kind_label = 'flow %s' % Path(flow_path).name
    else:
        cmd = ['recipe', o['recipe'], '--output', str(d), '--observe'] + (['--app', o['app']] if include_app and o.get('app') else [])
        kind_label = 'recipe %s' % o['recipe']
    began = time.monotonic()
    rc, res = cli(cmd)
    if rc != 0:
        failure = res.get('failure') or res.get('recipe') or {}
        raise CompareError('recipe-failed', 'the %s failed on %s (%s): %s' % (kind_label, ref, label, str(res.get('message') or failure)[:240]),
                           code=11, ref=ref, run=label)
    elapsed = round(time.monotonic() - began, 1)
    obs = read_pass(d)
    if not obs:
        raise CompareError('infra', 'the %s ran but no step left a picture (is this kit older than `--observe`?)' % kind_label, code=40)
    return elapsed, obs


def _needs_full_start(res):
    """True when `relaunch --app` reports any full-start-needed condition (services, WebKit, Metal, no device host)."""
    return isinstance(res, dict) and (res.get('needs') == 'down + up' or res.get('error') == 'metal-mismatch')


def app_passes(o, cli, out, say, base_app, head_app, flow_path=None, timings=None):
    """zero-config .app bundle compare: base (a1), base (a2), head (b), with no .frostline/project.yaml and no packager."""
    seen = {}
    stop = time.monotonic() + o['deadline'] if o.get('deadline') else None
    for label, app_path in (('a1', base_app), ('a2', base_app), ('b', head_app)):
        if stop and time.monotonic() > stop:
            raise CompareError('timeout', 'the %.0f s limit passed before the %s pass; the passes done so far are in %s' % (o['deadline'], label, out), code=5)
        d = Path(out) / 'runs' / label
        d.mkdir(parents=True, exist_ok=True)
        say('compare: %s on %s' % (label, Path(app_path).name))
        began = time.monotonic()
        if label == 'a1':
            rc, res = cli(['up', '--app', app_path, '--dev', '--clear-state'])
            if rc != 0 or not res.get('ok', True):
                raise CompareError('infra', 'up --app %s failed: %s' % (app_path, str(res.get('message') or res.get('error') or rc)[:200]),
                                   code=40, step='up', app=app_path)
        elif label == 'a2':
            rc, res = cli(['relaunch', '--clear-state'])
            if rc != 0 or not res.get('ok', True):
                raise CompareError('infra', 'relaunch --clear-state failed: %s' % str(res.get('message') or res.get('error') or rc)[:200],
                                   code=40, step='relaunch', app=app_path)
        else:
            rc, res = cli(['relaunch', '--app', app_path, '--clear-state'])
            if rc != 0 and _needs_full_start(res):
                rc_down, res_down = cli(['down'])
                if rc_down != 0:
                    raise CompareError('infra', 'down failed before launching %s: %s' % (app_path, str(res_down.get('message') or rc_down)[:200]),
                                       code=40, step='down', app=app_path)
                rc, res = cli(['up', '--app', app_path, '--dev', '--clear-state'])
            if rc != 0 or not res.get('ok', True):
                raise CompareError('infra', 'relaunch --app %s failed: %s' % (app_path, str(res.get('message') or res.get('error') or rc)[:200]),
                                   code=40, step='relaunch', app=app_path)
            if o.get('head_ready'):
                rc_w, res_w = cli(['wait-for', o['head_ready'], '--timeout', '30'])
                if rc_w != 0 or not res_w.get('ok', True):
                    raise CompareError('infra', 'head-ready label %r did not appear: %s' % (o['head_ready'], str(res_w.get('message') or rc_w)[:200]),
                                       code=40, step='wait-for', app=app_path)
        took = {'pass': label, 'app': app_path, 'launch_s': round(time.monotonic() - began, 1)}
        if timings is not None:
            timings.append(took)
        took['recipe_s'], seen[label] = _run_target(o, cli, d, label, Path(app_path).name, flow_path=flow_path, include_app=False)
    return seen


def passes(o, cli, out, say, clean=True, shas=None, timings=None, flow_path=None):
    """run base, base, head: [(label, ref, directory)] in order; returns {label: observations} or raises CompareError"""
    seen = {}
    stop = time.monotonic() + o['deadline'] if o.get('deadline') else None
    for label, ref in (('a1', o['base']), ('a2', o['base']), ('b', o['head'])):
        if stop and time.monotonic() > stop:   # the limit is checked between passes: a pass that has started is not cut
            raise CompareError('timeout', 'the %.0f s limit passed before the %s pass; the passes done so far are in %s' % (o['deadline'], label, out), code=5)
        d = Path(out) / 'runs' / label
        d.mkdir(parents=True, exist_ok=True)
        dev = ['dev', '--ref', ref, '--no-recipe'] + (['--app', o['app']] if o.get('app') else []) + \
              (['--expect-visible', o['head_ready']] if o.get('head_ready') and label == 'b' else []) + \
              (['--backend', o['backend']] if o.get('backend') else []) + trust_flags(o, (shas or {}).get(ref))
        say('compare: %s on %s' % (label, ref))
        began = time.monotonic()
        rc, res = cli(dev)
        took = {'pass': label, 'ref': ref, 'dev_s': round(time.monotonic() - began, 1)}
        pause = res.get('reload_wait_s')
        for stage in res.get('stages') or []:
            if isinstance(stage, dict) and stage.get('settle_wait_s') is not None:
                pause = stage['settle_wait_s']
        if pause is not None:
            took['reload_pause_s'] = pause   # the crash guard between two reloads (dev's settle time)
        if timings is not None:
            timings.append(took)
        if rc != 0 or not res.get('ok', True):
            raise CompareError('infra', 'dev --ref %s failed at %s: %s' % (ref, res.get('stopped_at') or res.get('error') or rc,
                                                                          str(res.get('message') or res.get('next') or '')[:200]), code=40, step='dev', ref=ref)
        if clean:
            rc, res = cli(['relaunch', '--clear-state'])
            if rc != 0:
                raise CompareError('infra', 'relaunch --clear-state failed: %s' % str(res.get('message') or rc)[:200], code=40, step='relaunch', ref=ref)
        took['recipe_s'], seen[label] = _run_target(o, cli, d, label, ref, flow_path=flow_path, include_app=True)
    return seen


def compare(o, cli, say, cwd=None, runs=None):
    """returns (exit code, result). `runs` replaces the three passes with {a1, a2, b} observations (tests)"""
    t0 = time.time()
    app_mode = bool(o.get('base_app'))
    stage_cap = o.get('max_stage_bytes') if o.get('max_stage_bytes') is not None else MAX_STAGE_BYTES
    needs_stage = app_mode or bool(o.get('flow'))
    tmp_parent = None
    if needs_stage:
        planned_bytes = 0
        input_roots = []
        plan_skip = [str(Path(o['out']).resolve())] if o.get('out') else []
        if app_mode:
            base_target, base_bytes = _plan_app_bundle(o['base_app'], '--base-app', cwd)
            head_target, head_bytes = _plan_app_bundle(o['head_app'], '--head-app', cwd)
            input_roots.extend([base_target, head_target])
            plan_skip.extend([str(base_target), str(head_target)])
            planned_bytes += base_bytes + head_bytes
        if o.get('flow'):
            _, flow_tree_root, flow_bytes = _plan_flow_input(o['flow'], cwd, skip_paths=plan_skip)
            if flow_tree_root is not None:
                input_roots.append(flow_tree_root)
            planned_bytes += flow_bytes
        tmp_parent = _prepare_stage_parent(input_roots, planned_bytes, stage_cap)
    stage_dir = None
    try:
        stage_root = None
        if needs_stage:
            try:
                stage_dir = tempfile.mkdtemp(prefix='fl-cmp-inputs-', dir=str(tmp_parent))
                os.chmod(stage_dir, 0o700)
            except OSError as e:
                raise CompareError('infra', 'cannot create compare staging directory in %s: %s' % (tmp_parent, e.strerror or e), code=40) from None
            stage_root = Path(stage_dir)
        budget = [0, stage_cap]
        if app_mode:
            try:
                orig_base, snap_base, base_sha = snapshot_app_bundle(o['base_app'], '--base-app', stage_root / 'base', cwd, budget=budget)
                orig_head, snap_head, head_sha = snapshot_app_bundle(o['head_app'], '--head-app', stage_root / 'head', cwd, budget=budget)
            except OSError as e:
                raise CompareError('infra', 'failed to stage app bundles in %s: %s' % (stage_root, e.strerror or e), code=40) from None
            base_info = {'ref': Path(orig_base).name, 'app': orig_base, 'sha': base_sha, 'runs': 2}
            head_info = {'ref': Path(orig_head).name, 'app': orig_head, 'sha': head_sha, 'runs': 1}
        else:
            orig_base = orig_head = snap_base = snap_head = None
            base_sha, head_sha = resolve(o['base'], cwd), resolve(o['head'], cwd)
            native, deps = native_changes(base_sha, head_sha, cwd)
            if native or deps:
                raise CompareError('unsupported', 'head changes native files (%s): ref compare requires matching native builds. '
                                   'Build both refs and compare them with --base-app BASE.app --head-app HEAD.app' %
                                   '; '.join((native[:6] + ['package %s' % d for d in deps[:6]])), code=2,
                                   native=native, packages=deps)
            base_info = {'ref': o['base'], 'sha': base_sha, 'runs': 2}
            head_info = {'ref': o['head'], 'sha': head_sha, 'runs': 1}
        approvals = load_approvals(o['approve']) if o.get('approve') else []
        out = Path(o['out'] or default_out(o, base_sha, head_sha))
        skip_paths = [str(out.resolve())] + [p for p in (orig_base, orig_head) if p] + ([str(stage_root)] if stage_root else [])
        if o.get('flow'):
            try:
                orig_flow, snap_flow = snapshot_flow_input(o['flow'], stage_root, cwd, skip_paths=skip_paths, budget=budget)
            except OSError as e:
                raise CompareError('infra', 'failed to stage flow input in %s: %s' % (stage_root, e.strerror or e), code=40) from None
        else:
            orig_flow = snap_flow = None
        out.mkdir(parents=True, exist_ok=True)
        res = {'ok': False, 'cmd': 'compare', 'mode': 'app' if app_mode else 'ref',
               'recipe': o.get('recipe'), 'base': base_info, 'head': head_info,
               'pixels': o['pixels'], 'artifacts': {'dir': str(out)}}
        if orig_flow:
            res['flow'] = orig_flow
        try:
            timings = []
            if runs is not None:
                seen = runs
            elif app_mode:
                seen = app_passes(o, cli, out, say, snap_base, snap_head, flow_path=snap_flow, timings=timings)
            else:
                seen = passes(o, cli, out, say, shas={o['base']: base_sha, o['head']: head_sha}, timings=timings, flow_path=snap_flow)
            res['passes'] = timings
        except CompareError as e:
            if e.kind == 'recipe-failed':
                nxt = ('frostline flow %s, then compare again' % orig_flow) if orig_flow else ('frostline recipe %s on that ref, then compare again' % o['recipe'])
                res.update(verdict=RECIPE_FAILED, error=e.message, next=nxt)
            elif e.kind == 'infra':
                res.update(verdict=INFRA, error=e.message)
            else:
                raise
            return e.code, finish(res, out, [], o, t0)
    finally:
        if stage_dir is not None:
            shutil.rmtree(stage_dir, ignore_errors=True)
    steps, noise_steps = compare_steps(seen['a1'], seen['a2'], seen['b'], o['pixels'])
    for s in steps:
        if s['verdict'] == CHANGED and approve(s, approvals):
            s['verdict'] = APPROVED
    changed = [s['n'] for s in steps if s['verdict'] == CHANGED]
    res['noise'] = {'steps_unstable': noise_steps, 'pixel_share_pct': max([(x['pixels'] or {}).get('noise_pct', 0) for x in steps] or [0])}
    res['steps'] = steps
    res['changed_steps'] = changed
    res['verdict'] = CHANGED if changed else (APPROVED if any(s['verdict'] == APPROVED for s in steps) else SAME)
    res['ok'] = not changed
    code = EXIT[res['verdict']]
    if o.get('report_only'):
        code = 0
        res['report_only'] = True
    return code, finish(res, out, steps, o, t0)


def finish(res, out, steps, o, t0):
    size = write_files(out, steps, res) if steps else 0
    if size > MAX_OUT_BYTES:
        res['artifacts']['over_cap'] = True
    res['artifacts']['bytes'] = size
    res['took_s'] = round(time.time() - t0, 1)
    for s in steps:
        s.pop('_rgba', None)
    lines = report_lines(res)
    (Path(out) / 'report.md').write_text('\n'.join(lines) + '\n')
    (Path(out) / 'result.json').write_text(json.dumps(res, indent=1))
    res['report'] = lines
    return res
