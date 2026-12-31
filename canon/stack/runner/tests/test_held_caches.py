"""An app's kept certificate and map caches are used where they lie in the app's saved data on disk, not from a copy in the phone's
memory: the mount helper's `hold`, run.py's hold_caches around it, and what saves, clears and size bounds do with a held folder. On the
real kernel, in a user and mount namespace the test makes; the one who asks and the one who mounts are joined by a real socket."""
import ast
import contextlib
import ctypes
import errno
import importlib.util
import io
import json
import os
import plistlib
import re
import select
import shutil
import signal
import socket
import stat
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from _names import GUEST_HELPERS, guest_helper_ns

SCRIPT = Path(__file__).resolve()
ROOT = SCRIPT.parents[4]
TOOLS = ROOT / 'canon/stack/tools'
sys.path.insert(0, str(TOOLS))
RUN_PY = ROOT / 'runtime/app-runner/run.py'
UNSHARE = ['unshare', '--user', '--map-root-user', '--mount', '--propagation', 'private']
TRUSTD, MAPS = 'private/var/protected/trustd', 'Library/Caches/GeoServices/Resources'
DEVICE, APP = 'dn-0123abcd', 'dev1/com.a'
RUNNER = {'KEEP_GENERATIONS', '_ARCHIVE_IDS', '_ARCHIVE_LOCK', '_PRUNE_LOCK', '_note_archive', 'archive_dir', '_open_archive', '_rm_contents',
          'prune_old_generations', 'carry_device_data', 'APP_GEO_CACHE', 'HELD_CACHES', 'hold_caches', 'held_cache_fault', 'drop_held_cache',
          'SET_ASIDE', 'empty_set_aside',
          'drop_biggest_held', '_load_tool', 'restore_saved', '_cache_folder', 'geo_caches', 'device_cache_merge', '_guest_cache_dir', '_guest_cache_refused', '_stat_at',
          '_copy_fd', '_write_all', '_sig', '_same_entry', '_cost', '_cache_use', 'app_data_restore', 'ICON_GROUP', 'HomeFolders', 'home_rel', 'is_link_at',
          'OLD_SCENE', 'old_scene', 'guest_readlink', 'guest_tree', 'fl_switch', 'forget_voice_load', 'SEED_PLIST_MAX'} | GUEST_HELPERS


def runner():
    """run.py's functions the caches go through, from its source"""
    body = [n for n in ast.parse(RUN_PY.read_text()).body if (isinstance(n, (ast.FunctionDef, ast.ClassDef)) and n.name in RUNNER)
            or (isinstance(n, ast.Assign) and any(getattr(t, 'id', '') in RUNNER or getattr(t, 'id', '').startswith('DEVICE_CACHE')
                                                  for t in n.targets))]
    ns = {**guest_helper_ns(), 'json': json, 'plistlib': plistlib, 'time': time, 'threading': threading, 'select': select, 'signal': signal,
          'importlib': importlib, 're': re, 'sys': sys, 'PROVIDER_ENTRYPOINT': RUN_PY}
    exec(compile(ast.Module(body=body, type_ignores=[]), 'run.py', 'exec'), ns)
    return SimpleNamespace(**ns, ns=ns)


class World:
    """STATE with one app's store and one phone's folder, as a launch leaves them before the runner asks"""

    def __init__(self, tmp, memory=True):
        import frostline_mount as fm
        self.fm, self.state, self.uid = fm, Path(tmp) / 'state', os.getuid()
        self.store, self.geo = self.state / 'appdata' / APP, self.state / 'appdata' / APP / 'geo-cache'
        self.p = self.state / DEVICE / 'p'
        self.home = self.p / 'Users/runner'
        self.list, self.maps = self.home / TRUSTD, self.home / MAPS
        self.geo.mkdir(parents=True)
        self.p.mkdir(parents=True)
        os.chmod(self.state, 0o700)
        fm.IN_HOLDER = True
        if memory:
            assert self.verb('tmpfs', str(self.p), str(256 << 20)) == 0
        fm.MADE.clear()

    def verb(self, *argv):
        said = io.StringIO()
        with contextlib.redirect_stderr(said):
            try:
                return int(self.fm.mount_verb(list(argv), self.state, self.uid, os.getgid()) or 0)
            except SystemExit as stop:
                return int(stop.code or 0)
            finally:
                self.said = said.getvalue()

    def folders(self):
        """both ends of both caches, with a list and a map file on disk"""
        for d in (self.geo / 'trustd', self.geo / 'GeoServices/Resources', self.list, self.maps):
            d.mkdir(parents=True, exist_ok=True)
            d.chmod(0o700)
        (self.geo / 'trustd/valid.sqlite3').write_text('list')
        (self.geo / 'GeoServices/Resources/tiles').write_text('map')
        return self

    def hold(self, cache='trustd', name=APP, device=DEVICE):
        return self.verb('hold', cache, name, device)

    def mounts(self):
        """what is mounted below the phone's folder, by its place there, with its options and file system"""
        rows = [x.split() for x in Path('/proc/self/mountinfo').read_text().splitlines()]
        return {r[4].split(f'/{DEVICE}/', 1)[1]: (r[5], r[r.index('-') + 1]) for r in rows if f'/{DEVICE}/p' in r[4]}

    @contextlib.contextmanager
    def supervisor(self, store=APP, broken=()):
        """the launch's supervisor at the other end of the runner's channel (frostline_tree.ViewMounts), its mounts made here"""
        import frostline_tree as tree
        views = tree.ViewMounts(self.state, self.p, None, store)
        views.mount = lambda argv: SimpleNamespace(returncode=32 if argv[1] in broken else self.verb(*argv), stderr=b'broken' if argv[1] in broken else b'')
        ours, theirs = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)

        def serve():
            with contextlib.suppress(EOFError, OSError):
                while True:
                    views.serve(theirs)
        thread = threading.Thread(target=serve, daemon=True)
        thread.start()
        with os.fdopen(os.dup(ours.fileno()), 'rb') as channel:
            yield channel
        ours.close()
        thread.join(5)
        theirs.close()


