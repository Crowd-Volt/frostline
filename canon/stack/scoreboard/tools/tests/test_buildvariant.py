"""lab 4 L4-0139: the Linux-built twins (python3 -m pytest tools/tests/test_buildvariant.py, or run it directly)"""
import io, json, os, sys, tarfile, tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import buildvariant as bv   # noqa: E402


def _bundle(root, name='Demo'):
    app = Path(root, 'src', name + '.app')
    app.mkdir(parents=True)
    (app / 'Info.plist').write_text('<plist/>')
    (app / name).write_bytes(b'\0' * 16)
    (app / 'link').symlink_to(name)
    tgz = Path(root, 'apps/linux-built/demo/app.tar.gz')
    tgz.parent.mkdir(parents=True)
    with tarfile.open(tgz, 'w:gz') as tf:
        tf.add(app, arcname=name + '.app')
    (tgz.parent / 'BUILD.md').write_text('')
    return tgz


def test_twins_unpack_and_compare():
    with tempfile.TemporaryDirectory() as d:
        _bundle(d)
        reg = [{'name': 'demo', 'category': 'app', 'linux_bundle': 'apps/linux-built/demo/app.tar.gz', 'installed': {'app': 'x'}},
               {'name': 'other', 'category': 'app'}, {'name': 'probe', 'category': 'probe', 'linux_bundle': 'nope'}]
        tw, meta = bv.twins(reg, ['xcode', 'linux'], d, Path(d, 'cache'))
        assert [t['name'] for t in tw] == ['demo.linux'] and tw[0]['twin_of'] == 'demo' and 'installed' not in tw[0]
        assert tw[0]['app'].endswith('Demo.app') and os.path.islink(Path(tw[0]['app'], 'link'))
        assert meta['linux']['demo']['build_md']['bytes'] == 0 and len(meta['linux']['demo']['sha256']) == 64
        again, _ = bv.twins(reg, ['xcode', 'linux'], d, Path(d, 'cache'))   # an unchanged bundle keeps its path
        assert again[0]['app'] == tw[0]['app']
        assert bv.twins(reg, ['xcode'], d, Path(d, 'cache'))[0] == []
        final = {'demo': {'usable': True, 'core': 'pass', 'first_ui_s': 10.0}, 'other': {'usable': True, 'core': 'fail', 'first_ui_s': 5},
                 'demo.linux': {'usable': True, 'core': 'fail', 'first_ui_s': 12.5}}
        c = bv.compare(final, reg)
        assert c['apps_with_linux'] == 1 and c['differ'] == ['demo'] and 'other' not in c['per_app']
        assert c['xcode']['core_pass'] == 1 and c['linux']['core_pass'] == 0
        md = '\n'.join(bv.md_section(c))
        assert '| demo | yes | pass | 10.0 | yes | fail | 12.5 |' in md
        assert bv.short(None) == bv.DASH


def test_missing_and_unsafe_bundles():
    with tempfile.TemporaryDirectory() as d:
        reg = [{'name': 'gone', 'category': 'app', 'linux_bundle': 'apps/linux-built/gone/app.tar.gz'}]
        tw, meta = bv.twins(reg, ['linux'], d, Path(d, 'cache'))
        assert tw[0]['app'] is None and tw[0]['app_missing'] == 'missing'
        evil = Path(d, 'evil.tar.gz')
        with tarfile.open(evil, 'w:gz') as tf:
            ti = tarfile.TarInfo('../escape')
            ti.size = 1
            tf.addfile(ti, io.BytesIO(b'x'))
        app, info = bv.unpack(evil, Path(d, 'cache2'))
        assert app is None and 'unsafe' in info['error'] and not Path(d, 'escape').exists()


def test_twin_keeps_installed_flags_and_variant():
    with tempfile.TemporaryDirectory() as d:
        _bundle(d)
        reg = [{'name': 'demo', 'category': 'app', 'app': None, 'linux_bundle': 'apps/linux-built/demo/app.tar.gz',
                'linux_variant': 'indiummetal', 'installed': {'app': 'x', 'args': ['--metro-url', 'h:1']}}]
        tw, _ = bv.twins(reg, ['linux'], d, Path(d, 'cache'))
        assert tw[0]['app'] is None and tw[0]['installed']['args'] == ['--metro-url', 'h:1']
        assert tw[0]['installed']['app'].endswith('Demo.app') and tw[0]['variant'] == 'indiummetal'
        assert 'linux_variant' not in tw[0]


def test_zst_bundle():
    import shutil as _sh, subprocess as _sp
    if not _sh.which('zstd'):
        return
    with tempfile.TemporaryDirectory() as d:
        tgz = _bundle(d)
        tar = Path(d, 'b.tar')
        _sp.run(['sh', '-c', 'gzip -dc "%s" > "%s"' % (tgz, tar)], check=True)
        zst = Path(d, 'apps/linux-built/demo/app.tar.zst')
        _sp.run(['zstd', '-q', str(tar), '-o', str(zst)], check=True)
        app, info = bv.unpack(zst, Path(d, 'cachez'))
        assert app and app.endswith('Demo.app') and os.path.islink(Path(app, 'link')), info


if __name__ == '__main__':
    test_twins_unpack_and_compare()
    test_twin_keeps_installed_flags_and_variant()
    test_zst_bundle()
    test_missing_and_unsafe_bundles()
    print('ok')
