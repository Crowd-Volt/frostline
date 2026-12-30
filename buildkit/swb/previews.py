"""A #Preview that the open Swift compiler cannot compile.

A type that is declared inside of `#Preview { }` can have a `@State` property and use it through its `$`. Xcode's compiler finds that name, the open one does not: in the
argument of a macro it hides every name that another macro made, and the SDK of iOS 27 has `@State` as a macro (macros/tests/cases/preview-local-dollar.swift). Only Xcode
shows a preview, so the app loses nothing without it.

The project stays as it is. The compiler reads the text of such a file from a copy in the build folder that has empty lines where the preview stood, by an overlay of file
names (-vfsoverlay): each name and each line in an error, in the debugger and in #file is still the project's. Every other file, and every other preview, is read as ever.
When the text of a file cannot be followed to its end, the file is left alone."""
import json
import os
import re
import sys
from pathlib import Path

SKIP = {'.git', 'DerivedData', 'node_modules', 'xcuserdata', '.symlinks'}
LARGEST = 1024 * 1024
BEGIN = re.compile(r'#Preview\b')
STRING = re.compile(r'(#*)("""|")')
MORE = re.compile(r'\s*\w+\s*:\s*(?=\{)')                      # #Preview(as: .systemSmall) { ... } timeline: { ... }
TYPE = re.compile(r'\b(?:struct|class|actor|enum)\s+\w+')
MADE_BY_A_MACRO = re.compile(r'@State\b')
USED = re.compile(r'\$[A-Za-z_]')


class Lost(ValueError):
    """The text could not be followed"""


def after_string(text, at):
    """Where the string ends that begins at AT"""
    hashes, quote = STRING.match(text, at).groups()
    end, escape, at = quote + hashes, '\\' + hashes, at + len(hashes) + len(quote)
    while at < len(text):
        if text.startswith(end, at):
            return at + len(end)
        if text.startswith(escape, at):
            at += len(escape)
            at = after(text, at, '(', ')') if text.startswith('(', at) else at + 1
        elif text[at] == '\n' and quote == '"':
            break
        else:
            at += 1
    raise Lost


def after_comment(text, at):
    if text.startswith('//', at):
        end = text.find('\n', at)
        return len(text) if end < 0 else end
    deep, at = 1, at + 2
    while deep:
        found = re.compile(r'/\*|\*/').search(text, at)
        if not found:
            raise Lost
        deep, at = deep + (1 if found[0] == '/*' else -1), found.end()
    return at


def code(text, at=0):
    """(place, letter) for all of TEXT from AT on that is neither a string nor a comment. What stands in a string's brackets counts as the string."""
    while at < len(text):
        if text.startswith(('//', '/*'), at):
            at = after_comment(text, at)
        elif text[at] in '#"' and STRING.match(text, at):
            at = after_string(text, at)
        else:
            yield at, text[at]
            at += 1


def bare(text):
    """TEXT without its strings and comments"""
    return ''.join(letter for _, letter in code(text))


def after(text, at, opens, closes):
    """Where the bracket ends that begins at AT"""
    deep = 0
    for place, letter in code(text, at):
        deep += (letter == opens) - (letter == closes)
        if not deep:
            return place + 1
    raise Lost


def previews(text):
    """[(begin, end)] of each #Preview in TEXT"""
    found, end = [], 0
    for at, letter in code(text):
        if letter != '#' or at < end or not BEGIN.match(text, at):
            continue
        end = BEGIN.match(text, at).end()
        for opens, closes in ('()', '{}'):
            here = re.compile(r'\s*').match(text, end).end()
            if text.startswith(opens, here):
                end = after(text, here, opens, closes)
            elif opens == '{':
                raise Lost
        while more := MORE.match(text, end):
            end = after(text, more.end(), '{', '}')
        found.append((at, end))
    return found


def without(text):
    """TEXT with empty lines in the place of the previews that do not compile, or None when it has none"""
    if '#Preview' not in text or not MADE_BY_A_MACRO.search(text):
        return None
    try:
        found = [(begin, end) for begin, end in previews(text) if all(one.search(bare(text[begin:end])) for one in (TYPE, MADE_BY_A_MACRO, USED))]
    except Lost:
        return None
    for begin, end in reversed(found):
        text = text[:begin] + '\n' * text.count('\n', begin, end) + text[end:]
    return text if found else None


def files(roots):
    for top in roots:
        for root, folders, names in os.walk(top):
            folders[:] = sorted(name for name in folders if name not in SKIP)
            for name in sorted(names):
                if name.endswith('.swift'):
                    yield os.path.join(root, name)


def known_in(kept):
    """What the last build kept in the file KEPT. What is no list of ours counts as nothing known: then every file is read again."""
    try:
        known = json.loads(kept.read_text())
        right = all(len(one) == 3 and type(one[0]) is type(one[1]) is int and re.fullmatch(r'(?:\d+\.swift)?', one[2]) for one in known.values())
    except (OSError, ValueError, TypeError, AttributeError):
        return {}
    return known if right else {}


def overlay(roots, folder):
    """The overlay for the Swift files below ROOTS, in FOLDER, or None when no file needs one. What each file needs is kept, by its time and size."""
    folder, now, table = Path(folder), {}, []
    kept = folder / 'known.json'
    known = known_in(kept)
    for path in dict.fromkeys(os.path.realpath(one) for one in files(roots)):
        try:
            facts = os.stat(path)
        except OSError:
            continue
        before = known.get(path)
        if before and before[:2] == [facts.st_mtime_ns, facts.st_size] and (not before[2] or (folder / before[2]).is_file()):
            now[path] = before
        else:
            try:
                text = without(Path(path).read_bytes().decode()) if facts.st_size <= LARGEST else None
            except (OSError, UnicodeDecodeError):
                text = None
            now[path] = [facts.st_mtime_ns, facts.st_size, '%d.swift' % (max([0, *(int(one[2].partition('.')[0]) for one in (*known.values(), *now.values()) if one[2])]) + 1) if text is not None else '']
            if text is not None:
                folder.mkdir(parents=True, exist_ok=True)
                (folder / now[path][2]).write_bytes(text.encode())
                print('warning: a #Preview in %s is left out: it declares a type with a @State of its own, which the open Swift compiler cannot read there. Only Xcode shows a preview' % path, file=sys.stderr)
        if now[path][2]:
            table.append({'type': 'file', 'name': path, 'external-contents': str(folder / now[path][2])})
    if now != known and (now or known):
        folder.mkdir(parents=True, exist_ok=True)
        fresh = kept.with_suffix('.new')                        # a build can be stopped at any moment, and half a list must not lie there
        fresh.write_text(json.dumps(now))
        os.replace(fresh, kept)
        for old in {one.name for one in folder.glob('*.swift')} - {one[2] for one in now.values()}:
            (folder / old).unlink(missing_ok=True)
    if not table:
        return None
    text = json.dumps({'version': 0, 'case-sensitive': 'true', 'use-external-names': 'false', 'roots': table}, indent=1)
    path = folder / 'overlay.yaml'
    if not path.is_file() or path.read_text() != text:
        path.write_text(text)
    return path


def roots_of(objects):
    """The folders of the projects and packages in OBJECTS, swift-build's project"""
    return sorted({one['contents']['projectDirectory'] for one in objects if one['type'] == 'project' and one['contents'].get('projectDirectory')})