def error(call):
    try:
        call()
    except OSError as e:
        return errno.errorcode[e.errno]
    return 'ok'


def probe_the_folder_on_disk_is_the_phones_own(w):
    w.folders()
    (w.list / 'private').mkdir()
    (w.list / 'private/TrustStore').write_text('mine')
    assert [w.hold(), w.hold('maps')] == [0, 0]
    assert (w.list / 'valid.sqlite3').read_text() == 'list' and (w.maps / 'tiles').read_text() == 'map'
    (w.list / 'valid.sqlite3-wal').write_text('w')
    assert (w.geo / 'trustd/valid.sqlite3-wal').read_text() == 'w'   # written where it lies, no copy
    assert (w.list / 'private/TrustStore').read_text() == 'mine'     # the user's own roots are not in the app's cache
    (w.list / 'private/more').write_text('x')
    assert os.listdir(w.geo / 'trustd/private') == []
    got = w.mounts()
    assert sorted(got) == ['p', f'p/Users/runner/{MAPS}', f'p/Users/runner/{TRUSTD}', f'p/Users/runner/{TRUSTD}/private'], got
    for at, (options, _) in got.items():
        assert {'nosuid', 'nodev', 'rw'} <= set(options.split(',')), (at, options)
    assert w.fm.MADE == [str(w.list), str(w.maps)]   # what is undone for an asker that left: each whole cache
    assert w.hold() == 2   # never twice
    assert w.verb('umount', str(w.maps)) == 0 and w.verb('umount', str(w.list)) == 0
    assert sorted(w.mounts()) == ['p'] and os.listdir(w.list) == ['private']   # the phone's plain folder again
    assert [w.hold(), w.hold('maps'), w.verb('umount', str(w.p)), w.mounts()] == [0, 0, 0, {}]   # the teardown takes all with it
    assert (w.geo / 'trustd/valid.sqlite3').read_text() == 'list'


def probe_each_check_of_the_mount_refuses_by_itself(w):
    """the words say which one it was: with one of them gone, a later one would still refuse most of these"""
    w.folders()

    def why(*argv, **named):
        assert w.hold(*argv, **named) == 2, named
        return w.said.partition('refused: ')[2]
    for named in (dict(cache='geod'), dict(name='dev1/.com.a.lock'), dict(name='dev1/../dev1'), dict(device='dn-0123abcde')):
        shutil.copytree(w.state / DEVICE, w.state / 'dn-0123abcde', dirs_exist_ok=True)   # there, and still no name of a phone
        assert why(**named).startswith('hold ') and 'not trustd or maps, DEVICE/APP, dn-<8 hex>' in w.said, w.said
    w.uid += 1
    assert why().startswith('hold runs as the account only'), w.said
    w.uid -= 1
    os.chmod(w.geo / 'trustd', 0o720)
    assert 'may be written by others' in why()
    os.chmod(w.geo / 'trustd', 0o700)
    (w.geo / 'trustd/private').symlink_to(w.state)
    with mock.patch.object(w.fm, 'bind_flags_fd', side_effect=AssertionError('something was attached first')):
        assert why().startswith('private: ')
    (w.geo / 'trustd/private').unlink()
    fd = os.open(w.list, os.O_RDONLY)
    with contextlib.redirect_stderr(io.StringIO()) as said:
        try:
            w.fm.open_own(fd, 'private', os.getuid() + 1)
            raise AssertionError('a folder of another owner was taken')
        except SystemExit:
            assert 'not a directory owned by' in said.getvalue(), said.getvalue()
    os.close(fd)
    assert w.hold('maps') == 0 and 'holds another mount' in why('maps')
    real = w.fm.bind_flags_fd

    def moved_away(sfd, tfd, flags):   # what has the name after the mount is not the folder that was mounted
        rc = real(sfd, tfd, flags)
        os.rename(w.home / 'private/var/protected', w.home / 'private/var/away')
        w.list.mkdir(parents=True)
        return rc
    with mock.patch.object(w.fm, 'bind_flags_fd', moved_away):
        assert w.hold() != 0
    assert str(w.list) not in w.fm.MADE


