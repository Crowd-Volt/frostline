"""lab 2 C156: leaf-name dylib lookups reach the runtime's /usr/lib, as on a simulator.

dlopen("libobjc.dylib") (rubicon-objc through ctypes: every BeeWare/Toga app) and any other leaf name fall back to
/usr/lib/<name>. dyld_sim does not prefix that fallback with DYLD_ROOT_PATH (MEASURED t57: tried
'<root>libobjc.dylib', '/usr/lib/libobjc.dylib' (no such file, no dyld cache), 'libobjc.dylib'). On a Mac the
simulator's dyld shared cache answers '/usr/lib/libobjc.dylib' (the runtime's genuine alias
usr/lib/libobjc.dylib -> libobjc.A.dylib, pinned 23F77 manifest). Without a cache, Darling resolves the fallback in the
launch prefix, whose usr/lib holds only host support and the trampolines copy, so the app aborts.

The resource view already carries the runtime's usr/lib (files and genuine aliases). For every top-level
usr/lib/*.dylib entry of the view this writes the missing prefix name as a Darling host link to the view entry
(/Volumes/SystemRoot/<view>/usr/lib/<name>), the form dyld_cache.link_roots uses: a prefix-relative link would clamp
the view's own escaping links at the prefix root. The view's entry resolves to the same file the absolute path loads,
so dyld returns the image it already has (one libobjc image, same handle; MEASURED t57 ObjcAlias57).

Names the prefix has are never replaced. With an admitted dyld cache nothing is linked: the cache's own aliases answer
first, and a disk link could map a second copy of a cached image. FROSTLINE_DYLD_LEAF_ALIASES=0 disables it
(plain or FROSTLINE_CHILD_ENV_ form; launch.py forwards the plain one).
"""
import hashlib
import os
from pathlib import Path

SYSTEM_ROOT = '/Volumes/SystemRoot'
SWITCH = 'FROSTLINE_DYLD_LEAF_ALIASES'
DIRECTORY = 'usr/lib'
# The runtime's own alias (pinned 23F77 manifest entry {"p": "usr/lib/libobjc.dylib", "t": "l", "l": "libobjc.A.dylib"}).
PINNED = {'libobjc.dylib': 'libobjc.A.dylib'}
# Frostline's own libraries among the runtime additions (the Metal layer and the guards)
OWN = 'libFrostline'


def link_own(prefix, view_root, dyld_root):
    """Frostline's own libraries (OWN) under the prefix's /usr/lib, where the phone's libraries do not come from the view.

    The runner and the launcher name each library they insert /usr/lib/<name>, and dyld_sim looks for it under DYLD_ROOT_PATH. That is
    the view, which holds them, except with a runtime that brings its own library cache: there DYLD_ROOT_PATH stays the runtime's own
    root, which has none of them. dyld_sim then tries the name as it stands, in the launch prefix, finds nothing and says nothing: the
    app runs without the Metal layer (MTLCreateSystemDefaultDevice is nil) and without the guards.
    dyld_root: DYLD_ROOT_PATH of the launch. A name the prefix has is never replaced."""
    if dyld_root == SYSTEM_ROOT + str(view_root):
        return {'state': 'skipped', 'reason': 'DYLD_ROOT_PATH is the view'}
    view, destination = Path(view_root) / DIRECTORY, Path(prefix) / DIRECTORY
    linked = []
    for entry in sorted(os.scandir(view), key=lambda e: e.name):
        if not (entry.name.startswith(OWN) and entry.name.endswith('.dylib') and entry.is_file()) or os.path.lexists(destination / entry.name):
            continue
        os.symlink(SYSTEM_ROOT + str(view / entry.name), destination / entry.name)
        linked.append(entry.name)
    return {'state': 'linked', 'view': str(view), 'linked': linked}


def link(prefix, dyld_root, cached=False, enabled=True):
    """enabled: run.py's fl_switch(SWITCH) != '0' (runner env or --child-env FROSTLINE_CHILD_ENV_<SWITCH>)."""
    if not enabled:
        return {'state': 'disabled', 'switch': SWITCH + '=0'}
    if cached:
        return {'state': 'skipped', 'reason': 'dyld cache admitted: its aliases answer /usr/lib leaf lookups'}
    if not dyld_root.startswith(SYSTEM_ROOT + '/'):
        return {'state': 'skipped', 'reason': 'no resource-view DYLD_ROOT_PATH'}
    view = Path(dyld_root[len(SYSTEM_ROOT):]) / DIRECTORY
    destination = Path(prefix) / DIRECTORY
    assert destination.is_dir() and not destination.is_symlink(), 'prefix has no usr/lib directory'
    pinned = {name: (os.readlink(view / name) if (view / name).is_symlink() else None) for name in PINNED}
    linked, kept = [], []
    for entry in sorted(os.scandir(view), key=lambda e: e.name):
        name = entry.name
        if not name.endswith('.dylib') or not entry.is_file():   # follows the view's links; skips dangling names
            continue
        target = destination / name
        if os.path.lexists(target):
            kept.append(name)
            continue
        os.symlink(SYSTEM_ROOT + str(view / name), target)
        linked.append(name)
    return {'state': 'linked', 'view': str(view), 'linked': len(linked), 'kept_prefix_names': kept,
            'pinned_aliases': {n: {'view_link': pinned[n], 'expected': t, 'genuine': pinned[n] == t,
                                   'linked': n in linked} for n, t in PINNED.items()},
            'names_sha': hashlib.sha256('\n'.join(linked).encode()).hexdigest(), 'switch': SWITCH + '=0'}
