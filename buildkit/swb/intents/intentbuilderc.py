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
    if not isinstance(value, str) or not re.fullmatch(r'[A-Za-z_][A-Za-z_0-9]*', value):
        raise Unsupported(f'not made on Linux yet: identifier {value!r}')
    return value


def cap(s):
    return s[:1].upper() + s[1:]


class Model:
    def __init__(self, data, prefix=''):
        if not isinstance(data, dict):
            raise Unsupported('not made on Linux yet: intent definition root (expected dictionary)')
        self.data = data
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
            if not e.get('INEnumGeneratesHeader', True):
                raise Unsupported('not made on Linux yet: manual enum: INEnumGeneratesHeader=false')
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
                if (p.get('INIntentParameterSupportsDynamicEnumeration') or p.get('INIntentParameterType') == 'PaymentMethod') and p.get('INIntentParameterType') not in DYNAMIC_OPTION_TYPES:
                    raise Unsupported('not made on Linux yet: dynamic enumeration for non-object parameter: ' + p['INIntentParameterName'])
                for key, value in p.items():
                    if value and 'Search' in key:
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
        return name if key + 'ClassName' in item else identifier(item.get(key + 'ClassPrefix', self.prefix) + name)

    def objc_name(self, name):
        for items, key in [(self.types, 'INType'), (self.enums, 'INEnum'), (self.intents, 'INIntent')]:
            for item in items:
                if self.class_name(item, key) == name:
                    return identifier(item.get(key + 'ClassPrefix', self.prefix) + name) if key + 'ClassName' in item else name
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
        if p.get(key + 'SupportsMultipleValues') and key + 'EnumType' in p:
            raise Unsupported('not made on Linux yet: multiple enum values: ' + p.get(key + 'Name', '?'))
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
            mapping = {'String': 'String', 'URL': 'URL', 'Integer': 'NSNumber', 'Decimal': 'NSNumber',
                       'Boolean': 'NSNumber', 'SpeakableString': 'INSpeakableString',
                       'DateComponents': 'DateComponents', 'File': 'INFile', 'TimeInterval': 'NSNumber',
                       'Placemark': 'CLPlacemark', 'Person': 'INPerson', 'CurrencyAmount': 'INCurrencyAmount',
                       'PaymentMethod': 'INPaymentMethod', 'Measurement': 'String'}
            if typ not in mapping:
                raise Unsupported('not made on Linux yet: parameter/property type: ' + str(typ))
            t = mapping[typ]
        if p.get(key + 'SupportsMultipleValues'):
            return '[' + t + ']?'
        return t if key + 'EnumType' in p else t + '?'


# As Xcode writes them: a collection of options keeps NSString for String and NSNumber for Boolean, but takes Int for Integer and Double for Decimal. The older callback with an
# array has String.
DYNAMIC_OPTION_TYPES = ('Object', 'PaymentMethod', 'String', 'Integer', 'Decimal', 'Boolean')
OPTION_ELEMENT = {'String': 'NSString', 'URL': 'NSURL'}


def option_element(model, p, legacy=False):
    """Swift element type of an INObjectCollection or deprecated array callback."""
    kind = p.get('INIntentParameterType')
    if kind == 'String' and legacy:
        return 'String'
    if kind in ('Integer', 'Decimal'):
        return {'Integer': 'Int', 'Decimal': 'Double'}[kind]
    t = model.type(p, 'INIntentParameter').rstrip('?').strip('[]')
    return OPTION_ELEMENT.get(t, t)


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
    """The definition as it goes into the app"""
    data = copy.deepcopy(source)
    if prefix:
        for items, key in [(data.get('INIntents', []), 'INIntent'), (data.get('INTypes', []), 'INType')]:
            if any(item.get(key + 'ClassPrefix') != prefix for item in items if key != 'INIntent' or item.get('INIntentType') != 'System'):
                raise Unsupported('the class prefix %s is not written at every intent and type of the definition itself' % prefix)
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