def probe_a_file_of_another_owner_is_a_fault(w):
    r = runner()
    w.folders()
    fd = os.open(w.geo / 'trustd', os.O_RDONLY)
    assert r.held_cache_fault(fd) is None
    with mock.patch.object(os, 'getuid', return_value=os.getuid() + 1):
        assert 'no plain file or folder of this account: valid.sqlite3' in r.held_cache_fault(fd)
    os.close(fd)


def probe_what_is_refused_leaves_nothing_mounted(w):
    w.folders()
    outside = w.state / 'elsewhere'
    outside.mkdir()
    (outside / 'secret').write_text('s')

    def swapped(path, make):
        aside = path.with_name(path.name + '.aside')
        os.rename(path, aside)
        make(path)
        try:
            return w.hold()
        finally:
            path.unlink() if path.is_symlink() or path.is_file() else shutil.rmtree(path)
            os.rename(aside, path)
    link = lambda p: p.symlink_to(outside)   # noqa: E731
    src, dst = w.geo / 'trustd', w.list
    got = {
        'a link for the kept folder': swapped(src, link),
        'a link above it': swapped(w.geo, link),
        'a file for it': swapped(src, lambda p: p.write_text('x')),
        "a link for the phone's folder": swapped(dst, link),
        'a link above that': swapped(w.home / 'private/var', link),
        'something in the phone\'s folder': swapped(dst, lambda p: (p.mkdir(), (p / 'x').write_text(''))),
        'no such cache': w.hold('geod'),
        'a path for a cache': w.hold('../trustd'),
        'a path for the store': w.hold(name='dev1/../dev1'),
        'a lock for the store': w.hold(name='dev1/.com.a.lock'),
        "the device's shader cache": w.hold(name='dev1/.frostline-indium'),
        'the whole device': w.hold(name='dev1'),
        'a store that is not there': w.hold(name='dev1/com.none'),
        'no device folder': w.hold(device='dn-xyz'),
        'another device folder': w.hold(device='dn-00000000'),
    }
    os.chmod(src, 0o777)
    got['a folder others may write'] = w.hold()
    os.chmod(src, 0o700)
    for where, top in (('store', src), ('phone', dst)):
        with contextlib.suppress(FileNotFoundError):
            (top / 'private').rmdir()   # a refusal later on may have made it
        (top / 'private').symlink_to(outside)
        got[f'a link for private in the {where}'] = w.hold()
        (top / 'private').unlink()
    assert got == dict.fromkeys(got, 2), got
    assert sorted(w.mounts()) == ['p'] and w.fm.MADE == []
    assert w.hold() == 0   # and the plain case still goes


def probe_half_a_mount_is_taken_back(w):
    """the list is in place and the user's own folder in it cannot be put back over it: the phone keeps its plain folder"""
    w.folders()
    (w.list / 'private').mkdir()
    for broken in (dict(return_value=32), dict(side_effect=OSError(errno.ENOMEM, 'no memory'))):
        with mock.patch.object(w.fm, 'bind_fd', **broken):
            try:
                assert w.hold() == 32
            except OSError:
                pass
        assert sorted(w.mounts()) == ['p'] and w.fm.MADE == [] and os.listdir(w.list) == ['private']
    with mock.patch.object(w.fm, 'bind_flags_fd', return_value=None):   # a kernel without mount_setattr
        assert w.hold() == 2


def probe_a_folder_swapped_after_the_look_is_not_mounted(w):
    """the folder that was opened and checked is the one that is bound, whatever has its name by then"""
    w.folders()
    real, src = w.fm.bind_flags_fd, w.geo / 'trustd'

    def swap(sfd, tfd, flags):
        os.rename(src, src.with_name('moved'))
        src.mkdir()
        (src / 'valid.sqlite3').write_text('another')
        return real(sfd, tfd, flags)
    with mock.patch.object(w.fm, 'bind_flags_fd', swap):
        assert w.hold() == 0
    assert (w.list / 'valid.sqlite3').read_text() == 'list'


