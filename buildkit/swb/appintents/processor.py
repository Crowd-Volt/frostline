#!/usr/bin/env -S python3 -I -B
"""Three tools of Xcode for App Intents, as swift-build calls them; the name says which one.

  appintentsmetadataprocessor      writes Metadata.appintents, from which Siri, Shortcuts and Spotlight know an app's intents. fl-ibtool makes it from what the Swift compiler
                                   says of the types. What it does not know is left out by name; what Xcode refuses is refused here too.
  appintentsnltrainingprocessor    trains the language models for an app's spoken phrases. Nobody but Apple can: the phrases of shortcuts work as they are written, others do not.
  appshortcutstringsprocessor      checks the phrases of shortcuts in AppShortcuts.strings and .xcstrings; swift-build reads its answer, a list of what is wrong."""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent), str(HERE.parent / 'bin')]
import left_out  # noqa: E402
import publish  # noqa: E402

COMPILER = HERE.parents[1] / 'bin/fl-ibtool'


class Unsupported(ValueError):
    pass


APP_NAME = '${applicationName}'
FLAGS = {'force', 'compile-time-extraction', 'deployment-aware-processing', 'validate-assistant-intents', 'no-app-shortcuts-localization', 'quiet-warnings', 'force-metadata-output', 'archive-ssu-assets',
         'deployment-postprocessing', 'disable', 'app-name-override', 'app-shortcuts-app-name-override'}
NAMES = ('extract.actionsdata', 'extract.packagedata', 'version.json')
MADE_BY = {'name': 'frostline-appintents', 'version': '0.2'}
# What a module without intents has, when the build asks for its description all the same
EMPTY = {'actions': {}, 'assistantEntities': [], 'assistantIntentNegativePhrases': [], 'assistantIntents': [], 'autoShortcuts': [], 'entities': {}, 'enums': [], 'negativePhrases': [], 'queries': {},
         'shortcutTileColor': 14, 'version': 1}


def options(words):
    """{option: [values]}. An option that this file does not know counts as one with a value when a value follows."""
    found, words = {}, list(words)
    while words:
        word = words.pop(0)
        if not word.startswith('--'):
            raise Unsupported('the argument ' + word)
        name = word[2:]
        value = words.pop(0) if name not in FLAGS and words and not words[0].startswith('--') else ''
        found.setdefault(name, []).append(value)
    return found


def listed(o, name):
    """The files that the lists of option NAME name"""
    return [line.replace('\\', '') for file in o.get(name, []) for line in Path(file).read_text().splitlines() if line]


def mark(path):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    Path(path).write_bytes(b'')


def metadata(o):
    module, root = o['module-name'][0], Path(o['output'][0]) / 'Metadata.appintents'
    if 'compile-time-extraction' not in o:
        raise Unsupported('the App Intents of %s are to be read out of its program; only what the compiler says of them can be read here' % module)
    words = [COMPILER, 'appintents', '--deployment-target', o['deployment-target'][0]]
    words += ['--app-name-optional'] if 'app-shortcuts-app-name-override' in o else []
    words += [] if 'no-app-shortcuts-localization' in o else ['--phrases-translated']
    # The code of a static library is in this module, so its intents are described here too. A framework has a description of its own, which this one refers to.
    for option, name in (('--library', 'static-metadata-file-list'), ('--framework', 'metadata-file-list')):
        words += [word for file in listed(o, name) if Path(file).exists() for word in (option, file)]
    done = subprocess.run([str(word) for word in [*words, *dict.fromkeys(listed(o, 'swift-const-vals-list'))]], capture_output=True, text=True)
    if done.returncode:
        raise Unsupported(done.stderr.strip().removeprefix('fl-ibtool: ') or 'fl-ibtool ended with status %d' % done.returncode)
    result = json.loads(done.stdout)
    made = {}
    if result['actions'] or 'force-metadata-output' in o:
        made = {'extract.actionsdata': {**(result['actions'] or EMPTY), 'generator': MADE_BY}, 'version.json': {'version': '3.0', 'toolsVersion': 'frostline-' + MADE_BY['version']}}
        if result['package']:
            made['extract.packagedata'] = result['package']
    lacks = []
    for place, what in (one.split(': warning: ', 1) for one in result['warnings']):
        lacks.append('App Intents: %s (%s)' % (what, os.path.basename(place)))
    for name in NAMES:
        (root / name).unlink(missing_ok=True)
    if result['errors']:
        print('\n'.join(result['errors']), file=sys.stderr)   # in Xcode's own words, with the place in the code: Xcode stops there too
        return 1
    if made or lacks:
        root.mkdir(parents=True, exist_ok=True)                 # the steps after this one read the folder, even an empty one
        publish.readable(str(root))
    elif root.is_dir() and not any(root.iterdir()):
        root.rmdir()                                            # it is called for every module, whether it has intents or not
    for name, content in made.items():
        with tempfile.TemporaryDirectory(prefix='.fl-', dir=root) as stage:
            (Path(stage) / name).write_text(json.dumps(content, sort_keys=True, separators=(',', ':')))
            publish.publish(str(Path(stage) / name), str(root / name))
    for file in o.get('stringsdata-file', []):
        mark(file)
    left_out.say(root, lacks)


