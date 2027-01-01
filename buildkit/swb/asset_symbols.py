"""The names of a project's assets in Swift and Objective-C, which Xcode's actool writes: Image(.logo), UIColor.accent, ACImageNameLogo.

An asset catalog is a tree of folders, each with a Contents.json. An asset's name is that of its folder; folders that "provide a namespace" stand before it with
a slash. Swift gets one member for each colour and each picture; a namespace is an enum around them. From iOS 17 on, the system has the types ColorResource
and ImageResource; for an app that also runs on older versions, both are declared here."""
import json
import plistlib
import re
import sys
import unicodedata
from pathlib import Path
from typing import NamedTuple

KINDS = {'.colorset': 'color', '.imageset': 'image', '.symbolset': 'symbol', '.dataset': 'data', '.appiconset': 'icon', '.stickerpack': 'sticker'}
SYSTEM = '@available(iOS 17.0, macOS 14.0, tvOS 17.0, watchOS 10.0, *)'
# the first versions with the calls that the names stand for; an app can be for an older one still
SINCE = {'UIKit': '@available(iOS 11.0, tvOS 11.0, *)', 'SwiftUI': '@available(iOS 13.0, macOS 10.15, tvOS 13.0, watchOS 6.0, *)'}


class Entry(NamedTuple):
    name: str
    kind: str
    tags: frozenset
    catalog: str
    path: Path


def entries(catalogs):
    """Every asset of CATALOGS that is a folder of a known kind"""
    def visit(folder, before, tags, catalog):
        path = folder / 'Contents.json'
        properties = json.loads(path.read_text(encoding='utf-8-sig')).get('properties', {}) if path.is_file() else {}
        tags = tags | set(properties.get('on-demand-resource-tags', []))
        if folder.suffix in KINDS:
            yield Entry(before + folder.stem, KINDS[folder.suffix], frozenset(tags), catalog, folder)
            return
        before += folder.name + '/' if properties.get('provides-namespace') else ''
        for child in sorted(folder.iterdir()):
            if child.is_dir():
                yield from visit(child, before, tags, catalog)
    for catalog in catalogs:
        if Path(catalog).suffix != '.icon':                     # one picture, which gets no name
            yield from visit(Path(catalog), '', set(), catalog)


def print_tags(catalogs):
    combinations = sorted({tuple(sorted(entry.tags)) for entry in entries(catalogs) if entry.tags})
    plistlib.dump({'com.apple.actool.asset-tag-combinations': [list(tags) for tags in combinations]}, sys.stdout.buffer)


# ---------------------------------------------------------------- names
# The words that actool puts in backticks: as members, and as names of a folder, which begin with a capital. `open` and `await` are none of them.
KEYWORDS = set('''as associatedtype break case catch class continue default defer deinit do else enum extension fallthrough false fileprivate for func guard if import in init
inout internal is let nil operator precedencegroup private protocol public repeat rethrows return self static struct subscript super switch throw throws true try typealias var
where while'''.split())


def letters(name):
    """The characters of NAME, each with the marks on it"""
    found = []
    for one in name:
        if found and unicodedata.category(one)[0] == 'M':
            found[-1] += one
        else:
            found.append(one)
    return found


def words(name):
    """URLImage-2x is URL, Image, 2, x. What is no letter and no digit is in no word. The last of several capitals belongs to the small letters after it."""
    found, before = [], None
    text = letters(name)
    for at, one in enumerate(text):
        now = 'capital' if one[0].isupper() else 'letter' if one[0].isalpha() else 'digit' if one[0].isnumeric() else None
        after = text[at + 1][0] if at + 1 < len(text) else ''
        if now is None:
            pass
        elif before is None or (now == 'capital' and before == 'capital' and after.islower()) or (now != before and (before, now) != ('capital', 'letter')):
            found.append(one)
        else:
            found[-1] += one
        before = now
    return found


def capitals_only(found):
    return bool(found) and all(unicodedata.category(one) in ('Lu', 'Lt', 'Nd') for one in ''.join(found))