def probe_no_memory_file_system_no_mount(w):
    """a launch whose folder is on the disk already (FROSTLINE_PREFIX_TMPFS=off) is left alone"""
    w.folders()
    assert w.hold() == 2


def as_account(call):
    """CALL's result from a thread without the powers of the namespace's root: a closed folder is closed to it, as to any account"""
    def powerless():
        assert ctypes.CDLL(None).capset(struct.pack('Ii', 0x20080522, 0), bytes(24)) == 0   # this thread's alone
    with ThreadPoolExecutor(1, initializer=powerless) as thread:
        return thread.submit(call).result()


def start(w, r, claimed=False, **supervisor):
    """what run.py does at a start -> (hold_caches' answer, what was dropped)"""
    record, args = {}, SimpleNamespace(app_data_store=w.store, standby_claim=claimed)
    w.home.mkdir(parents=True, exist_ok=True)
    with w.supervisor(**supervisor) as channel:
        as_account(lambda: r.restore_saved(args, record, channel, w.p, w.home, set(), w.geo))
        assert channel.closed   # from here on nobody can ask for a mount
    assert 'why' not in record['app_data'], record['app_data']
    assert (record['geo_cache']['trustd'] == 'held') is ((record.get('held_caches') or {}).get('trustd') == 'held'), record   # or it was copied
    return record.get('held_caches'), record.get('held_caches_dropped')


def look(w, r):
    """the look the runner takes every 15 s -> what it dropped"""
    dropped = []
    as_account(lambda: r.geo_caches(w.home, w.geo, seed=False, dropped=dropped))
    return [(d['key'], d['why']) for d in dropped]


def nest(top, n):
    """N folders in each other in TOP, the last with a file"""
    at = os.open(top, os.O_RDONLY)
    for _ in range(n):
        os.mkdir('d', 0o700, dir_fd=at)
        at, above = os.open('d', os.O_RDONLY, dir_fd=at), at
        os.close(above)
    os.close(os.open('f', os.O_CREAT | os.O_WRONLY, dir_fd=at))
    os.close(at)


def ends(w):
    """the phone is gone"""
    for at in (w.list, w.maps):
        w.verb('umount', str(at))
    shutil.rmtree(w.home)


def in_memory(w):
    """the files of the home that lie in the phone's memory"""
    dev = os.stat(w.p).st_dev
    return sorted(str(Path(d, f).relative_to(w.home)) for d, _, fs in os.walk(w.home) for f in fs if os.lstat(Path(d, f)).st_dev == dev)


def saved_home(w):
    """a home saved before: the list and a map file in it, as an older kit saved them, the user's own roots and the app's file"""
    for rel, text in ((f'{TRUSTD}/valid.sqlite3', 'old list'), (f'{TRUSTD}/private/TrustStore', 'roots'), (f'{MAPS}/tiles', 'old map'),
                      ('Library/Caches/GeoServices/small', 's'), ('Documents/note', 'n')):
        path = w.store / 'home' / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        os.utime(path, (1, 1))


def probe_a_start_copies_nothing_into_memory(w):
    r = runner()
    w.folders()
    (w.geo / 'trustd').chmod(0o775)   # an older kit's, under a umask of 002
    saved_home(w)
    how, dropped = start(w, r)
    assert (how, dropped) == ({'trustd': 'held', 'GeoServices': 'held'}, []), how
    assert (w.list / 'valid.sqlite3').read_text() == 'list'   # the store's cache, not the older one of the saved home
    assert in_memory(w) == ['Documents/note', 'Library/Caches/GeoServices/small', f'{TRUSTD}/private/TrustStore'], in_memory(w)
    # a save copies neither: the list is where it is kept already, and the saved home keeps only what is the home's own
    assert r.geo_caches(w.home, w.geo, seed=False)['trustd'] == 'held'
    import appdata
    assert appdata.save(w.p, w.store)['saved']
    left = sorted(str(p.relative_to(w.store / 'home')) for p in (w.store / 'home').rglob('*') if p.is_file())
    assert left == ['Documents/note', 'Library/Caches/GeoServices/small', f'{TRUSTD}/private/TrustStore'], left
    assert 'held' not in json.loads((w.store / 'meta.json').read_text())
    assert (w.geo / 'trustd/valid.sqlite3').read_text() == 'list'


def probe_a_home_from_before_brings_its_caches_once(w):
    """a copy made by an older kit has the caches in its home alone"""
    r = runner()
    saved_home(w)
    how, dropped = start(w, r)
    assert (how, dropped) == ({'trustd': 'held', 'GeoServices': 'held'}, []), how
    assert (w.geo / 'trustd/valid.sqlite3').read_text() == 'old list' and (w.geo / 'GeoServices/Resources/tiles').read_text() == 'old map'
    assert not (w.geo / 'trustd/private/TrustStore').exists() and (w.list / 'private/TrustStore').read_text() == 'roots'


