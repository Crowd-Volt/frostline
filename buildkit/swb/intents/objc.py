"""The classes of an intent definition in Objective-C; the model is that of intentbuilderc.py."""


def cap(name):
    return name[:1].upper() + name[1:]


AVAIL = 'API_AVAILABLE(ios(12.0), macos(11.0), watchos(5.0)) API_UNAVAILABLE(tvos)'
AVAIL13 = 'API_AVAILABLE(ios(13.0), macos(11.0), watchos(6.0))'
AVAIL14 = 'API_AVAILABLE(ios(14.0), macos(11.0), watchos(7.0))'


def option_element(model, p):
    """Element class of a parameter's dynamic options (INObjectCollection<T *> / NSArray<T *>); String -> NSString."""
    if p.get('INIntentParameterType') not in ('Object', 'PaymentMethod', 'String', 'Integer', 'Decimal', 'Boolean') or p.get('INIntentParameterSupportsSearch'):
        raise ValueError('not made on Linux yet in Objective-C: a list of choices for ' + p['INIntentParameterName'])
    t = model.type(p, 'INIntentParameter').rstrip('?').strip('[]')
    return {'String': 'NSString', 'URL': 'NSURL'}.get(t, t)


def typ(model, p, key):
    swift = model.type(p, key)
    optional = swift.endswith('?')
    raw = swift.rstrip('?')
    if raw.startswith('['):
        item = {'String': 'NSString', 'URL': 'NSURL', 'DateComponents': 'NSDateComponents'}.get(raw[1:-1], raw[1:-1])
        return f'NSArray<{item} *> *', True
    if key + 'EnumType' in p:
        return raw, False
    return {'String': 'NSString *', 'URL': 'NSURL *', 'DateComponents': 'NSDateComponents *'}.get(raw, raw + ' *'), optional


def props(model, params, key):
    lines = []
    for p in params:
        t, optional = typ(model, p, key)
        attrs = 'readwrite, copy, ' + ('nullable, ' if optional else '') + 'nonatomic'
        if key + 'EnumType' in p and not p.get(key + 'SupportsMultipleValues'):
            attrs = 'readwrite, assign, nonatomic'
        avail = ''
        if p.get(key + 'Type') in ('Boolean', 'DateComponents', 'File', 'TimeInterval'):
            avail = ' API_AVAILABLE(ios(13.0), macos(10.16), watchos(6.0))'
        elif p.get(key + 'Type') == 'CurrencyAmount':
            avail = ' API_AVAILABLE(ios(12.0), macos(12.0), watchos(5.0))'
        lines.append(f"@property ({attrs}) {t}{'' if t.endswith('*') else ' '}{p[key + 'Name']}{avail};")
    return '\n'.join(lines)


def imports(model, params, key):
    refs = []
    for p in params:
        for suffix in ['ObjectType', 'EnumType']:
            if key + suffix in p:
                refs.append(model.name(p[key + suffix]))
    return ''.join(f'#import "{ref}.h"\n' for ref in sorted(set(refs)))


def header(name, body, extra=''):
    return '#import <Intents/Intents.h>\n' + extra + '\nNS_ASSUME_NONNULL_BEGIN\n\n' + body + '\n\nNS_ASSUME_NONNULL_END\n'


def implementation(name, body):
    return f'#import "{name}.h"\n\n@implementation {name}\n{body}\n@end\n'


def enum_header(model, enum):
    name = model.name(enum['INEnumName'])
    values = ',\n'.join(f"    {name}{cap(v['INEnumValueName'])} = {v.get('INEnumValueIndex', 0)}" for v in enum['INEnumValues'])
    return header(name, AVAIL + f'\ntypedef NS_ENUM(NSInteger, {name}) {{\n{values}\n}} NS_SWIFT_NAME({model.class_name(enum, "INEnum")});')


