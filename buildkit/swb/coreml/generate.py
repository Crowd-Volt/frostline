"""The classes that an app uses a Core ML model with, in Swift and Objective-C, made from the model's interface (model.py).

They have the interface that Xcode's coremlc gives them: <Name>Input and <Name>Output, which provide the features, and <Name>, with the same members, initializers, selectors,
rules for names and availability. Shape and rules follow x86sim, tools/launcher/core/src/dev/coremlc/{swift,objc,names}.rs (NOTICE), translated from Rust; the text is ours."""
import collections
import re
import unicodedata

import model

# Words coremlc keeps out of identifiers by appending "_" (Swift and Objective-C keywords and reserved names).
KEYWORDS = frozenset('''
associatedtype class deinit enum extension fileprivate func import init inout internal let open operator private
precedencegroup protocol public rethrows static struct subscript typealias var break case catch continue default
defer do else fallthrough for guard if in repeat return throw switch where while Any as await false is nil self Self
super throws true try Type Protocol id BOOL YES NO'''.split())

# Specification version -> (macOS, iOS, tvOS, watchOS, visionOS) that first runs it (the format's history).
AVAILABILITY = {1: ('10.13', '11.0', '11.0', '4.0', '1.0'), 2: ('10.13.2', '11.2', '11.2', '4.2', '1.0'),
                3: ('10.14', '12.0', '12.0', '5.0', '1.0'), 4: ('10.15', '13.0', '13.0', '6.0', '1.0'),
                5: ('11.0', '14.0', '14.0', '7.0', '1.0'), 6: ('12.0', '15.0', '15.0', '8.0', '1.0'),
                7: ('13.0', '16.0', '16.0', '9.0', '1.0'), 8: ('14.0', '17.0', '17.0', '10.0', '1.0'),
                9: ('15.0', '18.0', '18.0', '11.0', '2.0')}
# The specification version whose OS releases first have an API the generated classes call.
CONFIGURATION, IMAGE, LOAD, ASYNC_LOAD, SHAPED, ASYNC_PREDICTION = 3, 4, 5, 6, 6, 8

FLOAT32, DOUBLE, INT32, FLOAT16 = 65568, 65600, 131104, 65552
ELEMENT = {DOUBLE: 'Double', INT32: 'Int32', FLOAT16: 'Float16'}
# Image color space -> the pixel format the generated code asks Core ML for (10/40 grayscale, 20 RGB, 30 BGR).
PIXEL_FORMAT = {10: 'kCVPixelFormatType_OneComponent8', 40: 'kCVPixelFormatType_OneComponent16Half',
                20: 'kCVPixelFormatType_32ARGB'}


def availability(spec):
    if spec > max(AVAILABILITY):
        return ('26.0',) * 5
    return AVAILABILITY[max(1, spec)]


def base(name):
    s = re.sub(r'[^A-Za-z0-9_]', '_', name)
    return '_' + s if not s or s[0].isdigit() else s


def ident(name):
    s = base(name)
    return s + '_' if s in KEYWORDS else s


def upper_first(s):
    return s[:1].upper() + s[1:]


def comment(text):
    """Model text as one line of a // comment: control characters and Unicode line breaks become spaces, runs of
    space collapse, a trailing backslash (a C line continuation) is dropped, "*/" is split and "??" becomes "? ?" (no
    C trigraph such as ??/, a backslash, can form), so the text cannot end the comment, here or in a block comment."""
    text = ' '.join(''.join(' ' if breaks(c) else c for c in text).split()).rstrip('\\ ').replace('*/', '* /')
    return re.sub(r'\?(?=\?)', '? ', text)


def breaks(c):
    return unicodedata.category(c) in ('Cc', 'Zl', 'Zp')


def literal(s):
    return '"' + s.replace('\\', '\\\\').replace('"', '\\"') + '"'


def c_literal(s):
    """A C/Objective-C string literal: also "?" as "\\?", so no trigraph (??/, ??=) forms inside it."""
    return literal(s).replace('?', '\\?')


def pixel_format(f):
    return PIXEL_FORMAT.get(f['color'], 'kCVPixelFormatType_32BGRA')


def is_array(f):
    return f['kind'] == 'array'


def is_image(f):
    return f['kind'] == 'image'


def is_f16(f):
    return is_array(f) and f['dtype'] == FLOAT16


