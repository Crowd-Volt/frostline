#!/usr/bin/env -S python3 -I -B
"""intentbuilderc: SiriKit's intent definitions (.intentdefinition), as swift-build calls Xcode's tool of that name.

  intentbuilderc generate -input A.intentdefinition -output DIR -language Swift [-swiftVersion 5.0] [-visibility public] [-classPrefix XY] [-moduleName M] [-dryRun]
  intentbuilderc compile -input A.intentdefinition -output DIR

`generate` writes the classes that an app uses: one file for each intent, type and enum. `compile` puts the definition into the app, without the hash that Xcode writes for each
intent and nobody else knows how to make: the app's own code can use its intents, and whether Siri and Shortcuts offer them is not known. Every build says so."""
import argparse
import copy
import plistlib
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent)]
import left_out  # noqa: E402


class Unsupported(ValueError):
    pass


def identifier(value):
    """VALUE, which becomes a name in source code and of a file: letters of any language, digits and `_`, and nothing else"""
    if not isinstance(value, str) or not value.isidentifier():
        raise Unsupported(f'not made on Linux yet: identifier {value!r}')
    return value


def cap(s):
    return s[:1].upper() + s[1:]


def plain(data):
    """A copy of a definition in the form that the rest reads: parameters in the order of the editor, Apple's own types under the names of their kinds, and an enum without a file of its
    own (INEnumGeneratesHeader) once for each intent that uses it, with the intent's name in front, as Xcode writes it"""
    data, own = copy.deepcopy(data), {}
    enums = {one['INEnumName']: one for one in data.get('INEnums', [])}
    lists = [(one, one.get('INTypeProperties', []), 'INTypeProperty') for one in data.get('INTypes', [])]
    for intent in data.get('INIntents', []):
        lists += [(intent, intent.get('INIntentParameters', []), 'INIntentParameter'), (intent, intent.get('INIntentResponse', {}).get('INIntentResponseParameters', []), 'INIntentResponseParameter')]
    for owner, values, key in lists:
        values.sort(key=lambda one: one.get(key + 'DisplayPriority', 0))
        for one in values:
            if one.get(key + 'Type') == 'Object' and one.get(key + 'ObjectTypeNamespace') == 'System' and one.get(key + 'ObjectType') in KINDS:
                one[key + 'Type'] = one.pop(key + 'ObjectType')
                del one[key + 'ObjectTypeNamespace']
            enum = enums.get(one.get(key + 'EnumType'))
            if enum and not enum.get('INEnumGeneratesHeader', True):
                if 'INIntentName' not in owner:
                    raise Unsupported('not made on Linux yet: %s, a property of a type whose enum has no file of its own' % one.get(key + 'Name'))
                if one.get(key + 'SupportsResolution') or one.get(key + 'SupportsDynamicEnumeration'):
                    raise Unsupported('not made on Linux yet: %s, a parameter to be asked for whose enum has no file of its own' % one.get(key + 'Name'))
                name = owner['INIntentName'] + enum['INEnumName']
                own[name] = {**{k: v for k, v in enum.items() if k != 'INEnumClassName'}, 'INEnumName': name, 'of': owner['INIntentName'], 'instead': enum['INEnumName']}
                one[key + 'EnumType'] = name
    if own:
        data['INEnums'] = [*data['INEnums'], *own.values()]
    return data