def probe_an_empty_folder_at_a_first_start(w):
    how, dropped = start(w, runner())
    assert (how, dropped) == ({'trustd': 'held', 'GeoServices': 'held'}, []), how
    (w.list / 'valid.sqlite3').write_text('fetched')
    assert (w.geo / 'trustd/valid.sqlite3').read_text() == 'fetched'


def probe_no_mount_is_todays_way(w):
    """the supervisor refuses, breaks, or is one of a kit that has no such request: the phone has its list, copied into its memory"""
    r = runner()
    w.folders()
    for path in (w.geo / 'trustd/valid.sqlite3', w.geo / 'GeoServices/Resources/tiles'):
        os.utime(path, (1, 1))
    how, _ = start(w, r, broken=('trustd',))
    assert how == {'trustd': 'no: broken', 'GeoServices': 'held'}, how
    assert (w.list / 'valid.sqlite3').read_text() == 'list' and f'{TRUSTD}/valid.sqlite3' in in_memory(w)
    w.verb('umount', str(w.maps))
    shutil.rmtree(w.home)
    how, _ = start(w, r, store=None)
    assert all(v.startswith('no: this launch keeps no caches on disk') for v in how.values()), how
    assert (w.list / 'valid.sqlite3').read_text() == 'list' and (w.maps / 'tiles').read_text() == 'map'
    # and what the phone writes is saved as before
    (w.list / 'valid.sqlite3').write_text('newer')
    os.utime(w.list / 'valid.sqlite3', (2e9, 2e9))
    with mock.patch.object(r.ns['time'], 'time', return_value=2e9 + 60):
        r.geo_caches(w.home, w.geo, seed=False)
    assert (w.geo / 'trustd/valid.sqlite3').read_text() == 'newer'


def probe_a_kept_folder_that_is_not_sound_is_emptied(w):
    r = runner()
    secret = w.state / 'secret'
    secret.write_text('s')
    how = lambda p: {   # noqa: E731
        'link': lambda: p.symlink_to(secret), 'pipe': lambda: os.mkfifo(p), 'big': lambda: os.truncate(os.open(p, os.O_CREAT | os.O_WRONLY), 2 << 30),
        'closed file': lambda: (p.write_text('x'), p.chmod(0)), 'closed folder': lambda: (p.mkdir(), nest(p, 2), p.chmod(0)),
        '30 folders': lambda: nest(p.parent, 30), '1,500 folders': lambda: nest(p.parent, 1500)}
    for kind, why in (('link', 'no plain file'), ('pipe', 'no plain file'), ('big', 'more than 1024 MiB'), ('closed file', 'closed'),
                      ('closed folder', 'closed'), ('30 folders', 'nested deeper than 24'), ('1,500 folders', 'nested deeper than 24')):
        w.folders()
        how(w.geo / 'trustd/planted')[kind]()
        got, dropped = start(w, r)
        assert got['trustd'] == 'held' and [d['key'] for d in dropped] == ['trustd'] and why in dropped[0]['why'], (kind, got, dropped)
        assert set(os.listdir(w.list)) == {'private'} and 'set_aside' not in dropped[0], kind   # what could be emptied stays where it is
        assert secret.read_text() == 's'
        ends(w)
    r.ns['DEVICE_CACHE_MAX_FILES'], stat_at = 100, r.ns['_stat_at']
    for spread in (False, True, None):   # in one folder, a few in each of many, or folders alone
        w.folders()
        for k in range(400):
            at = w.geo / 'trustd' / (str(k % 20) if spread else '.')
            at.mkdir(exist_ok=True)
            (at / f'f{k}').mkdir() if spread is None else (at / f'f{k}').write_text('')
        r.ns['_stat_at'] = mock.Mock(side_effect=stat_at)
        got, dropped = start(w, r)
        assert got['trustd'] == 'held' and [d['why'] for d in dropped] == ['it holds more than 100 files and folders'], (spread, got, dropped)
        assert r.ns['_stat_at'].call_count < 150, spread   # a start does not wait for all of them
        r.ns['_stat_at'] = stat_at
        ends(w)


