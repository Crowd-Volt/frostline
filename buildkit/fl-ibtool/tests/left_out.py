"""left_out.py FOLDER.storyboardc: for smoke.sh, what the page of LeftOut.storyboard holds for the screens that its views are left out of.
UIKit stops an app whose page has a constraint to a view that is not on the page. So no constraint of a view may lead to one, and each that does has to stand in the list
of what comes and goes with the size class, once as removed and once as added."""
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).parent))     # `python3 -I` leaves the own folder out
from nib import Page, Reference

page = Page(next(one for one in pathlib.Path(sys.argv[1]).glob('*-view-*.nib')).read_bytes())


def inside(at):
    """What the list or the set AT holds"""
    return [value for key, value in page.objects[at][1] if key == 'UINibEncoderEmptyKey' or key.startswith('NS.object')]


def held(at, key):
    values = dict(page.objects[at][1])
    return inside(values[key]) if isinstance(values.get(key), Reference) else []


def under(view):
    return {view}.union(*map(under, held(view, 'UISubviews')))


def leads_to(constraint):
    return {value for key, value in page.objects[constraint][1] if key in ('NSFirstItem', 'NSSecondItem') and 'UIBounds' in dict(page.objects[value][1])}


top = next(one for one in inside(dict(page.objects[0][1])['UINibTopLevelObjectsKey']) if page.objects[one][0] == 'UIView')
there = under(top)
print('views on the page', len(there))
print('constraints that lead away from it', sum(not leads_to(one) <= there for view in there for one in held(view, 'UIViewAutolayoutConstraints')))
for view in there:
    if page.objects[view][0] == 'UIStackView':
        print('views that the stack arranges', len(held(view, 'UIStackViewArrangedSubviews')))
for index, (name, values) in enumerate(page.objects):
    if name == '_UIRelationshipTraitStorage':
        for record in held(index, 'UIRecords'):
            size = len(dict(page.objects[dict(page.objects[record][1])['UITraitCollection']][1]))
            print(bytes(dict(page.objects[dict(values)['UIKeyPath']][1])['NS.bytes']).decode(), 'any size' if not size else 'one size', *('%s %d' % (word, len(held(record, key))) for word, key in (('added', 'UIAddedObjects'), ('removed', 'UIRemovedObjects'))))
