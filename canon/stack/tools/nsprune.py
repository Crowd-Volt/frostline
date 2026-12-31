#!/usr/bin/env python3
"""lab 4 L4-0095: launch namespace cleanup (dn-XXXXXXXX under the output root, and arm-dnssd/task7-dn-XXXXXXXX).

Every launch (runner/run.sh) creates R/dn-XXXXXXXX/p (the app prefix, usually a tmpfs mount) and R/arm-dnssd/task7-<ns>
(its relocated DNS-SD build). Before L4-0095 nothing removed them: run.sh's EXIT trap only unmounted, so each launch left
one namespace and one build directory behind (MEASURED lab 4: 2,027 namespaces; each is a guest-writable root that every
protection check visits).

  nsprune.py own NS [BUILD_OUT]   run.sh's EXIT trap: remove this launch's namespace and build output
  nsprune.py stale                frostline up (LAUNCH.lock held): remove namespaces left by runs that died or were
                                  killed before their trap ran

A namespace is removed only when ALL hold (otherwise it is kept and counted):
  - its name is dn-[0-9a-f]{8} (task7-dn-[0-9a-f]{8}) directly under the root, it is a directory, not a symlink, and is
    owned by the caller's uid;
  - no mount point is at or below it (/proc/self/mountinfo): a mounted view or tmpfs is never walked;
  - no process has an argv token equal to it or under it (an argv ownership rule), or a cwd/root under it;
  - stale only: it and its p/ were last modified at least 1800 s ago, so a
    namespace another tool has just created and not yet started anything in is never taken;
  - stale only: it is not the prefix namespace of a frostline session whose supervisor is alive (passed with --keep).
Removal never crosses into another file system (lstat st_dev checked per entry). FROSTLINE_NS_PRUNE=off disables both.
stale stops starting new removals after 20 s, so a launch never waits on a large backlog
(MEASURED lab 4: the first prune of 2,097 namespaces, 342 of them full ~250 MB disk prefixes, took longer than 10 min); the rest
is taken by later launches.
Output: one JSON line."""
import json, os, re, stat, sys, time

R = os.environ.get('FROSTLINE_STATE', '/run/ios-linux-lab-1000').rstrip('/')   # canon4.12 r18: installed boxes (lab 4 hard-coded the main lab)
NS = re.compile(r'dn-[0-9a-f]{8}')
TASK7 = re.compile(r'task7-(dn-[0-9a-f]{8})')
STALE_S = 1800.0   # a folder younger than this may be one that a start has just made
SPARE = re.compile(r'\.ns-[0-9a-f]{8}')   # protected/views/.ns-<hex>: the view build folder of R/dn-<hex>


def mounts():
    out = []
    with open('/proc/self/mountinfo') as f:
        for line in f:
            p = line.split()[4]
            out.append(re.sub(r'\\([0-7]{3})', lambda m: chr(int(m.group(1), 8)), p))
    return out


def users():
    """paths in use: every argv token, cwd and root of every process we can see"""
    tokens, places = [], []
    for p in os.listdir('/proc'):
        if not p.isdigit() or int(p) == os.getpid():
            continue
        try:
            tokens += [a.decode(errors='replace') for a in open('/proc/%s/cmdline' % p, 'rb').read().split(b'\0') if a]
        except OSError:
            continue
        for link in ('cwd', 'root'):
            try:
                places.append(os.readlink('/proc/%s/%s' % (p, link)))
            except OSError:
                pass
    return tokens, places


def under(path, root):
    return path == root or path.startswith(root + '/')


def busy(root, mnt, tokens, places):
    if any(under(m, root) for m in mnt):
        return 'mounted'
    if any(under(t, root) for t in tokens):
        return 'process-argv'
    if any(under(p, root) for p in places if p != '/'):
        return 'process-cwd'
    return None


def remove(root):
    """rmtree that never leaves root's file system and never follows symlinks; returns entries it could not remove. Walked and
    removed by folder fd (os.fwalk): a folder below root that becomes a link while the walk runs is removed as a link, and the
    names in the folder it names are never touched"""
    dev = os.lstat(root).st_dev
    failed = 0
    for _dp, dns, fns, dfd in os.fwalk(root, topdown=False, follow_symlinks=False):
        for n in fns + dns:
            try:
                st = os.lstat(n, dir_fd=dfd)
                if st.st_dev != dev:
                    failed += 1
                    continue
                if stat.S_ISDIR(st.st_mode):
                    os.rmdir(n, dir_fd=dfd)
                else:
                    os.unlink(n, dir_fd=dfd)
            except FileNotFoundError:   # removed meanwhile (another prune)
                pass
            except OSError:
                failed += 1
    try:
        os.rmdir(root)
    except FileNotFoundError:
        pass
    except OSError:
        failed += 1
    return failed


def owned_dir(path):
    try:
        st = os.lstat(path)
    except OSError:
        return False
    return stat.S_ISDIR(st.st_mode) and st.st_uid == os.getuid()