def probe_a_cache_too_big_to_empty_in_time_is_set_aside(w):
    """no start waits for it, nothing of it is mounted, and it goes while the phone runs, or while the next one does"""
    r = runner()
    openat, aside = r.ns['_load_tool']('frostline_openat'), lambda: [n for n in os.listdir(w.store) if n.startswith(r.SET_ASIDE)]
    real, waits, nice, load = openat.empty_folder, [], [], r.ns['_load_tool']
    r.ns['_load_tool'] = lambda name: openat if name == 'frostline_openat' else load(name)

    def out_of_time(fd, seconds=float('inf'), rest=0):   # the start's second is over at once; the thread has all the time
        waits.append((seconds, rest))
        if rest:
            nice.append(os.getpriority(os.PRIO_PROCESS, threading.get_native_id()))
        return real(fd, 0 if seconds < 5 else seconds)

    def fill():
        w.folders()
        for k in range(50):
            (w.geo / 'trustd' / str(k)).write_text('')
        (w.geo / 'trustd/link').symlink_to('/etc')
    for late in (False, True):
        fill()
        gate, tidy = threading.Event(), r.empty_set_aside
        r.ns['empty_set_aside'] = lambda store, go=gate, ended=late: (go.wait(20), ended or tidy(store))
        with mock.patch.object(openat, 'empty_folder', out_of_time):
            got, dropped = start(w, r)
            assert got == {'trustd': 'held', 'GeoServices': 'held'} and [d.get('set_aside') for d in dropped] == [True], (got, dropped)
            assert waits == [(1, 0)] and os.listdir(w.list) == ['private'] and len(aside()) == 1, (waits, os.listdir(w.list), aside())
            (w.list / 'valid.sqlite3').write_text('fetched')   # the new folder is the one that is kept
            assert (w.geo / 'trustd/valid.sqlite3').read_text() == 'fetched' and (w.maps / 'tiles').read_text() == 'map'
            if late:   # the phone ended first
                ends(w)
                r.ns['empty_set_aside'] = tidy
                assert start(w, r) == ({'trustd': 'held', 'GeoServices': 'held'}, []) and (w.list / 'valid.sqlite3').read_text() == 'fetched'
            assert [t.daemon for t in threading.enumerate() if t.name == 'set-aside'], 'nobody empties it'
            assert all(t.daemon for t in threading.enumerate() if t.name == 'set-aside')   # a phone that ends does not wait for it
            gate.set()
            for t in threading.enumerate():
                if t.name == 'set-aside':
                    t.join(20)
        assert aside() == [] and sorted(os.listdir(w.geo / 'trustd')) == ['private', 'valid.sqlite3'], (aside(), os.listdir(w.geo / 'trustd'))
        assert waits[1:] == [(float('inf'), 9)], waits   # it leaves the disk to the phone nine tenths of the time
        assert set(nice) == {19} and os.getpriority(os.PRIO_PROCESS, 0) < 19, nice   # and the processor, and it alone
        r.ns['empty_set_aside'] = tidy
        waits.clear()
        ends(w)


def probe_a_cache_that_grows_too_big_while_the_phone_runs(w):
    r = runner()
    w.folders()
    start(w, r)
    dropped = []
    with open(w.list / 'valid.sqlite3') as opened:   # trustd's
        r.geo_caches(w.home, w.geo, seed=False, dropped=dropped)
        assert dropped == [] and (w.geo / 'trustd/valid.sqlite3').exists()
        r.ns['DEVICE_CACHE_QUOTA'] = 60 << 10
        (w.maps / 'grown').write_bytes(b'x' * (70 << 10))
        r.geo_caches(w.home, w.geo, seed=False, dropped=dropped)
        assert [(d['key'], 'while the phone ran' in d['why']) for d in dropped] == [('GeoServices', True)], dropped
        assert os.listdir(w.maps) == [] and (w.list / 'valid.sqlite3').read_text() == 'list'   # the one that grew, not the other
        (w.list / 'grown').write_bytes(b'x' * (70 << 10))
        r.geo_caches(w.home, w.geo, seed=False, dropped=dropped)
        assert [d['key'] for d in dropped] == ['GeoServices', 'trustd'] and os.listdir(w.list) == ['private']
        assert opened.read() == 'list'   # a daemon goes on with the file it has open
    w.verb('umount', str(w.maps))   # one the phone does not hold is the store's own, copied in and out
    (w.geo / 'GeoServices/Resources/big').write_bytes(b'x' * (70 << 10))
    dropped = look(w, r)
    assert [key for key, _ in dropped] == ['trustd'] and (w.geo / 'GeoServices/Resources/big').exists(), dropped