def check(name, interface, reserved_in, reserved_out, language):
    """Identifiers must be distinct members of their class; a clash fails here rather than in the app's compile."""
    if len(name.encode('utf-8')) > model.MAX_NAME:
        raise ValueError('the model name is longer than %d bytes' % model.MAX_NAME)
    if not name or any(map(breaks, name)):
        raise ValueError('unsupported model name: ' + repr(name))
    for side, reserved in (('inputs', reserved_in), ('outputs', reserved_out)):
        members = list(reserved)
        for f in interface[side]:
            members.append(ident(f['name']))
            if side == 'outputs' and is_array(f) and language == 'Swift':
                members.append(ident(f['name']) + 'ShapedArray')
        clashes = sorted(m for m, n in collections.Counter(members).items() if n > 1)
        if clashes:
            raise ValueError('%s %s generate clashing member names: %s' % (language, side, ', '.join(clashes)))


# ---- Swift

def swift_available(spec):
    m, i, t, w, v = availability(spec)
    return 'macOS %s, iOS %s, tvOS %s, watchOS %s, visionOS %s, *' % (m, i, t, w, v)


F16_AVAILABLE = ('    #if (os(macOS) || targetEnvironment(macCatalyst)) && arch(x86_64)\n    @available(macOS, unavailable)\n'
                 '    @available(macCatalyst, unavailable)\n    #else\n    @available(macOS 15.0, *)\n    #endif\n')


def swift_type(f, optional=True):
    t = {'int64': 'Int64', 'double': 'Double', 'string': 'String', 'image': 'CVPixelBuffer', 'array': 'MLMultiArray',
         'dictionary': '[Int64 : Double]' if f.get('int_keys') else '[String : Double]',
         'sequence': '[Int64]' if f.get('ints') else '[String]'}[f['kind']]
    return t + '?' if optional and f['optional'] else t


def swift_value(f, v, provider_input):
    k = f['kind']
    if k == 'dictionary':
        return ('try! MLFeatureValue(dictionary: %s as [NSObject : NSNumber])' if provider_input
                else 'MLFeatureValue(dictionary: %s as [AnyHashable : NSNumber])') % v
    if k == 'sequence':
        return ('MLFeatureValue(sequence: MLSequence(int64s: %s as [NSNumber]))' if f['ints']
                else 'MLFeatureValue(sequence: MLSequence(strings: %s))') % v
    return 'MLFeatureValue(%s: %s)' % ({'int64': 'int64', 'double': 'double', 'string': 'string', 'image': 'pixelBuffer',
                                        'array': 'multiArray'}[k], v)


def swift_getter(f):
    k = f['kind']
    if k == 'dictionary':
        return 'dictionaryValue as! ' + swift_type(f, optional=False)
    if k == 'sequence':
        return 'sequenceValue!.int64Values as! [Int64]' if f['ints'] else 'sequenceValue!.stringValues'
    return {'int64': 'int64Value', 'double': 'doubleValue', 'string': 'stringValue', 'image': 'imageBufferValue!',
            'array': 'multiArrayValue!'}[k]


def shaped_type(f):
    return 'MLShapedArray<%s>%s' % (ELEMENT.get(f['dtype'], 'Float'), '?' if f['optional'] else '')


def swift_image(f, source):
    return ('try MLFeatureValue(%s: %s, pixelsWide: %d, pixelsHigh: %d, pixelFormatType: %s, options: nil)'
            '.imageBufferValue!' % (source, ident(f['name']), f['width'], f['height'], pixel_format(f)))


def swift_params(inputs, image=None, shaped=False, defaults=True):
    """Parameter list and forwarded arguments; image: None (pixel buffers), 'With' (CGImage) or 'At' (URL)."""
    params, args = [], []
    for f in inputs:
        i = ident(f['name'])
        default = ' = nil' if f['optional'] and defaults else ''
        if image and is_image(f):
            params.append('%s%s %s: %s' % (i, image, i, 'CGImage' if image == 'With' else 'URL'))
            args.append('%s: %s' % (i, swift_image(f, 'cgImage' if image == 'With' else 'imageAt')))
        elif shaped and is_array(f):
            params.append('%s: %s%s' % (i, shaped_type(f), default))
            args.append('%s: %s != nil ? MLMultiArray(%s!) : nil' % (i, i, i) if f['optional']
                        else '%s: MLMultiArray(%s)' % (i, i))
        else:
            params.append('%s: %s%s' % (i, swift_type(f), default))
            args.append('%s: %s' % (i, i))
    return ', '.join(params), ', '.join(args)