class Model:
    def __init__(self, data, prefix=''):
        if not isinstance(data, dict):
            raise Unsupported('not made on Linux yet: intent definition root (expected dictionary)')
        self.data = data = plain(data)
        self.prefix = prefix
        self.swift_access = "public "
        identifier(prefix or '_')
        if data.get('INIntentDefinitionModelVersion') != '1.2':
            raise Unsupported('not made on Linux yet: INIntentDefinitionModelVersion: ' + str(data.get('INIntentDefinitionModelVersion')))
        self.enums = data.get('INEnums', [])
        self.types = data.get('INTypes', [])
        intents = data.get('INIntents', [])
        for intent in intents:
            if intent.get('INIntentType') not in ('Custom', 'System'):
                raise Unsupported(f"not made on Linux yet: INIntentType {intent.get('INIntentType')}")
            identifier(intent['INIntentName'])
        # System intents already have classes and handling protocols in Intents.framework.
        # Their system-owned parameter schema stays in the definition, not generated source.
        self.intents = [i for i in intents if i['INIntentType'] == 'Custom']
        for e in self.enums:
            identifier(e['INEnumName'])
            if not e.get('INEnumValues'):
                raise Unsupported('not made on Linux yet: empty enum: ' + e['INEnumName'])
            seen_values = set()
            seen_names = set()
            if e.get('INEnumType', 'Regular') != 'Regular':
                raise Unsupported(f"not made on Linux yet: INEnumType {e['INEnumType']}")
            for v in e.get('INEnumValues', []):
                value_name = identifier(v['INEnumValueName'])
                if 'INEnumValueIndex' not in v and value_name != 'unknown':
                    raise Unsupported('not made on Linux yet: missing INEnumValueIndex: ' + value_name)
                index = v.get('INEnumValueIndex', 0)
                if type(index) is not int or not -(2**63) <= index < 2**63:
                    raise Unsupported('not made on Linux yet: enum index: ' + str(index))
                if index in seen_values or value_name in seen_names:
                    raise Unsupported('not made on Linux yet: duplicate enum value: ' + value_name)
                seen_values.add(index)
                seen_names.add(value_name)
        for t in self.types:
            identifier(t['INTypeName'])
            if t.get('INTypeSuperclass') not in (None, '', 'INObject'):
                raise Unsupported('not made on Linux yet: INTypeSuperclass: ' + str(t['INTypeSuperclass']))
            for p in t.get('INTypeProperties', []):
                identifier(p['INTypePropertyName'])
                if not p.get('INTypePropertyDefault'):
                    self.type(p, 'INTypeProperty')
        for i in self.intents:
            if i.get('INIntentType') != 'Custom':
                raise Unsupported(f"not made on Linux yet: INIntentType {i.get('INIntentType')}")
            identifier(i['INIntentName'])
            self.intent_name(i)
            for p in i.get('INIntentParameters', []):
                identifier(p['INIntentParameterName'])
                for key, value in p.items():
                    if value and 'Search' in key and key != 'INIntentParameterSupportsSearch':
                        raise Unsupported('not made on Linux yet: parameter search feature: ' + key)
                self.type(p, 'INIntentParameter')
            for p in i.get('INIntentResponse', {}).get('INIntentResponseParameters', []):
                identifier(p['INIntentResponseParameterName'])
                self.type(p, 'INIntentResponseParameter')
        declared = set()
        for items, key, suffixes in [(self.types, 'INType', ['', 'ResolutionResult']),
                                      (self.enums, 'INEnum', ['', 'ResolutionResult']),
                                      (self.intents, 'INIntent', ['', 'Handling', 'Response', 'ResponseCode'])]:
            for item in items:
                for suffix in suffixes:
                    name = self.class_name(item, key) + suffix
                    if name in declared:
                        raise Unsupported('not made on Linux yet: generated declaration collision: ' + name)
                    declared.add(name)

    def class_name(self, item, key):
        name = identifier(item.get(key + 'ClassName', item[key + 'Name'] + ('Intent' if key == 'INIntent' else '')))
        return name if key + 'ClassName' in item else identifier(self.prefix + name)            # one that the editor wrote into the definition does not count

    def objc_name(self, name):
        if any(self.class_name(item, key) == name for items, key in [(self.types, 'INType'), (self.enums, 'INEnum'), (self.intents, 'INIntent')] for item in items):
            return name
        return identifier(self.prefix + name)

    def name(self, name):
        for items, key in [(self.types, 'INType'), (self.enums, 'INEnum')]:
            for item in items:
                if item[key + 'Name'] == name:
                    resolved = self.class_name(item, key)
                    return self.objc_name(resolved) if getattr(self, 'language', 'Swift') == 'Objective-C' else resolved
        return identifier(name)

    def intent_name(self, i):
        name = self.class_name(i, 'INIntent')
        return self.objc_name(name) if getattr(self, 'language', 'Swift') == 'Objective-C' else name

    def raw_name(self, name):
        for items, key in [(self.types, 'INType'), (self.enums, 'INEnum')]:
            for item in items:
                alias = self.class_name(item, key)
                if name in (alias, self.objc_name(alias)):
                    return identifier(item[key + 'Name'])
        return identifier(name)

    def type(self, p, key):
        for suffix in ['ObjectTypeNamespace', 'EnumTypeNamespace']:
            namespace = p.get(key + suffix)
            if namespace and namespace != self.data.get('INIntentDefinitionNamespace'):
                raise Unsupported('not made on Linux yet: external type namespace: ' + namespace)
        many, objc = p.get(key + 'SupportsMultipleValues'), getattr(self, 'language', 'Swift') == 'Objective-C'
        if objc and any(one['INEnumName'] == p.get(key + 'EnumType') and 'of' in one for one in self.enums):
            raise Unsupported('not made on Linux yet in Objective-C: %s, whose enum has no file of its own' % p.get(key + 'Name', '?'))
        if objc and (many and key + 'EnumType' in p or p.get(key + 'Type') in SWIFT_ONLY):
            raise Unsupported('not made on Linux yet in Objective-C: %s, which is %s' % (p.get(key + 'Name', '?'), 'a list of an enum' if key + 'EnumType' in p else p[key + 'Type']))
        if key + 'EnumType' in p:
            ref = p[key + 'EnumType']
            if ref not in [e['INEnumName'] for e in self.enums]:
                raise Unsupported('not made on Linux yet: external enum: ' + ref)
            t = self.name(ref)
        elif p.get(key + 'Type') == 'Object':
            ref = p.get(key + 'ObjectType')
            if ref not in [t['INTypeName'] for t in self.types]:
                raise Unsupported('not made on Linux yet: external object: ' + str(ref))
            t = self.name(ref)
        else:
            typ = p.get(key + 'Type')
            if typ not in KINDS:
                raise Unsupported('not made on Linux yet: parameter/property type: ' + str(typ))
            t = KINDS[typ]
        if many and not objc and (key + 'EnumType' in p or p[key + 'Type'] in LISTED):      # in a list a number is a number of Swift, and so is the value of an enum
            t = 'Int' if key + 'EnumType' in p else LISTED[p[key + 'Type']]
        plain = key + 'EnumType' in p or p[key + 'Type'] == 'Double'                         # these two are never nil
        return ('[' + t + ']' if many else t) + ('' if plain else '?')


