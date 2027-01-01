"""sizes.py FOLDER.storyboardc: for smoke.sh, what changes with the size class in the cells of a storyboard: one line for each object and thing, with the conditions in
their order (h and v are the width and the height class: 1 is compact, 2 regular) and for each the value, or how many views or constraints come (+) and go (-)."""
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).parent))     # `python3 -I` leaves the own folder out
from nib import Page


def cells(page):
    """The pages that lie in PAGE, one for each cell"""
    for name, inside in page.objects:
        for _, value in inside:
            if isinstance(value, bytes) and value[:10] == b'NIBArchive':
                yield Page(value)


def lines(page):
    def get(at):
        return dict(page.objects[at][1])

    def inside(at):
        return [value for key, value in page.objects[at][1] if key == 'UINibEncoderEmptyKey' or key.startswith('NS.object.')]

    for one in inside(get(0)['UINibTraitStorageListsKey']):
        for storage in inside(get(one)['UITraitStorages']):
            changed, said = get(storage), []
            for record in map(get, inside(changed['UIRecords'])):
                condition = ''.join({'H': 'h', 'V': 'v'}[key.rsplit('Name', 1)[1][0]] + str(value) for key, value in sorted(get(record['UITraitCollection']).items())) or 'any'
                if 'UIAddedObjects' in record:
                    said.append('%s +%d -%d' % (condition, len(inside(record['UIAddedObjects'])), len(inside(record['UIRemovedObjects']))))
                else:
                    value = get(record['UIValue'])
                    said.append('%s %g' % (condition, value.get('UINumericConstant', value.get('UIFontPointSize'))))
            yield '%s %s: %s' % (page.objects[changed['UIObject']][0], page.say(changed['UIKeyPath']).strip("'"), ', '.join(said))


for file in sorted(pathlib.Path(sys.argv[1]).glob('*.nib')):
    for cell in cells(Page(file.read_bytes())):
        print('a cell')
        print(*sorted(set('  ' + line for line in lines(cell))), sep='\n')