def swift(name, interface, public=False, swift6=False, global_module=False):
    """The <name>.swift file's text: <C>Input, <C>Output and <C>, C = ident(name); the bundle resource is name."""
    check(name, interface, ['featureNames', 'featureValue'], ['featureNames', 'featureValue', 'provider'], 'Swift')
    c, spec, p = ident(name), interface['spec'], 'public ' if public else ''
    inputs, outputs = interface['inputs'], interface['outputs']
    anyp = 'any ' if swift6 else ''
    error = 'any Error' if swift6 else 'Error'

    def available(need, f16=False):
        if f16:
            return F16_AVAILABLE
        return '    @available(%s)\n' % swift_available(need) if need > spec else ''

    def doc(f):
        text = comment(f['description'])
        return '    /// %s\n' % text if text else ''

    s = '// %s.swift\n// Generated by Frostline coremlc from the model\'s interface; do not edit.\n\n' % c
    s += '%simport CoreML\n\n' % ('@unsafe @preconcurrency ' if swift6 else '')
    head = '@available(%s)\n' % swift_available(spec)

    # input
    s += '/// The inputs of %s\n%s%sclass %sInput : MLFeatureProvider {\n' % (c, head, p, c)
    for f in inputs:
        s += '\n%s    %svar %s: %s%s\n' % (doc(f), p, ident(f['name']), swift_type(f), ' = nil' if f['optional'] else '')
    s += '\n    %svar featureNames: Set<String> { [%s] }\n\n' % (p, ', '.join(literal(f['name']) for f in inputs))
    s += '    %sfunc featureValue(for featureName: String) -> MLFeatureValue? {\n' % p
    for f in inputs:
        i = ident(f['name'])
        value = ('%s == nil ? nil : %s' % (i, swift_value(f, i + '!', True)) if f['optional']
                 else swift_value(f, i, True))
        s += '        if featureName == %s {\n            return %s\n        }\n' % (literal(f['name']), value)
    s += '        return nil\n    }\n\n'
    params, _ = swift_params(inputs)
    s += '    %sinit(%s) {\n%s    }\n' % (p, params, ''.join('        self.%s = %s\n' % ((ident(f['name']),) * 2)
                                                              for f in inputs))
    arrays, f16 = any(map(is_array, inputs)), any(map(is_f16, inputs))
    images = [f for f in inputs if is_image(f)]
    if arrays:
        params, args = swift_params(inputs, shaped=True)
        s += '\n%s    %sconvenience init(%s) {\n        self.init(%s)\n    }\n' % (available(SHAPED, f16), p, params, args)
    if images:
        for how in ('With', 'At'):
            for shaped in ((False, True) if arrays else (False,)):
                params, args = swift_params(inputs, image=how, shaped=shaped)
                need = max(IMAGE, SHAPED) if shaped else IMAGE
                s += '\n%s    %sconvenience init(%s) throws {\n        self.init(%s)\n    }\n' % (
                    available(need, f16 and shaped), p, params, args)
        for source, typ in (('cgImage', 'CGImage'), ('imageAt', 'URL')):
            for f in images:
                i = ident(f['name'])
                s += '\n%s    %sfunc set%s(with %s: %s) throws {\n        self.%s = %s\n    }\n' % (
                    available(IMAGE), p, upper_first(i), i, typ, i, swift_image(f, source))
    s += '}\n\n'

    # output
    s += '/// The outputs of %s\n%s%sclass %sOutput : MLFeatureProvider {\n' % (c, head, p, c)
    s += '\n    private let provider: %sMLFeatureProvider\n' % anyp
    for f in outputs:
        i = ident(f['name'])
        s += '\n%s    %svar %s: %s {\n        provider.featureValue(for: %s)!.%s\n    }\n' % (
            doc(f), p, i, swift_type(f), literal(f['name']), swift_getter(f))
        if is_array(f):
            e = ELEMENT.get(f['dtype'], 'Float')
            s += '\n%s    %svar %sShapedArray: MLShapedArray<%s> {\n        MLShapedArray<%s>(%s)\n    }\n' % (
                available(SHAPED, is_f16(f)), p, i, e, e, i)
    s += '\n    %svar featureNames: Set<String> {\n        provider.featureNames\n    }\n' % p
    s += '\n    %sfunc featureValue(for featureName: String) -> MLFeatureValue? {\n' % p
    s += '        provider.featureValue(for: featureName)\n    }\n'
    s += '\n    %sinit(%s) {\n' % (p, ', '.join('%s: %s' % (ident(f['name']), swift_type(f)) for f in outputs))
    s += '        self.provider = try! MLDictionaryFeatureProvider(dictionary: [%s])\n    }\n' % ', '.join(
        '%s : %s' % (literal(f['name']), swift_value(f, ident(f['name']), False)) for f in outputs)
    s += '\n    %sinit(features: %sMLFeatureProvider) {\n        self.provider = features\n    }\n}\n\n' % (p, anyp)

    # model
    modern = spec >= LOAD     # iOS 14 models: no init(), and init(configuration:) has a default configuration
    s += '/// Loads %s and makes predictions with it\n%s' % (c, head)
    s += ('@objc %sclass %s:NSObject {\n' if global_module else '%sclass %s {\n') % (p, c)
    s += '    %slet model: MLModel\n\n' % p
    s += '    /// The compiled model in the bundle of this class\n'
    s += '    class var urlOfModelInThisBundle: URL {\n        let bundle = Bundle(for: self)\n'
    s += '        return bundle.url(forResource: %s, withExtension: "mlmodelc")!\n    }\n\n' % literal(name)
    s += '    init(model: MLModel) {\n        self.model = model\n    }\n\n'
    if not modern:
        s += '    @available(*, deprecated, message: "Use init(configuration:) instead and handle errors appropriately.")\n'
        s += '    %s%sconvenience init() {\n' % (p, 'override ' if global_module else '')
        s += '        try! self.init(contentsOf: type(of:self).urlOfModelInThisBundle)\n    }\n\n'
    default_config = ' = MLModelConfiguration()' if modern else ''
    s += '%s    %sconvenience init(configuration: MLModelConfiguration%s) throws {\n' % (
        available(CONFIGURATION), p, default_config)
    s += '        try self.init(contentsOf: type(of:self).urlOfModelInThisBundle, configuration: configuration)\n    }\n\n'
    s += '    %sconvenience init(contentsOf modelURL: URL) throws {\n' % p
    s += '        try self.init(model: MLModel(contentsOf: modelURL))\n    }\n\n'
    s += '%s    %sconvenience init(contentsOf modelURL: URL, configuration: MLModelConfiguration) throws {\n' % (
        available(CONFIGURATION), p)
    s += '        try self.init(model: MLModel(contentsOf: modelURL, configuration: configuration))\n    }\n\n'
    handler = 'completionHandler handler: @escaping (Swift.Result<%s, %s>) -> Void' % (c, error)
    config = 'configuration: MLModelConfiguration = MLModelConfiguration()'
    s += '%s    %sclass func load(%s, %s) {\n' % (available(LOAD), p, config, handler)
    s += '        load(contentsOf: self.urlOfModelInThisBundle, configuration: configuration, completionHandler: handler)\n'
    s += '    }\n\n'
    s += '%s    %sclass func load(%s) async throws -> %s {\n' % (available(ASYNC_LOAD), p, config, c)
    s += '        try await load(contentsOf: self.urlOfModelInThisBundle, configuration: configuration)\n    }\n\n'
    s += '%s    %sclass func load(contentsOf modelURL: URL, %s, %s) {\n' % (available(LOAD), p, config, handler)
    s += '        MLModel.load(contentsOf: modelURL, configuration: configuration) { result in\n'
    s += '            switch result {\n            case .failure(let error):\n                handler(.failure(error))\n'
    s += '            case .success(let model):\n                handler(.success(%s(model: model)))\n' % c
    s += '            }\n        }\n    }\n\n'
    s += '%s    %sclass func load(contentsOf modelURL: URL, %s) async throws -> %s {\n' % (
        available(ASYNC_LOAD), p, config, c)
    s += '        let model = try await MLModel.load(contentsOf: modelURL, configuration: configuration)\n'
    s += '        return %s(model: model)\n    }\n\n' % c
    s += '    %sfunc prediction(input: %sInput) throws -> %sOutput {\n' % (p, c, c)
    s += '        try prediction(input: input, options: MLPredictionOptions())\n    }\n\n'
    s += '    %sfunc prediction(input: %sInput, options: MLPredictionOptions) throws -> %sOutput {\n' % (p, c, c)
    s += '        let outFeatures = try model.prediction(from: input, options: options)\n'
    s += '        return %sOutput(features: outFeatures)\n    }\n\n' % c
    s += ('%s    %sfunc prediction(input: %sInput, options: MLPredictionOptions = MLPredictionOptions()) async throws '
          '-> %sOutput {\n' % (available(ASYNC_PREDICTION), p, c, c))
    s += '        let outFeatures = try await model.prediction(from: input, options: options)\n'
    s += '        return %sOutput(features: outFeatures)\n    }\n' % c
    forward = ', '.join('%s: %s' % ((ident(f['name']),) * 2) for f in inputs)
    for shaped in ((False, True) if arrays else (False,)):
        params, _ = swift_params(inputs, shaped=shaped, defaults=False)
        s += '\n%s    %sfunc prediction(%s) throws -> %sOutput {\n' % (
            available(SHAPED, f16) if shaped else '', p, params, c)
        s += '        let input_ = %sInput(%s)\n        return try prediction(input: input_)\n    }\n' % (c, forward)
    s += ('\n%s    %sfunc predictions(inputs: [%sInput], options: MLPredictionOptions = MLPredictionOptions()) throws '
          '-> [%sOutput] {\n' % (available(CONFIGURATION), p, c, c))
    s += '        let batchIn = MLArrayBatchProvider(array: inputs)\n'
    s += '        let batchOut = try model.predictions(from: batchIn, options: options)\n'
    s += '        return (0..<batchOut.count).map { %sOutput(features: batchOut.features(at: $0)) }\n    }\n}\n' % c
    return s