# What the editor calls a measurement: its unit. Intents has a resolution result for each.
UNITS = {'Distance': 'Length', 'Energy': 'Energy', 'Mass': 'Mass', 'Speed': 'Speed', 'Temperature': 'Temperature', 'Volume': 'Volume'}
# Kinds whose Swift was compared with Xcode's. Nobody has looked at its Objective-C for them.
SWIFT_ONLY = {'Double': 'Double', 'Date': 'Date', 'DateComponentsRange': 'INDateComponentsRange', 'Location': 'CLLocation', 'Image': 'INImage', 'Data': 'Data',
              **{kind: 'Measurement<Unit%s>' % unit for kind, unit in UNITS.items()}}
LISTED = {'Integer': 'Int', 'Decimal': 'Double'}
KINDS = {'String': 'String', 'URL': 'URL', 'Integer': 'NSNumber', 'Decimal': 'NSNumber', 'Boolean': 'NSNumber', 'SpeakableString': 'INSpeakableString', 'DateComponents': 'DateComponents',
         'File': 'INFile', 'TimeInterval': 'NSNumber', 'Placemark': 'CLPlacemark', 'Person': 'INPerson', 'CurrencyAmount': 'INCurrencyAmount', 'PaymentMethod': 'INPaymentMethod',
         'Measurement': 'String', **SWIFT_ONLY}


# As Xcode writes them: a collection of options keeps NSString for String and NSNumber for Boolean, but takes Int for Integer and Double for Decimal. The older callback with an
# array has the types of Swift.
OPTION_ELEMENT = {'String': 'NSString', 'URL': 'NSURL', 'DateComponents': 'NSDateComponents'}


def option_element(model, p, legacy=False):
    """Swift element type of an INObjectCollection or deprecated array callback."""
    kind = p.get('INIntentParameterType')
    if kind in LISTED:
        return LISTED[kind]
    if kind in UNITS and not legacy:
        return 'NSMeasurement'
    t = model.type(p, 'INIntentParameter').rstrip('?').strip('[]')
    return t if legacy else OPTION_ELEMENT.get(t, t)