def without_kind(found):
    """photoImage is photo, AccentColor is Accent: the last word says only what the asset is"""
    while len(found) > 1 and found[-1].lower() in ('image', 'color'):
        found = found[:-1]
    return found


def capitalized(word):
    return word[:1].upper() + word[1:]


def finished(made, keywords):
    if not made:
        return None
    return '_' + made if made[0] in '0123456789' else '`%s`' % made if made in keywords else made


def namespace_name(name):
    """menu-icons is MenuIcons. None for Type, Protocol and Self: Swift reads X.Type as the type of X, and code cannot reach a type of that name inside of X."""
    found = without_kind(words(name))
    made = '_'.join(found) if capitals_only(found) else ''.join(map(capitalized, found))
    return None if made in ('Type', 'Protocol', 'Self') else finished(made, {'Any'})


def member_name(name):
    """menu-icon is menuIcon, photoImage is photo, URLIcon is urlIcon, share-24x24 is share24X24, TV-16 is TV_16, 2nd is _2Nd, public is `public`. None for a name without a letter or digit"""
    found = without_kind(words(name))
    if capitals_only(found):
        return finished('_'.join(found), KEYWORDS)
    return finished(''.join([*(''.join(map(str.lower, one)) for one in found[:1]), *map(capitalized, found[1:])]), KEYWORDS)


def c_name(name, kind):
    """ACImageNamePhotoImage: every word, and of these only the letters of ASCII. None when none is left"""
    found = words(name)
    if capitals_only(found):
        made = ('_' if len(found) > 1 else '') + '_'.join(found)
    else:
        made = ''.join(one for one in letters(''.join(map(capitalized, found))) if one.isascii())
    return ('ACColorName' if kind == 'color' else 'ACImageName') + made if made else None


# ---------------------------------------------------------------- Swift
def quoted(text):
    return '"%s"' % text.replace('\\', '\\\\').replace('"', '\\"')


def members(names, kind, type_name, before='', depth=1):
    """The members of the type TYPE_NAME for NAMES, {name: None, name/: the names in that namespace}"""
    lines, taken, pad = [], set(), '    ' * depth
    for name, inner in names.items():
        name = name.rstrip('/')
        made = member_name(name) if inner is None else namespace_name(name)
        if made is None and inner is None:
            continue                                            # no letter and no digit, so Xcode gives it no name either
        if made is None:
            lines.append('%s#warning("the assets in the folder %s have no names in Swift, which has another meaning for it; they are there by their own names")' % (pad, (before + name).replace('"', "'")))
        elif made in taken:
            lines.append('%s#warning("the asset %s has the same Swift name as another one: %s")' % (pad, (before + name).replace('"', "'"), made))
        elif inner is None:
            lines.append('%sstatic let %s = %s(name: %s, bundle: resourceBundle)' % (pad, made, type_name, quoted(before + name)))
        else:
            lines += ['%senum %s {' % (pad, made), *members(inner, kind, type_name, before + name + '/', depth + 1), pad + '}']
        taken.add(made)
    return lines


# What the types themselves have: an asset with such a name gets no short one, so .red and .primary stay the system's. Color(.red) is the asset.
TAKEN = {name: frozenset(words.split()) for name, words in {
    'UIKit.UIColor': '''black blue brown buttonFontSize clear cyan darkGray darkText gray green groupTableViewBackground label labelFontSize lightGray lightText link
                      magenta opaqueSeparator orange placeholderText purple quaternaryLabel quaternarySystemFill red secondaryLabel secondarySystemBackground
                      secondarySystemFill secondarySystemGroupedBackground separator smallSystemFontSize systemBackground systemBlue systemBrown systemCyan systemFill
                      systemFontSize systemGray systemGray2 systemGray3 systemGray4 systemGray5 systemGray6 systemGreen systemGroupedBackground systemIndigo systemMint
                      systemOrange systemPink systemPurple systemRed systemTeal systemYellow tertiaryLabel tertiarySystemBackground tertiarySystemFill
                      tertiarySystemGroupedBackground white yellow''',
    'SwiftUI.Color': '''black blue brown clear cyan gray green indigo mint orange pink primary purple red secondary teal transferRepresentation white yellow''',
    'UIKit.UIImage': 'actions add checkmark remove strokedCheckmark'}.items()}


