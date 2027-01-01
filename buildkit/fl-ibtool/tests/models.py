"""models.py FL-IBTOOL [--write XCODE]: the Core Data models of models/ against what momc of Xcode 27 made of them, by value.

models/NAME.xcdatamodeld and .xcmappingmodel are the sources, models/values/NAME.txt what Xcode wrote, in words: each value with its place, and the hashes by which Core Data finds the model
that a store was written with. --write makes the lists out of XCODE/NAME.momd and .cdm. Not compared: the numbers of the two compilers, and the order of sets and dictionaries."""
import pathlib
import plistlib
import re
import subprocess
import sys
import tempfile

MODELS = pathlib.Path(__file__).resolve().parent / 'models'
OWN = {'NSEntityDescription': r'\.NSEntities/\w+', 'NSRelationshipDescription': r'\.NSEntities/\w+\.NSProperties/\w+', 'NSEntityMapping': r'\.NSEntityMappings\[\d+\]'}         # where each is told whole
TOOL = ('CDMCompilerToolVersion', 'CDMCompilerXcodeVersion')


def words(data):
    """One line for each value in a file of Xcode's: its place, and the value"""
    archive = plistlib.loads(data)
    if '$objects' not in archive:
        return sorted('%s %s = %s' % (key, '/'.join(name), one) for key, value in archive.items() for name, one in leaves(value))
    objects, lines = archive['$objects'], []

    def at(value):
        return objects[value.data] if isinstance(value, plistlib.UID) else value

    def kind(one):
        return at(one['$class'])['$classname'] if isinstance(one, dict) else ''

    def name(one):
        return next((at(one[key]) for key in ('NSEntityName', 'NSPropertyName', 'NSIndexName', 'NSMappingName') if key in one), '')

    def walk(value, place, above):
        one, number = at(value), value.data if isinstance(value, plistlib.UID) else -1
        if not isinstance(one, dict):
            lines.append('%s = %r' % (place, None if one == '$null' else one))
        elif number in above or kind(one) in OWN and not re.fullmatch(OWN[kind(one)], place):
            owner = name(at(one['NSEntity'])) + '.' if 'NSEntity' in one else ''
            lines.append('%s = the %s %s%s' % (place, kind(one), owner, name(one)))         # it is told at its own place
        elif 'NS.keys' in one:
            pairs = sorted((str(at(key)), each) for key, each in zip(one['NS.keys'], one['NS.objects']))
            lines.extend(['%s = {}' % place] * (not pairs))
            for key, each in pairs:
                walk(each, '%s/%s' % (place, key), above | {number})
        elif 'NS.objects' in one and 'Set' in kind(one):
            lines.append('%s = {%s}' % (place, ', '.join(sorted(str(name(at(each)) if isinstance(at(each), dict) else at(each)) for each in one['NS.objects']))))
        elif 'NS.objects' in one:
            lines.extend(['%s = []' % place] * (not one['NS.objects']))
            for index, each in enumerate(one['NS.objects']):
                walk(each, '%s[%d]' % (place, index), above | {number})
        else:
            lines.append('%s is a %s' % (place, kind(one)))
            for key, each in sorted(one.items()):
                if key != '$class' and key not in TOOL:
                    walk(each, '%s.%s' % (place, key), above | {number})

    walk(archive['$top']['root'], '', frozenset())
    return lines


def leaves(value, place=()):
    if isinstance(value, dict):
        for key, one in sorted(value.items()):
            yield from leaves(one, (*place, key))
    else:
        yield place, value.hex() if isinstance(value, bytes) else value


def told(folder):
    files = sorted(folder.iterdir()) if folder.is_dir() else [folder]
    return ''.join('== %s\n%s' % (file.name, ''.join(line + '\n' for line in words(file.read_bytes()))) for file in files)


def main(program, *more):
    bad = 0
    for source in sorted([*MODELS.glob('*.xcdatamodeld'), *MODELS.glob('*.xcmappingmodel')]):
        wanted, mapping = MODELS / 'values' / (source.stem + '.txt'), source.suffix == '.xcmappingmodel'
        if more:
            wanted.write_text(told(next(pathlib.Path(more[1]).rglob(source.stem + ('.cdm' if mapping else '.momd')))))
        with tempfile.TemporaryDirectory() as work:
            done = subprocess.run([program, 'mapc' if mapping else 'momc', '--module', 'App', '--iphonesimulator-deployment-target', '17.0', str(source), work + ('/made.cdm' if mapping else '/')], capture_output=True, text=True, timeout=60)
            made = told(next(pathlib.Path(work).iterdir())).replace('== made.cdm', '== %s.cdm' % source.stem).splitlines() if not done.returncode else ['it is refused: ' + done.stderr.replace(str(MODELS), '')[-300:]]
        theirs = wanted.read_text().splitlines()
        apart = ['lacks ' + line for line in theirs if line not in set(made)] + ['more  ' + line for line in made if line not in set(theirs)]
        bad += bool(apart)
        print(''.join('%s %s\n' % (source.stem, line[:300]) for line in apart[:12]), end='')
    if bad:
        sys.exit('models.py: %d models say something else than those of Xcode' % bad)


if __name__ == '__main__':
    main(*sys.argv[1:])
