"""Siri's intent definitions: the classes that an app uses, against Xcode's (swb/intents)."""
import hashlib
import plistlib
import re

import support

TOOL = support.load('swb/intents/intentbuilderc.py', 'intentbuilderc')
# What Xcode 27.3 wrote for the same definitions, as a fingerprint of its statements. For another definition: put it into fingerprint() with what Xcode makes of it.
XCODE = '''
Boolean 51833d0e2803 2a7dc2161a66
CurrencyAmount e95da1a853a0 1ed6ab087185
CustomObject 3c5c8b4d35b8 d332c4a82b06
DateComponents 72824f95c945 ef69a98beb08
Decimal aa37ca3ec968 b377779f61b6
Duration 444e4be8a3e7 cf1cba5fdb44
Enum 263c071c2e78 04cb04994c42
File 429db61a199f 10debe7fe21c
Integer fdda25bef144 842bae71ae97
Location 008175792d69 3564c6299715
PaymentMethod 2767eae02ddd ba2472c7d950
Person c8fb3b3acda6 37f9e482532d
SpeakableString ffb148aa15fd caa016244814
String eaa1105dbde4 0bfd2d69c7b0
URL 167f37025df3 929c0ed68d87
'''


def request(kind):
    """A definition with one intent, whose parameter and answer have one type"""
    named = {'Duration': 'TimeInterval', 'Location': 'Placemark', 'Enum': 'Integer', 'CustomObject': 'Object'}.get(kind, kind)
    more = {'Enum': ('EnumType', 'Choice'), 'CustomObject': ('ObjectType', 'Entry')}.get(kind)

    def value(key, name, **others):
        return {key + 'Name': name, key + 'Type': named, **({key + more[0]: more[1]} if more else {}), **others}
    asked = {'INIntentParameterDisplayName': 'Value', 'INIntentParameterSupportsResolution': True,
             'INIntentParameterPromptDialogs': [{'INIntentParameterPromptDialogType': 'Primary', 'INIntentParameterPromptDialogFormatString': 'Which value?'}]}
    several = kind == 'DateComponents'
    parameters, answers = [value('INIntentParameter', 'value', **asked)], [value('INIntentResponseParameter', 'value')]
    types = [{'INTypeName': 'Entry', 'INTypeDisplayName': 'Entry', 'INTypeClassPrefix': 'SP', 'INTypeProperties': [{'INTypePropertyName': 'detail', 'INTypePropertyType': named if several else 'String'}]}]
    if several:
        parameters.append(value('INIntentParameter', 'values', INIntentParameterSupportsMultipleValues=True, **asked))
        answers.append(value('INIntentResponseParameter', 'values', INIntentResponseParameterSupportsMultipleValues=True))
        types[0]['INTypeProperties'].append({'INTypePropertyName': 'details', 'INTypePropertyType': named, 'INTypePropertySupportsMultipleValues': True})
    return {
        'INIntentDefinitionModelVersion': '1.2', 'INIntentDefinitionNamespace': 'Example', **({'INTypes': types} if several or kind == 'CustomObject' else {}),
        **({'INEnums': [{'INEnumName': 'Choice', 'INEnumClassPrefix': 'SP', 'INEnumType': 'Regular', 'INEnumGeneratesHeader': True, 'INEnumValues': [
            {'INEnumValueName': 'unknown', 'INEnumValueDisplayName': 'Unknown'}, {'INEnumValueName': 'first', 'INEnumValueDisplayName': 'First', 'INEnumValueIndex': 1}]}]} if kind == 'Enum' else {}),
        'INIntents': [{'INIntentName': 'Probe' + kind, 'INIntentType': 'Custom', 'INIntentClassPrefix': 'SP', 'INIntentTitle': 'Probe', 'INIntentCategory': 'generic', 'INIntentParameters': parameters,
                       'INIntentResponse': {'INIntentResponseParameters': answers, 'INIntentResponseCodes': [{'INIntentResponseCodeName': 'success', 'INIntentResponseCodeSuccess': True}, {'INIntentResponseCodeName': 'failure'}]}}]}


