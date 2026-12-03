"""Build variants for the scoreboard (lab 4 L4-0139, build-stream ask 3): the same flows on an app's Xcode build and on its
Linux-built bundle, side by side.

apps.json: an app may carry `"linux_bundle": "apps/linux-built/<app>/app.tar.gz"` (relative to --linux-root, default the
directory above the scoreboard, i.e. the mirror root; or absolute). The value may be a .tar.gz/.tgz/.tar/.zip holding one
.app, or a .app directory. A `BUILD.md` beside it is the build stream's note (its size and sha256 go into the run's meta).

`run.py --build-variant xcode,linux` adds a twin entry `<name>.linux` for each app with a bundle. The twin has the base app's
flow, fixtures and settings; only the bundle differs. Twins are never in the headline (`summarise` counts the registry only):
they get their own comparison block (`summary.builds`) and a column in the md, the gallery and the history diff. An app without
a Linux bundle shows "—".

lab 4 L4-0142: a .tar.zst bundle unpacks too (zstd on PATH); an app launched by its `installed` block keeps that block's
launch flags on the twin; `"linux_variant": V` adds a launch variant for the twin only.
"""
import hashlib, json, os, shutil, subprocess, tarfile, zipfile
from pathlib import Path

SUFFIX = '.linux'   # `frostline app add --name` takes [0-9A-Za-z.-]+
DASH = '—'


def parse(spec):
    """'xcode,linux' -> ['xcode', 'linux'] (unknown tokens are an error)"""
    v = [x.strip() for x in (spec or 'xcode').split(',') if x.strip()]
    bad = [x for x in v if x not in ('xcode', 'linux')]
    if bad or not v:
        raise SystemExit('--build-variant takes xcode, linux or xcode,linux (got %r)' % spec)
    return v


def is_twin(name):
    return name.endswith(SUFFIX)


def base_name(name):
    return name[:-len(SUFFIX)] if is_twin(name) else name


def _sha256(p):
    h = hashlib.sha256()
    with open(p, 'rb') as f:
        for b in iter(lambda: f.read(1 << 20), b''):
            h.update(b)
    return h.hexdigest()


def _find_app(root):
    """the shallowest *.app directory with an Info.plist under root (exactly one at that depth)"""
    best = None
    for dp, dns, _ in os.walk(root):
        apps = sorted(d for d in dns if d.endswith('.app') and (Path(dp, d) / 'Info.plist').is_file())
        if apps:
            depth = Path(dp).relative_to(root).parts
            if best is None or len(depth) < best[0]:
                best = (len(depth), [str(Path(dp, d)) for d in apps])
            dns[:] = [d for d in dns if not d.endswith('.app')]
    if not best:
        return None, 'no .app with an Info.plist in the bundle'
    if len(best[1]) > 1:
        return None, 'the bundle holds %d apps at one depth' % len(best[1])
    return best[1][0], None


def _safe_members(tf, dest):
    dest = os.path.realpath(dest)
    for m in tf.getmembers():
        target = os.path.realpath(os.path.join(dest, m.name))
        if not (target == dest or target.startswith(dest + os.sep)) or m.isdev():
            raise ValueError('unsafe path in archive: %s' % m.name[:80])
        if m.issym() or m.islnk():
            lt = os.path.realpath(os.path.join(os.path.dirname(target), m.linkname)) if m.issym() else \
                os.path.realpath(os.path.join(dest, m.linkname))
            if not (lt == dest or lt.startswith(dest + os.sep)):
                raise ValueError('link out of the archive: %s' % m.name[:80])
        yield m


def unpack(src, cache):
    """src (archive or .app dir) -> (app_path, info). Archives unpack once into cache/<sha12>/ (kept between runs, so an
    unchanged bundle keeps its path and `frostline app add` keeps the added copy)."""
    src = Path(src)
    info = {'bundle': str(src)}
    if src.is_dir():
        if src.suffix == '.app':
            return str(src), dict(info, kind='app-dir')
        app, err = _find_app(src)
        return app, dict(info, kind='dir', error=err) if err else dict(info, kind='dir')
    if not src.is_file():
        return None, dict(info, error='missing')
    sha = _sha256(src)
    info.update(sha256=sha, bytes=src.stat().st_size)
    dest = Path(cache) / sha[:12]
    done = dest / '.unpacked'
    if not done.is_file():
        if dest.exists():
            shutil.rmtree(dest)
        tmp = dest.with_name(dest.name + '.tmp%d' % os.getpid())
        tmp.mkdir(parents=True)
        try:
            if zipfile.is_zipfile(src):
                with zipfile.ZipFile(src) as z:
                    for n in z.namelist():
                        t = os.path.realpath(os.path.join(tmp, n))
                        if not t.startswith(os.path.realpath(tmp) + os.sep):
                            raise ValueError('unsafe path in archive: %s' % n[:80])
                    z.extractall(tmp)   # I: zip drops symlinks and modes; the build stream ships .tar.gz
            elif src.name.endswith(('.zst', '.tzst')):   # lab 4 L4-0142: the build stream ships that React Native app as .tar.zst
                plain = tmp / '.archive.tar'
                with open(plain, 'wb') as f:
                    subprocess.run(['zstd', '-dcq', str(src)], stdout=f, check=True, timeout=900)
                with tarfile.open(plain) as tf:
                    tf.extractall(tmp, members=list(_safe_members(tf, tmp)))
                plain.unlink()
            else:
                with tarfile.open(src) as tf:
                    tf.extractall(tmp, members=list(_safe_members(tf, tmp)))
        except (OSError, ValueError, tarfile.TarError, zipfile.BadZipFile, subprocess.SubprocessError) as e:
            shutil.rmtree(tmp, ignore_errors=True)
            return None, dict(info, error='unpack failed: %s' % str(e)[:160])
        os.rename(tmp, dest)
        done.write_text(json.dumps({'sha256': sha, 'src': str(src)}))
    app, err = _find_app(dest)
    return app, dict(info, kind='archive', unpacked=str(dest), error=err) if err else dict(info, kind='archive', unpacked=str(dest))


