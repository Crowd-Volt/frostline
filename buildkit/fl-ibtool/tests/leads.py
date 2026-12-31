"""leads.py FOLDER.storyboardc: for smoke.sh, what leads to what in the pages of a storyboard: one line for each action, segue and outlet, and what a page finds in its scene by a name."""
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).parent))     # `python3 -I` leaves the own folder out
from nib import Page, Reference


def text(page, at):
    return next((value.decode() for _, value in page.objects[at][1] if isinstance(value, bytes)), '')


def said(page, at):
    """An object by its class, or by the name that stands for it"""
    name, values = page.objects[at]
    values = dict(values)
    for key in ('UIProxiedObjectIdentifier', 'UIClassName', 'UIDestinationViewControllerIdentifier'):
        if key in values:
            return text(page, values[key])
    return ' and '.join(said(page, value) for _, value in page.objects[at][1] if isinstance(value, Reference)) if 'Array' in name else name


for file in sorted(pathlib.Path(sys.argv[1]).glob('*.nib')):
    page, lines = Page(file.read_bytes()), []
    for name, values in page.objects:
        values = dict(values)
        if name.startswith('UIRuntime') and name.endswith('Connection'):
            lines.append('%s: %s to %s' % (text(page, values['UILabel']), said(page, values['UISource']), said(page, values['UIDestination'])))
        table = values.get('UIExternalObjectsTableForViewLoading')
        if table:
            inside = [value for _, value in page.objects[table][1] if isinstance(value, Reference)]
            lines += ['%s is %s' % (text(page, key), said(page, one)) for key, one in zip(inside[::2], inside[1::2])]
    print('== ' + file.name, *sorted(lines), sep='\n')