def age(path):
    ages = []
    for q in (path, os.path.join(path, 'p')):
        try:
            ages.append(time.time() - os.lstat(q).st_mtime)
        except OSError:
            pass
    return min(ages) if ages else 0


def anything_stale(root: str, keep: list[str]) -> bool:
    """Whether `stale` would have a folder under ROOT to look at more closely: the names and dates alone, no process and no mount table. Nearly every
    start finds none, and then needs no program for it. An answer of yes says only that `stale` is to decide."""
    def names(folder: str, pattern: re.Pattern[str]) -> list[str]:
        try:
            return [os.path.join(folder, n) for n in os.listdir(folder) if pattern.fullmatch(n)]
        except OSError:
            return []
    def gone(name: str) -> bool:
        return not os.path.lexists(os.path.join(root, 'dn-' + name[-8:]))
    left = [p for folder, pattern in (('protected/views', SPARE), ('arm-dnssd', TASK7)) for p in names(os.path.join(root, folder), pattern) if gone(p)]
    return any(p not in keep and age(p) >= STALE_S for p in (*names(root, NS), *left))


def main(argv):
    out = {'mode': argv[0] if argv else None, 'removed': 0, 'kept': {}, 'failed_entries': 0}
    if os.environ.get('FROSTLINE_NS_PRUNE') == 'off':
        out['disabled'] = True
        print(json.dumps(out)); return 0
    t0 = time.monotonic()
    mnt = mounts(); tokens, places = users()

    def take(path, stale_age=None):
        reason = None
        if not owned_dir(path):
            reason = 'not-owned-dir'
        elif stale_age is not None and age(path) < stale_age:
            reason = 'recent'
        else:
            reason = busy(path, mnt, tokens, places)
        if reason:
            out['kept'][reason] = out['kept'].get(reason, 0) + 1
            return False
        out['failed_entries'] += remove(path)
        out['removed'] += 1
        return True

    if argv[:1] == ['own'] and len(argv) in (2, 3):
        ns = argv[1].rstrip('/')
        assert os.path.dirname(ns) == R and NS.fullmatch(os.path.basename(ns)), 'own: not a launch namespace'
        take(ns)
        spare = os.path.join(R, 'protected/views', '.ns-' + os.path.basename(ns)[3:])   # its view build folder (launch.py tree_grant)
        if os.path.lexists(spare):
            take(spare)
        if len(argv) == 3:
            b = argv[2].rstrip('/')
            assert os.path.dirname(b) == R + '/arm-dnssd' and TASK7.fullmatch(os.path.basename(b)) \
                and TASK7.fullmatch(os.path.basename(b)).group(1) == os.path.basename(ns), 'own: not this launch build output'
            take(b)
    elif argv[:1] == ['stale']:
        keep = set(a.rstrip('/') for a in argv[1:] if a.startswith(R + '/'))
        min_age = STALE_S
        names = sorted(n for n in os.listdir(R) if NS.fullmatch(n))
        out['before'] = len(names)
        budget = time.monotonic() + 20.0
        for n in names:
            if time.monotonic() > budget:
                out['budget_left'] = out.get('budget_left', 0) + 1
                continue
            p = os.path.join(R, n)
            if p in keep:
                out['kept']['session'] = out['kept'].get('session', 0) + 1
                continue
            take(p, min_age)
        views = os.path.join(R, 'protected/views')
        for n in sorted(os.listdir(views) if os.path.isdir(views) else []):   # view build folders of namespaces gone
            if SPARE.fullmatch(n) and not os.path.lexists(os.path.join(R, 'dn-' + n[4:])) and time.monotonic() <= budget:
                take(os.path.join(views, n), min_age)
        d = os.path.join(R, 'arm-dnssd')
        builds = sorted(n for n in (os.listdir(d) if os.path.isdir(d) else []) if TASK7.fullmatch(n))
        out['builds_before'] = len(builds)
        removed_ns = out['removed']
        for n in builds:
            if time.monotonic() > budget:
                out['budget_left'] = out.get('budget_left', 0) + 1
                continue
            ns = os.path.join(R, TASK7.fullmatch(n).group(1))
            if ns in keep or os.path.lexists(ns):   # its namespace is kept (busy, recent or a session): keep the build too
                out['kept']['build-of-kept'] = out['kept'].get('build-of-kept', 0) + 1
                continue
            take(os.path.join(d, n), min_age)
        out['builds_removed'] = out['removed'] - removed_ns
        out['removed'] = removed_ns
        out['after'] = len([n for n in os.listdir(R) if NS.fullmatch(n)])
    else:
        print('usage: nsprune.py own NS [BUILD_OUT] | stale [KEEP...]', file=sys.stderr); return 2
    out['seconds'] = round(time.monotonic() - t0, 3)
    print(json.dumps(out, sort_keys=True))
    return 0


if __name__ == '__main__':
    raise SystemExit(main(sys.argv[1:]))