def twins(registry, variants, linux_root, cache):
    """The `<name>.linux` registry entries for --build-variant ... linux, and the meta block that says what was found."""
    meta = {'variants': variants, 'linux': {}}
    out = []
    if 'linux' not in variants:
        return out, meta
    for a in registry:
        lb = a.get('linux_bundle')
        if not lb or a.get('category', 'app') != 'app':
            continue
        src = Path(lb) if os.path.isabs(lb) else Path(linux_root) / lb
        app, info = unpack(src, Path(cache) / a['name'])
        bmd = src.parent / 'BUILD.md' if src.is_file() else src / 'BUILD.md'
        if bmd.is_file():
            info['build_md'] = {'bytes': bmd.stat().st_size, 'sha256': _sha256(bmd)}
        info['registry'] = lb
        meta['linux'][a['name']] = info
        t = {k: v for k, v in a.items() if k not in ('installed', 'app_missing', 'app_registry', 'linux_bundle', 'linux_variant')}
        t.update(name=a['name'] + SUFFIX, build='linux', twin_of=a['name'])
        if a.get('linux_variant'):   # lab 4 L4-0142: a launch variant the Linux build needs (that app's: indiummetal, BUILD.md)
            t['variant'] = '+'.join(x for x in (a.get('variant'), a['linux_variant']) if x)
        inst = a.get('installed') or {}
        if app and not a.get('app') and inst.get('args'):
            # lab 4 L4-0142: an app launched through its installed block (the lab's React Native app: Metro URL + bundle sha) keeps those
            # flags; only the bundle differs. Before, the twin dropped them and launched without its JavaScript
            t['installed'] = {'app': app, 'args': list(inst['args']), 'note': 'the Xcode entry\'s launch flags, the Linux bundle'}
            t['app'] = None
        elif app:
            t['app'] = app
        else:
            t['app_missing'] = info.get('error') or 'no app'
            t['app'] = None
        out.append(t)
    return out, meta


def _cell(r):
    if not r:
        return None
    return {'usable': bool(r.get('usable')), 'core': r.get('core'), 'first_ui_s': r.get('first_ui_s'),
            'outcome': r.get('outcome') or None}


def compare(final, registry):
    """per-app xcode vs linux for every scored app; counts over the apps that have both"""
    apps = [a for a in registry if a.get('category', 'app') == 'app' and not is_twin(a['name'])]
    per, both = {}, []
    for a in apps:
        x, l = final.get(a['name']), final.get(a['name'] + SUFFIX)
        if not l and not a.get('linux_bundle'):
            continue
        per[a['name']] = {'xcode': _cell(x), 'linux': _cell(l)}
        if x and l:
            both.append((a, x, l))
    if not per:
        return None
    n = len(both)
    cnt = lambda rows, f: sum(1 for r in rows if f(r))   # noqa: E731
    xs, ls = [x for _, x, _ in both], [l for _, _, l in both]
    return {'apps_with_linux': n, 'per_app': per,
            'xcode': {'usable': cnt(xs, lambda r: r.get('usable')), 'core_pass': cnt(xs, lambda r: r.get('core') == 'pass')},
            'linux': {'usable': cnt(ls, lambda r: r.get('usable')), 'core_pass': cnt(ls, lambda r: r.get('core') == 'pass')},
            'differ': sorted(a['name'] for a, x, l in both if bool(x.get('usable')) != bool(l.get('usable')) or
                             (x.get('core') == 'pass') != (l.get('core') == 'pass'))}


def short(c):
    """one cell: 'usable yes · core pass · 12.3 s' or '—'"""
    if not c:
        return DASH
    return 'usable %s · core %s · %s' % ('yes' if c['usable'] else 'no', c['core'],
                                         ('%s s' % c['first_ui_s']) if c.get('first_ui_s') is not None else 'no UI')


def md_section(builds):
    if not builds:
        return []
    L = ['## Xcode vs Linux-built', '',
         'The Xcode build is the headline; the Linux-built bundle runs the same flow on the same kit. %d app(s) have both: '
         'Xcode usable %d, core %d; Linux-built usable %d, core %d.%s' % (
             builds['apps_with_linux'], builds['xcode']['usable'], builds['xcode']['core_pass'], builds['linux']['usable'],
             builds['linux']['core_pass'], (' Differ: %s.' % ', '.join(builds['differ'])) if builds['differ'] else ''), '',
         '| App | Xcode usable | Xcode core | Xcode first UI (s) | Linux usable | Linux core | Linux first UI (s) |', '|---|---|---|---|---|---|---|']
    for name, p in builds['per_app'].items():
        cells = []
        for k in ('xcode', 'linux'):
            c = p[k]
            cells += [DASH] * 3 if not c else ['yes' if c['usable'] else 'no', c['core'], str(c['first_ui_s']) if c.get('first_ui_s') is not None else DASH]
        L.append('| %s | %s |' % (name, ' | '.join(cells)))
    return L + ['']