# ---- Objective-C

ERR = '(NSError * _Nullable __autoreleasing * _Nullable)error'
HIDDEN = '__attribute__((visibility("hidden")))'


def objc_available(spec):
    m, i, t, w, _ = availability(spec)
    return 'macos(%s), ios(%s), watchos(%s), tvos(%s)' % (m, i, w, t)


def objc_type(f):
    return {'int64': 'int64_t', 'double': 'double', 'string': 'NSString *', 'image': 'CVPixelBufferRef',
            'array': 'MLMultiArray *',
            'dictionary': 'NSDictionary<%s *, NSNumber *> *' % ('NSNumber' if f.get('int_keys') else 'NSString'),
            'sequence': 'NSArray<%s *> *' % ('NSNumber' if f.get('ints') else 'NSString')}[f['kind']]


def is_object(f):
    return f['kind'] not in ('int64', 'double', 'image')


def objc_selector(first, features, image=None):
    """'initWithAge:(int64_t)age weight:(double)weight'; image: None (pixel buffers), 'CGImage' or 'URL'."""
    pieces = []
    for k, f in enumerate(features):
        i = ident(f['name'])
        label = first + upper_first(base(f['name'])) if k == 0 else i
        if image == 'CGImage' and is_image(f):
            pieces.append('%s%s:(CGImageRef)%s' % (label, 'FromCGImage' if k == 0 else 'CGImage', i))
        elif image == 'URL' and is_image(f):
            pieces.append('%sAtURL:(NSURL *)%sURL' % (label, i))
        else:
            nullable = 'nullable ' if f['optional'] and is_object(f) else ''
            pieces.append('%s:(%s%s)%s' % (label, nullable, objc_type(f), i))
    return ' '.join(pieces)