def training(o):
    product = Path(o['product-path'][0])
    root = Path(o.get('extracted-metadata-path', [str(product / 'Metadata.appintents')])[0])
    (root / 'root.ssu.yaml').unlink(missing_ok=True)            # of an earlier build, with other phrases
    for folder in product.glob('*.lproj/nlu.appintents'):
        if folder.is_dir() and not folder.is_symlink():
            shutil.rmtree(folder)
    mark(Path(o['temp-dir-path'][0]) / 'root.ssu.yaml')


# ---------------------------------------------------------------- the phrases of shortcuts
TOKEN = re.compile(r'\s+|/\*.*?\*/|//[^\n]*|"((?:[^"\\]|\\.)*)"|([A-Za-z0-9_.$:/-]+)|([=;])', re.S)


def read_strings(path):
    """{key: value} of a .strings file"""
    raw = Path(path).read_bytes()
    text = raw.decode('utf-16') if raw[:2] in (b'\xff\xfe', b'\xfe\xff') else raw.decode('utf-8-sig')
    words, at = [], 0
    while at < len(text):
        found = TOKEN.match(text, at)
        if not found:
            raise ValueError('%s: %r is not expected there' % (path, text[at:at + 20]))
        at = found.end()
        if found[3]:
            words.append(('mark', found[3]))
        elif found[1] is not None or found[2]:
            words.append(('word', found[1] if found[1] is not None else found[2]))
    entries = [words[i:i + 4] for i in range(0, len(words), 4)]
    if any([kind for kind, _ in one] != ['word', 'mark', 'word', 'mark'] or one[1][1] != '=' or one[3][1] != ';' for one in entries):
        raise ValueError('%s: an entry is not "key" = "value";' % path)
    return {one[0][1]: [(None, one[2][1], False)] for one in entries}


def read_catalog(path):
    """{key: [(state, text, whether it is one of several)]} of a String Catalog"""
    try:
        said = json.loads(Path(path).read_text(encoding='utf-8-sig'))
    except json.JSONDecodeError as error:
        raise ValueError('%s: no String Catalog: %s' % (path, error)) from error
    if not isinstance(said, dict) or not isinstance(said.get('strings'), dict) or not all(isinstance(one, dict) for one in said['strings'].values()):
        raise ValueError('%s: a String Catalog without its strings' % path)

    def texts(node):
        if isinstance(node, dict):
            unit, several = node.get('stringUnit'), node.get('stringSet')
            if isinstance(unit, dict) and isinstance(unit.get('value'), str):
                yield unit.get('state'), unit['value'], False
            if isinstance(several, dict) and isinstance(several.get('values'), list):
                yield from ((several.get('state'), one, True) for one in several['values'] if isinstance(one, str))
            for name, inner in node.items():
                if name not in ('stringUnit', 'stringSet'):
                    yield from texts(inner)
    return {key: list(texts(one.get('localizations', {}))) for key, one in said['strings'].items()}


def shortcut_strings(o):
    """Each phrase has to name the app: Xcode stops at one that does not. An empty text and a new one, which nobody has translated, are not looked at."""
    wrong = []
    for file in [] if 'disable' in o else o.get('source-file', []):
        for key, texts in (read_catalog if file.endswith('.xcstrings') else read_strings)(file).items():
            bad = [text for state, text, _ in [(None, key, False), *texts] if text and state != 'new' and APP_NAME not in text]
            wrong += ['%s: error: the phrase "%s" does not name the app: %s has to be in it' % (file, text, APP_NAME) for text in dict.fromkeys(bad)]
    if wrong:
        print('\n'.join(wrong), file=sys.stderr)
        return 1
    print('[]')
    return 0


def main(name, words):
    try:
        return {'appintentsmetadataprocessor': metadata, 'appintentsnltrainingprocessor': training, 'appshortcutstringsprocessor': shortcut_strings}[name](options(words)) or 0
    except (Unsupported, OSError, ValueError, KeyError) as error:
        print('error: App Intents: %s' % ('the call has no --%s' % error.args[0] if isinstance(error, KeyError) else error), file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main(os.path.basename(sys.argv[0]), sys.argv[1:]))
