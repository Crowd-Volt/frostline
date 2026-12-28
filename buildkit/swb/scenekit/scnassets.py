#!/usr/bin/env -S python3 -I -B
"""SceneKit's files, as swift-build calls Xcode's two tools for them. The link's name says which one is meant.

  copySceneKitAssets A.scnassets -o OUT.scnassets [--target-platform=P] ...     a folder: scenes converted, everything else copied
  scntool --compress A.dae -o OUT.dae [--target-platform=P] ...                 one COLLADA file

A .dae becomes SceneKit's compiled form under the same name: collada.py reads it here, and flscnbuild.m writes it on a phone, with SceneKit itself. A .scn is written anew by SceneKit, and so
is a .scnp (particles), whose image is named from the folder's name on. What a phone made is looked at here: every animation gets back its name, which SceneKit's writer replaces by a
number, and a file with a path of the phone in it is refused. Results are kept by content (onphone.py)."""
import argparse
import base64
import json
import os
import plistlib
import shutil
import struct
import sys
import tempfile
from pathlib import Path
from urllib.parse import unquote

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent), str(HERE.parent / 'bin')]
import collada  # noqa: E402
import onphone  # noqa: E402
import publish  # noqa: E402

KINDS = {'.dae': 'collada', '.scn': 'scene', '.scnp': 'particles'}
WIDTHS = {'transform': 16, 'translation': 3, 'quaternion': 4}


class Refused(Exception):
    """One or more sentences, each with its file"""


# ---------------------------------------------------------------- which file is what
def plan(folder):
    """([(kind, file, name in the folder)] to convert, [(file, name)] to copy)"""
    convert, copy = [], []
    for base, folders, names in os.walk(folder):
        folders[:] = sorted(one for one in folders if not one.startswith('._'))
        for name in [one for one in folders if os.path.islink(os.path.join(base, one))] + sorted(names):
            path = Path(base) / name
            inside = str(path.relative_to(folder))
            if name == '.DS_Store' or name.startswith('._'):
                continue
            if path.is_symlink():
                raise Refused('%s: error: a link. In a .scnassets folder it could show any file of this machine: put the file itself there' % path)
            kind = KINDS.get(path.suffix.lower())               # .obj, .usdz and the like are copied, as Xcode does
            convert.append((kind, path, inside)) if kind else copy.append((path, inside))
    return convert, copy


# ---------------------------------------------------------------- animations: which one is number 3?
# SceneKit writes the times of the keys as big-endian doubles and their values as big-endian floats, a matrix column by column.
def written(animation):
    """{(node, what moves): (times, values of each key)} of an animation in a file that SceneKit wrote"""
    found = {}
    for channel in animation.get('channels', []):
        path = [one for one in channel.get('targetPath') or [] if isinstance(one, str)] or ['?']
        width, keys = WIDTHS.get(path[-1]), channel.get('animation', {}).get('keyframeController', {})
        times, values = keys.get('keytimes-data', b''), keys.get('values-data', b'')
        count = len(times) // 8
        if not width or len(values) < 4 * width * count:
            found[path[0].lstrip('/'), path[-1]] = ([], [])
            continue
        flat = struct.unpack('>%df' % (width * count), values[:4 * width * count])
        rows = [list(flat[i * width:(i + 1) * width]) for i in range(count)]
        if path[-1] == 'transform':
            rows = [[row[c * 4 + r] for r in range(4) for c in range(4)] for row in rows]
        found[path[0].lstrip('/'), path[-1]] = (list(struct.unpack('>%dd' % count, times[:8 * count])), rows)
    return found


