"""The description of an app's App Intents, as Xcode's appintentsmetadataprocessor writes it: Metadata.appintents/extract.actionsdata. The Swift compiler says what an intent is made
of (.swiftconstvalues, JSON). Each form is translated as it was seen in Xcode's own output; a form that was not seen is left out, by its name, and nothing is guessed."""
import collections
import json
from pathlib import Path


class Unsupported(ValueError):
    pass


# What a form that nobody has seen yet can end in, while it is translated: that intent is left out by name, and the app builds
UNKNOWN = (Unsupported, KeyError, IndexError, TypeError, AttributeError)


def require(condition, feature):
    if not condition:
        raise Unsupported(feature)


def arguments(node):
    require(node.get('valueKind') == 'InitCall', 'nonconstant initializer')
    return {a['label']: a for a in node['value']['arguments']}


def literal(node):
    require(node.get('valueKind') == 'RawLiteral', 'nonliteral value')
    return node['value']


def localized(node):
    if node.get('valueKind') == 'InitCall':
        a = arguments(node)
        require(set(a) <= {'', 'table', 'locale', 'bundle', 'comment'}, 'localized string initializer')
        require(a.get('table', {}).get('valueKind', 'NilLiteral') == 'NilLiteral', 'localization table')
        node = a['']
    return {'alternatives': [], 'key': literal(node)}


def boolean(node):
    v = literal(node)
    require(v in ('true', 'false'), 'boolean literal')
    return v == 'true'


def absent(node):
    """Whether an argument was not given: nil, or a default that the compiler does not look into"""
    return node is None or node.get('valueKind') in ('NilLiteral', 'Runtime')


def number(node):
    """A whole or broken number as JSON writes it: 1 and 0.5"""
    text = str(literal(node)).replace('_', '')
    try:
        return int(text)
    except ValueError:
        require(text.replace('.', '', 1).lstrip('-').isdigit(), 'number ' + text)
        return int(float(text)) if float(text).is_integer() else float(text)


def list_of(facts):
    """The facts of a type as Xcode lists them: name, value, name, value"""
    return [one for name in sorted(facts) for one in (name, facts[name])]


def props(t):
    return {p['label']: p for p in t.get('properties', [])}


def conforms(t, protocol):
    return 'AppIntents.' + protocol in t.get('conformances', [])


def short(name):
    return name.rsplit('.', 1)[-1]


def availability(t):
    require(set(t) <= {'typeName', 'mangledTypeName', 'kind', 'file', 'line', 'conformances', 'allConformances', 'associatedTypeAliases', 'properties', 'cases', 'availabilityAttributes'}, 'unrecognized type metadata fields')
    require(not t.get('availability'), 'availability annotations')
    result = {'LNPlatformNameWildcard': {'introducedVersion': '*'}}
    for attr in t.get('availabilityAttributes', []):
        require(set(attr) <= {'platform', 'introducedVersion', 'isUnavailable', 'isDeprecated'}
                and not attr.get('isUnavailable') and not attr.get('isDeprecated'), 'availability restriction')
        require(attr.get('platform') == 'iOS' and 'introducedVersion' in attr, 'availability platform')
        require('LNPlatformNameIOS' not in result, 'duplicate availability platform')
        version_parts(attr['introducedVersion'])
        result['LNPlatformNameIOS'] = {'introducedVersion': attr['introducedVersion']}
    return result


def version_parts(value):
    parts = str(value).split('.')
    require(1 <= len(parts) <= 3 and all(p.isdigit() for p in parts), 'availability version')
    return tuple(int(p) for p in parts) + (0,) * (3 - len(parts))


def action_availability(t, deployment_target, deployment_aware):
    annotations = availability(t)
    if not t.get('availabilityAttributes'):
        return annotations, t['mangledTypeName']
    require(deployment_aware and deployment_target is not None, 'availability lowering without deployment context')
    introduced = annotations['LNPlatformNameIOS']['introducedVersion']
    pair = (version_parts(deployment_target), version_parts(introduced))
    # Xcode does not always write the version of the source. (deployment target, version of the source): (what it writes, whether the older name of the type stays too)
    seen = {((15, 0, 0), (16, 0, 0)): (introduced, True),
            ((15, 0, 0), (16, 4, 0)): ('16.4', False),
            ((16, 0, 0), (17, 0, 0)): ('17.2', False),
            ((16, 0, 0), (18, 0, 0)): (introduced, False),
            **{((17, 0, 0), later): (introduced, False) for later in ((17, 2, 0), (18, 0, 0), (26, 0, 0))}}
    require(pair in seen, 'an intent for iOS %s and later in an app for iOS %s' % (introduced, deployment_target))
    version, keep_legacy = seen[pair]
    annotations['LNPlatformNameIOS']['introducedVersion'] = version
    return annotations, t['mangledTypeName'] if keep_legacy else ''


def visibility(discoverable=True):
    return {'assistantOnly': False, 'isDiscoverable': discoverable}


def primitive(n):
    return {'primitive': {'wrapper': {'typeIdentifier': n}}}


def array(t):
    return {'array': {'wrapper': {'capabilities': 3, 'memberValueType': t}}}


def file_or_so(n):
    return {'intents': {'wrapper': {'typeIdentifier': n}}}