def swift_properties(model, params, key, availability=''):
    lines = []
    for p in params:
        typ = p.get(key + 'Type')
        avail = availability
        if typ in ('Boolean', 'DateComponents', 'File', 'TimeInterval'):
            avail = '@available(iOS 13.0, macOS 10.16, watchOS 6.0, *)'
        elif typ == 'CurrencyAmount':
            avail = '@available(iOS 12.0, macOS 12.0, watchOS 5.0, *)'
        lines.append((avail + '\n' if avail else '') + f"    @NSManaged {model.swift_access}var {p[key + 'Name']}: {model.type(p, key)}")
    return '\n'.join(lines)


def swift_enum(model, enum):
    name = model.name(enum['INEnumName'])
    cases = [f"    case `{v['INEnumValueName']}` = {v.get('INEnumValueIndex', 0)}" for v in enum['INEnumValues']]
    return AVAIL + f'\n@objc {model.swift_access}enum {name}: Int {{\n' + '\n'.join(cases) + '\n}\n'


def swift_object(model, obj):
    name = model.name(obj['INTypeName'])
    props = [p for p in obj.get('INTypeProperties', []) if not p.get('INTypePropertyDefault')]
    source = AVAIL + f'\n@objc({name})\n{model.swift_access}class {name}: INObject {{\n'
    source += swift_properties(model, props, 'INTypeProperty', AVAIL13)
    source += '\n    override ' + model.swift_access + 'class var supportsSecureCoding: Bool { true }\n}\n'
    return source


def resolution_type(model, p):
    key = 'INIntentParameter'
    if key + 'EnumType' in p:
        return model.name(p[key + 'EnumType']) + 'ResolutionResult'
    if p[key + 'Type'] == 'Object':
        return model.name(p[key + 'ObjectType']) + 'ResolutionResult'
    mapping = {'String': 'INStringResolutionResult', 'Integer': 'INIntegerResolutionResult',
               'Decimal': 'INDoubleResolutionResult', 'Boolean': 'INBooleanResolutionResult',
               'SpeakableString': 'INSpeakableStringResolutionResult',
               'DateComponents': 'INDateComponentsResolutionResult', 'File': 'INFileResolutionResult',
               'Measurement': 'INStringResolutionResult', 'TimeInterval': 'INTimeIntervalResolutionResult', 'URL': 'INURLResolutionResult',
               'Placemark': 'INPlacemarkResolutionResult', 'Person': 'INPersonResolutionResult',
               'PaymentMethod': 'INPaymentMethodResolutionResult', 'CurrencyAmount': 'INCurrencyAmountResolutionResult'}
    if p[key + 'Type'] in ('Integer', 'Decimal', 'CurrencyAmount'):
        intent = next(i for i in model.intents if p in i.get('INIntentParameters', []))
        return model.intent_name(intent).removesuffix('Intent') + cap(p[key + 'Name']) + 'ResolutionResult'
    if p[key + 'Type'] not in mapping:
        raise Unsupported('not made on Linux yet: resolution type: ' + p[key + 'Type'])
    return mapping[p[key + 'Type']]