def validate_compilation(data):
    """The mistakes in a definition at which Xcode's compiler stops. It writes the classes even then, and so does this one."""
    errors = []
    for intent in data.get('INIntents', []):
        if intent.get('INIntentType') == 'System':
            continue
        name = intent['INIntentName']
        category = intent.get('INIntentCategory', '')
        if not isinstance(category, str) or not category or category != category.lower():
            errors.append(f"{name}: ‘{category or '(null)'} / (null)’ is not a valid category.")
        for p in intent.get('INIntentParameters', []):
            if not p.get('INIntentParameterSupportsResolution') or p.get('INIntentParameterType') == 'Object' or 'INIntentParameterEnumType' in p:
                continue
            prompts = p.get('INIntentParameterPromptDialogs', [])
            if not any(d.get('INIntentParameterPromptDialogType') == 'Primary' and d.get('INIntentParameterPromptDialogFormatString') for d in prompts):
                errors.append(f"{name}.{p['INIntentParameterName']}: Parameter voice-only prompt dialog can’t be empty. Alternately, this parameter can be marked as unresolvable.")
        for p in intent.get('INIntentParameters', []):
            if p.get('INIntentParameterType') == 'Measurement':
                errors.append(f"{name}.{p['INIntentParameterName']}: parameters that are measurements are not made on Linux yet")
    for obj in data.get('INTypes', []):
        if not obj.get('INTypeDisplayName'):
            errors.append(obj['INTypeName'] + ': Type must have a display name.')
    for enum in data.get('INEnums', []):
        for value in enum.get('INEnumValues', []):
            if not value.get('INEnumValueDisplayName'):
                errors.append(enum['INEnumName'] + '.' + value['INEnumValueName'] + ': Enum case must have a display name.')
    if errors:
        raise Unsupported('\n'.join(errors))


def words():
    p = argparse.ArgumentParser(prog='intentbuilderc', allow_abbrev=False)
    p.add_argument('action', choices=['compile', 'generate'])
    p.add_argument('-input', required=True, type=Path)
    p.add_argument('-output', required=True, type=Path)
    p.add_argument('-classPrefix', default='')
    p.add_argument('-language', choices=['Swift', 'Objective-C', 'None'], default='Swift')
    p.add_argument('-swiftVersion', default='5.0')
    p.add_argument('-visibility', choices=['public', 'private', 'project'], default='public')
    p.add_argument('-moduleName', default='')
    p.add_argument('-dryRun', action='store_true')
    return p


def write(folder, files):
    folder.mkdir(parents=True, exist_ok=True)
    for name, content in files.items():
        path = folder / name
        path.write_bytes(content if isinstance(content, bytes) else content.encode())
        path.chmod(0o644)


def compiled(source, prefix):
    """The definition as it goes into the app. Each intent and type gets the class PREFIX of the project, and one that the editor wrote there goes. Apple's own intents have theirs."""
    data = copy.deepcopy(source)
    for items, key in [(data.get('INIntents', []), 'INIntent'), (data.get('INTypes', []), 'INType')]:
        for item in items:
            item.pop(key + 'ClassPrefix', None)
            own = 'IN' if item.get('INIntentType') == 'System' else prefix
            if own:
                item[key + 'ClassPrefix'] = own
    for intent in data.get('INIntents', []):
        intent.pop('INIntentHash', None)
    data.update(INIntentDefinitionSystemVersion='Linux', INIntentDefinitionToolsVersion='Frostline intentbuilderc 1', INIntentDefinitionToolsBuildVersion='without-hashes-1')
    return plistlib.dumps(data, fmt=plistlib.FMT_XML, sort_keys=False)


def main(argv=None):
    args = words().parse_args(argv)
    try:
        data = plistlib.loads(args.input.read_bytes())
        model = Model(data, args.classPrefix)
        if args.action == 'compile':
            validate_compilation(data)
            write(args.output, {args.input.name: compiled(data, args.classPrefix)})
            names = [one['INIntentName'] for one in model.intents]
            left_out.say(args.output / args.input.name, ['Siri intents: %s works inside the app; whether Siri and Shortcuts offer %s is not known, because only Xcode can write the hash that they look for'
                                                         % (args.input.name, ', '.join(names) if len(names) <= 5 else 'its %d intents' % len(names))] if names else [])
            return 0
        if args.language == 'None':
            return 0
        if args.language == 'Swift' and args.swiftVersion.split('.')[0] not in ('4', '5', '6'):
            raise Unsupported('Swift ' + args.swiftVersion)
        if args.moduleName:
            identifier(args.moduleName)
        model.language = args.language
        files = generate(model, args)
        if args.dryRun:
            for name in files:
                print((args.output / name).absolute())
        else:
            write(args.output, files)
        return 0
    except (ValueError, KeyError, TypeError, AttributeError, OSError, plistlib.InvalidFileException) as error:
        said = 'the definition has no %s where one belongs' % error if isinstance(error, KeyError) else str(error)
        print('%s: error: %s' % (args.input, said), file=sys.stderr)
        return 1


AVAIL = '@available(iOS 12.0, macOS 11.0, watchOS 5.0, *) @available(tvOS, unavailable)'
AVAIL13 = '@available(iOS 13.0, macOS 11.0, watchOS 6.0, *)'
AVAIL14 = '@available(iOS 14.0, macOS 11.0, watchOS 7.0, *)'