def objc_call(first, features, value):
    return ' '.join('%s:%s' % (first + upper_first(base(f['name'])) if k == 0 else ident(f['name']), value(f))
                    for k, f in enumerate(features))


def objc_read(f, provider):
    v = '[%s featureValueForName:%s]' % (provider, '@' + c_literal(f['name']))
    k = f['kind']
    if k in ('int64', 'double'):
        return '%s.%sValue' % (v, k)
    if k == 'sequence':
        return '(%s)%s.sequenceValue.%s' % (objc_type(f), v, 'int64Values' if f['ints'] else 'stringValues')
    return '(%s)%s.%s' % (objc_type(f), v, {'string': 'stringValue', 'image': 'imageBufferValue',
                                             'array': 'multiArrayValue', 'dictionary': 'dictionaryValue'}[k])


def objc_value(f):
    i = 'self.' + ident(f['name'])
    k = f['kind']
    if k == 'dictionary':
        v = '[MLFeatureValue featureValueWithDictionary:%s error:nil]' % i
    elif k == 'sequence':
        v = '[MLFeatureValue featureValueWithSequence:[MLSequence %s:%s]]' % (
            'sequenceWithInt64Array' if f['ints'] else 'sequenceWithStringArray', i)
    else:
        v = '[MLFeatureValue featureValueWith%s:%s]' % ({'int64': 'Int64', 'double': 'Double', 'string': 'String',
                                                        'image': 'PixelBuffer', 'array': 'MultiArray'}[k], i)
    return '%s == nil ? nil : %s' % (i, v) if f['optional'] else v