def many():
    """A definition with what request() has not: units, lists, a search, reasons, Apple's own types, an enum without a file, codes with texts of their own"""
    def value(name, place, kind, key='INIntentParameter', **more):
        return {key + 'Name': name, key + 'DisplayName': name, key + 'DisplayPriority': place, key + 'Type': kind, **{key + k: v for k, v in more.items()}}

    def enum(name, **more):
        return {'INEnumName': name, 'INEnumType': 'Regular', **more, 'INEnumValues': [{'INEnumValueName': 'unknown'}, {'INEnumValueName': 'high', 'INEnumValueIndex': 1}]}
    answer, prompt = 'INIntentResponseParameter', [{'INIntentParameterPromptDialogType': 'Primary', 'INIntentParameterPromptDialogFormatString': 'Which?'}]
    return {
        'INIntentDefinitionModelVersion': '1.2', 'INIntentDefinitionNamespace': 'Example', 'INEnums': [enum('Level'), enum('Quiet', INEnumGeneratesHeader=False)],
        'INTypes': [{'INTypeName': 'Place', 'INTypeDisplayName': 'Place', 'INTypeProperties': [{'INTypePropertyName': 'city', 'INTypePropertyType': 'String'}]}],
        'INIntents': [{
            'INIntentName': 'Ask', 'INIntentType': 'Custom', 'INIntentTitle': 'Ask', 'INIntentCategory': 'generic',
            'INIntentParameters': [
                value('who', 7, 'Object', ObjectType='Person', ObjectTypeNamespace='System', SupportsResolution=True, PromptDialogs=prompt),
                value('far', 1, 'Distance', SupportsResolution=True, PromptDialogs=prompt, UnsupportedReasons=[{'INIntentParameterUnsupportedReasonCode': 'tooFar'}]),
                value('numbers', 2, 'Integer', SupportsMultipleValues=True),
                value('place', 3, 'Object', ObjectType='Place', SupportsDynamicEnumeration=True, SupportsSearch=True, Configurable=True),
                value('level', 4, 'Integer', EnumType='Level'),
                value('quiet', 5, 'Integer', EnumType='Quiet'), value('unasked', 6, 'String', SupportsDynamicEnumeration=True)],
            'INIntentResponse': {
                'INIntentResponseParameters': [value('who', 2, 'Object', answer, ObjectType='Person', ObjectTypeNamespace='System'), value('place', 1, 'Object', answer, ObjectType='Place')],
                'INIntentResponseCodes': [{'INIntentResponseCodeName': 'failure'}, {'INIntentResponseCodeName': 'found', 'INIntentResponseCodeFormatString': '${place.city} ${none} ${who}'},
                                          {'INIntentResponseCodeName': 'withWho', 'INIntentResponseCodeFormatString': '${who}'}]}}]}


def statements(folder):
    """Every statement of the files in FOLDER, without comments and with even spaces"""
    found = set()
    for path in folder.iterdir():
        text = re.sub(r'(?m)//.*$', ' ', re.sub(r'(?s)/\*.*?\*/', ' ', path.read_text()))
        for line in re.split(r'[;{}\n]', text):
            line = re.sub(r'\s*([(),:<>*=\[\]?])\s*', r'\1', re.sub(r'\s+', ' ', line).strip())
            if line and not line.startswith(('import', '#import', '@import', '#if', '#endif')):
                found.add((path.name, line))
    return found


def fingerprint(found):
    return hashlib.sha256('\n'.join('%s %s' % one for one in sorted(found)).encode()).hexdigest()[:12]