def swift_header():
    return '#if canImport(Intents)\n\nimport Intents\n\n'


def since(params, key):
    """The systems that have the types of PARAMS, as Xcode writes them; nothing when each has been there since the first"""
    kinds = {p.get(key + 'Type') for p in params}
    if kinds & {'Boolean', 'DateComponents', 'File', 'TimeInterval', 'Energy', 'Mass', 'Speed', 'Volume'}:
        return '@available(iOS 13.0, macOS 10.16, watchOS 6.0, *)'
    return '@available(iOS 12.0, macOS 12.0, watchOS 5.0, *)' if 'CurrencyAmount' in kinds else ''


def swift_properties(model, params, key, availability=''):
    lines = []
    for p in params:
        avail = since([p], key) or availability
        lines.append((avail + '\n' if avail else '') + f"    @NSManaged {model.swift_access}var {p[key + 'Name']}: {model.type(p, key)}")
    return '\n'.join(lines)


def swift_enum(model, enum):
    name = model.name(enum['INEnumName'])
    there = AVAIL
    if 'of' in enum:
        there = '\n'.join(f'@available({system}, introduced: {version}, deprecated: {version}, message: "{name} is deprecated. Please use {model.name(enum["instead"])} instead. You can update this by tapping the '
                          f'warning icon next to this enum in the Intent Definition file", renamed: "{model.name(enum["instead"])}")' for system, version in (('iOS', '12.0'), ('watchOS', '5.0')))
    cases = [f"    case `{v['INEnumValueName']}` = {v.get('INEnumValueIndex', 0)}" for v in enum['INEnumValues']]
    return there + f'\n@objc {model.swift_access}enum {name}: Int {{\n' + '\n'.join(cases) + '\n}\n'


def swift_object(model, obj):
    name = model.name(obj['INTypeName'])
    props = [p for p in obj.get('INTypeProperties', []) if not p.get('INTypePropertyDefault')]
    source = AVAIL + f'\n@objc({name})\n{model.swift_access}class {name}: INObject {{\n'
    source += swift_properties(model, props, 'INTypeProperty', AVAIL13)
    source += '\n    override ' + model.swift_access + 'class var supportsSecureCoding: Bool { true }\n}\n'
    return source


NUMBER_REASONS = ['negativeNumbersNotSupported', 'greaterThanMaximumValue', 'lessThanMinimumValue']


def reasons(p):
    """For what a value of parameter P is refused: what each number has, and the app's own"""
    given = [] if 'INIntentParameterEnumType' in p else NUMBER_REASONS if p['INIntentParameterType'] in ('Integer', 'Decimal', 'CurrencyAmount') else NUMBER_REASONS[:1] if p['INIntentParameterType'] in UNITS else []
    return given + [identifier(one['INIntentParameterUnsupportedReasonCode']) for one in p.get('INIntentParameterUnsupportedReasons', []) if not one.get('INIntentParameterUnsupportedReasonDefault')]


def resolution_base(model, p):
    """The class of Intents, or of a type or enum of the definition, that says what became of a parameter's value"""
    key = 'INIntentParameter'
    if key + 'EnumType' in p or p[key + 'Type'] == 'Object':
        return model.name(p.get(key + 'EnumType') or p[key + 'ObjectType']) + 'ResolutionResult'
    kinds = {'Decimal': 'Double', 'Measurement': 'String', **UNITS}
    if p[key + 'Type'] in ('Date', 'Location', 'Image', 'Data'):
        raise Unsupported('not made on Linux yet: resolution type: ' + p[key + 'Type'])
    return 'IN%sResolutionResult' % kinds.get(p[key + 'Type'], p[key + 'Type'])


def resolution_type(model, p):
    """That class, or with reasons the intent's own one"""
    if not reasons(p):
        return resolution_base(model, p)
    intent = next(i for i in model.intents if p in i.get('INIntentParameters', []))
    return identifier(model.prefix + cap(intent['INIntentName'])) + cap(p['INIntentParameterName']) + 'ResolutionResult'


def offered(p):
    """Whether the app offers values for parameter P: in the settings of a widget, or where it is asked for"""
    return (p.get('INIntentParameterSupportsDynamicEnumeration') or p.get('INIntentParameterType') == 'PaymentMethod') and (p.get('INIntentParameterConfigurable') or p.get('INIntentParameterSupportsResolution'))