def described(animation):
    """The same of an animation in a description by collada.py"""
    found = {}
    for channel in animation['channels']:
        for key, path in (('matrices', 'transform'), ('translations', 'translation'), ('quaternions', 'quaternion')):
            if key in channel:
                width, raw = WIDTHS[path], base64.b64decode(channel[key])
                flat = struct.unpack('<%df' % (len(raw) // 4), raw)
                rows = [list(flat[i:i + width]) for i in range(0, len(flat), width)]
                found[channel['node'], path] = (list(channel['times'][:len(rows)]), rows)
    return found


def at(times, rows, t, turn):
    if t <= times[0]:
        return rows[0]
    for i in range(len(times) - 1):
        if times[i] <= t <= times[i + 1]:
            f = (t - times[i]) / (times[i + 1] - times[i]) if times[i + 1] > times[i] else 0.0
            a, b = rows[i], rows[i + 1]
            if turn and sum(x * y for x, y in zip(a, b)) < 0:
                b = [-x for x in b]
            return [x + (y - x) * f for x, y in zip(a, b)]
    return rows[-1]


def same(one, other, off=1e-3):
    """Whether both describe one motion. SceneKit may keep fewer keys (two for what does not move), so they are compared at the times of both. It keeps a time as a float: where a
    movement jumps, a millionth of its length to either side counts as the same time."""
    if set(one) != set(other):
        return False
    for key in one:
        (times, rows), (times_2, rows_2) = one[key], other[key]
        if not times or not times_2:
            return False
        near = 1e-6 * max(times[-1], times_2[-1])
        for t in sorted({*times, *times_2}):
            a, around = at(times, rows, t, key[1] == 'quaternion'), [at(times_2, rows_2, t + d, key[1] == 'quaternion') for d in (-near, 0, near)]
            if key[1] == 'quaternion':                          # a turn has two quaternions
                around = [[-x for x in b] if sum(x * y for x, y in zip(a, b)) < 0 else b for b in around]
            slack = off * (1 + max(map(abs, a + around[1])))
            if any(not min(ys) - slack <= x <= max(ys) + slack for x, ys in zip(a, zip(*around))):
                return False
    return True


def which(animation, wanted, taken):
    """The number of ANIMATION in the list WANTED, found by its length and all of its keys, never by its place: walking and running often begin in the same pose"""
    keys = written(animation)
    fitting = [i for i, one in enumerate(wanted) if i not in taken and abs(float(one['duration']) - float(animation.get('duration', 0))) <= 1e-3 and same(keys, described(one))]
    if any(not same(described(wanted[fitting[0]]), described(wanted[i]), 0) for i in fitting[1:]):
        raise ValueError('an animation fits to %s, which differ' % ' and '.join(wanted[i]['id'] for i in fitting))
    return fitting[0] if fitting else None


# ---------------------------------------------------------------- what a phone made
def strings(value):
    if isinstance(value, dict):
        for one in value.values():
            yield from strings(one)
    elif isinstance(value, list):
        for one in value:
            yield from strings(one)
    elif isinstance(value, str):
        yield value


def finish(path, description):
    """The file that SceneKit wrote for a .dae: animations named, unit noted, images named as the .dae names them"""
    with open(path, 'rb') as file:
        scene = plistlib.load(file)
    if scene.get('zipped'):
        raise ValueError('SceneKit wrote it in a form that is not known here')
    stored, wanted, taken = scene.get('library', {}).get('libraryStorage', {}), description['animations'], set()
    for number, animation in stored.get('animation', {}).items():
        match = which(animation, wanted, taken)
        if match is None:
            raise ValueError('SceneKit wrote an animation of %g seconds (%s) that fits to none of the file' % (float(animation.get('duration', 0)), ', '.join(sorted({node for node, _ in written(animation)}))[:200]))
        taken.add(match)
        ident, name = wanted[match]['id'], wanted[match]['name']
        animation.setdefault('attributes', {}).update(kIDKey=ident, kNameKey=name)
        # As in Xcode's files: an app finds it by its name, it runs again and again, and a node keeps the first and the last pose around it.
        animation.update(id=ident, name=name, repeatCount=float('inf'), fillModeMask=3)
        for channel in animation.get('channels', []):
            channel.get('animation', {})['fillModeMask'] = 3
    if len(taken) != len(wanted):
        raise ValueError('SceneKit wrote %d of %d animations' % (len(taken), len(wanted)))
    scene.setdefault('scene', {})['unit'] = float(description['unit'])
    for camera in stored.get('camera', {}).values():
        aspect = description['cameras'].get(camera.get('id'), {}).get('aspect_ratio')
        if aspect:
            camera['aspectRatio'] = float(aspect)               # SceneKit has no property for it
    for light in stored.get('light', {}).values():
        exponent = description['lights'].get(light.get('id'), {}).get('spotFalloffExponent')
        if exponent is not None:
            light['spotFalloffExponent'] = float(exponent)      # nor for this
    images = sorted({value['image'] for one in description['materials'].values() for value in one['props'].values() if isinstance(value, dict) and value.get('image')})
    for image in stored.get('image', {}).values():
        name = image.get('imageRelativePath')
        if isinstance(name, str) and name not in images:        # an image that is not there gets a path of the phone
            fitting = [one for one in images if os.path.basename(one) == os.path.basename(name)]
            if len(fitting) != 1:
                raise ValueError('SceneKit wrote the image %s, and the file has %s' % (name, ', '.join(images)[:300]))
            image['imageRelativePath'] = fitting[0]
    with open(path, 'wb') as file:
        plistlib.dump(scene, file, fmt=plistlib.FMT_BINARY)


def images_by_name(path, inside, names):
    """A .scn can name an image by the place where it lay on the author's machine. As Xcode does, it is named from the scene's own folder on, when the .scnassets folder has it
    (NAMES: everything in it). Returns a warning for each that is nowhere."""
    with open(path, 'rb') as file:
        archive = plistlib.load(file)
    objects, wrong, changed = archive.get('$objects', []), [], False

    def of(value):
        return objects[value.data] if isinstance(value, plistlib.UID) else value
    for one in list(objects):
        if not isinstance(one, dict) or [of(key) for key in one.get('NS.keys', [])] != ['URL']:
            continue
        place = of(one['NS.objects'][0])
        text = of(place.get('NS.relative')) if isinstance(place, dict) else None
        if not isinstance(text, str) or not text.startswith('file:') and '://' in text:
            continue
        text, folder = unquote(text.removeprefix('file:')), os.path.dirname(inside)
        fitting = [name for name in names if name == os.path.normpath(os.path.join(folder, text))] or [name for name in names if os.path.basename(name) == os.path.basename(text)]
        if len(fitting) != 1:
            wrong.append('it names the image %s, and %s in its .scnassets folder' % (text, 'several are called so' if fitting else 'there is none of this name'))
            continue
        for key, value in (('NS.keys', 'path'), ('NS.objects', os.path.relpath(fitting[0], folder or '.'))):
            objects.append(value)
            one[key], changed = [plistlib.UID(len(objects) - 1)], True
    if changed:
        with open(path, 'wb') as file:
            plistlib.dump(archive, file, fmt=plistlib.FMT_BINARY)
    return wrong


def stage(items, copied, name, work):
    """Fill the folder WORK for flscnbuild.m. Returns the descriptions of the .dae files."""
    descriptions, wrong, jobs = {}, [], []
    for path, inside in [(path, inside) for kind, path, inside in items if kind != 'collada'] + copied:     # never the .dae themselves, which can be large
        (work / 'files' / inside).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(path, work / 'files' / inside)
    for i, (kind, path, inside) in enumerate(items):
        output = '%d%s' % (i, path.suffix.lower())
        if kind != 'collada':
            jobs.append({'kind': kind, 'input': 'files/' + inside, 'output': output, 'prefix': name})
            continue
        try:
            descriptions[i] = collada.read(str(path), str(path)[:-len(inside)].rstrip('/') or '.')
        except collada.ColladaError as error:
            for text in getattr(error, 'warnings', []):
                print('%s: warning: %s' % (path, text), file=sys.stderr)
            wrong.append('%s: error: %s' % (path, str(error).removeprefix('%s: ' % path)))
            continue
        folder = os.path.normpath('files/' + os.path.dirname(inside))
        (work / folder).mkdir(parents=True, exist_ok=True)
        (work / ('%d.json' % i)).write_text(json.dumps(descriptions[i]))
        jobs.append({'kind': kind, 'description': '%d.json' % i, 'folder': folder, 'output': output})
    if wrong:
        raise Refused('\n'.join(wrong))
    (work / 'job.json').write_text(json.dumps({'items': jobs}))
    return descriptions


def made(items, copied, name):
    """[the folder with what became of each item], from this machine's memory or made on a phone now. All that are new are made together."""
    listing = '\n'.join(sorted([inside for _, _, inside in items] + [inside for _, inside in copied]))      # an image is found by its name in the folder
    keys = ['scene-' + onphone.content(kind, inside, name if kind == 'particles' else listing, path, onphone.tool('flscnbuild'), HERE / 'collada.py', HERE / 'document.py', Path(__file__).resolve()) for kind, path, inside in items]
    new = [i for i, key in enumerate(keys) if not (onphone.cache() / key).is_dir()]
    with tempfile.TemporaryDirectory(prefix='scenes-') as base:
        work, out = Path(base) / 'in', Path(base) / 'out'
        work.mkdir()
        out.mkdir()
        wrong = []
        if new:
            descriptions = stage([items[i] for i in new], copied, name, work)
            status, told, err = onphone.run('flscnbuild', ['{in}', '{out}'], {'in': work}, out)
            errors = dict(line[6:].partition(': ')[::2] for line in told.splitlines() if line.startswith('error '))
            if status not in (0, 65):
                raise Refused('%s: error: SceneKit ended with status %d: %s' % (items[new[0]][1], status, err.strip()[-600:]))
        for n, i in enumerate(new):
            path, result = items[i][1], out / ('%d%s' % (n, items[i][1].suffix.lower()))
            try:
                if result.name in errors or not result.is_file():
                    raise ValueError(errors.get(result.name, 'SceneKit wrote nothing and gave no reason'))
                said = descriptions[n]['warnings'] if n in descriptions else []
                if n in descriptions:
                    finish(result, descriptions[n])
                elif items[i][0] == 'scene':
                    said = images_by_name(result, items[i][2], [inside for _, inside in copied])
                with open(result, 'rb') as file:
                    left = [one for one in strings(plistlib.load(file)) if 'fl-on-phone-' in one]
                if left:
                    raise ValueError('SceneKit wrote a path of the phone into it: ' + left[0])
            except (ValueError, KeyError, TypeError, AttributeError, struct.error, plistlib.InvalidFileException) as error:
                wrong.append('%s: error: %s' % (path, error))
                continue

            def keep(folder):
                shutil.copyfile(result, folder / 'made')
                (folder / 'warnings').write_text(json.dumps(said))
            onphone.once(keys[i], keep)
        for i, (_, path, _) in enumerate(items):
            kept = onphone.cache() / keys[i] / 'warnings'
            for text in json.loads(kept.read_text()) if kept.is_file() else []:
                print('%s: warning: %s' % (path, text), file=sys.stderr)
        if wrong:
            raise Refused('\n'.join(wrong))
    return [onphone.once(key, None) / 'made' for key in keys]


# ---------------------------------------------------------------- the two tools
def words(tool):
    p = argparse.ArgumentParser(prog=tool, allow_abbrev=False)
    if tool == 'scntool':
        p.add_argument('--compress', action='store_true')
        p.add_argument('--decompress', action='store_true')
    p.add_argument('input', type=Path)
    p.add_argument('-o', dest='output', type=Path, required=True)
    for one in ('target-platform', 'target-version', 'developer-dir', 'target-build-dir', 'resources-folder-path', 'intermediate-dir'):
        p.add_argument('--' + one)
    return p


def main(argv):
    tool = Path(argv[0]).name
    if argv[1:] in (['--version'], ['-version']):
        print('%s: Frostline 1.0' % tool)
        return 0
    args = words(tool).parse_args(argv[1:])
    try:
        if args.target_platform not in (None, 'iphonesimulator', 'iphoneos'):
            raise Refused('%s: error: scenes are made for iOS only, not for %s' % (args.input, args.target_platform))
        source, output = args.input.resolve(), args.output
        if tool == 'scntool':
            if args.decompress:
                raise Refused('%s: error: a .dae that stays COLLADA text (scntool --decompress) cannot be read by iOS' % args.input)
            if not source.is_file():
                raise Refused('%s: error: there is no such file' % args.input)
            copied = [(path, str(path.relative_to(source.parent))) for path in images(source)]
            publish.publish(str(made([('collada', source, source.name)], copied, '')[0]), str(output))
            return 0
        if not source.is_dir():
            raise Refused('%s: error: there is no such folder' % args.input)
        items, copied = plan(source)
        results = made(items, copied, source.name) if items else []
        with tempfile.TemporaryDirectory(prefix='.scenes-', dir=output.resolve().parent) as base:
            folder = Path(base) / output.name
            folder.mkdir()
            for path, inside in copied + [(result, inside) for result, (_, _, inside) in zip(results, items)]:
                (folder / inside).parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(path, folder / inside)
            publish.publish(str(folder), str(output))
        return 0
    except Refused as error:
        print(error, file=sys.stderr)
    except onphone.NoPhone as error:
        print("%s: error: a scene is converted by SceneKit itself, on a phone of Frostline's: %s" % (args.input, error), file=sys.stderr)
    except OSError as error:
        print('%s: error: %s' % (args.input, error), file=sys.stderr)
    return 1


def images(source):
    """The images that a .dae outside of a .scnassets folder names, and that lie beside or below it"""
    try:
        found = collada.read(str(source))
    except collada.ColladaError:
        return []                                               # read again, and said, when it is converted
    names = {value['image'] for one in found['materials'].values() for value in one['props'].values() if isinstance(value, dict) and value.get('image')}
    paths = [Path(os.path.normpath(source.parent / one)) for one in sorted(names)]
    return [path for path in paths if path.is_file() and path.is_relative_to(source.parent)]


if __name__ == '__main__':
    sys.exit(main(sys.argv))