# The types of the standard library and of the SDK: (what a value is, what it can be made of)
WORDS = [array(primitive(2)), primitive(0), primitive(2)]
NUMBERS = [primitive(0), primitive(2), primitive(7)]
TYPES = {
    'Swift.String': (primitive(0), WORDS), 'Swift.Bool': (primitive(1), [primitive(1)]), 'Swift.Int': (primitive(2), NUMBERS), 'Swift.Double': (primitive(7), NUMBERS),
    'Foundation.Date': (primitive(8), [primitive(8)]), 'Foundation.DateComponents': (primitive(9), [primitive(9)]), 'CoreLocation.CLPlacemark': (primitive(10), [primitive(10)]),
    'Foundation.URL': (primitive(11), [primitive(0), primitive(11)]), 'Foundation.AttributedString': (primitive(12), [primitive(0), primitive(12)]),
    'AppIntents.IntentFile': (file_or_so(12), [file_or_so(12)]), 'AppIntents.IntentPerson': (file_or_so(3), []), 'AppIntents.IntentCurrencyAmount': (file_or_so(14), [])}
MEASURES = {'Foundation.UnitLength': 1, 'Foundation.UnitTemperature': 3}
SYMBOLS = {'celsius': '\u00b0C'}
STYLES = {'stepper': 0, 'slider': 2}
CAPITALS = {'sentences': 2}
FILES = {'image': 'public.image', 'jpeg': 'public.jpeg', 'png': 'public.png', 'gif': 'com.compuserve.gif', 'heic': 'public.heic', 'pdf': 'com.adobe.pdf', 'plainText': 'public.plain-text'}
# What a parameter's initializer may say. What is not here is refused, so nothing of a source is dropped in silence.
KNOWN = {'title', 'description', 'default', 'inputConnectionBehavior', 'optionsProvider', 'requestValueDialog', 'requestDisambiguationDialog', 'inputOptions', 'displayName', 'supportedValues',
         'supportedContentTypes', 'supportedTypeIdentifiers', 'controlStyle', 'inclusiveRange', 'kind', 'mode', 'displayStyle', 'currencyCodes', 'defaultValue', 'defaultUnit', 'defaultUnitAdjustForLocale', 'supportsNegativeNumbers'}


def interpolation(node):
    require(node.get('valueKind') == 'InterpolatedStringLiteral', 'string interpolation')
    out, params = '', []
    for s in node['value']['segments']:
        if s['valueKind'] == 'RawLiteral':
            out += s['value']
        elif s['valueKind'] == 'KeyPath':
            p = s['value']['path']
            require(p.startswith('$') and '.' not in p, 'nested parameter key path')
            params.append(p[1:]); out += '${' + p[1:] + '}'
        elif s['valueKind'] == 'Enum' and s['value']['name'] == 'applicationName':
            out += '${applicationName}'
        else:
            raise Unsupported('interpolation segment ' + s['valueKind'])
    return out, params


def built(node):
    """The expressions of a result builder's block"""
    require(node.get('valueKind') == 'Builder' and all(m['kind'] == 'buildExpression' for m in node['value']['members']), 'a condition inside of a parameter summary')
    return [m['element'] for m in node['value']['members']]


def key_path(node):
    require(node.get('valueKind') == 'KeyPath', 'summary key path')
    path = node['value']['path']
    require(path.startswith('$') and '.' not in path, 'summary key path')
    return path[1:]


