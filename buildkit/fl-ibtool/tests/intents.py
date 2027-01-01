"""intents.py FL-IBTOOL: for smoke.sh, `fl-ibtool appintents` on the App Intents of the example app examples/tiles and some more.
fixtures/Tiles.swiftconstvalues is what the Swift compiler says of them. fixtures/Tiles.intents is the description, a line for each intent, entity, enum and query: by value the same as
Xcode 27.3 writes for these sources. `intents.py FL-IBTOOL --write` writes it anew."""
import copy
import json
import pathlib
import subprocess
import sys
import tempfile

PROGRAM, FILES = sys.argv[1], pathlib.Path(__file__).parent / 'fixtures'
TYPES = json.loads((FILES / 'Tiles.swiftconstvalues').read_text())


def described(types, *words, code=0):
    with tempfile.TemporaryDirectory() as folder:
        file = pathlib.Path(folder) / 'values.swiftconstvalues'
        file.write_text(json.dumps(types))
        done = subprocess.run([PROGRAM, 'appintents', '--deployment-target', '17.0', *map(str, words), str(file)], capture_output=True, text=True)
    if done.returncode != code:
        sys.exit('fl-ibtool appintents ended with %d: %s' % (done.returncode, done.stderr))
    return json.loads(done.stdout) if not code else done.stderr


def lines(actions):
    rows = [(part, name, one) for part in ('actions', 'entities', 'queries') for name, one in actions[part].items()] + [('enums', one['identifier'], one) for one in actions['enums']]
    rows += [(part, '', one) for part, one in actions.items() if part not in ('actions', 'entities', 'queries', 'enums', 'generator')]
    return ['%s %s %s' % (part, name, json.dumps(one, sort_keys=True, ensure_ascii=False)) for part, name, one in sorted(rows, key=lambda row: row[:2])]


def expect(what, got, wanted):
    if got != wanted:
        sys.exit('fl-ibtool appintents: %s\n  is     %s\n  not    %s' % (what, got, wanted))


def changed(name, **facts):
    """The types, with FACTS in the one that is called NAME"""
    types = copy.deepcopy(TYPES)
    next(one for one in types if one['typeName'] == 'Tiles.' + name).update(facts)
    return types


whole = described(TYPES)
expect('errors', (whole['errors'], whole['warnings'], whole['package']), ([], [], None))
if '--write' in sys.argv:
    (FILES / 'Tiles.intents').write_text('\n'.join(lines(whole['actions'])) + '\n')
for got, wanted in zip(lines(whole['actions']) + [''], (FILES / 'Tiles.intents').read_text().splitlines() + ['']):
    expect('a part of the description', got, wanted)

# One that is not known here is left out and told, and the others stay.
types = json.loads(json.dumps(changed('Brew')).replace('Tiles.Strength>', 'Tiles.Kettle>').replace('"type": "Tiles.Strength"', '"type": "Tiles.Kettle"'))
made = described(types)
expect('what is left out', sorted(set(whole['actions']['actions']) - set(made['actions']['actions'])), ['Brew'])
expect('errors for what is left out', made['errors'], [])
if not any("'Tiles.Brew' is not in the description of App Intents" in one and one.startswith('Brew.swift:') for one in made['warnings']):
    sys.exit('fl-ibtool appintents: an intent is left out and nobody is told: %s' % made['warnings'])

# What Xcode stops at stops here, in its words: two intents with one name.
twin = copy.deepcopy(next(one for one in TYPES if one['typeName'] == 'Tiles.Play'))
twin.update(typeName='Tiles.Other.Play', mangledTypeName='5Tiles5OtherO4PlayV')
made = described([*TYPES, twin])
expect('a description of a wrong app', made['actions'], None)
if not any("error: Duplicate AppIntent identifier 'Play' already exists in 'Tiles." in one for one in made['errors']):
    sys.exit('fl-ibtool appintents: two intents have one name and nobody is told: %s' % made['errors'])

# The intents of a static library are in the description of the app; those of a framework are in its own.
with tempfile.TemporaryDirectory() as folder:
    file = pathlib.Path(folder) / 'extract.actionsdata'
    file.write_text(json.dumps(whole['actions']))
    expect('a library in the app', lines(described([], '--library', file)['actions'])[:12], lines(whole['actions'])[:12])
    expect('a framework in the app', described([], '--framework', file)['actions'], None)
if 'usage: fl-ibtool appintents' not in described([], '--nothing', code=2):
    sys.exit('fl-ibtool appintents: a word that it does not know is passed over')

# The translated phrases of shortcuts, in the words of Xcode
value = lambda kind: {kind: {'wrapper': {'typeName': 'Tea'}}}
shop = {'actions': {'Brew': {'identifier': 'Brew', 'parameters': [{'name': 'tea', 'valueType': value('entity')}, {'name': 'cups', 'valueType': value('primitive')}]}},
        'autoShortcuts': [{'actionIdentifier': 'Brew', 'phraseTemplates': [{'key': 'Brew ${tea} with ${applicationName}'}]}], 'negativePhrases': [{'phrase': {'key': 'Pour it out'}}]}
phrase, name = 'Brew ${tea} with ${applicationName}', ' ${applicationName}'
with tempfile.TemporaryDirectory() as folder:
    file = pathlib.Path(folder) / 'extract.actionsdata'
    file.write_text(json.dumps(shop))
    for key, text, words, wanted in (
            (phrase, 'Tee ${tea}' + name, [], None), (phrase, 'Tee', ['--app-name-optional'], None), ('Pour it out', 'Weg damit', [], None),
            (phrase, 'Tee', [], ('error', "Every App Shortcut utterance should contain '${applicationName}'")), (phrase, '${pot}' + name, [], ('error', 'Parameter named pot not found in Brew')),
            (phrase, '${tea} ${cups}' + name, [], ('error', 'A single phrase can only use a single parameter')),
            (phrase, '${cups}' + name, [], ('error', "'AppEntity' and 'AppEnum' are the only allowed types for 'cups'")),
            ('Pour it out', 'Ohne ${tea}', [], ('error', "Invalid negative phrase, found parameter named 'tea'")),
            ('Sing', 'Sing', [], ('warning', 'This phrase is not used in any App Shortcut or as a Negative Phrase'))):
        done = subprocess.run([PROGRAM, 'appintents', '--phrases-of', str(file), *words], input=json.dumps([[key, [['de', text]]]]), capture_output=True, text=True)
        expect('the phrase ' + text, done.stdout and json.loads(done.stdout), [] if not wanted else [{'key': key, 'languageCode': 'de', 'status': wanted[0], 'message': wanted[1]}])
