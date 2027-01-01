"""Launch images: the pictures that an app showed while it started, before there were launch storyboards.

Each picture of a set has one of a few places. It becomes a file of the app, and Info.plist names it. iOS 13 and later prefer a launch storyboard, but an old project still
has its set, and Xcode builds it.

Only PNG files are taken. Any other picture is left out with a warning, and so is one that has the wrong size for its place."""
import json
import os
import plistlib
import struct
import sys
from pathlib import Path

import publish

SIGNATURE = b'\x89PNG\r\n\x1a\n'
# (idiom, subtype, oldest iOS, orientation): (scales, width and height of the upright screen, what comes after the name of the set). In the order of Info.plist. The places
# from before iOS 7 name no version, and one key stands for all of them.
PLACES = {
    ('iphone', '2688h', '12.0', 'portrait'): ((3,), (414, 896), '-1200-Portrait-2688h'),
    ('iphone', '2688h', '12.0', 'landscape'): ((3,), (414, 896), '-1200-Landscape-2688h'),
    ('iphone', '1792h', '12.0', 'portrait'): ((2,), (414, 896), '-1200-Portrait-1792h'),
    ('iphone', '1792h', '12.0', 'landscape'): ((2,), (414, 896), '-1200-Landscape-1792h'),
    ('iphone', '2436h', '11.0', 'portrait'): ((3,), (375, 812), '-1100-Portrait-2436h'),
    ('iphone', '2436h', '11.0', 'landscape'): ((3,), (375, 812), '-1100-Landscape-2436h'),
    ('iphone', '736h', '8.0', 'portrait'): ((3,), (414, 736), '-800-Portrait-736h'),
    ('iphone', '736h', '8.0', 'landscape'): ((3,), (414, 736), '-800-Landscape-736h'),
    ('iphone', '667h', '8.0', 'portrait'): ((2,), (375, 667), '-800-667h'),
    ('iphone', None, '7.0', 'portrait'): ((2,), (320, 480), '-700'),
    ('iphone', 'retina4', '7.0', 'portrait'): ((2,), (320, 568), '-700-568h'),
    ('ipad', None, '7.0', 'portrait'): ((1, 2), (768, 1024), '-700-Portrait'),
    ('ipad', None, '7.0', 'landscape'): ((1, 2), (768, 1024), '-700-Landscape'),
    ('iphone', None, None, 'portrait'): ((1, 2), (320, 480), ''),
    ('iphone', 'retina4', None, 'portrait'): ((2,), (320, 568), '-568h'),
    ('ipad', None, None, 'portrait'): ((1, 2), (768, 1024), '-Portrait'),
    ('ipad', None, None, 'landscape'): ((1, 2), (768, 1024), '-Landscape')}


def size(path):
    """(width, height) of the PNG file PATH in pixels, or None when it is no such file"""
    try:
        with open(path, 'rb') as stream:
            head = stream.read(24)
    except OSError:
        return None
    return struct.unpack('>II', head[16:24]) if len(head) == 24 and head.startswith(SIGNATURE) else None


def found(name, catalogs, devices):
    """({name in the app: picture}, the places that are used, [what is left out and why]) of the set NAME for DEVICES, iphone and ipad"""
    sets = sorted((path.relative_to(catalog), str(path)) for catalog in catalogs for path in Path(catalog).rglob(name + '.launchimage') if (path / 'Contents.json').is_file())
    if not sets:
        return {}, [], []
    folder, files, used, left = Path(sets[0][1]), {}, set(), ['%s: another set of the name %s' % (path, name) for _, path in sets[1:]]
    images = [one for one in json.loads((folder / 'Contents.json').read_text(encoding='utf-8-sig')).get('images', []) if one.get('filename') and one.get('idiom') in devices]
    # one for the whole screen takes the place of one that leaves out the status bar
    for one in sorted(images, key=lambda one: (one.get('extent') == 'full-screen', one['filename'])):
        picture, place = folder / one['filename'], (one['idiom'], one.get('subtype'), one.get('minimum-system-version'), one.get('orientation'))
        scale = {'1x': 1, '2x': 2, '3x': 3}.get(one.get('scale'))
        scales, (width, height), suffix = PLACES.get(place, ((), (0, 0), ''))
        bar = 0 if one.get('extent') == 'full-screen' else 20 if one.get('extent') == 'to-status-bar' and place[0] == 'ipad' and not place[2] else None
        if scale not in scales or bar is None:
            left.append('%s: no place in a set of launch images is like this' % picture)
            continue
        if place[3] == 'landscape':
            width, height = height, width
        wanted, has = (width * scale, (height - bar) * scale), size(picture)
        if has != wanted:
            left.append('%s: %s' % (picture, 'it is %dx%d and its place is %dx%d' % (*has, *wanted) if has else 'it is not there' if not picture.is_file() else 'only PNG files are taken on Linux'))
            continue
        files['%s%s%s%s.png' % (name, suffix, '@%dx' % scale if scale > 1 else '', '~ipad' if place[0] == 'ipad' else '')] = picture
        used.add(place)
    return files, [place for place in PLACES if place in used], left


def info(name, used):
    """What Info.plist says about the places USED"""
    images = [{'UILaunchImageMinimumOSVersion': place[2], 'UILaunchImageName': name + PLACES[place][2], 'UILaunchImageOrientation': place[3].capitalize(),
               'UILaunchImageSize': '{%d, %d}' % PLACES[place][1]} for place in used if place[2]]
    return {**({'UILaunchImageFile': name} if any(not place[2] for place in used) else {}), **({'UILaunchImages': images} if images else {})}


def put(name, catalogs, devices, folder, partial):
    """Put the set NAME into FOLDER, the app, and its names into PARTIAL, the part of Info.plist that the catalogs give"""
    files, used, left = found(name, catalogs, devices or ['iphone', 'ipad'])
    for one in left:
        print('actool: warning: launch image left out: ' + one, file=sys.stderr)
    for name_there, picture in files.items():
        publish.publish(picture, os.path.join(folder, name_there))
    if used and partial:
        said = plistlib.loads(Path(partial).read_bytes()) if os.path.exists(partial) else {}
        Path(partial).write_bytes(plistlib.dumps({**said, **info(name, used)}))