def swift_intent(model, intent):
    name = model.intent_name(intent)
    selector = intent['INIntentName']
    params = intent.get('INIntentParameters', [])
    source = AVAIL + f'\n@objc({name})\n{model.swift_access}class {name}: INIntent {{\n'
    # The open Swift compiler gives each class an init(coder:) of its own, and Foundation asks a class with one whether it is safe to decode.
    source += swift_properties(model, params, 'INIntentParameter')
    source += '\n    override ' + model.swift_access + 'class var supportsSecureCoding: Bool { true }\n}\n\n'
    source += AVAIL + f'\n@objc({name}Handling)\n{model.swift_access}protocol {name}Handling: NSObjectProtocol {{\n'
    dynamic = [p for p in params if (p.get('INIntentParameterSupportsDynamicEnumeration') or p.get('INIntentParameterType') == 'PaymentMethod')]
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
    for p in dynamic:
        pn = cap(p['INIntentParameterName'])
        typ = option_element(model, p)
        source += AVAIL14 + f'\n    @available(*, renamed: "provide{pn}OptionsCollection(for:)")\n    @objc(provide{pn}OptionsCollectionFor{selector}:withCompletion:)\n    func provide{pn}OptionsCollection(for intent: {name}, with completion: @escaping (INObjectCollection<{typ}>?, Error?) -> Swift.Void)\n'
        source += AVAIL14 + f'\n    @objc(provide{pn}OptionsCollectionFor{selector}:withCompletion:)\n    func provide{pn}OptionsCollection(for intent: {name}) async throws -> INObjectCollection<{typ}>\n'
    source += f'    @available(*, renamed: "confirm(intent:)")\n    @objc(confirm{selector}:completion:)\n    optional func confirm(intent: {name}, completion: @escaping ({name}Response) -> Swift.Void)\n'
    source += AVAIL13 + f'\n    @objc(confirm{selector}:completion:)\n    optional func confirm(intent: {name}) async -> {name}Response\n'
    if not handling:
        source += f'    @available(*, renamed: "handle(intent:)")\n    @objc(handle{selector}:completion:)\n    optional func handle(intent: {name}, completion: @escaping ({name}Response) -> Swift.Void)\n'
        source += AVAIL13 + f'\n    @objc(handle{selector}:completion:)\n    optional func handle(intent: {name}) async -> {name}Response\n'
    for p in dynamic:
        pn = cap(p['INIntentParameterName'])
        source += AVAIL14 + f'\n    @objc(default{pn}For{selector}:)\n    optional func default{pn}(for intent: {name}) -> {model.type(p, "INIntentParameter")}\n'
    for p in dynamic:
        pn = cap(p['INIntentParameterName'])
        typ = option_element(model, p, legacy=True)
        source += f'    @available(iOS, introduced: 13.0, deprecated: 14.0, message: "")\n    @available(watchOS, introduced: 6.0, deprecated: 7.0, message: "")\n    @objc(provide{pn}OptionsFor{selector}:withCompletion:)\n    optional func provide{pn}Options(for intent: {name}, with completion: @escaping ([{typ}]?, Error?) -> Swift.Void)\n'
    return source + '}\n'


def response_codes(intent):
    codes = ['unspecified', 'ready', 'continueInApp', 'inProgress']
    for code in intent.get('INIntentResponse', {}).get('INIntentResponseCodes', []):
        name = identifier(code['INIntentResponseCodeName'])
        if name in codes or name == 'failureRequiringAppLaunch':
            raise Unsupported('not made on Linux yet: duplicate/reserved response code: ' + name)
        codes.append(name)
    return codes + ['failureRequiringAppLaunch']


def template_parameters(response, code):
    fields = []
    for template_key in ['INIntentResponseCodeFormatString', 'INIntentResponseCodeConciseFormatString']:
        for field in re.findall(r'\$\{([^}]*)\}', code.get(template_key, '')):
            if not re.fullmatch(r'[A-Za-z_][A-Za-z_0-9]*', field):
                raise Unsupported('not made on Linux yet: response template substitution: ' + field)
            if field not in fields:
                fields.append(field)
    selected = []
    for field in fields:
        param = next((p for p in response.get('INIntentResponseParameters', []) if p['INIntentResponseParameterName'] == field), None)
        if param is None:
            raise Unsupported('not made on Linux yet: response template reference: ' + field)
        selected.append(param)
    return selected