def _generate_fragments(model, args):
    from intentbuilderc import offered, response_codes, resolution_type, template_parameters
    out = {}
    aliases = {model.name(item[key + 'Name']): model.class_name(item, key) for items, key in [(model.enums, 'INEnum'), (model.types, 'INType')] for item in items}
    for e in model.enums:
        if e.get('INEnumGeneratesHeader', True):
            n = model.name(e['INEnumName'])
            out[n + '.h'] = enum_header(model, e)
    for obj in model.types:
        n = model.name(obj['INTypeName'])
        pp = [p for p in obj.get('INTypeProperties', []) if not p.get('INTypePropertyDefault')]
        body = AVAIL + f'\nNS_SWIFT_NAME({aliases[n]})\n@interface {n} : INObject\n' + props(model, pp, 'INTypeProperty') + '\n@end'
        out[n + '.h'] = header(n, body, imports(model, pp, 'INTypeProperty'))
        out[n + '.m'] = implementation(n, '+ (BOOL)supportsSecureCoding { return YES; }\n' + '\n'.join('@dynamic ' + p['INTypePropertyName'] + ';' for p in pp))
    for intent in model.intents:
        n = model.intent_name(intent)
        selector = intent['INIntentName']
        pp = intent.get('INIntentParameters', [])
        body = AVAIL + f'\nNS_SWIFT_NAME({model.class_name(intent, "INIntent")})\n@interface {n} : INIntent\n' + props(model, pp, 'INIntentParameter') + '\n@end\n\n'
        body += AVAIL + f'\nNS_SWIFT_NAME({model.class_name(intent, "INIntent")}Handling)\n@protocol {n}Handling <NSObject>\n@required\n'
        handling = not (intent.get('INIntentEligibleForWidgets') and intent.get('INIntentIneligibleForSuggestions'))
        dynamic = [p for p in pp if offered(p)]
        if handling:
            body += f'- (void)handle{selector}:({n} *)intent completion:(void (^)({n}Response *response))completion NS_SWIFT_NAME(handle(intent:completion:));\n'
        for param in pp:
            pn = cap(param['INIntentParameterName'])
            if param.get('INIntentParameterSupportsResolution'):
                r = resolution_type(model, param)
                rt = f'NSArray<{r} *> *' if param.get('INIntentParameterSupportsMultipleValues') else r + ' *'
                body += f'- (void)resolve{pn}For{selector}:({n} *)intent withCompletion:(void (^)({rt}resolutionResult))completion NS_SWIFT_NAME(resolve{pn}(for:with:)) {AVAIL13};\n'
        for param in dynamic:
            pn = cap(param['INIntentParameterName'])
            item = option_element(model, param)
            body += f'- (void)provide{pn}OptionsCollectionFor{selector}:({n} *)intent withCompletion:(void (^)(INObjectCollection<{item} *> * _Nullable collection, NSError * _Nullable error))completion NS_SWIFT_NAME(provide{pn}OptionsCollection(for:with:)) {AVAIL14};\n'
        body += '@optional\n'
        body += f'- (void)confirm{selector}:({n} *)intent completion:(void (^)({n}Response *response))completion NS_SWIFT_NAME(confirm(intent:completion:));\n'
        if not handling:
            body += f'- (void)handle{selector}:({n} *)intent completion:(void (^)({n}Response *response))completion NS_SWIFT_NAME(handle(intent:completion:));\n'
        for param in dynamic:
            pn = cap(param['INIntentParameterName'])
            t, _ = typ(model, param, 'INIntentParameter')
            body += f'- (nullable {t})default{pn}For{selector}:({n} *)intent NS_SWIFT_NAME(default{pn}(for:)) {AVAIL14};\n'
        for param in dynamic:
            pn = cap(param['INIntentParameterName'])
            item = option_element(model, param)
            body += f'- (void)provide{pn}OptionsFor{selector}:({n} *)intent withCompletion:(void (^)(NSArray<{item} *> * _Nullable options, NSError * _Nullable error))completion NS_SWIFT_NAME(provide{pn}Options(for:with:)) API_DEPRECATED("", ios(13.0, 14.0), watchos(6.0, 7.0));\n'
        body += '@end'
        extra = imports(model, pp, 'INIntentParameter') + f'@class {n}Response;\n'
        for param in pp:
            if param.get('INIntentParameterSupportsResolution') and ('INIntentParameterEnumType' in param or 'INIntentParameterObjectType' in param):
                extra += '#import "' + resolution_type(model, param) + '.h"\n'
        out[n + '.h'] = header(n, body, extra)
        out[n + '.m'] = implementation(n, '\n'.join('@dynamic ' + p['INIntentParameterName'] + ';' for p in pp))
        rn = n + 'Response'
        response = intent.get('INIntentResponse', {})
        pp = response.get('INIntentResponseParameters', [])
        codes = ',\n'.join(f'    {rn}Code{cap(code)} = {number}' for code, number in response_codes(intent).items())
        body = AVAIL + f'\ntypedef NS_ENUM(NSInteger, {rn}Code) {{\n{codes}\n}} NS_SWIFT_NAME({model.class_name(intent, "INIntent")}ResponseCode);\n\n'
        body += AVAIL + f'\nNS_SWIFT_NAME({model.class_name(intent, "INIntent")}Response)\n@interface {rn} : INIntentResponse\n'
        body += f'- (instancetype)initWithCode:({rn}Code)code userActivity:(nullable NSUserActivity *)userActivity;\n'
        body += f'@property (readonly, assign, nonatomic) {rn}Code code;\n' + props(model, pp, 'INIntentResponseParameter') + '\n'
        factories = []
        for code in response.get('INIntentResponseCodes', []):
            selected = template_parameters(response, code)
            if not selected:
                continue
            fields = [p['INIntentResponseParameterName'] for p in selected]
            fn = code['INIntentResponseCodeName']
            first = fn + 'IntentResponseWith' + cap(fields[0])
            signature = '+ (instancetype)' + first + ':' + '(' + typ(model, selected[0], 'INIntentResponseParameter')[0] + ')' + fields[0]
            for param in selected[1:]:
                field = param['INIntentResponseParameterName']
                signature += ' ' + field + ':(' + typ(model, param, 'INIntentResponseParameter')[0] + ')' + field
            body += signature + ' NS_SWIFT_NAME(' + fn + '(' + ''.join(field + ':' for field in fields) + '));\n'
            factory_body = signature + f' {{\n    {rn} *response = [[self alloc] initWithCode:{rn}Code{cap(fn)} userActivity:nil];\n'
            for field in fields:
                factory_body += f'    response.{field} = {field};\n'
            factories.append(factory_body + '    return response;\n}\n')
        body += '@end'
        out[rn + '.h'] = header(rn, body, imports(model, pp, 'INIntentResponseParameter'))
        body = f'@synthesize code = _code;\n- (instancetype)initWithCode:({rn}Code)code userActivity:(NSUserActivity *)userActivity {{\n    self = [super init];\n    if (self) {{ _code = code; self.userActivity = userActivity; }}\n    return self;\n}}\n'
        body += '\n'.join('@dynamic ' + p['INIntentResponseParameterName'] + ';' for p in pp)
        out[rn + '.m'] = implementation(rn, body + '\n' + '\n'.join(factories))
        out[n + '.h'] += f'\n#import "{rn}.h"\n'
    for name, enum in [(model.name(e['INEnumName']), True) for e in model.enums if e.get('INEnumGeneratesHeader', True)] + [(model.name(t['INTypeName']), False) for t in model.types]:
        n = name + 'ResolutionResult'
        logical = model.raw_name(name)
        base = 'INEnumResolutionResult' if enum else 'INObjectResolutionResult'
        t = name if enum else name + ' *'
        body = AVAIL13 + ' API_UNAVAILABLE(tvos)' + f'\nNS_SWIFT_NAME({aliases[name]}ResolutionResult)\n@interface {n} : {base}\n'
        body += f'+ (instancetype)successWithResolved{logical}:({t})resolved{name} NS_SWIFT_NAME(success(with:));\n'
        body += f'+ (instancetype)confirmationRequiredWith{logical}ToConfirm:({t}){name[:1].lower()+name[1:]}ToConfirm NS_SWIFT_NAME(confirmationRequired(with:));\n'
        if not enum:
            body += f'+ (instancetype)disambiguationWith{logical}sToDisambiguate:(NSArray<{name} *> *){name[:1].lower()+name[1:]}sToDisambiguate NS_SWIFT_NAME(disambiguation(with:));\n'
        out[n + '.h'] = header(n, body + '@end', f'#import "{name}.h"\n')
        out[name + '.h'] += f'\n#import "{n}.h"\n'
        kind = 'Value' if enum else 'Object'
        body = f'+ (instancetype)successWithResolved{logical}:({t})resolved{name} {{ return [super successWithResolved{kind}:resolved{name}]; }}\n'
        body += f'+ (instancetype)confirmationRequiredWith{logical}ToConfirm:({t}){name[:1].lower()+name[1:]}ToConfirm {{ return [super confirmationRequiredWith{kind}ToConfirm:{name[:1].lower()+name[1:]}ToConfirm]; }}\n'
        if not enum:
            body += f'+ (instancetype)disambiguationWith{logical}sToDisambiguate:(NSArray<{name} *> *){name[:1].lower()+name[1:]}sToDisambiguate {{ return [super disambiguationWithObjectsToDisambiguate:{name[:1].lower()+name[1:]}sToDisambiguate]; }}\n'
        out[n + '.m'] = implementation(n, body)
    return out

