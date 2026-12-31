"""The names that code has for the texts of a String Catalog, which Xcode's xcstringstool writes: Text(.welcome), String(localized: .Errors.notFound(count: 3)).

Only a text that a person added by hand gets one. Its name comes from its key without the arguments, the arguments from the texts in all languages. The texts of
Localizable.xcstrings stand in LocalizedStringResource itself, those of Errors.xcstrings in LocalizedStringResource.Errors. The member holds the key and its
arguments and never the text: that is looked up when the app runs.

Translated and changed from Paron, Copyright (c) 2026 Matin Zadeh Dolatabad, MIT (see ../NOTICE), which compared the rules with Xcode 27.2."""
import re
import unicodedata

KEYWORDS = set('''as associatedtype await borrowing break case catch class consuming continue default defer deinit do else enum extension fallthrough false fileprivate for func
guard if import in init inout internal is let nil nonisolated open operator precedencegroup private protocol public repeat rethrows return static struct subscript super switch
throw throws true try typealias var where while _'''.split())
TYPES = {'@': 'String', 'd': 'Int32', 'ld': 'Int', 'lld': 'Int', 'u': 'UInt32', 'lu': 'UInt', 'llu': 'UInt', 'f': 'Float', 'lf': 'Double', 'g': 'Double'}
# %2$(name)5.1f, %#@name@ for a part of the text that is counted by itself, %arg for the number of such a part. What is not whole is text, and %% is a percent sign.
SPECIFIER = re.compile(r'''%(?:%|(?:(?P<place>[1-9][0-9]*)\$)?(?:\#@(?P<part>[^@]+)@|(?:\((?P<name>[^)]+)\))?(?:(?P<value>arg)|
    (?P<form>[-+]?[0-9]*(?:\.[0-9]+)?)(?P<type>(?:hh|h|ll|l|q|z|t|j)?[diouxDOUX]|[lL]?[aefgAEFG]|[@cCsSp]))))''', re.X)
INCONSISTENT = 'its texts do not agree on their arguments'


class NoName(ValueError):
    """Why a text has no name in code"""


class Argument:
    """What stands in a text: its place, its name, its form (5.1) and its type (f); `part` for %#@name@, `arg` for %arg"""
    def __init__(self, place=None, name=None, form='', type='', counted=False):
        self.place, self.name, self.form, self.type, self.counted = place, name, form, type, counted


def arguments_in(text):
    for one in SPECIFIER.finditer(text):
        if one[0] != '%%':
            place = int(one['place']) if one['place'] else None
            yield one, Argument(place, one['part'] or one['name'], one['form'] or '', 'part' if one['part'] else one['value'] or one['type'])


def without_names(text):
    """TEXT as the phone reads it, which knows no names of arguments: %1$(name)@ is %1$@"""
    return SPECIFIER.sub(lambda one: one[0].replace('(%s)' % one['name'], '', 1) if one['name'] else one[0], text)


# ---------------------------------------------------------------- names
def starts_name(one):
    """Whether a name in Swift can begin with the character ONE"""
    return one in '_\u00ad\u00b7\u200d\u203f\ufeff' or one.isalpha() or one.isnumeric() and one not in '0123456789' or unicodedata.category(one) in ('So', 'Sc', 'Sk') and one not in '$`^' and ord(one) > 0x7f


def kept(one):
    return one not in '_\uff3f\u1806\ufe63\uff0d\u200b' and (starts_name(one) or unicodedata.category(one)[0] == 'M' or one in '0123456789$')


def capital(one):
    # A small letter that has no capital counts as one, as in Swift.
    return one.isupper() or one.islower() and one.upper() == one


def lowered(part):
    """HTMLView is htmlview, View is view: all capitals at the begin"""
    at = 0
    while at < len(part) and (capital(part[at]) or at and unicodedata.combining(part[at])):
        at += 1
    return ''.join(map(str.lower, part[:at])) + part[at:]


def raised(part):
    """view is View, HTMLView is Htmlview"""
    if not capital(part[0]):
        return part[0].upper() + part[1:] if part[0].islower() else part
    at = 1
    while at < len(part) and unicodedata.combining(part[at]):
        at += 1
    return part[:at] + lowered(part[at:])