def swift_intent(model, intent):
    name = model.intent_name(intent)
    selector = intent['INIntentName']
    params = intent.get('INIntentParameters', [])
    source = AVAIL + f'\n@objc({name})\n{model.swift_access}class {name}: INIntent {{\n'
    # The open Swift compiler gives each class an init(coder:) of its own, and Foundation asks a class with one whether it is safe to decode.
    source += swift_properties(model, params, 'INIntentParameter')
    source += '\n    override ' + model.swift_access + 'class var supportsSecureCoding: Bool { true }\n}\n\n'
    source += AVAIL + f'\n@objc({name}Handling)\n{model.swift_access}protocol {name}Handling: NSObjectProtocol {{\n'
    dynamic = [p for p in params if offered(p)]
    handling = not (intent.get('INIntentEligibleForWidgets') and intent.get('INIntentIneligibleForSuggestions'))
    if handling:
        source += f'    @available(*, renamed: "handle(intent:)")\n    @objc(handle{selector}:completion:)\n    func handle(intent: {name}, completion: @escaping ({name}Response) -> Swift.Void)\n'
        source += AVAIL13 + f'\n    @objc(handle{selector}:completion:)\n    func handle(intent: {name}) async -> {name}Response\n'
    for p in params:
        pn = p['INIntentParameterName']
        if p.get('INIntentParameterSupportsResolution'):
            res = resolution_type(model, p)
            if p.get('INIntentParameterSupportsMultipleValues'):
                res = '[' + res + ']'
            source += AVAIL13 + f'\n    @available(*, renamed: "resolve{cap(pn)}(for:)")\n    @objc(resolve{cap(pn)}For{selector}:withCompletion:)\n    func resolve{cap(pn)}(for intent: {name}, with completion: @escaping ({res}) -> Swift.Void)\n'
            source += AVAIL13 + f'\n    @objc(resolve{cap(pn)}For{selector}:withCompletion:)\n    func resolve{cap(pn)}(for intent: {name}) async -> {res}\n'
    for p in sorted(dynamic, key=lambda one: not one.get('INIntentParameterSupportsSearch')):
        pn = cap(p['INIntentParameterName'])
        typ = option_element(model, p)
        label, word, argument = ('searchTerm:', ':searchTerm', ', searchTerm: String?') if p.get('INIntentParameterSupportsSearch') else ('', '', '')
        source += AVAIL14 + f'\n    @available(*, renamed: "provide{pn}OptionsCollection(for:{label})")\n    @objc(provide{pn}OptionsCollectionFor{selector}{word}:withCompletion:)\n    func provide{pn}OptionsCollection(for intent: {name}{argument}, with completion: @escaping (INObjectCollection<{typ}>?, Error?) -> Swift.Void)\n'
        source += AVAIL14 + f'\n    @objc(provide{pn}OptionsCollectionFor{selector}{word}:withCompletion:)\n    func provide{pn}OptionsCollection(for intent: {name}{argument}) async throws -> INObjectCollection<{typ}>\n'
    source += f'    @available(*, renamed: "confirm(intent:)")\n    @objc(confirm{selector}:completion:)\n    optional func confirm(intent: {name}, completion: @escaping ({name}Response) -> Swift.Void)\n'
    source += AVAIL13 + f'\n    @objc(confirm{selector}:completion:)\n    optional func confirm(intent: {name}) async -> {name}Response\n'
    if not handling:
        source += f'    @available(*, renamed: "handle(intent:)")\n    @objc(handle{selector}:completion:)\n    optional func handle(intent: {name}, completion: @escaping ({name}Response) -> Swift.Void)\n'
        source += AVAIL13 + f'\n    @objc(handle{selector}:completion:)\n    optional func handle(intent: {name}) async -> {name}Response\n'
    for p in dynamic:
        pn = cap(p['INIntentParameterName'])
        source += AVAIL14 + f'\n    @objc(default{pn}For{selector}:)\n    optional func default{pn}(for intent: {name}) -> {model.type(p, "INIntentParameter").rstrip("?")}?\n'
    for p in dynamic:
        pn = cap(p['INIntentParameterName'])
        typ = option_element(model, p, legacy=True)
        source += f'    @available(iOS, introduced: 13.0, deprecated: 14.0, message: "")\n    @available(watchOS, introduced: 6.0, deprecated: 7.0, message: "")\n    @objc(provide{pn}OptionsFor{selector}:withCompletion:)\n    optional func provide{pn}Options(for intent: {name}, with completion: @escaping ([{typ}]?, Error?) -> Swift.Void)\n'
    return source + '}\n'