class Translator:
    def __init__(self, types, *, deployment_target=None, deployment_aware=True):
        self.deployment_target = deployment_target
        self.deployment_aware = deployment_aware
        names = collections.Counter(short(t['typeName']) for t in types)
        self.types = {t['typeName']: t for t in types if names[short(t['typeName'])] == 1}
        self.left_out = {t['typeName']: 'two types have this name, each inside of another type' for t in types if t['typeName'] not in self.types}      # the record knows a type by its last name
        self.enums = {}
        self.entities = {}
        self.queries = {}

    def warn(self, name, feature):
        self.left_out.setdefault(name, feature)

    def summary(self, node, types):
        """A parameter summary: a sentence, or one that depends on a parameter (When, Switch). TYPES names the type of each parameter."""
        require(node.get('valueKind') == 'InitCall', 'summary builder')
        kind, args = node['value']['type'].split('<')[0].rsplit('.', 1)[-1], node['value']['arguments']
        if kind == 'ParameterSummaryWhenCondition':
            require(len(args) == 5 and args[1]['valueKind'] == 'Enum' and args[1]['value']['name'] == 'equalTo' and args[4]['label'] == 'otherwise', 'the condition of a summary')
            name = key_path(args[0])
            return {'whenClause': {'wrapper': {'condition': {'comparisonOperator': 2, 'parameterIdentifier': name, 'value': self.case(args[2], types.get(name))},
                                               'when': self.only(args[3], types), 'otherwise': self.only(args[4], types)}}}
        if kind == 'ParameterSummarySwitchCondition':
            require(len(args) == 2, 'the condition of a summary')
            name, cases = key_path(args[0]), []
            for one in built(args[1]):
                require(one.get('valueKind') == 'InitCall', 'a case of a summary')
                what, inner = one['value']['type'].split('<')[0].rsplit('.', 1)[-1], one['value']['arguments']
                if what == 'ParameterSummaryDefaultCaseCondition' and len(inner) == 1:
                    cases.append({'configuration': self.only(inner[0], types), 'isDefaultCase': True})
                else:
                    require(what == 'ParameterSummaryCaseCondition' and len(inner) == 2, 'a case of a summary')
                    cases.append({'configuration': self.only(inner[1], types), 'isDefaultCase': False, 'value': {'array': {'valueType': self.value_type(types.get(name, '')), 'values': [self.case(inner[0], types.get(name))]}}})
            return {'switchStatement': {'wrapper': {'cases': cases, 'parameterIdentifier': name}}}
        require(kind == 'IntentParameterSummary', 'summary ' + kind)
        text, identifiers = interpolation(args[0])
        other = []
        for a in args[1:]:
            if a.get('label') == 'table':
                require(a['valueKind'] == 'NilLiteral', 'summary localization table')
            else:
                other += [key_path(one) for one in built(a)]
        return {'actionSummary': {'wrapper': {'otherParameterIdentifiers': other, 'summaryString': {'formatString': text, 'parameterIdentifiers': identifiers}}}}

    def only(self, node, types):
        inside = built(node)
        require(len(inside) == 1, 'a condition inside of a parameter summary')
        return self.summary(inside[0], types)

    def case(self, node, name):
        require(name in self.enums and node.get('valueKind') == 'Enum', 'the condition of a summary')
        return {'enumeration': {'identifier': short(name), 'value': self.identifier(name, node)}}

    def identifier(self, name, node):
        """What a case of the enum NAME is called in the record: its raw value"""
        found = [c.get('rawValue', c['name']) for c in self.types[name]['cases'] if c['name'] == node['value']['name']]
        require(len(found) == 1, 'enum case ' + node['value']['name'])
        return found[0]

    def value_type(self, name):
        if name.startswith('Swift.Array<'):
            return array(self.value_type(name[12:-1]))
        if name in TYPES:
            return TYPES[name][0]
        if name.startswith('Foundation.Measurement<') and name[23:-1] in MEASURES:
            return {'measurement': {'wrapper': {'unitType': MEASURES[name[23:-1]]}}}
        if name in self.entities:
            return {'entity': {'wrapper': {'typeName': short(name)}}}
        if name in self.enums:
            return {'linkEnumeration': {'wrapper': {'identifier': short(name)}}}
        raise Unsupported('parameter value type ' + name)

    def parameter(self, p):
        require(not p.get('availabilityAttributes'), 'parameter availability')
        a = arguments(p)
        explicit = {}
        for w in p.get('propertyWrappers', []):
            require(w['type'] == 'AppIntents.IntentParameter', 'parameter property wrapper ' + w['type'])
            explicit.update({v['label']: v for v in w['arguments']})
        require(bool(p.get('propertyWrappers')), 'parameter without wrapper provenance')
        unknown = [one for one in [*a, *explicit] if one not in KNOWN]
        require(not unknown, 'parameter initializer arguments ' + ', '.join(dict.fromkeys(unknown)))
        for k in ('requestValueDialog', 'requestDisambiguationDialog'):
            if not absent(a.get(k)):
                literal(a[k])                                   # Xcode does not write it down
        name = p['type']
        optional = name.startswith('Swift.Optional<')
        if optional:
            name = name[15:-1]
        member = name[12:-1] if name.startswith('Swift.Array<') else name
        for k in ('supportedValues', 'mode', 'displayStyle', 'currencyCodes', 'defaultUnitAdjustForLocale', 'supportsNegativeNumbers'):
            require(absent(a.get(k)), 'parameter ' + k)
        vt, facts, capabilities = self.value_type(name), {}, 0
        behavior = 0
        if 'inputConnectionBehavior' in explicit:
            b = explicit['inputConnectionBehavior']
            require(b['valueKind'] == 'Enum', 'inputConnectionBehavior runtime value')
            require(b['value']['name'] in ('default', 'connectToPreviousIntentResult'), 'input connection behavior')
            behavior = 2 if b['value']['name'] == 'connectToPreviousIntentResult' else 0
        dynamic = 0
        if 'optionsProvider' in a:
            provider = a['optionsProvider']
            require(provider['valueKind'] == 'InitCall' and not provider['value']['arguments'], 'dynamic provider initializer')
            t = self.types.get(provider['value']['type'], {})
            require(conforms(t, 'DynamicOptionsProvider'), 'missing dynamic provider type')
            aliases = {x['typeAliasName']: x['substitutedTypeName'] for x in t.get('associatedTypeAliases', [])}
            require(name == 'Swift.String' and aliases.get('Result') == 'Swift.Array<Swift.String>', 'dynamic provider result type')
            capabilities, dynamic = 8, 1
        elif member in self.entities:
            dynamic = 2 if conforms(self.types[self.entities[member]['defaultQueryIdentifier']], 'EntityStringQuery') else 1
        if not absent(a.get('default')):
            require(not dynamic, 'parameter default beside options of its own')
            kind = {'Swift.Int': 'int', 'Swift.Double': 'double', 'Swift.String': 'string', 'Swift.Bool': 'int'}.get(name, 'string' if name in self.enums else None)
            require(kind, 'parameter default of ' + name)
            value = a['default']
            value = self.identifier(name, value) if name in self.enums else int(boolean(value)) if name == 'Swift.Bool' else literal(value) if name == 'Swift.String' else number(value)
            facts['LNValueTypeSpecificMetadataKeyDefaultValue'] = {kind: {'wrapper': value}}
            capabilities = 1
        if not absent(a.get('controlStyle')):
            style = a['controlStyle']
            require(name in ('Swift.Int', 'Swift.Double') and style['valueKind'] == 'Enum' and style['value']['name'] in STYLES, 'parameter controlStyle')
            facts['LNValueTypeMetadataKeyNumberControlStyle'] = {'int': {'wrapper': STYLES[style['value']['name']]}}
        if not absent(a.get('inclusiveRange')):
            r = a['inclusiveRange']
            require(name in ('Swift.Int', 'Swift.Double') and r['valueKind'] == 'Tuple' and len(r['value']) == 2, 'inclusiveRange form')
            lower, upper = (number(x) for x in r['value'])
            facts.update(LNValueTypeMetadataKeyNumberRangeType={'int': {'wrapper': 0}}, LNValueTypeMetadataKeyNumberUpperBound={'double': {'wrapper': upper}}, LNValueTypeMetadataKeyNumberLowerBound={'double': {'wrapper': lower}})
        if not absent(a.get('inputOptions')):
            given = {k: v for k, v in arguments(a['inputOptions']).items() if not absent(v)}
            require(set(given) <= {'capitalizationType', 'multiline'}, 'inputOptions ' + ', '.join(sorted(set(given) - {'capitalizationType', 'multiline'})))
            if 'multiline' in given:
                facts['LNValueTypeMetadataKeyStringMultiline'] = {'int': {'wrapper': int(boolean(given['multiline']))}}
            if 'capitalizationType' in given:
                require(given['capitalizationType'].get('valueKind') == 'Enum' and given['capitalizationType']['value']['name'] in CAPITALS, 'inputOptions capitalizationType')
                facts['LNValueTypeMetadataKeyStringCapitalizationType'] = {'int': {'wrapper': CAPITALS[given['capitalizationType']['value']['name']]}}
        if not absent(a.get('displayName')):
            require(name == 'Swift.Bool', 'parameter displayName')
            for word, text in arguments(a['displayName']).items():
                require(word in ('true', 'false'), 'parameter displayName')
                facts['LNValueTypeMetadataKeyBool%sDisplayName' % word.capitalize()] = {'staticDeferredLocalizedString': {'wrapper': localized(text)}}
        if not absent(a.get('kind')):
            require(name == 'Foundation.Date' and a['kind'].get('valueKind') == 'Enum' and a['kind']['value']['name'] == 'date', 'parameter kind')
            facts['LNValueTypeMetadataKeyDateFormat'] = {'int': {'wrapper': 0}}
        if name.startswith('Foundation.Measurement<'):
            facts.update(LNValueTypeMetadataKeyMeasurementUnitAdjustsForLocale={'int': {'wrapper': 0}}, LNValueTypeMetadataKeyMeasurementUnitType={'int': {'wrapper': vt['measurement']['wrapper']['unitType']}})
        if not (absent(a.get('defaultValue')) and absent(a.get('defaultUnit'))):
            unit = a.get('defaultUnit', {})
            unit = unit['value'].get('name') or unit['value'].get('memberLabel') if unit.get('valueKind') in ('Enum', 'MemberReference') else None
            require(unit in SYMBOLS and not absent(a.get('defaultValue')), 'parameter defaultUnit %s' % unit)
            facts['LNValueTypeMetadataKeyMeasurementDefaultUnitSymbol'] = {'string': {'wrapper': SYMBOLS[unit]}}
            facts['LNValueTypeSpecificMetadataKeyDefaultValue'] = {'double': {'wrapper': number(a['defaultValue'])}}
            capabilities = 1
        kinds = [a[k] for k in ('supportedContentTypes', 'supportedTypeIdentifiers') if not absent(a.get(k))]
        if kinds:
            require(member == 'AppIntents.IntentFile' and len(kinds) == 1 and kinds[0]['valueKind'] == 'Array', 'file content types')
            values = []
            for x in kinds[0]['value']:
                if x['valueKind'] == 'MemberReference':
                    require(x['value']['baseType'] == 'UniformTypeIdentifiers.UTType' and x['value']['memberLabel'] in FILES, 'UTType.' + str(x['value'].get('memberLabel')))
                values.append({'string': {'wrapper': FILES[x['value']['memberLabel']] if x['valueKind'] == 'MemberReference' else literal(x)}})
            facts['LNValueTypeMetadataKeyFileSupportedTypes'] = {'array': {'elements': values}}
        resolve = [vt] if 'measurement' in vt else TYPES[name][1] if name in TYPES else []
        result = dict(capabilities=capabilities, dynamicOptionsSupport=dynamic,
                      inputConnectionBehavior=behavior, isInput=behavior == 2, isOptional=optional,
                      name=p['label'], resolvableInputTypes=[dict(kindValue=0, valueType=v) for v in resolve],
                      title=localized(a['title']), typeSpecificMetadata=list_of(facts), valueType=vt)
        if not absent(a.get('description')):
            result['parameterDescription'] = localized(a['description'])
        return result

    def enum(self, t):
        p = props(t)
        require(not any(v.get('isStatic') == 'true' and k not in {'caseDisplayRepresentations', 'typeDisplayRepresentation', 'typeDisplayName', 'allCases'} for k,v in p.items()), 'enum static metadata')
        node = p['caseDisplayRepresentations']
        require(node['valueKind'] == 'Dictionary', 'enum display representations')
        representations = {}
        for entry in node['value']:
            require(entry['key']['valueKind'] == 'Enum', 'enum case key')
            v, shown = entry['value'], {}
            if v['valueKind'] == 'InitCall' and v['value']['type'].endswith('.DisplayRepresentation'):
                a = arguments(v)
                require(set(a) <= {'title', 'subtitle', 'image'}, 'enum display ' + ', '.join(sorted(set(a) - {'title', 'subtitle', 'image'})))
                if not absent(a.get('subtitle')):
                    shown['subtitle'] = localized(a['subtitle'])
                if not absent(a.get('image')):
                    image = {k: x for k, x in arguments(a['image']).items() if not absent(x)}
                    require(set(image) == {'systemName'}, 'enum display image')
                    shown['image'] = shown['imageV2'] = {'systemImageName': {'_0': literal(image['systemName'])}}
                v = a['title']
            representations[entry['key']['value']['name']] = {**shown, 'title': localized(v)}
        all_cases = p.get('allCases', {})
        require(all_cases.get('valueKind') == 'Array', 'runtime enum allCases')
        require(all(x.get('valueKind') == 'Enum' for x in all_cases['value']), 'enum allCases expression')
        require([x['value']['name'] for x in all_cases['value']] == [c['name'] for c in t['cases']], 'custom enum allCases order/membership')
        cases = []
        for c in t['cases']:
            require(set(c) <= {'name', 'rawValue'}, 'enum associated values')
            cases.append({'identifier': c.get('rawValue', c['name']), 'displayRepresentation': representations[c['name']]})
        return dict(assistantDefinedSchemas=[], availabilityAnnotations=availability(t), cases=cases,
                    effectiveBundleIdentifiers=[], **self.type_name(p['typeDisplayRepresentation']),
                    fullyQualifiedTypeName=t['typeName'], identifier=short(t['typeName']), isSystem=False,
                    mangledTypeName=t['mangledTypeName'], mangledTypeNameByBundleIdentifier={}, systemProtocolMetadata=[], visibilityMetadata=visibility())

    def type_name(self, node):
        if node.get('valueKind') != 'InitCall' or not node['value']['type'].endswith('.TypeDisplayRepresentation'):
            return {'displayTypeName': localized(node)}
        a = arguments(node)
        require(set(a) <= {'name', 'numericFormat'} and absent(a.get('numericFormat')), 'type display ' + ', '.join(sorted(a)))
        return {'displayTypeName': localized(a['name']), 'numericFormatTypeName': localized(a['name'])}

    def entity_query(self, t):
        allowed_entity = {'AppIntents.AppEntity', 'AppIntents.AppValue', 'AppIntents.DisplayRepresentable',
                          'AppIntents.PersistentlyIdentifiable', 'AppIntents.TypeDisplayRepresentable',
                          'AppIntents._IntentValue', 'AppIntents.InstanceDisplayRepresentable'}
        require(all(not c.startswith('AppIntents.') or c in allowed_entity for c in t['conformances']), 'specialized entity protocol')
        p = props(t)
        properties = []
        for label, v in p.items():
            if v.get('propertyWrappers') and not label.startswith(('_', '$')):
                require([w['type'] for w in v['propertyWrappers']] == ['AppIntents.EntityProperty'], 'property wrapper of ' + label)
                a = arguments(v)
                require(set(a) == {'title'}, 'property %s without a title alone' % label)
                kind = v['type'][15:-1] if v['type'].startswith('Swift.Optional<') else v['type']
                properties.append({'capabilities': 0, 'identifier': label, 'isOptional': kind != v['type'], 'title': localized(a['title']), 'valueType': self.value_type(kind)})
        require(not any(v.get('isStatic') == 'true' and k not in ('defaultQuery', 'typeDisplayRepresentation') for k,v in p.items()), 'entity static metadata')
        q = p['defaultQuery']; require(q['valueKind'] == 'InitCall' and not q['value']['arguments'], 'default query initializer')
        qt = self.types[q['value']['type']]
        allowed = {'AppIntents.EntityQuery', 'AppIntents.DynamicOptionsProvider', 'AppIntents.PersistentlyIdentifiable', 'AppIntents._SupportsAppDependencies', 'AppIntents.EntityStringQuery', 'AppIntents.EnumerableEntityQuery'}
        require(all(not c.startswith('AppIntents.') or c in allowed for c in qt['conformances']), 'specialized entity query')
        special = [one for one in ('EnumerableEntityQuery', 'EntityStringQuery') if conforms(qt, one)]
        require(len(special) < 2, 'a query that is ' + ' and '.join(special))
        for prop in qt['properties']:
            require(prop['type'].startswith(('AppIntents.IntentParameterDependency<', 'Swift.Optional<AppIntents.IntentProjection<')), 'query property ' + prop['label'])
        aliases = {a['typeAliasName']: a['substitutedTypeName'] for a in qt['associatedTypeAliases']}
        require(aliases.get('Entity') == t['typeName'] and aliases.get('Result') == 'Swift.Array<' + t['typeName'] + '>', 'query entity/result types')
        entity = dict(assistantDefinedSchemas=[], availabilityAnnotations=availability(t),
            defaultQueryIdentifier=qt['typeName'], **self.type_name(p['typeDisplayRepresentation']), entitySyncMetadata={'entitySyncType': 0}, typeSpecificMetadata=[],
            effectiveBundleIdentifiers=[], fullyQualifiedTypeName=t['typeName'], mangledTypeName=t['mangledTypeName'],
            mangledTypeNameByBundleIdentifier={}, properties=properties, requiredCapabilities=[], systemProtocolMetadata=[],
            systemProtocolMetadataV2=[], transient=False, typeName=short(t['typeName']), visibilityMetadata=visibility())
        query = dict(availabilityAnnotations=availability(qt), capabilities={'EnumerableEntityQuery': 67, 'EntityStringQuery': 70}[special[0]] if special else 66, defaultQueryForEntity=True,
            effectiveBundleIdentifiers=[], entityType=short(t['typeName']), fullyQualifiedIdentifier=qt['typeName'],
            identifier=short(qt['typeName']), mangledTypeName=qt['mangledTypeName'], mangledTypeNameByBundleIdentifier={},
            parameters=[], queryType=short(qt['typeName']),
            resultValueType={'entity': {'wrapper': {'typeName': short(t['typeName'])}}}, sortingOptions=[], visibilityMetadata=visibility())
        self.entities[t['typeName']] = entity
        self.queries[qt['typeName']] = query

    def value_query(self, t):
        """An IntentValueQuery: it finds things by a value and not by their names"""
        require('<' not in t['typeName'], 'a generic type')
        require(not props(t), 'the properties of a query by value')
        taken = {x['typeAliasName']: x['substitutedTypeName'] for x in t['associatedTypeAliases']}
        require({'Input', 'ResultValue'} <= set(taken), 'a query by value without its types')
        found, name = self.value_type(taken['ResultValue']), short(t['typeName'])
        return dict(availabilityAnnotations=action_availability(t, self.deployment_target, self.deployment_aware)[0], capabilities=32, defaultQueryForEntity=False, effectiveBundleIdentifiers=[],
            entityType=short(taken['ResultValue']) if taken['ResultValue'] in self.entities else '', fullyQualifiedIdentifier=t['typeName'], identifier=name,
            inputValueType=self.value_type(taken['Input']), mangledTypeName=t['mangledTypeName'], mangledTypeNameByBundleIdentifier={}, parameters=[], queryType=name,
            resultValueType=found, sortingOptions=[], visibilityMetadata=visibility(True))

    def action(self, t):
        p = props(t)
        require('<' not in t['typeName'], 'a generic type')
        widget = conforms(t, 'WidgetConfigurationIntent')
        require(not any(c.startswith('AppIntents.') and c not in ('AppIntents.AppIntent', 'AppIntents.PersistentlyIdentifiable',
                    'AppIntents._SupportsAppDependencies', 'AppIntents.WidgetConfigurationIntent',
                    'AppIntents.SetValueIntent', 'AppIntents.LiveActivityIntent', 'AppIntents.SystemIntent',
                    'AppIntents.OpenIntent', 'AppIntents.DeleteIntent', 'AppIntents.AudioPlaybackIntent',
                    'AppIntents.ForegroundContinuableIntent') for c in t['conformances']), 'specialized intent protocol')
        parameter_props = [v for k,v in p.items() if v.get('propertyWrappers') and not k.startswith(('_', '$'))]
        known = {'title', 'description', 'openAppWhenRun', 'parameterSummary', 'isDiscoverable', 'authenticationPolicy', 'supportedModes'}
        unsupported = [k for k,v in p.items() if k not in known and v.get('isStatic') == 'true' and not v['type'].startswith(t['typeName'].split('.')[0] + '.')]
        require(not unsupported, 'static metadata properties ' + ', '.join(unsupported))
        opened = boolean(p['openAppWhenRun']) if 'openAppWhenRun' in p else False
        discoverable = boolean(p['isDiscoverable']) if 'isDiscoverable' in p else True
        auth = 0
        if 'authenticationPolicy' in p:
            policy = p['authenticationPolicy']
            require(policy['valueKind'] == 'Enum', 'runtime authenticationPolicy')
            policies = {'alwaysAllowed': 0, 'requiresAuthentication': 1, 'requiresLocalDeviceAuthentication': 2}
            require(policy['value']['name'] in policies, 'authenticationPolicy case ' + policy['value']['name'])
            auth = policies[policy['value']['name']]
        annotations, legacy_name = action_availability(t, self.deployment_target, self.deployment_aware)
        flags = 0
        perform = next((x for x in t['associatedTypeAliases'] if x['typeAliasName'] == 'PerformResult'), None)
        require(perform is not None, 'perform result type')
        requirements = set(perform.get('opaqueTypeProtocolRequirements', []))
        require((widget and perform['substitutedTypeName'] == 'Swift.Never') or (requirements and requirements <= {'AppIntents.IntentResult', 'AppIntents.ProvidesDialog', 'AppIntents.ShowsSnippetView', 'AppIntents.OpensIntent', 'AppIntents.ReturnsValue'}), 'perform result protocols')
        # the T of ReturnsValue<T>
        output_type = None
        if 'AppIntents.ReturnsValue' in requirements:
            value = [r['substitutedTypeName'] for r in perform.get('opaqueTypeSameTypeRequirements', [])
                     if r.get('typeAliasName') == 'AppIntents.IntentResult.Value']
            require(len(value) == 1, 'ReturnsValue without its value type')
            output_type = self.value_type(value[0])
        if 'AppIntents.ProvidesDialog' in requirements:
            flags = 4
        if 'AppIntents.ShowsSnippetView' in requirements:
            flags |= 2
        if 'AppIntents.OpensIntent' in requirements:
            flags |= 1
        settings_only = widget and perform['substitutedTypeName'] == 'Swift.Never'      # one with a perform() of its own runs as any other
        if settings_only:
            flags = 8
        result = dict(assistantDefinedSchemaTraits=[], assistantDefinedSchemas=[], authenticationPolicy=auth,
            availabilityAnnotations=annotations, effectiveBundleIdentifiers=[], fullyQualifiedTypeName=t['typeName'],
            identifier=short(t['typeName']), isAuthPolExplicit='authenticationPolicy' in p, isDiscoverable=discoverable and not settings_only,
            mangledTypeName=legacy_name, mangledTypeNameByBundleIdentifier={}, mangledTypeNameByBundleIdentifierV2={},
            mangledTypeNameV2=t['mangledTypeName'], openAppWhenRun=opened, outputFlags=flags,
            parameters=[self.parameter(v) for v in parameter_props], presentationStyle=0, requiredCapabilities=[],
            supportedModes=2 if opened else 1, systemProtocolMetadata=[], systemProtocolMetadataV2=[], systemProtocols=[],
            title=localized(p['title']), typeSpecificMetadata=[], visibilityMetadata=visibility(discoverable))
        if output_type is not None:
            result['outputType'] = output_type
        opens = conforms(t, 'OpenIntent')
        if opens and 'openAppWhenRun' not in p:
            result['supportedModes'] = 2                        # to open is what it is for
            result['openAppWhenRun'] = True
        protocols = {'WidgetConfigurationIntent': 'WidgetConfiguration', 'SetValueIntent': 'SetValue',
                     'LiveActivityIntent': 'SessionStarting', 'ForegroundContinuableIntent': 'ForegroundContinuable',
                     'OpenIntent': 'OpenEntity', 'DeleteIntent': 'DeleteEntity', 'AudioPlaybackIntent': 'AudioStarting'}
        active = [v for k,v in protocols.items() if conforms(t, k)]
        require(len(active) <= 1, 'combined specialized intent protocols')
        require(not conforms(t, 'SystemIntent') or active, 'unclassified SystemIntent')
        if opens or conforms(t, 'DeleteIntent'):
            target = [v['type'] for v in parameter_props if v['label'] == ('target' if opens else 'entities')]
            entity = target[0][12:-1] if target and target[0].startswith('Swift.Array<') else target[0] if target else ''
            require(entity in self.entities, 'an intent for %s, which is no entity of the app' % (entity or 'nothing'))
            result['typeSpecificMetadata'] = ['LNActionTypeMetadataKeyEntityMetadata', {'entityMetadata': {'wrapper': self.entities[entity]}}, 'LNActionTypeMetadataKeyEntityType', {'string': {'wrapper': short(entity)}}]
        if 'supportedModes' in p:
            modes = p['supportedModes']
            modes = [(x['valueKind'], x['value'].get('memberLabel'), [y['value'].get('memberLabel') for y in x['value'].get('arguments', [])]) for x in (modes['value'] if modes['valueKind'] == 'Array' else [modes])]
            require(modes == [('MemberReference', 'background', []), ('StaticFunctionCall', 'foreground', ['dynamic'])] and not active and 'openAppWhenRun' not in p, 'supportedModes')
            active = ['ForegroundContinuable']
            result['supportedModes'] = 9
        if conforms(t, 'SetValueIntent'):
            require(any(p['name'] == 'value' and p['valueType'] == primitive(1) for p in result['parameters']), 'SetValueIntent value type')
        for suffix in active:
            protocol = 'com.apple.link.systemProtocol.' + suffix
            result['systemProtocols'] = [protocol]
            result['systemProtocolMetadata'] = [protocol, {'empty': {}}]
            result['systemProtocolMetadataV2'] = [protocol, {'empty': {}}]
        if conforms(t, 'ForegroundContinuableIntent'):
            require(not opened, 'foreground-continuable intent with openAppWhenRun')
            result['supportedModes'] = 8
        if 'description' in p:
            result['descriptionMetadata'] = self.description(p['description'])
        if 'parameterSummary' in p:
            result['actionConfiguration'] = self.summary(p['parameterSummary'], {v['label']: v['type'] for v in parameter_props})
        return result

    def description(self, node):
        a = arguments(node) if node.get('valueKind') == 'InitCall' and node['value']['type'].endswith('.IntentDescription') else {'': node}
        a = {k: v for k, v in a.items() if not absent(v)}
        require(set(a) <= {'', 'categoryName', 'searchKeywords'}, 'description ' + ', '.join(sorted(set(a) - {'', 'categoryName', 'searchKeywords'})))
        words = a.get('searchKeywords', {'valueKind': 'Array', 'value': []})
        require(words['valueKind'] == 'Array', 'description searchKeywords')
        return {'descriptionText': localized(a['']), 'searchKeywords': [localized(one) for one in words['value']], **({'categoryName': {'title': localized(a['categoryName'])}} if 'categoryName' in a else {})}

    def shortcuts(self, t, actions):
        p = props(t)
        require(set(p) == {'appShortcuts'}, 'shortcut provider metadata properties')
        n = p['appShortcuts']; require(n['valueKind'] == 'Builder', 'shortcuts builder')
        result = []
        for member in n['value']['members']:
            try:
                require(member['kind'] == 'buildExpression', 'conditional shortcuts builder')
                a = arguments(member['element'])
                require(set(a) == {'intent', 'phrases', 'shortTitle', 'systemImageName'}, 'shortcut initializer')
                intent = a['intent']; require(intent['valueKind'] == 'InitCall' and not intent['value']['arguments'], 'preset shortcut parameters')
                identifier = short(intent['value']['type'])
                require(identifier in actions, 'shortcut refers to omitted intent ' + identifier)
                require(a['phrases']['valueKind'] == 'Array', 'shortcut phrases')
                phrases = []
                for phrase in a['phrases']['value']:
                    s, parameters = interpolation(phrase)
                    require(not parameters, 'parameterized shortcut phrase')
                    require('${applicationName}' in s, 'shortcut phrase without application name')
                    phrases.append({'alternatives': [], 'key': s})
                shortcut = dict(actionIdentifier=identifier, availabilityAnnotations=availability(t),
                                phraseTemplates=phrases, systemImageName=literal(a['systemImageName']))
                if a['shortTitle']['valueKind'] != 'NilLiteral':
                    shortcut['shortTitle'] = localized(a['shortTitle'])
                result.append(shortcut)
            except UNKNOWN as e:
                self.warn(t['typeName'], str(e))
        return result

    def translate(self):
        result = dict(actions={}, assistantEntities=[], assistantIntentNegativePhrases=[], assistantIntents=[],
            autoShortcuts=[], entities={}, enums=[], generator={'name': 'frostline-appintents', 'version': '0.1'},
            negativePhrases=[], queries={}, shortcutTileColor=14, version=1)
        for t in self.types.values():
            if conforms(t, 'AppEnum'):
                try:
                    self.enums[t['typeName']] = self.enum(t)
                except UNKNOWN as e:
                    self.warn(t['typeName'], str(e))
        result['enums'] = list(self.enums.values())
        for t in self.types.values():
            if conforms(t, 'AppEntity'):
                try:
                    require(not conforms(t, 'TransientEntity'), 'transient entity')
                    self.entity_query(t)
                except UNKNOWN as e:
                    self.warn(t['typeName'], str(e))
        result['entities'] = {short(k): v for k,v in self.entities.items()}
        result['queries'] = {short(k): v for k,v in self.queries.items()}
        for t in self.types.values():
            if conforms(t, 'AppIntent'):
                try:
                    result['actions'][short(t['typeName'])] = self.action(t)
                except UNKNOWN as e:
                    self.warn(t['typeName'], str(e))
            elif conforms(t, 'IntentValueQuery'):
                try:
                    result['queries'][short(t['typeName'])] = self.value_query(t)
                except UNKNOWN as e:
                    self.warn(t['typeName'], str(e))
            elif conforms(t, 'EntityQuery') and t['typeName'] not in self.queries:
                self.warn(t['typeName'], 'entity/query metadata and capabilities')
        for t in self.types.values():
            if conforms(t, 'AppShortcutsProvider'):
                try:
                    require('autoShortcutProviderMangledName' not in result, 'multiple shortcut providers')
                    result['autoShortcuts'] = self.shortcuts(t, result['actions'])
                    result['autoShortcutProviderMangledName'] = t['mangledTypeName']
                    result['shortcutTileColor'] = 14
                except UNKNOWN as e:
                    self.warn(t['typeName'], str(e))
        return result