def parts(text):
    """The parts of a name, each of which begins with a capital. The ' of it's is left out"""
    found, inside, no_case = [], False, False
    for at, one in enumerate(text):
        if one in "'\u2019" and at and text[at - 1].isalpha() and text[at + 1:at + 2].isalpha():
            continue
        if not kept(one):
            inside = False
            continue
        mark = unicodedata.category(one)[0] == 'M'
        if mark and not inside:
            continue
        cased = one.islower() or one.isupper()
        if inside and (mark or not (cased and no_case)):
            found[-1] += one
        else:
            found.append(one)
        inside, no_case = True, no_case if mark else not cased
    return found


def name_of(original, text=None, first=lowered):
    """The name for TEXT, which comes from ORIGINAL"""
    text = original if text is None else text
    if original in ('Any', 'Self'):
        return '`%s`' % original
    if original in ('Type', 'Protocol'):
        raise NoName('%s means something else in Swift' % original)
    made = '_' if next((one for one in text if one == '_' or kept(one)), '') == '_' else ''
    for part in parts(text):
        made += first(part) if not made else raised(part) if first is lowered else first(part)
    if not made:
        raise NoName('nothing in it can stand in a name')
    if made[0] in '0123456789$' or unicodedata.category(made[0])[0] == 'M':
        made = '_' + made
    if made == 'self':
        raise NoName('self means something else in Swift')
    return '`%s`' % made if made in KEYWORDS else made


def name_of_text(key):
    """The name for the text KEY: its arguments are out, a part that is counted by itself leaves its place and its name"""
    made, end, counted = [], 0, 0
    for one, argument in arguments_in(key):
        counted += argument.place is None
        made += [key[end:one.start()], '%', '%d$#@%s@' % (argument.place or counted, argument.name) if argument.type == 'part' else '']
        end = one.end()
    return name_of(key, ''.join(made) + key[end:])


def name_of_table(table):
    """The type that holds the texts of TABLE; None for Localizable, whose texts are in none"""
    if table == 'Localizable':
        return None
    return '`%s`' % table if table in KEYWORDS else name_of(table, first=lambda part: part[0].upper() + part[1:] if part[0].islower() else part)


# ---------------------------------------------------------------- arguments
def texts(node):
    """The texts of a language or of a part: the only one, or one for each case"""
    if isinstance(node.get('stringUnit'), dict) and isinstance(node['stringUnit'].get('value'), str):
        yield node['stringUnit']['value']
    for _, cases in sorted((node.get('variations') or {}).items()):
        for _, inner in sorted(cases.items()):
            yield from texts(inner)


def add(found, text, numbers, counted=0):
    """Puts the arguments of TEXT into FOUND, {place: argument}; those without a place come after the first COUNTED. Gives {part: place}"""
    parts_at, named = {}, {}
    for _, one in arguments_in(text):
        if one.type == 'part':
            if one.name not in parts_at:
                place = one.place or numbers.get(one.name)
                if place is None:
                    counted += 1
                    place = counted
                parts_at[one.name] = place
            continue
        place = one.place
        if place is None:
            counted += one.type != 'arg'
            place = max(counted, 1)
        if one.name and (one.name in named and (named[one.name] != place or one.type == 'arg')):
            raise NoName(INCONSISTENT)
        if one.name:
            named[one.name] = place
        if place in found and (found[place].name, found[place].type) != (one.name, one.type):
            raise NoName(INCONSISTENT)
        found[place] = one
    return parts_at


def arguments_of(localization):
    """{place: argument} of one language, with those of the parts that are counted by themselves"""
    found, parts_at = {}, {}
    counted_parts = localization.get('substitutions') or {}
    numbers = {name: part.get('argNum') for name, part in counted_parts.items()}
    for text in texts(localization):
        parts_at.update(add(found, text, numbers))
    own = {}
    for name, part in sorted(counted_parts.items()):
        form, number = part.get('formatSpecifier') or 'arg', numbers[name]
        place = parts_at.get(name, number)
        # %arg is the number itself, and has its place only where the catalog says one. As in Xcode, %(name)arg is %(name)a.
        value = '%' + ('%d$' % number if number else '') + form
        for text in texts(part):
            text = SPECIFIER.sub(lambda one: value if one[0] == '%arg' else one[0][:-3] + 'a' if one['value'] and one['name'] else one[0], text)
            add(found, text, {}, max((place or 1) - 1, 0))
        if place is None:
            continue
        whole = SPECIFIER.fullmatch('%' + form)
        own[place] = Argument(place, name if form != 'arg' else None, whole['form'] or '', whole['value'] or whole['type'], form != 'arg') if whole and whole[0] != '%%' and not whole['part'] else Argument(place, name, '', form, True)
    names = [one.name for one in found.values() if one.name]
    if len(set(names)) < len(names):
        raise NoName(INCONSISTENT)
    return {**found, **own}