def probe_what_a_phone_hides_is_emptied_while_it_runs(w):
    """a closed folder, folders nested very deep, more files than a look has the time for: the look sees no size, and the cache goes. What
    is mounted in it, the user's own roots, stays."""
    r = runner()
    w.folders()
    (w.list / 'private').mkdir()
    (w.list / 'private/TrustStore').write_text('mine')
    start(w, r)
    (w.maps / 'more').write_bytes(b'x' * (70 << 10))   # the other cache is the bigger one

    def closed():
        (w.list / 'x').mkdir()
        os.truncate(os.open(w.list / 'x/big', os.O_CREAT | os.O_WRONLY), 2 << 30)
        (w.list / 'x').chmod(0)

    def closed_itself():
        (w.list / 'y').write_text('')
        w.list.chmod(0)

    def behind_long_names():   # more letters than a path may have
        at = os.open(w.list, os.O_RDONLY)
        for _ in range(30):
            os.mkdir('n' * 200, 0o700, dir_fd=at)
            at, above = os.open('n' * 200, os.O_RDONLY, dir_fd=at), at
            os.close(above)
        os.truncate(os.open('big', os.O_CREAT | os.O_WRONLY, dir_fd=at), 2 << 30)
        os.close(at)

    def deep():
        nest(w.list, 1500)
        os.truncate(os.open(w.list / 'big', os.O_CREAT | os.O_WRONLY), 2 << 30)
    for hide in (closed, closed_itself, behind_long_names, deep):
        assert look(w, r) == [], hide
        hide()
        got = look(w, r)
        assert [key for key, why in got if 'while the phone ran' in why] == ['trustd'], (hide, got)
        assert os.listdir(w.list) == ['private'] and (w.list / 'private/TrustStore').read_text() == 'mine', hide
        assert (w.maps / 'tiles').read_text() == 'map', hide
    for k in range(400):
        (w.maps / str(k)).write_text('')
    r.ns['DEVICE_CACHE_QUOTA'], stat_at = 100 << 12, r.ns['_stat_at']
    r.ns['_stat_at'] = mock.Mock(side_effect=stat_at)
    assert r._cache_use(w.geo, time.monotonic() + 5) > 100 << 12 and r.ns['_stat_at'].call_count < 110   # enough seen, however many more
    r.ns['_stat_at'] = stat_at
    got = look(w, r)
    assert [key for key, _ in got] == ['GeoServices'] and os.listdir(w.maps) == [], got
    (w.list / 'x').write_text('')
    phones = os.open(w.list, os.O_RDONLY)   # not as the runner opens it, by the store's path: here the roots can be reached
    r.ns['_load_tool']('frostline_openat').empty_folder(phones)
    assert os.listdir(w.list) == ['private'] and (w.list / 'private/TrustStore').read_text() == 'mine'


def probe_what_cannot_be_emptied_ends_no_phone(w):
    r = runner()
    w.folders()
    start(w, r)
    os.truncate(os.open(w.maps / 'big', os.O_CREAT | os.O_WRONLY), 2 << 30)
    r.ns['drop_held_cache'] = mock.Mock(side_effect=RecursionError('too deep'))
    assert look(w, r) == [(None, "not emptied: RecursionError('too deep')")]


def probe_a_phone_from_the_warm_pool_copies(w):
    """its processes run already, with the files they opened: nothing is mounted over them"""
    r = runner()
    w.folders()
    for path in (w.geo / 'trustd/valid.sqlite3', w.geo / 'GeoServices/Resources/tiles'):
        os.utime(path, (1, 1))
    assert start(w, r, claimed=True) == (None, None)
    assert sorted(w.mounts()) == ['p'] and (w.list / 'valid.sqlite3').read_text() == 'list'
    shutil.rmtree(w.home)
    with mock.patch.dict(os.environ, FROSTLINE_HELD_CACHES='0'):   # and neither does one that is told not to
        assert start(w, r) == (None, None)
    assert sorted(w.mounts()) == ['p'] and (w.list / 'valid.sqlite3').read_text() == 'list'


def probe_clear_state_takes_the_mount_along(w):
    r = runner()
    w.folders()
    start(w, r)
    (w.home / 'private/var/protected/other').write_text('the app\'s')
    (w.home / 'Documents').mkdir()
    opened = os.open(w.list / 'valid.sqlite3', os.O_RDWR)
    for k in (1, 2, 3, 4):
        r.archive_dir(w.p, w.home, f'Users/runner.g{k}')
        w.home.mkdir()
        got = r.carry_device_data(w.p, f'Users/runner.g{k}')
        assert got['trustd'] == got['GeoServices'] == 'carried', got
        r.prune_old_generations(w.p, k)
        assert sorted(os.listdir(w.home / 'private/var/protected')) == ['trustd'], k   # what else was there is cleared
        assert os.path.samestat(os.fstat(opened), os.stat(w.list / 'valid.sqlite3')) and os.fstat(opened).st_nlink == 1
        assert (w.maps / 'tiles').read_text() == 'map' and not (w.home / 'Documents').exists()
        assert r.geo_caches(w.home, w.geo, seed=False)['trustd'] == 'held'
    assert not (w.p / 'Users/runner.g1').exists() and (w.geo / 'trustd/valid.sqlite3').read_text() == 'list'
    # a cache that was not carried over stays in the home put aside: what goes with that home is not the cache in the store
    r.archive_dir(w.p, w.home, 'Users/runner.g5')
    w.home.mkdir()
    r.prune_old_generations(w.p, 5 + r.KEEP_GENERATIONS)
    assert (w.geo / 'trustd/valid.sqlite3').read_text() == 'list' and (w.geo / 'GeoServices/Resources/tiles').read_text() == 'map'