def merge_type_records(first, second):
    """The compiler writes a type and its extensions in other files as records of their own. Their lists are put together; where they contradict each other the build stops."""
    name = first['typeName']
    collections = {
        'conformances': lambda x: x,
        'allConformances': lambda x: (x['protocolName'], x['conformanceDefiningModule']),
        'associatedTypeAliases': lambda x: x['typeAliasName'],
        'properties': lambda x: (x['label'], x.get('isStatic', 'false')),
        'cases': lambda x: x['name'],
    }
    result = dict(first)
    for field, value in second.items():
        if field not in result:
            result[field] = value
        elif field in collections:
            key = collections[field]
            joined = {}
            for member in result[field] + value:
                identity = key(member)
                require(identity not in joined or joined[identity] == member,
                        'conflicting extracted type: ' + name + ' (' + field + ')')
                joined[identity] = member
            result[field] = list(joined.values())
        else:
            require(result[field] == value, 'conflicting extracted type: ' + name + ' (' + field + ')')
    return result


def read_types(paths, module):
    types = []
    for path in paths:
        data = json.loads(Path(path).read_text())
        require(isinstance(data, list), 'const-values root')
        types.extend(t for t in data if t['typeName'].startswith(module + '.'))
    unique = {}
    for t in types:
        name = t['typeName']
        unique[name] = merge_type_records(unique[name], t) if name in unique else t
    return list(unique.values())