def shortcuts(names, kind, resource, value, label, nested=True, depth=1, warn=True):
    """The members that make a VALUE of a RESOURCE by its name: UIColor.accent, and UIColor.Theme.accent for one in a namespace"""
    lines, taken, pad = [], set(), '    ' * depth
    for name, inner in names.items():
        made = member_name(name) if inner is None else namespace_name(name.rstrip('/'))
        if made is None or made in taken or inner is not None and not nested:
            continue                                            # members() warns of two assets with one name
        taken.add(made)
        if inner is None and depth == 1 and made in TAKEN[value]:
            if nested and warn:                                 # told once, and not for ShapeStyle again
                lines.append('%s#warning("the asset %s has no short name: %s.%s is the system\'s own")' % (pad, name.replace('"', "'"), value.partition('.')[2], made))
        elif inner is None:
            lines.append('%sstatic var %s: %s { .init(%s%s.%s) }' % (pad, made, value, label, resource, made))
        else:
            deeper = shortcuts(inner, kind, '%s.%s' % (resource, made), value, label, nested, depth + 1, warn)
            lines += ['%senum %s {' % (pad, made), *deeper, pad + '}'] if deeper else []
    return lines


def tree(names):
    """{name: None, namespace/: {name: ...}}. A picture and a namespace can have one name: they are `menu` and `Menu` in Swift."""
    made = {}
    for name in sorted(set(names)):
        *above, last = name.split('/')
        place = made
        for part in above:
            place = place.setdefault(part + '/', {})
        place[last] = None
    return made


def swift_file(found, options):
    names = {'color': [one.name for one in found if one.kind == 'color'], 'image': [one.name for one in found if one.kind in ('image', 'symbol')]}
    frameworks = {word for text in options.get('--generate-asset-symbol-framework-support', []) for word in text.split()} or {'UIKit', 'SwiftUI'}
    short = options.get('--generate-swift-asset-symbol-extensions', ['YES']) != ['NO']
    old = int(options.get('--minimum-deployment-target', ['99'])[0].split('.')[0]) < 17
    lines = ['// Written by flb: the assets of this module by name.', 'import Foundation']
    for framework in ('UIKit', 'SwiftUI'):
        if framework in frameworks or old:
            lines += ['#if canImport(%s)' % framework, 'import ' + framework, '#endif']
    lines += ['import DeveloperToolsSupport'] if not old else []
    lines += ['', '#if SWIFT_PACKAGE', 'private let resourceBundle = Foundation.Bundle.module', '#else', 'private final class ResourceBundleClass {}',
              'private let resourceBundle = Foundation.Bundle(for: ResourceBundleClass.self)', '#endif', '']
    if old:
        lines += OLD.splitlines() + ['']
    available = [] if old else [SYSTEM]
    for kind, all_names in names.items():
        # The system's type by its full name: an app or a library in it can have an ImageResource of its own (Kingfisher has).
        type_name = ('' if old else 'DeveloperToolsSupport.') + kind.capitalize() + 'Resource'
        lines += [*available, 'extension %s {' % type_name, *members(tree(all_names), kind, type_name), '}', '']
        if not short:
            continue
        targets = [('UIKit', 'UIKit.UI' + kind.capitalize(), 'UIKit.UI' + kind.capitalize(), 'resource: ')]
        if kind == 'color':
            targets += [('SwiftUI', 'SwiftUI.Color', 'SwiftUI.Color', ''), ('SwiftUI', 'SwiftUI.ShapeStyle where Self == SwiftUI.Color', 'SwiftUI.Color', '')]
        for framework, place, kind_of_value, label in targets:
            # Swift has no type inside of a protocol, so ShapeStyle gets the names outside of every namespace only.
            made = shortcuts(tree(all_names), kind, type_name, kind_of_value, label, nested=' where ' not in place, warn=options.get('--generate-asset-symbol-warnings') != ['NO']) if framework in frameworks else []
            if made:
                lines += ['#if canImport(%s)' % framework, *(available or [SINCE[framework]]), 'extension %s {' % place, *made, '}', '#endif', '']
    return '\n'.join(lines)