NO_MEMORY = {'no_memory_file_system_no_mount'}
PROBES = {k[len('probe_'):]: v for k, v in list(globals().items()) if k.startswith('probe_')}


class HeldCaches(unittest.TestCase):
    def test_on_the_kernel(self):
        if subprocess.run([*UNSHARE, 'true'], capture_output=True, timeout=5).returncode:
            self.skipTest('unprivileged mount namespaces are unavailable')
        for name in PROBES:
            with self.subTest(name), tempfile.TemporaryDirectory() as tmp:
                got = subprocess.run([*UNSHARE, sys.executable, '-B', str(SCRIPT), name, tmp], capture_output=True, text=True, timeout=60)
                self.assertEqual(got.returncode, 0, got.stdout[-2000:] + got.stderr[-3000:])


class WhoMayAsk(unittest.TestCase):
    def test_the_runner_names_a_cache_and_nothing_else(self):
        import frostline_tree as tree
        state = Path('/state')
        done = SimpleNamespace(returncode=0, stderr=b'')
        views = tree.ViewMounts(state, state / 'dn-12345678/p', None, 'dev1/com.a')
        with mock.patch.object(views, 'mount', return_value=done) as mount:
            for words in ([], ['geod'], ['trustd', 'dev2/com.b'], ['trustd', 'dev2/com.b', 'dn-87654321'], ['/etc']):
                with self.subTest(words=words), self.assertRaises(ValueError):
                    views.request(['hold', *words])
            mount.assert_not_called()
            self.assertEqual(views.request(['hold', 'trustd']), [0, ''])
            mount.assert_called_once_with(['hold', 'trustd', 'dev1/com.a', 'dn-12345678'])
            with self.assertRaises(ValueError):
                views.request(['hold', 'trustd'])   # once
        plain = tree.ViewMounts(state, state / 'dn-12345678/p', None)
        with mock.patch.object(plain, 'mount') as mount, self.assertRaises(ValueError):
            plain.request(['hold', 'trustd'])
        mount.assert_not_called()

    def test_the_launch_names_the_store_only_when_the_caches_are_in_it(self):
        source = ast.parse((ROOT / 'canon/stack/runner/launch.py').read_text())
        ns = {'Path': Path}
        exec(compile(ast.Module([n for n in source.body if isinstance(n, ast.FunctionDef) and n.name in ('held_store', 'flag_value')], []), 'launch.py', 'exec'), ns)
        store = '/st/appdata/dev1/com.a'
        for flags, want in ((['--app-data-store', store, '--geo-cache-dir', store + '/geo-cache'], 'dev1/com.a'),
                            (['--app-data-store', store, '--geo-cache-dir', '/st/control/r/geo-cache'], None),
                            (['--geo-cache-dir', '/st/control/r/geo-cache'], None), (['--app-data-store', store], None),
                            (['--app-data-store', '/x/dev1/com.a', '--geo-cache-dir', '/x/dev1/com.a/geo-cache'], None), ([], None)):
            with self.subTest(flags=flags):
                self.assertEqual(ns['held_store']('/st', flags), want)

    def test_the_two_tables_name_the_same_folders(self):
        import frostline_mount as fm
        self.assertEqual({ask: (str(kept), str(rel)) for kept, rel, ask in runner().HELD_CACHES.values()},
                         {ask: (kept, rel) for ask, (kept, rel, _) in fm.HELD_CACHES.items()})

    def test_only_a_held_folder_of_a_phone_may_be_taken_off(self):
        import frostline_mount as fm
        state = Path('/st')
        for path, want in ((f'dn-0123abcd/p/Users/runner/{TRUSTD}', True), (f'dn-0123abcd/p/Users/runner/{MAPS}', True),
                           (f'dn-0123abcd/p/Users/runner/{TRUSTD}/private', False), ('dn-0123abcd/p/Users/runner', False),
                           (f'dn-0123abcd/v/Users/runner/{TRUSTD}', False), (f'sr-0123abcd/p/Users/runner/{TRUSTD}', False),
                           (f'appdata/{TRUSTD}', False), ('', False)):
            with self.subTest(path=path):
                self.assertEqual(fm.is_held(state / path, state), want)
        self.assertFalse(fm.is_held(Path('/elsewhere') / TRUSTD, state))


if __name__ == '__main__':
    probe, where = sys.argv[1], sys.argv[2]
    PROBES[probe](World(where, memory=probe not in NO_MEMORY))
