"""What `ibtool` looks at in a storyboard or xib before fl-ibtool gets it."""
import re
import xml.etree.ElementTree as ET


def validate(path):
    try: root = ET.parse(path).getroot()
    except ET.ParseError as error: raise ValueError('invalid Interface Builder XML: ' + str(error)) from error
    if root.tag == 'archive':
        raise ValueError('unsupported Interface Builder old archive format')
    runtime = root.get('targetRuntime', '')
    if runtime and not runtime.startswith('iOS.CocoaTouch'):
        raise ValueError('unsupported platform document: ' + runtime)
    if root.tag != 'document' or not root.get('toolsVersion'):
        raise ValueError('invalid Interface Builder document: missing toolsVersion on <document>')
    for parent in root.iter():
        for child in parent:
            if child.tag == 'resources' and parent is not root:
                raise ValueError('invalid Interface Builder document: <resources> must be a child of <document>')
    if 'Storyboard' in root.get('type', ''):
        for scene in root.findall('./scenes/scene'):
            if not any(p.get('placeholderIdentifier') == 'IBFirstResponder' for p in scene.findall('./objects/placeholder')):
                raise ValueError('invalid storyboard scene: missing IBFirstResponder placeholder')


# A constraint as Interface Builder and the tools that edit its files write it: one empty element. Any other form stays as it is.
CONSTRAINT = re.compile(rb'<constraint(?:\s+[\w:.-]+\s*=\s*(?:"[^"<]*"|\'[^\'<]*\'))*\s*(?:/>|>\s*</constraint\s*>)')


def without_dangling_constraints(path):
    """(PATH's bytes without its constraints between things of which one is not in the file, [(constraint, the missing one)]), or (None, []).

    Some tools that edit such files take a view out and leave the constraints that place it (expo-splash-screen does, in every
    project without a picture for its start page). There is nothing to place, so nothing that could be seen is lost. Only an id
    that stands nowhere in the file counts: an item that is there and not understood is still refused, and so is a constraint
    that something else in the file names."""
    with open(path, 'rb') as stream: data = stream.read()
    if b'<constraint' not in data: return None, []
    try: root = ET.fromstring(data)
    except ET.ParseError: return None, []                       # validate() says what is wrong with it
    ids = {node.get('id') for node in root.iter()}
    named = {value for node in root.iter() for key, value in node.items() if key != 'id'}
    def missing(node): return next((node.get(key) for key in ('firstItem', 'secondItem') if node.get(key) and node.get(key) not in ids), None)
    gone = {node.get('id'): missing(node) for node in root.iter('constraint') if node.get('id') and missing(node) and node.get('id') not in named}
    if not gone: return None, []
    def cut(match):
        node = ET.fromstring(match[0])
        return b'' if node.get('id') in gone else match[0]
    try: shorter = CONSTRAINT.sub(cut, data)
    except ET.ParseError: return None, []
    # The cut is on the text, so that all else stays as it was written; that it took exactly these is checked on the document.
    for parent in list(root.iter()):
        for node in [node for node in parent if node.tag == 'constraint' and node.get('id') in gone]: parent.remove(node)
    def rows(node): return [(one.tag, sorted(one.items()), (one.text or '').strip()) for one in node.iter()]
    if rows(ET.fromstring(shorter)) != rows(root): return None, []
    return shorter, sorted(gone.items())
