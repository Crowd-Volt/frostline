"""An .xcarchive: a folder with the app that was built, the symbols of its programs, and an Info.plist that says what it is.

  NAME.xcarchive/Info.plist                     which app, which version, when
                 Products/Applications/X.app    what the build installed, and nothing else
                 dSYMs/X.app.dSYM               one for each program and library, from which a crash report gets its names

It is laid out as Xcode's own, so that -exportArchive, here or on a Mac, and the tools around it find what they look for."""
import datetime
import os
import plistlib
import shutil
from pathlib import Path

import programs

APPS = 'Applications'


class NoArchive(Exception):
    pass


def place(path):
    """The Path of the archive that PATH names. NoArchive when something else lies there: only an archive, or an empty folder, is replaced."""
    path = Path(os.path.abspath(path))
    path = path if path.suffix == '.xcarchive' else path.with_name(path.name + '.xcarchive')
    if path.is_symlink() or path.exists() and not (path.is_dir() and (is_one(path) or not any(path.iterdir()))):
        raise NoArchive('%s is there already and is no archive, so it stays as it is: name another place with -archivePath' % path)
    return path


def is_one(path):
    try:
        return 'ArchiveVersion' in plistlib.loads((path / 'Info.plist').read_bytes())
    except (OSError, ValueError):
        return False


def symbols(folder):
    """{UUID: the .dSYM below FOLDER that has it}. Each pod has a folder of its own there. A link is no .dSYM of this build."""
    found = {}
    for place, folders, _ in os.walk(folder):
        for one in sorted(Path(place, name) for name in folders if name.endswith('.dSYM')):
            for file in sorted(one.glob('Contents/Resources/DWARF/*')) if not one.is_symlink() else ():
                for _, _, image in programs.programs_of(file) if file.is_file() and not file.is_symlink() else ():
                    found.setdefault(image.uuid, one)
        folders[:] = [name for name in folders if not name.endswith(('.dSYM', '.app', '.framework'))]
    return found


def make(installed, built, out, name):
    """Lay out the archive OUT of what the build put into INSTALLED, with the .dSYM that lie below the folder BUILT. NAME: that of the scheme. What a person should hear, in sentences."""
    installed, said = Path(installed), []
    apps = sorted(one for one in (installed / APPS).glob('*.app') if one.is_dir() and not one.is_symlink())
    others = sorted(str(one.relative_to(installed)) for one in installed.rglob('*') if (one.is_symlink() or not one.is_dir()) and not any(app in one.parents for app in apps))
    if not apps and not others:
        raise NoArchive('the scheme %s installs nothing, so there is nothing to archive: does it build an app for archiving, and is SKIP_INSTALL of the app NO?' % name)
    part = out.with_name('.%s.part' % out.name)
    shutil.rmtree(part, ignore_errors=True)
    part.mkdir(parents=True)
    try:
        shutil.copytree(installed, part / 'Products', symlinks=True)
        (part / 'dSYMs').mkdir()
        there, taken, without = symbols(built), {}, []                  # TAKEN {name in dSYMs: which one it is}; two can have one name
        for app in apps:
            for path, images in programs.programs(app).items():
                own = {there[image.uuid]: image.uuid for _, _, image in images if image and image.uuid in there}
                for one, uuid in own.items():
                    if one in taken.values():
                        continue
                    label = one.name if one.name not in taken else '%s-%s.dSYM' % (one.stem, uuid)
                    taken[label] = one
                    shutil.copytree(one, part / 'dSYMs' / label, symlinks=True)
                if not own:
                    without.append(path)
        if without:
            said.append('no .dSYM was made for %s: what a crash report says of it stays without names' % ', '.join(without))
        about = {'ArchiveVersion': 2, 'CreationDate': datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None, microsecond=0), 'Name': name, 'SchemeName': name}
        if len(apps) == 1 and not others:
            about['ApplicationProperties'] = properties(apps[0])
        else:                                                       # Xcode writes no app into it then either, and exports nothing from it
            said.append('the archive holds more than one app, or files beside it (%s), so no .ipa can be made of it. A framework or a library that goes into the app needs SKIP_INSTALL = YES'
                        % ', '.join([*(one.name for one in apps), *others][:4]) if apps else 'the archive holds no app, so no .ipa can be made of it')
        (part / 'Info.plist').write_bytes(plistlib.dumps(about))
        shutil.rmtree(out, ignore_errors=True)
        part.replace(out)
    finally:
        shutil.rmtree(part, ignore_errors=True)
    return said


def properties(app):
    info, images = programs.info(app), programs.programs(app)
    kinds = [programs.PROCESSORS.get(kind, hex(kind)) for kind, _, _ in images.get(str(info.get('CFBundleExecutable')), [])]
    return {'ApplicationPath': '%s/%s' % (APPS, app.name), 'Architectures': kinds, **{key: str(info.get(key) or '') for key in ('CFBundleIdentifier', 'CFBundleShortVersionString', 'CFBundleVersion')}}


def app_of(path):
    """(the app in the archive PATH, what its Info.plist says)"""
    path = Path(path)
    if not is_one(path):
        raise NoArchive('%s is no archive' % path if path.exists() else "'%s' does not exist" % path)
    about = plistlib.loads((path / 'Info.plist').read_bytes())
    inside = str((about.get('ApplicationProperties') or {}).get('ApplicationPath') or '')
    app = path / 'Products' / inside
    if not inside:
        raise NoArchive('%s holds no app, or more than one, so no .ipa can be made of it' % path.name)
    if '..' in Path(inside).parts or app.suffix != '.app' or app.is_symlink() or not app.is_dir():
        raise NoArchive('%s names the app %s, which is not in it' % (path.name, inside))
    return app, about