def arguments(key, entry, source, warn):
    """[(label or None, argument)] of the text KEY in all its languages; the source language has the last word"""
    languages = {language: arguments_of(one) for language, one in (entry.get('localizations') or {}).items()}
    if source not in languages:
        languages[source] = {}
        add(languages[source], key, {})
    every = {}
    for language in sorted(languages, key=lambda one: (one == source, one)):
        for place, one in languages[language].items():
            label = None
            if one.name:
                try:
                    label = name_of(one.name)
                except NoName as why:
                    warn('key %r, language %r: the argument %s has no label: %s' % (key, language, one.name, why))
            every[place] = label, one
    if every and max(every) != len(every):
        raise NoName('no language uses the argument %d' % min(set(range(1, max(every))) - set(every)))
    labels = {}
    for _, (label, one) in sorted(every.items()):
        if one.type not in TYPES:
            raise NoName('an argument %%%s%s has no type in Swift' % (one.form, one.type))
        if label and not one.counted and labels.setdefault(label, one.name) != one.name:
            raise NoName('its arguments %s and %s would both be %s' % (labels[label], one.name, label))
    return [every[place] for place in sorted(every)]


# ---------------------------------------------------------------- the file
def quoted(text):
    """TEXT as a string of Swift"""
    known = {'\\': '\\\\', '"': '\\"', '\0': '\\0', '\t': '\\t', '\n': '\\n', '\r': '\\r'}
    return '"%s"' % ''.join(known.get(one) or ('\\u{%X}' % ord(one) if unicodedata.category(one) in ('Cc', 'Cf') else one) for one in text)


def swift_file(catalog, table, warn):
    """The Swift file with the names of the texts of CATALOG; WARN is told of each text that has none"""
    source, members = catalog.get('sourceLanguage', 'en'), {}
    for key, entry in sorted(catalog.get('strings', {}).items()):
        if entry.get('extractionState') != 'manual' or entry.get('generatesSymbol') is False:
            continue
        try:
            name, found = name_of_text(key), arguments(key, entry, source, warn)
        except NoName as why:
            warn('no Swift symbol for a string: key %r: %s' % (key, why))
            continue
        named = [(label or 'arg%d' % at, '%s: %s' % (label or '_ arg%d' % at, TYPES[one.type]), one) for at, (label, one) in enumerate(found, 1)]
        head = 'func %s(%s) ->' % (name, ', '.join(parameter for _, parameter, _ in named)) if named else 'var %s:' % name
        values = ''.join('\\(%s)' % label if one.type == '@' else '\\(%s, specifier: "%%%s%s")' % (label, one.form, one.type) for label, _, one in named)
        # What the compiler takes for one and the same: names and types, not how an argument is called inside.
        members.setdefault(re.sub(r'\b_ arg\d+', '_', head), []).append((key, ['static %s LocalizedStringResource {' % head,
                           '    LocalizedStringResource(%s,%s table: %s, bundle: resourceBundleDescription)' % (quoted(key), ' defaultValue: "%s",' % values if named else '', quoted(table)), '}']))
    lines = []
    for head, same in members.items():
        if len(same) > 1:
            # A guess could show the wrong text without a word, so none of them has a name, and code that uses one does not compile.
            warn('no Swift symbol for a string: %s would all be .%s' % (', '.join(repr(key) for key, _ in same), re.split(r'[ (:]', head)[1]))
        else:
            lines += same[0][1]
    if not lines:
        return HEAD
    try:
        place = name_of_table(table)
    except NoName as why:
        warn('no Swift symbols for the table %s: %s' % (table, why))
        return HEAD
    lines = ['enum %s {' % place, *('    ' + line for line in lines), '}'] if place else lines
    return HEAD + '\n'.join(['', SINCE, 'nonisolated extension LocalizedStringResource {', *('    ' + line for line in lines), '}', ''])


SINCE = '@available(iOS 16.0, macOS 13.0, tvOS 16.0, watchOS 9.0, *)'
HEAD = '''// Written by flb: the strings of this module that were added by hand, by name.
import Foundation

#if SWIFT_PACKAGE
%s
private nonisolated let resourceBundleDescription = LocalizedStringResource.BundleDescription.atURL(Foundation.Bundle.module.bundleURL)
#else
private final class ResourceBundleClass {}
%s
private nonisolated let resourceBundleDescription = LocalizedStringResource.BundleDescription.forClass(ResourceBundleClass.self)
#endif
''' % (SINCE, SINCE)