# Xcode puts the response and the results of an intent into the intent's own file: these fragments are put together so.


def generate(model, args):
    import re
    from intentbuilderc import own_results
    old = _generate_fragments(model, args)
    out = {}
    def body(text):
        return text.split('NS_ASSUME_NONNULL_BEGIN\n', 1)[1].split('NS_ASSUME_NONNULL_END', 1)[0].strip()
    def clean(text):
        text = re.sub(r'NS_SWIFT_NAME\((\w+)\)\n(@(?:interface|protocol) (\w+))', lambda m: m[2] if m[1] == m[3] else m[0], text)
        return text
    def wrap(n, content, extra='', impl=False):
        if impl:
            return f'#import "{n}.h"\n#if __has_include(<Intents/Intents.h>) && !TARGET_OS_TV\n{content}\n#endif\n'
        return '#if __has_include(<Intents/Intents.h>)\n#import <Intents/Intents.h>\n' + extra + '\nNS_ASSUME_NONNULL_BEGIN\n' + content + '\nNS_ASSUME_NONNULL_END\n#endif\n'
    def impl_body(text):
        return text.split('\n', 1)[1].strip()
    for intent in model.intents:
        n = model.intent_name(intent); rn = n + 'Response'
        h = clean(body(old[n + '.h']))
        h = h.replace('@end\n\n' + AVAIL, '@end\n\n@class ' + rn + ';\n\n' + AVAIL, 1)
        response = clean(body(old[rn + '.h']))
        response = re.sub(re.escape(AVAIL) + r'\ntypedef NS_ENUM\(NSInteger, (\w+)\) \{(.*?)\} NS_SWIFT_NAME\([^;]+;',
                          lambda m: 'typedef NS_ENUM(NSInteger, ' + m[1] + ') {' + re.sub(r' = [1-9][0-9]*', '', m[2]) + '} ' + AVAIL + ';', response, flags=re.S)
        response = response.replace(f'@interface {rn} : INIntentResponse\n', f'@interface {rn} : INIntentResponse\n- (instancetype)init NS_UNAVAILABLE;\n')
        response = response.replace('userActivity;\n', 'userActivity NS_DESIGNATED_INITIALIZER;\n', 1)
        response = response.replace(f'@property (readonly, assign, nonatomic) {rn}Code code;\n', '')
        pos = response.rfind('@end')
        response = response[:pos] + f'@property (readonly, NS_NONATOMIC_IOSONLY) {rn}Code code;\n' + response[pos:]
        h += '\n' + response
        for name, _, _ in own_results(model, intent):
            h = h.replace('@class ' + rn + ';', '@class ' + rn + ';\n@class ' + name + 'ResolutionResult;')
        m = impl_body(old[n + '.m']) + f'\n@interface {rn} ()\n@property (readwrite, NS_NONATOMIC_IOSONLY) {rn}Code code;\n@end\n' + impl_body(old[rn + '.m'])
        response_dynamics = re.findall(r'@dynamic (\w+);', impl_body(old[rn + '.m']))
        m = re.sub(r'(@implementation ' + re.escape(rn) + r'\n)(.*?)(@end)', lambda match: match[1] + re.sub(r'@dynamic \w+;\s*', '', match[2]).replace('@synthesize code = _code;', '@synthesize code = _code;\n' + ('@dynamic ' + ', '.join(response_dynamics) + ';' if response_dynamics else '')) + match[3], m, count=1, flags=re.S)
        m = m.replace('userActivity:(NSUserActivity *)', 'userActivity:(nullable NSUserActivity *)')
        for name, base, reasons in own_results(model, intent):
            h += f'\ntypedef NS_ENUM(NSInteger, {name}UnsupportedReason) {{\n'
            h += ',\n'.join('    ' + name + 'UnsupportedReason' + cap(reason) + (' = 1' if j == 0 else '') for j, reason in enumerate(reasons)) + ',\n} ' + AVAIL13 + ';\n'
            h += AVAIL13 + f'\n@interface {name}ResolutionResult : {base}\n+ (instancetype)unsupportedForReason:({name}UnsupportedReason)reason;\n@end\n'
            m += f'\n@implementation {name}ResolutionResult\n+ (instancetype)unsupportedForReason:({name}UnsupportedReason)reason {{ return [super unsupportedWithReason:reason]; }}\n@end\n'
        pp = intent.get('INIntentParameters', []) + intent.get('INIntentResponse', {}).get('INIntentResponseParameters', [])
        extra = ''.join(f'#import "{ref}.h"\n' for ref in sorted({model.name(p[k]) for p in pp for k in ('INIntentParameterObjectType','INIntentParameterEnumType','INIntentResponseParameterObjectType','INIntentResponseParameterEnumType') if k in p}))
        if any(p.get('INIntentParameterType', p.get('INIntentResponseParameterType')) == 'Placemark' for p in pp): extra += '#import <CoreLocation/CoreLocation.h>\n'
        for param in intent.get('INIntentParameters', []):
            pn = cap(param['INIntentParameterName'])
            if param.get('INIntentParameterSupportsMultipleValues'):
                h = h.replace('resolutionResult))completion NS_SWIFT_NAME(resolve' + pn, 'resolutionResults))completion NS_SWIFT_NAME(resolve' + pn)
            if param.get('INIntentParameterSupportsDynamicEnumeration') or param.get('INIntentParameterType') == 'PaymentMethod':
                h = h.replace('_Nullable collection,', '_Nullable ' + param['INIntentParameterName'] + 'OptionsCollection,').replace('_Nullable options,', '_Nullable ' + param['INIntentParameterName'] + 'Options,')
        out[n + '.h'] = wrap(n, h, extra)
        m = re.sub(r'(?:@dynamic \w+;\s*)+', lambda match: '@dynamic ' + ', '.join(re.findall(r'@dynamic (\w+)', match[0])) + ';\n', m)
        out[n + '.m'] = wrap(n, m, impl=True)
    for items, key, enum in [(model.enums, 'INEnum', True), (model.types, 'INType', False)]:
        for item in items:
            n = model.name(item[key + 'Name']); logical = model.raw_name(n)
            if enum:
                h = 'typedef NS_ENUM(NSInteger, ' + n + ') {\n' + ',\n'.join(f"    {n}{cap(v['INEnumValueName'])} = {v.get('INEnumValueIndex', 0)}" for v in item['INEnumValues']) + '\n} ' + AVAIL + ';\n'
                m = ''
            else:
                pp = [p for p in item.get('INTypeProperties', []) if not p.get('INTypePropertyDefault')]
                h = AVAIL + f'\n@interface {n} : INObject\n' + '\n'.join(line if 'API_AVAILABLE' in line else line.replace(';', ' ' + AVAIL13 + ';') for line in props(model, pp, 'INTypeProperty').splitlines()) + '\n@end\n'
                m = f'@implementation {n}\n' + '\n'.join('@dynamic ' + p['INTypePropertyName'] + ';' for p in pp) + '\n@end\n'
            base = 'INEnumResolutionResult' if enum else 'INObjectResolutionResult'
            t = n if enum else n + ' *'; value = 'resolvedValue' if enum else 'resolvedObject'; confirm = 'valueToConfirm' if enum else 'objectToConfirm'
            funcs = [(f'+ (instancetype)successWithResolved{logical}:({t}){value} NS_SWIFT_NAME(success(with:));', f'[super successWithResolved{"Value" if enum else "Object"}:{value}]')]
            if not enum: funcs.append((f'+ (instancetype)disambiguationWith{logical}sToDisambiguate:(NSArray<{n} *> *)objectsToDisambiguate NS_SWIFT_NAME(disambiguation(with:));', '[super disambiguationWithObjectsToDisambiguate:objectsToDisambiguate]'))
            funcs.append((f'+ (instancetype)confirmationRequiredWith{logical}ToConfirm:({t}){confirm} NS_SWIFT_NAME(confirmationRequired(with:));', f'[super confirmationRequiredWith{"Value" if enum else "Object"}ToConfirm:{confirm}]'))
            h += AVAIL13 + f' API_UNAVAILABLE(tvos)\n@interface {n}ResolutionResult : {base}\n' + '\n'.join(f[0] for f in funcs) + '\n'
            if enum:
                h += '+ (instancetype)successWithResolvedValue:(NSInteger)resolvedValue NS_UNAVAILABLE;\n+ (instancetype)confirmationRequiredWithValueToConfirm:(NSInteger)valueToConfirm NS_UNAVAILABLE;\n'
            else:
                h += '+ (instancetype)successWithResolvedObject:(__kindof INObject *)resolvedObject NS_UNAVAILABLE;\n+ (instancetype)disambiguationWithObjectsToDisambiguate:(NSArray<__kindof INObject *> *)objectsToDisambiguate NS_UNAVAILABLE;\n+ (instancetype)confirmationRequiredWithObjectToConfirm:(nullable __kindof INObject *)objectToConfirm NS_UNAVAILABLE;\n'
            h += '@end\n'
            m += f'@implementation {n}ResolutionResult\n'
            for signature, call in funcs: m += signature.split(' NS_SWIFT_NAME')[0] + ' { return ' + call + '; }\n'
            if not enum: m += '+ (BOOL)supportsSecureCoding { return YES; }\n'
            m += '@end\n'
            alias = model.class_name(item, key)
            if alias != n:
                h = h.replace('@interface ' + n + ' :', 'NS_SWIFT_NAME(' + alias + ')\n@interface ' + n + ' :').replace('@interface ' + n + 'ResolutionResult :', 'NS_SWIFT_NAME(' + alias + 'ResolutionResult)\n@interface ' + n + 'ResolutionResult :')
                if enum:
                    h = h.replace('} ' + AVAIL + ';', '} ' + AVAIL + ' NS_SWIFT_NAME(' + alias + ');', 1)
            extra = '' if enum else imports(model, pp, 'INTypeProperty')
            if not enum and any(p.get('INTypePropertyType') == 'Placemark' for p in pp):
                extra += '#import <CoreLocation/CoreLocation.h>\n'
            out[n + '.h'] = wrap(n, h, extra)
            m = re.sub(r'(?:@dynamic \w+;\s*)+', lambda match: '@dynamic ' + ', '.join(re.findall(r'@dynamic (\w+)', match[0])) + ';\n', m)
            out[n + '.m'] = wrap(n, m, impl=True)
    return out