class Classes(support.Case):
    def made(self, definition, *words, code=0):
        source, out = self.file('A.intentdefinition', plistlib.dumps(definition)), self.dir / 'out'
        support.shutil.rmtree(out, ignore_errors=True)
        with support.unittest.mock.patch('sys.stderr') as err:
            self.assertEqual(TOOL.main([words[0], '-input', str(source), '-output', str(out), *words[1:]]), code)
        self.said = ''.join(call.args[0] for call in err.write.call_args_list)
        return out

    def test_the_statements_are_those_of_xcode(self):
        rows = [line.split() for line in XCODE.split('\n') if line]
        self.assertEqual(len(rows), 15)
        for kind, swift, objc in rows:
            for language, wanted in (('Swift', swift), ('Objective-C', objc)):
                with self.subTest(kind, language=language):
                    found = statements(self.made(request(kind), 'generate', '-language', language, '-classPrefix', 'SP'))
                    # One line of ours is not in Xcode's: a class of the open Swift compiler has to say that it is safe to decode.
                    ours = {(name, line) for name, line in found if language == 'Swift' and name.endswith('Intent.swift') and (line == 'true' or 'supportsSecureCoding' in line)}
                    self.assertEqual(len(ours), 2 if language == 'Swift' else 0)
                    self.assertEqual(fingerprint(found - ours), wanted)

    def test_what_is_not_known_is_refused_and_nothing_is_written(self):
        def but(change):
            definition = request('Enum')
            change(definition)
            return definition
        for wrong, words in (
                (but(lambda d: d['INEnums'][0]['INEnumValues'][1].update(INEnumValueName='unknown')), 'duplicate enum value: unknown'),
                (but(lambda d: d['INIntents'][0]['INIntentParameters'][0].update(INIntentParameterEnumTypeNamespace='other')), 'external type namespace: other'),
                (but(lambda d: d['INIntents'][0]['INIntentParameters'][0].update(INIntentParameterName='a; b')), "identifier 'a; b'"),
                (but(lambda d: d['INIntents'][0].update(INIntentClassName='Choice')), 'collision: Choice'),
                (but(lambda d: d.pop('INIntentDefinitionModelVersion')), 'INIntentDefinitionModelVersion'),
                (but(lambda d: d['INIntents'][0].pop('INIntentName')), 'has no'), ([], 'expected dictionary')):
            with self.subTest(words):
                self.assertFalse(self.made(wrong, 'generate', code=1).exists())
                self.assertIn(words, self.said)
                self.assertRegex(self.said, r'A\.intentdefinition: error: ')

    def test_every_kind_of_parameter_as_xcode_writes_it(self):
        out = self.made(many(), 'generate', '-language', 'Swift')
        asks, place = ((out / name).read_text() for name in ('AskIntent.swift', 'Place.swift'))
        lines = [' '.join(line.split()) for line in asks.splitlines()]
        for wanted in (
                '@NSManaged public var far: Measurement<UnitLength>?', '@NSManaged public var numbers: [Int]?', '@NSManaged public var place: Place?', '@NSManaged public var who: INPerson?',
                '@NSManaged public var level: Level', '@NSManaged public var quiet: AskQuiet', '@objc public enum AskQuiet: Int {', '@objc public enum AskFarUnsupportedReason: Int {',
                'case negativeNumbersNotSupported = 1', 'case tooFar', 'public class AskFarResolutionResult: INLengthResolutionResult {',
                'func providePlaceOptionsCollection(for intent: AskIntent, searchTerm: String?) async throws -> INObjectCollection<Place>', 'optional func defaultPlace(for intent: AskIntent) -> Place?',
                'func resolveWho(for intent: AskIntent) async -> INPersonResolutionResult', 'case found = 100', 'public static func found(place: Place, who: INPerson) -> AskIntentResponse {',
                'public static func withWho(_ who: INPerson) -> AskIntentResponse {'):
            self.assertIn(wanted, lines)
        # In the order of the editor, not of the file; values that the app would offer and never asks for are left out, and so are names in a text that no value has.
        self.assertEqual(re.findall(r'@NSManaged public var (\w+)', asks), ['far', 'numbers', 'place', 'level', 'quiet', 'unasked', 'who', 'place', 'who'])
        self.assertNotIn('provideUnasked', asks)
        self.assertNotIn('none', asks)
        self.assertEqual(asks.count('renamed: "Quiet")'), 2)
        self.assertEqual(sorted(path.name for path in out.iterdir()), ['AskIntent.swift', 'Level.swift', 'Place.swift'])
        self.assertIn('public class Place: INObject', place)
        # What nobody has seen Xcode write in Objective-C is said and not guessed.
        self.assertFalse(self.made(many(), 'generate', '-language', 'Objective-C', code=1).exists())
        self.assertIn('not made on Linux yet in Objective-C: ', self.said)

    def test_a_target_keeps_its_classes_to_itself(self):
        out = self.made(request('Enum'), 'generate', '-visibility', 'project')
        self.assertFalse([line for _, line in statements(out) if line.startswith(('public', '@objc public', '@NSManaged public'))])

    def test_the_definition_goes_into_the_app_and_the_build_says_what_it_lacks(self):
        definition = request('Integer')
        definition['INIntents'][0]['INIntentHash'] = 'of an older text'
        made = plistlib.loads((self.made(definition, 'compile') / 'A.intentdefinition').read_bytes())
        self.assertNotIn('INIntentHash', made['INIntents'][0])
        self.assertEqual(made['INIntents'][0]['INIntentParameters'], definition['INIntents'][0]['INIntentParameters'])
        self.assertIn('whether Siri and Shortcuts offer ProbeInteger is not known', self.said)
        definition['INIntents'][0]['INIntentParameters'][0]['INIntentParameterPromptDialogs'] = []
        self.assertFalse(self.made(definition, 'compile', code=1).exists())
        self.assertIn('ProbeInteger.value: Parameter voice-only prompt dialog', self.said)
        system = {'INIntentDefinitionModelVersion': '1.2', 'INIntents': [{'INIntentName': 'SendMessage', 'INIntentType': 'System'}]}
        self.assertEqual(self.made(system, 'compile').joinpath('A.intentdefinition').is_file(), True)
        self.assertEqual(self.said, '')
        for given, own in (((), None), (('-classPrefix', 'SP'), 'SP')):
            definition = {**request('Integer'), 'INTypes': [{'INTypeName': 'Bowl', 'INTypeDisplayName': 'Bowl', 'INTypeClassPrefix': 'OLD'}]}
            definition['INIntents'].append({'INIntentName': 'SendMessage', 'INIntentType': 'System'})
            made = plistlib.loads((self.made(definition, 'compile', *given) / 'A.intentdefinition').read_bytes())
            self.assertEqual([one.get('INIntentClassPrefix') for one in made['INIntents']] + [made['INTypes'][0].get('INTypeClassPrefix')], [own, 'IN', own])
        definition['INIntents'][0]['INIntentClassPrefix'] = 'OLD'
        self.assertIn('@objc(SPProbeIntegerIntent)', (self.made(definition, 'generate', '-language', 'Swift', '-classPrefix', 'SP') / 'SPProbeIntegerIntent.swift').read_text())
        self.assertEqual(list(self.made(system, 'generate').glob('*')), [], "Apple's own intents have their classes in the SDK")


if __name__ == '__main__':
    support.unittest.main()