EVERY_CODE = ('unspecified', 'ready', 'continueInApp', 'inProgress', 'success', 'failure', 'failureRequiringAppLaunch')


def response_codes(intent):
    """{code: its number}: the seven that each answer has, and the intent's own from 100"""
    own = [identifier(code['INIntentResponseCodeName']) for code in intent.get('INIntentResponse', {}).get('INIntentResponseCodes', [])]
    for name in own:
        if own.count(name) > 1 or name in EVERY_CODE and name not in ('success', 'failure'):
            raise Unsupported('not made on Linux yet: duplicate/reserved response code: ' + name)
    return {**{name: number for number, name in enumerate(EVERY_CODE)}, **{name: 100 + number for number, name in enumerate(one for one in own if one not in EVERY_CODE)}}


def names_a_part(code):
    """Whether the text of an answer names a part of a parameter, ${drink.name}"""
    return any(re.search(r'\$\{[^}]*\.', code.get(text, '')) for text in ('INIntentResponseCodeFormatString', 'INIntentResponseCodeConciseFormatString'))


def template_parameters(response, code, objc=True):
    """The parameters that the text of an answer names, ${size} or a part of one, ${drink.name}"""
    fields = []
    for template_key in ['INIntentResponseCodeFormatString', 'INIntentResponseCodeConciseFormatString']:
        for field in re.findall(r'\$\{([^}]*)\}', code.get(template_key, '')):
            if objc and not re.fullmatch(r'[^\W\d]\w*', field):
                raise Unsupported('not made on Linux yet: response template substitution: ' + field)
            field = field.partition('.')[0]
            if field not in fields:
                fields.append(field)
    selected = []
    for field in fields:
        param = next((p for p in response.get('INIntentResponseParameters', []) if p['INIntentResponseParameterName'] == field), None)
        if param is None and not objc:
            continue  # words in the text and nothing else, as in Xcode
        if param is None:
            raise Unsupported('not made on Linux yet: response template reference: ' + field)
        selected.append(param)
    return selected


def swift_response(model, intent):
    name = model.intent_name(intent) + 'Response'
    objcname = model.intent_name(intent) + 'Response'
    codes, response = response_codes(intent), intent.get('INIntentResponse', {})
    source = AVAIL + f'\n@objc {model.swift_access}enum {name}Code: Int {{\n'
    parts = {one['INIntentResponseCodeName'] for one in response.get('INIntentResponseCodes', []) if names_a_part(one)}
    source += '\n'.join((f'    {AVAIL13}\n' if c in parts else '') + f'    case {c}' + (f' = {number}' if number in (0, 100) else '') for c, number in codes.items()) + '\n}\n\n'
    source += AVAIL + f'\n@objc({objcname})\n{model.swift_access}class {name}: INIntentResponse {{\n'
    params = response.get('INIntentResponseParameters', [])
    source += swift_properties(model, params, 'INIntentResponseParameter') + '\n'
    source += f'    @objc {model.swift_access}fileprivate(set) var code: {name}Code = .unspecified\n'
    source += f'    @objc(initWithCode:userActivity:)\n    {model.swift_access}convenience init(code: {name}Code, userActivity: NSUserActivity?) {{\n        self.init()\n        self.code = code\n        self.userActivity = userActivity\n    }}\n'
    for code in sorted(response.get('INIntentResponseCodes', []), key=lambda one: codes[one['INIntentResponseCodeName']]):
        selected = template_parameters(response, code, objc=False)
        fields = [p['INIntentResponseParameterName'] for p in selected]
        if not selected:
            continue
        fn = identifier(code['INIntentResponseCodeName'])
        # withSize(_ size:), as Swift shortens the name of a function that ends with its first parameter
        signature = ('_ ' if fn.endswith(cap(fields[0])) else '') + ', '.join(f"{p['INIntentResponseParameterName']}: {model.type(p, 'INIntentResponseParameter').rstrip('?')}" for p in selected)
        avail = AVAIL13 if names_a_part(code) else since(selected, 'INIntentResponseParameter')
        selector = fn + 'IntentResponseWith' + cap(fields[0]) + ':' + ''.join(f + ':' for f in fields[1:])
        source += '\n' + (f'    {avail}\n' if avail else '') + f'    @objc({selector})\n    {model.swift_access}static func {fn}({signature}) -> {name} {{\n'
        source += f'        let intentResponse = {name}(code: .{fn}, userActivity: nil)\n'
        for field in fields:
            source += f'        intentResponse.{field} = {field}\n'
        source += '        return intentResponse\n    }\n'
    return source + '}\n'