def objc(name, interface):
    """(<C>.h, <C>.m) texts, C = ident(name); the bundle resource is name.mlmodelc (the compiled model's name)."""
    reserved = ['featureNames', 'featureValueForName', 'description', 'debugDescription', 'hash', 'superclass', 'init',
                'new', 'alloc', 'copy']
    check(name, interface, reserved, reserved, 'Objective-C')
    for f in interface['inputs'] + interface['outputs']:
        if f['optional'] and not is_object(f):
            raise ValueError('an optional %s feature has no Objective-C form: %s' % (f['kind'], f['name']))
    c, spec = ident(name), interface['spec']
    inputs, outputs = interface['inputs'], interface['outputs']
    required = [f for f in inputs if not f['optional']]
    images = [f for f in inputs if is_image(f)]
    av = 'API_AVAILABLE(%s) %s' % (objc_available(spec), HIDDEN)

    def available(need):
        return ' API_AVAILABLE(%s) %s' % (objc_available(need), HIDDEN) if need > spec else ''

    def prop(f):
        attrs = ('readwrite, nonatomic, strong' + (', nullable' if f['optional'] else '')) if is_object(f) \
            else 'readwrite, nonatomic'
        text = comment(f['description'])
        return '%s\n@property (%s) %s %s;\n' % ('\n/// ' + text if text else '', attrs, objc_type(f), ident(f['name']))

    h = '// %s.h\n// Generated by Frostline coremlc from the model\'s interface; do not edit.\n\n' % c
    h += '#import <Foundation/Foundation.h>\n#import <CoreML/CoreML.h>\n#include <stdint.h>\n#include <os/log.h>\n\n'
    h += 'NS_ASSUME_NONNULL_BEGIN\n\n'
    h += '/// The inputs of %s\n%s\n@interface %sInput : NSObject<MLFeatureProvider>\n' % (c, av, c)
    h += ''.join(map(prop, inputs))
    h += '\n- (instancetype)init NS_UNAVAILABLE;\n'
    if len(required) < len(inputs):
        h += '- (instancetype)%s;\n' % objc_selector('initWith', required)
    h += '- (instancetype)%s NS_DESIGNATED_INITIALIZER;\n' % objc_selector('initWith', inputs)
    if images:
        for how in ('CGImage', 'URL'):
            h += '- (nullable instancetype)%s error:%s%s;\n' % (objc_selector('initWith', inputs, how), ERR,
                                                               available(IMAGE))
        for how, typ in (('CGImage', '(CGImageRef)%s'), ('URL', '(NSURL *)%sURL')):
            for f in images:
                i = ident(f['name'])
                h += '- (BOOL)set%sWith%s:%s error:%s%s;\n' % (upper_first(i), how, typ % i, ERR, available(IMAGE))
    h += '@end\n\n'
    h += '/// The outputs of %s\n%s\n@interface %sOutput : NSObject<MLFeatureProvider>\n' % (c, av, c)
    h += ''.join(map(prop, outputs))
    h += '\n- (instancetype)init NS_UNAVAILABLE;\n'
    h += '- (instancetype)%s NS_DESIGNATED_INITIALIZER;\n@end\n\n' % objc_selector('initWith', outputs)
    load_handler = 'completionHandler:(void (^)(%s * _Nullable model, NSError * _Nullable error))handler' % c
    predict_handler = ('completionHandler:(void (^)(%sOutput * _Nullable output, NSError * _Nullable error))'
                       'completionHandler' % c)
    members = [
        '@property (readonly, nonatomic, nullable) MLModel * model;',
        '/// The compiled model in the bundle of this class\n+ (nullable NSURL *)URLOfModelInThisBundle;',
        '- (instancetype)initWithMLModel:(MLModel *)model NS_DESIGNATED_INITIALIZER;',
        '- (nullable instancetype)init;',
        '- (nullable instancetype)initWithConfiguration:(MLModelConfiguration *)configuration error:%s%s;' % (
            ERR, available(CONFIGURATION)),
        '- (nullable instancetype)initWithContentsOfURL:(NSURL *)modelURL error:%s;' % ERR,
        '- (nullable instancetype)initWithContentsOfURL:(NSURL *)modelURL configuration:(MLModelConfiguration *)'
        'configuration error:%s%s;' % (ERR, available(CONFIGURATION)),
        '+ (void)loadWithConfiguration:(MLModelConfiguration *)configuration %s%s;' % (load_handler, available(LOAD)),
        '+ (void)loadContentsOfURL:(NSURL *)modelURL configuration:(MLModelConfiguration *)configuration %s%s;' % (
            load_handler, available(LOAD)),
        '- (nullable %sOutput *)predictionFromFeatures:(%sInput *)input error:%s;' % (c, c, ERR),
        '- (nullable %sOutput *)predictionFromFeatures:(%sInput *)input options:(MLPredictionOptions *)options '
        'error:%s;' % (c, c, ERR),
        '- (void)predictionFromFeatures:(%sInput *)input %s%s;' % (c, predict_handler, available(ASYNC_PREDICTION)),
        '- (void)predictionFromFeatures:(%sInput *)input options:(MLPredictionOptions *)options %s%s;' % (
            c, predict_handler, available(ASYNC_PREDICTION)),
        '- (nullable %sOutput *)%s error:%s;' % (c, objc_selector('predictionFrom', inputs), ERR),
        '- (nullable NSArray<%sOutput *> *)predictionsFromInputs:(NSArray<%sInput*> *)inputArray '
        'options:(MLPredictionOptions *)options error:%s%s;' % (c, c, ERR, available(CONFIGURATION)),
    ]
    h += '/// Loads %s and makes predictions with it\n%s\n@interface %s : NSObject\n' % (c, av, c)
    h += '\n'.join(members) + '\n@end\n\nNS_ASSUME_NONNULL_END\n'

    def init_body(features):
        body = '    self = [super init];\n    if (self) {\n'
        for f in features:
            i = ident(f['name'])
            body += '        _%s = %s;\n' % (i, i)
            if is_image(f):
                body += '        CVPixelBufferRetain(_%s);\n' % i
        return body + '    }\n    return self;\n}\n'

    def dealloc(features):
        held = [f for f in features if is_image(f)]
        if not held:
            return ''
        return '\n- (void)dealloc {\n%s}\n' % ''.join('    CVPixelBufferRelease(_%s);\n' % ident(f['name']) for f in held)

    def provider(features):
        m = '\n- (NSSet<NSString *> *)featureNames {\n    return [NSSet setWithArray:@[%s]];\n}\n' % ', '.join(
            '@' + c_literal(f['name']) for f in features)
        m += '\n- (nullable MLFeatureValue *)featureValueForName:(NSString *)featureName {\n'
        for f in features:
            m += '    if ([featureName isEqualToString:@%s]) {\n        return %s;\n    }\n' % (c_literal(f['name']),
                                                                                        objc_value(f))
        return m + '    return nil;\n}\n'

    def image_value(f, how):
        i = ident(f['name'])
        constructor, source = ('featureValueWithCGImage', i) if how == 'CGImage' else \
            ('featureValueWithImageAtURL', i + 'URL')
        return ('MLFeatureValue *__%s = [MLFeatureValue %s:%s pixelsWide:%d pixelsHigh:%d pixelFormatType:%s '
                'options:nil error:error];' % (i, constructor, source, f['width'], f['height'], pixel_format(f)))

    out_from = lambda p: '[[%sOutput alloc] %s]' % (c, objc_call('initWith', outputs, lambda f: objc_read(f, p)))
    m = '// %s.m\n// Generated by Frostline coremlc from the model\'s interface; do not edit.\n\n' % c
    m += '#if !__has_feature(objc_arc)\n'
    m += '#error This file must be compiled with automatic reference counting enabled (-fobjc-arc)\n#endif\n\n'
    m += '#import "%s.h"\n\n@implementation %sInput\n\n' % (c, c)
    if len(required) < len(inputs):
        m += '- (instancetype)%s {\n    return [self %s];\n}\n\n' % (
            objc_selector('initWith', required),
            objc_call('initWith', inputs, lambda f: 'nil' if f['optional'] else ident(f['name'])))
    m += '- (instancetype)%s {\n%s' % (objc_selector('initWith', inputs), init_body(inputs))
    m += dealloc(inputs)
    for how in (('CGImage', 'URL') if images else ()):
        m += '\n- (nullable instancetype)%s error:%s {\n' % (objc_selector('initWith', inputs, how), ERR)
        for f in images:
            m += '    %s\n    if (__%s == nil) { return nil; }\n' % (image_value(f, how), ident(f['name']))
        m += '    return [self %s];\n}\n' % objc_call(
            'initWith', inputs,
            lambda f: '(CVPixelBufferRef)__%s.imageBufferValue' % ident(f['name']) if is_image(f) else ident(f['name']))
    for how, typ in ((('CGImage', '(CGImageRef)%s'), ('URL', '(NSURL *)%sURL')) if images else ()):
        for f in images:
            i = ident(f['name'])
            m += '\n- (BOOL)set%sWith%s:%s error:%s {\n    %s\n' % (upper_first(i), how, typ % i, ERR, image_value(f, how))
            m += '    if (__%s == nil) { return NO; }\n    CVPixelBufferRef __buffer = __%s.imageBufferValue;\n' % (i, i)
            m += '    CVPixelBufferRetain(__buffer);\n    CVPixelBufferRelease(_%s);\n    _%s = __buffer;\n' % (i, i)
            m += '    return YES;\n}\n'
    m += provider(inputs)
    m += '\n@end\n\n@implementation %sOutput\n\n' % c
    m += '- (instancetype)%s {\n%s' % (objc_selector('initWith', outputs), init_body(outputs))
    m += dealloc(outputs) + provider(outputs) + '\n@end\n\n'
    m += '@implementation %s\n\n' % c
    m += '+ (nullable NSURL *)URLOfModelInThisBundle {\n'
    m += ('    NSString *assetPath = [[NSBundle bundleForClass:[self class]] pathForResource:@%s ofType:@"mlmodelc"];\n'
          % c_literal(name))
    m += ('    if (nil == assetPath) { os_log_error(OS_LOG_DEFAULT, "Could not find %%{public}s.mlmodelc in the bundle", '
          '%s); return nil; }\n' % c_literal(name))
    m += '    return [NSURL fileURLWithPath:assetPath];\n}\n\n'
    m += '- (instancetype)initWithMLModel:(MLModel *)model {\n    if (model == nil) {\n        return nil;\n    }\n'
    m += '    self = [super init];\n    if (self != nil) {\n        _model = model;\n    }\n    return self;\n}\n\n'
    m += '- (nullable instancetype)init {\n'
    m += '    return [self initWithContentsOfURL:(NSURL * _Nonnull)self.class.URLOfModelInThisBundle error:nil];\n}\n\n'
    m += '- (nullable instancetype)initWithConfiguration:(MLModelConfiguration *)configuration error:%s {\n' % ERR
    m += ('    return [self initWithContentsOfURL:(NSURL * _Nonnull)self.class.URLOfModelInThisBundle '
          'configuration:configuration error:error];\n}\n\n')
    m += '- (nullable instancetype)initWithContentsOfURL:(NSURL *)modelURL error:%s {\n' % ERR
    m += '    MLModel *model = [MLModel modelWithContentsOfURL:modelURL error:error];\n'
    m += '    if (model == nil) { return nil; }\n    return [self initWithMLModel:model];\n}\n\n'
    m += ('- (nullable instancetype)initWithContentsOfURL:(NSURL *)modelURL configuration:(MLModelConfiguration *)'
          'configuration error:%s {\n' % ERR)
    m += '    MLModel *model = [MLModel modelWithContentsOfURL:modelURL configuration:configuration error:error];\n'
    m += '    if (model == nil) { return nil; }\n    return [self initWithMLModel:model];\n}\n\n'
    m += '+ (void)loadWithConfiguration:(MLModelConfiguration *)configuration %s {\n' % load_handler
    m += ('    [self loadContentsOfURL:(NSURL * _Nonnull)[self URLOfModelInThisBundle] configuration:configuration '
          'completionHandler:handler];\n}\n\n')
    m += '+ (void)loadContentsOfURL:(NSURL *)modelURL configuration:(MLModelConfiguration *)configuration %s {\n' % (
        load_handler)
    m += ('    [MLModel loadContentsOfURL:modelURL configuration:configuration completionHandler:'
          '^(MLModel *model, NSError *error) {\n')
    m += '        if (model != nil) {\n            handler([[%s alloc] initWithMLModel:model], nil);\n' % c
    m += '        } else {\n            handler(nil, error);\n        }\n    }];\n}\n\n'
    m += '- (nullable %sOutput *)predictionFromFeatures:(%sInput *)input error:%s {\n' % (c, c, ERR)
    m += '    return [self predictionFromFeatures:input options:[[MLPredictionOptions alloc] init] error:error];\n}\n\n'
    m += ('- (nullable %sOutput *)predictionFromFeatures:(%sInput *)input options:(MLPredictionOptions *)options '
          'error:%s {\n' % (c, c, ERR))
    m += '    id<MLFeatureProvider> outFeatures = [self.model predictionFromFeatures:input options:options error:error];\n'
    m += '    if (!outFeatures) { return nil; }\n    return %s;\n}\n\n' % out_from('outFeatures')
    for options, args in (('', ''), (' options:(MLPredictionOptions *)options', ' options:options')):
        m += '- (void)predictionFromFeatures:(%sInput *)input%s %s {\n' % (c, options, predict_handler)
        m += ('    [self.model predictionFromFeatures:input%s completionHandler:^(id<MLFeatureProvider> prediction, '
              'NSError *predictionError) {\n' % args)
        m += '        if (prediction != nil) {\n            completionHandler(%s, predictionError);\n' % out_from(
            'prediction')
        m += '        } else {\n            completionHandler(nil, predictionError);\n        }\n    }];\n}\n\n'
    m += '- (nullable %sOutput *)%s error:%s {\n' % (c, objc_selector('predictionFrom', inputs), ERR)
    m += '    %sInput *input_ = [[%sInput alloc] %s];\n' % (c, c, objc_call('initWith', inputs, lambda f: ident(f['name'])))
    m += '    return [self predictionFromFeatures:input_ error:error];\n}\n\n'
    m += ('- (nullable NSArray<%sOutput *> *)predictionsFromInputs:(NSArray<%sInput*> *)inputArray '
          'options:(MLPredictionOptions *)options error:%s {\n' % (c, c, ERR))
    m += '    id<MLBatchProvider> inBatch = [[MLArrayBatchProvider alloc] initWithFeatureProviderArray:inputArray];\n'
    m += '    id<MLBatchProvider> outBatch = [self.model predictionsFromBatch:inBatch options:options error:error];\n'
    m += '    if (!outBatch) { return nil; }\n'
    m += '    NSMutableArray<%sOutput *> *results = [NSMutableArray arrayWithCapacity:(NSUInteger)outBatch.count];\n' % c
    m += '    for (NSInteger i = 0; i < outBatch.count; i++) {\n'
    m += '        id<MLFeatureProvider> resultProvider = [outBatch featuresAtIndex:i];\n'
    m += '        [results addObject:%s];\n    }\n    return results;\n}\n\n@end\n' % out_from('resultProvider')
    return h, m