OLD = '''struct ColorResource: Hashable, Sendable {
    fileprivate let name: String
    fileprivate let bundle: Foundation.Bundle
    init(name: String, bundle: Foundation.Bundle) { self.name = name; self.bundle = bundle }
}
struct ImageResource: Hashable, Sendable {
    fileprivate let name: String
    fileprivate let bundle: Foundation.Bundle
    init(name: String, bundle: Foundation.Bundle) { self.name = name; self.bundle = bundle }
}
#if canImport(UIKit)
@available(UIKit)
extension UIKit.UIColor {
    convenience init(resource: ColorResource) { self.init(named: resource.name, in: resource.bundle, compatibleWith: nil)! }
}
@available(UIKit)
extension UIKit.UIImage {
    convenience init(resource: ImageResource) { self.init(named: resource.name, in: resource.bundle, compatibleWith: nil)! }
}
#endif
#if canImport(SwiftUI)
@available(SwiftUI)
extension SwiftUI.Color {
    init(_ resource: ColorResource) { self.init(resource.name, bundle: resource.bundle) }
}
@available(SwiftUI)
extension SwiftUI.Image {
    init(_ resource: ImageResource) { self.init(resource.name, bundle: resource.bundle) }
}
#endif'''
for framework, since in SINCE.items():
    OLD = OLD.replace('@available(%s)' % framework, since)


# ---------------------------------------------------------------- Objective-C, and the list for editors
def objc_file(found, options):
    lines = ['// Written by flb: the assets of this module by name.', '#import <Foundation/Foundation.h>', '#if __has_attribute(swift_private)',
             '#define AC_SWIFT_PRIVATE __attribute__((swift_private))', '#else', '#define AC_SWIFT_PRIVATE', '#endif', '']
    bundle, taken = options.get('--bundle-identifier'), set()
    if bundle and any(one.kind == 'color' for one in found):
        lines += ['static NSString * const ACBundleID AC_SWIFT_PRIVATE = @%s;' % quoted(bundle[0])]
    for kind in ('color', 'image', 'symbol'):
        for name in sorted({one.name for one in found if one.kind == kind}):
            made = c_name(name, kind)
            if made is None:
                continue
            lines.append('#warning the asset %s has the same name as another one: %s' % (name, made) if made in taken else
                         'static NSString * const %s AC_SWIFT_PRIVATE = @%s;' % (made, quoted(name)))
            taken.add(made)
    return '\n'.join([*lines, '', '#undef AC_SWIFT_PRIVATE', ''])


def index(found):
    return plistlib.dumps({key: [{'catalogPath': str(Path(one.catalog).resolve()), 'relativePath': './' + str(one.path.relative_to(one.catalog)),
                                  'objcSymbol': c_name(one.name.rpartition('/')[2], kind) or '', 'swiftSymbol': member_name(one.name.rpartition('/')[2]) or ''}
                                 for one in sorted(found) if one.kind == kind] for key, kind in (('colors', 'color'), ('images', 'image'), ('symbols', 'symbol'))})


def write(options, catalogs):
    found = [one for one in entries(catalogs) if one.kind in ('color', 'image', 'symbol')]
    for option, made in (('--generate-swift-asset-symbols', lambda: swift_file(found, options)), ('--generate-objc-asset-symbols', lambda: objc_file(found, options)),
                         ('--generate-asset-symbol-index', lambda: index(found))):
        for path in options.get(option, []):
            data = made()
            Path(path).write_bytes(data if isinstance(data, bytes) else data.encode())