def swift_response(model, intent):
    name = model.intent_name(intent) + 'Response'
    objcname = model.intent_name(intent) + 'Response'
    codes = response_codes(intent)
    source = AVAIL + f'\n@objc {model.swift_access}enum {name}Code: Int {{\n'
    source += '\n'.join(f'    case {c}' + (' = 0' if idx == 0 else '') for idx, c in enumerate(codes)) + '\n}\n\n'
    source += AVAIL + f'\n@objc({objcname})\n{model.swift_access}class {name}: INIntentResponse {{\n'
    response = intent.get('INIntentResponse', {})
    params = response.get('INIntentResponseParameters', [])
    source += swift_properties(model, params, 'INIntentResponseParameter') + '\n'
    source += f'    @objc {model.swift_access}fileprivate(set) var code: {name}Code = .unspecified\n'
    source += f'    @objc(initWithCode:userActivity:)\n    {model.swift_access}convenience init(code: {name}Code, userActivity: NSUserActivity?) {{\n        self.init()\n        self.code = code\n        self.userActivity = userActivity\n    }}\n'
    for code in response.get('INIntentResponseCodes', []):
        selected = template_parameters(response, code)
        fields = [p['INIntentResponseParameterName'] for p in selected]
        if not selected:
            continue
        fn = identifier(code['INIntentResponseCodeName'])
        signature = ', '.join(f"{p['INIntentResponseParameterName']}: {model.type(p, 'INIntentResponseParameter').rstrip('?')}" for p in selected)
        selector = fn + 'IntentResponseWith' + cap(fields[0]) + ':' + ''.join(f + ':' for f in fields[1:])
        source += f'\n    @objc({selector})\n    {model.swift_access}static func {fn}({signature}) -> {name} {{\n'
        source += f'        let response = {name}(code: .{fn}, userActivity: nil)\n'
        for field in fields:
            source += f'        response.{field} = {field}\n'
        source += '        return response\n    }\n'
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


def numeric_results(model, intent):
    for p in intent.get('INIntentParameters', []):
        typ = p['INIntentParameterType']
        if p.get('INIntentParameterSupportsResolution') and typ in ('Integer', 'Decimal', 'CurrencyAmount') and 'INIntentParameterEnumType' not in p:
            name = resolution_type(model, p).removesuffix('ResolutionResult')
            reasons = ['negativeNumbersNotSupported', 'greaterThanMaximumValue', 'lessThanMinimumValue']
            yield name, {'Integer': 'INIntegerResolutionResult', 'Decimal': 'INDoubleResolutionResult', 'CurrencyAmount': 'INCurrencyAmountResolutionResult'}[typ], reasons


def swift_numeric_results(model, intent):
    source = ''
    for name, base, reasons in numeric_results(model, intent):
        source += AVAIL13 + f'\n@objc {model.swift_access}enum {name}UnsupportedReason: Int {{\n'
        source += '\n'.join(f'    case {r}' + (' = 1' if j == 0 else '') for j, r in enumerate(reasons)) + '\n}\n'
        source += AVAIL13 + f'\n@objc({name}ResolutionResult)\n{model.swift_access}class {name}ResolutionResult: {base} {{\n'
        source += f'    @objc(unsupportedForReason:)\n    {model.swift_access}class func unsupported(forReason reason: {name}UnsupportedReason) -> Self {{ return __unsupported(withReason: reason.rawValue) }}\n}}\n'
    return source


def generate(model, args):
    if args.language == 'Objective-C':
        import objc
        return objc.generate(model, args)
    model.swift_access = 'public ' if args.visibility == 'public' else ''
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
        out[n + '.swift'] = swift_header() + swift_intent(model, i) + '\n' + swift_response(model, i) + '\n' + swift_numeric_results(model, i) + '\n#endif\n'
    if any(p.get(k + 'Type') == 'Placemark' for item in model.intents for k, ps in [('INIntentParameter', item.get('INIntentParameters', [])), ('INIntentResponseParameter', item.get('INIntentResponse', {}).get('INIntentResponseParameters', []))] for p in ps) or any(p.get('INTypePropertyType') == 'Placemark' for t in model.types for p in t.get('INTypeProperties', [])):
        out = {n: text.replace('import Intents\n', 'import Intents\nimport CoreLocation\n') for n, text in out.items()}
    return out


if __name__ == '__main__':
    sys.exit(main())