def swift_resolution(model, name, enum=False):
    base = 'INEnumResolutionResult' if enum else 'INObjectResolutionResult'
    logical = model.raw_name(name)
    src = AVAIL13 + ' @available(tvOS, unavailable)' + f'\n@objc({name}ResolutionResult)\n{model.swift_access}class {name}ResolutionResult: {base} {{\n'
    value = 'resolvedValue' if enum else 'resolvedObject'
    src += f'    @objc(successWithResolved{logical}:)\n    {model.swift_access}class func success(with {value}: {name}) -> Self {{\n'
    call = '__success(withResolvedValue: resolvedValue.rawValue)' if enum else 'super.success(with: resolvedObject)'
    src += f'        return {call}\n    }}\n'
    if not enum:
        src += f'    @objc(disambiguationWith{logical}sToDisambiguate:)\n    {model.swift_access}class func disambiguation(with objectsToDisambiguate: [{name}]) -> Self {{\n        return super.disambiguation(with: objectsToDisambiguate)\n    }}\n'
    typ = name if enum else name + '?'
    value = 'valueToConfirm' if enum else 'objectToConfirm'
    src += f'    @objc(confirmationRequiredWith{logical}ToConfirm:)\n    {model.swift_access}class func confirmationRequired(with {value}: {typ}) -> Self {{\n'
    call = '__confirmationRequiredWithValue(toConfirm: valueToConfirm.rawValue)' if enum else 'super.confirmationRequired(with: objectToConfirm)'
    src += f'        return {call}\n    }}\n'
    if not enum:
        for fn, value, typ in [('success', 'resolvedObject', 'INObject'), ('disambiguation', 'objectsToDisambiguate', '[INObject]'), ('confirmationRequired', 'objectToConfirm', 'INObject?')]:
            src += f'    @available(*, unavailable)\n    override {model.swift_access}class func {fn}(with {value}: {typ}) -> Self {{ fatalError() }}\n'
    return src + '}\n'


def own_results(model, intent):
    """(name, the class it is made from, the reasons) for each parameter whose value can be refused for a reason"""
    for p in intent.get('INIntentParameters', []):
        if p.get('INIntentParameterSupportsResolution') and reasons(p):
            yield resolution_type(model, p).removesuffix('ResolutionResult'), resolution_base(model, p), reasons(p)


def swift_own_results(model, intent):
    source = ''
    for name, base, reasons in own_results(model, intent):
        source += AVAIL13 + f'\n@objc {model.swift_access}enum {name}UnsupportedReason: Int {{\n'
        source += '\n'.join(f'    case {r}' + (' = 1' if j == 0 else '') for j, r in enumerate(reasons)) + '\n}\n'
        source += AVAIL13 + f'\n@objc({name}ResolutionResult)\n{model.swift_access}class {name}ResolutionResult: {base} {{\n'
        source += f'    @objc(unsupportedForReason:)\n    {model.swift_access}class func unsupported(forReason reason: {name}UnsupportedReason) -> Self {{ return __unsupported(withReason: reason.rawValue) }}\n}}\n'
    return source


def generate(model, args):
    if args.language == 'Objective-C':
        import objc
        return objc.generate(model, args)
    model.swift_access = 'public ' if args.visibility == 'public' else 'internal '
    out = {}
    for e in model.enums:
        if not e.get('INEnumGeneratesHeader', True):
            continue
        n = model.name(e['INEnumName'])
        out[n + '.swift'] = swift_header() + swift_enum(model, e) + '\n' + swift_resolution(model, n, True) + '\n#endif\n'
    for t in model.types:
        n = model.name(t['INTypeName'])
        out[n + '.swift'] = swift_header() + swift_object(model, t) + '\n' + swift_resolution(model, n) + '\n#endif\n'
    for i in model.intents:
        n = model.intent_name(i)
        own = ''.join(swift_enum(model, e) + '\n' for e in model.enums if e.get('of') == i['INIntentName'])
        out[n + '.swift'] = swift_header() + own + swift_intent(model, i) + '\n' + swift_response(model, i) + '\n' + swift_own_results(model, i) + '\n#endif\n'
    out = {n: text.replace('import Intents\n', 'import Intents\nimport CoreLocation\n', 1) if re.search(r'\bCL(Placemark|Location)\b', text) else text for n, text in out.items()}
    return out


if __name__ == '__main__':
    sys.exit(main())
