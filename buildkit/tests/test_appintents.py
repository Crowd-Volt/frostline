"""App Intents: what Siri and Shortcuts are told of an app, and what is left out by name (swb/appintents)."""
import contextlib
import copy
import io
import json
import os

import support

TOOL = support.load('swb/appintents/processor.py', 'appintents_processor')
METADATA = support.load('swb/appintents/metadata.py', 'appintents_metadata')
NIL = {'valueKind': 'NilLiteral'}


# The Swift compiler's own form for constant values (.swiftconstvalues)
def raw(value):
    return {'valueKind': 'RawLiteral', 'value': value}


def case(name):
    return {'valueKind': 'Enum', 'value': {'name': name}}


def call(kind, /, **arguments):
    return {'valueKind': 'InitCall', 'value': {'type': kind, 'arguments': [{'label': label.strip('_'), 'type': '-', **value} for label, value in arguments.items()]}}


def record(name, *protocols, properties=(), aliases=(), **more):
    return {'typeName': 'App.' + name, 'mangledTypeName': '3App' + name, 'kind': 'struct', 'conformances': ['Swift.Sendable', *('AppIntents.' + one for one in protocols)], 'associatedTypeAliases': list(aliases), 'properties': list(properties), **more}


def fixed(label, value, kind='-'):
    return {'label': label, 'type': kind, 'isStatic': 'true', **value}


def parameter(name, kind, /, **explicit):
    made = call('AppIntents.IntentParameter<%s>' % kind, **{'title': raw(name.capitalize()), 'description': NIL, 'default': NIL, 'inputConnectionBehavior': {'valueKind': 'Runtime'}, **explicit})
    return {'label': name, 'type': kind, 'isStatic': 'false', 'propertyWrappers': [{'type': 'AppIntents.IntentParameter', 'arguments': [{'label': 'title', **raw(name.capitalize())}]}], **made}


def intent(name, *parameters, protocols=('AppIntent',), result='AppIntents.IntentResult', more=()):
    return record(name, *protocols, properties=[*parameters, fixed('title', raw(name)), *more],
                  aliases=[{'typeAliasName': 'PerformResult', 'substitutedTypeName': 'some ' + result, 'opaqueTypeProtocolRequirements': [result], 'opaqueTypeSameTypeRequirements': []}])


STRENGTH = record('Strength', 'AppEnum', cases=[{'name': 'mild', 'rawValue': 'mild'}, {'name': 'strong'}], properties=[
    fixed('typeDisplayRepresentation', raw('Strength')), fixed('allCases', {'valueKind': 'Array', 'value': [case('mild'), case('strong')]}),
    fixed('caseDisplayRepresentations', {'valueKind': 'Dictionary', 'value': [{'key': case('mild'), 'value': raw('Mild')}, {'key': case('strong'), 'value': call('AppIntents.DisplayRepresentation', title=raw('Strong'), subtitle=NIL, image=NIL)}]})])
BREW = intent('Brew', parameter('name', 'Swift.String'), parameter('strength', 'App.Strength'), result='AppIntents.ProvidesDialog', more=[
    fixed('openAppWhenRun', raw('true')), fixed('parameterSummary', {'valueKind': 'InitCall', 'value': {'type': 'AppIntents.IntentParameterSummary<App.Brew>', 'arguments': [{'label': '', 'valueKind': 'InterpolatedStringLiteral', 'value': {'segments': [
        raw('Brew '), {'valueKind': 'KeyPath', 'value': {'path': '$strength'}}, raw(' tea for '), {'valueKind': 'KeyPath', 'value': {'path': '$name'}}]}}]}})])
SHORTCUTS = record('Shortcuts', 'AppShortcutsProvider', properties=[fixed('appShortcuts', {'valueKind': 'Builder', 'value': {'members': [{'kind': 'buildExpression', 'element': call(
    'AppIntents.AppShortcut', intent=call('App.Brew'), phrases={'valueKind': 'Array', 'value': [{'valueKind': 'InterpolatedStringLiteral', 'value': {'segments': [raw('Tea with '), case('applicationName')]}}]},
    shortTitle=raw('Brew'), systemImageName=raw('cup.and.saucer'))}]}})])


class Case(support.Case):
    def tool(self, name, *words, code=0):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), support.unittest.mock.patch.dict(os.environ):
            os.environ.pop('FL_LEFT_OUT', None)
            self.assertEqual(TOOL.main(name, [str(word) for word in words]), code, err.getvalue())
        return out.getvalue(), err.getvalue()


class Records(Case):
    def made(self, *types, code=0, words=()):
        app = self.dir / 'App.app'
        app.mkdir(exist_ok=True)
        listing = self.file('values', str(self.file('App.swiftconstvalues', json.dumps(types))) + '\n')
        _, said = self.tool('appintentsmetadataprocessor', '--output', app, '--module-name', 'App', '--deployment-target', '17.0', '--swift-const-vals-list', listing, '--compile-time-extraction', '--deployment-aware-processing', *words, code=code)
        path = app / 'Metadata.appintents/extract.actionsdata'
        return json.loads(path.read_text()) if path.is_file() else None, said

    def test_the_settings_of_a_widget_and_an_intent_that_runs_too(self):
        never = {'typeAliasName': 'PerformResult', 'substitutedTypeName': 'Swift.Never'}
        settings, runs = (intent(name, protocols=('AppIntent', 'WidgetConfigurationIntent', 'SystemIntent')) for name in ('Settings', 'Runs'))
        settings['associatedTypeAliases'] = [never]
        made, said = self.made(settings, runs)
        self.assertEqual({name: (one['isDiscoverable'], one['outputFlags']) for name, one in made['actions'].items()}, {'Settings': (False, 8), 'Runs': (True, 0)})
        self.assertEqual(said, '')

    def test_a_query_by_value(self):
        """It was left out without a word"""
        def by_value(name, takes): return record(name, 'IntentValueQuery', aliases=[{'typeAliasName': one, 'substitutedTypeName': kind} for one, kind in (('Input', takes), ('ResultValue', 'Swift.String'))])
        made, said = self.made(by_value('FromText', 'Swift.String'), by_value('FromPicture', 'AppIntents.SemanticContentDescriptor'))
        self.assertEqual(list(made['queries']), ['FromText'])
        one = made['queries']['FromText']
        self.assertEqual((one['capabilities'], one['inputValueType'], one['resultValueType'], one['entityType']), (32, METADATA.primitive(0), METADATA.primitive(0), ''))
        self.assertIn('do not offer FromPicture: ', said)

    def test_a_generic_type_is_left_out_by_name(self):
        made, said = self.made(BREW, STRENGTH, intent('Any<T>'))
        self.assertEqual(list(made['actions']), ['Brew'])
        self.assertIn('do not offer Any<T>: this form is not translated on Linux yet: a generic type', said)

    def test_an_intent_its_enum_and_its_shortcut(self):
        made, said = self.made(STRENGTH, BREW, SHORTCUTS)
        self.assertEqual(said, '')
        action = made['actions']['Brew']
        self.assertEqual([(one['name'], one['valueType']) for one in action['parameters']], [('name', {'primitive': {'wrapper': {'typeIdentifier': 0}}}), ('strength', {'linkEnumeration': {'wrapper': {'identifier': 'Strength'}}})])
        self.assertEqual((action['openAppWhenRun'], action['supportedModes'], action['outputFlags']), (True, 2, 4))
        self.assertEqual(action['actionConfiguration']['actionSummary']['wrapper']['summaryString'], {'formatString': 'Brew ${strength} tea for ${name}', 'parameterIdentifiers': ['strength', 'name']})
        self.assertEqual([one['displayRepresentation']['title']['key'] for one in made['enums'][0]['cases']], ['Mild', 'Strong'])
        self.assertEqual((made['autoShortcuts'][0]['actionIdentifier'], made['autoShortcuts'][0]['phraseTemplates']), ('Brew', [{'alternatives': [], 'key': 'Tea with ${applicationName}'}]))
        self.assertTrue(os.stat(self.dir / 'App.app/Metadata.appintents/extract.actionsdata').st_mode & 0o004)

    def test_a_form_that_was_never_seen_is_left_out_by_name_and_the_others_stay(self):
        late = intent('Late')
        late['availabilityAttributes'] = [{'platform': 'iOS', 'introducedVersion': '99.0'}]
        secret = copy.deepcopy(BREW)
        secret.update(typeName='App.Secret', properties=[*secret['properties'], fixed('authenticationPolicy', case('requiresLuck'))])
        for wrong, words in ((intent('Odd', parameter('when', 'Foundation.Data')), 'parameter value type Foundation.Data'), (late, 'an intent for iOS 99.0 and later in an app for iOS 17.0'),
                             (secret, 'authenticationPolicy case requiresLuck'), (intent('Free', more=[fixed('newThing', raw('1'))]), 'static metadata properties newThing'),
                             (intent('Range', parameter('count', 'Swift.Int', step=raw('2'))), 'parameter initializer arguments step'),
                             (intent('Money', parameter('sum', 'AppIntents.IntentCurrencyAmount', currencyCodes={'valueKind': 'Array', 'value': [raw('EUR')]})), 'parameter currencyCodes'),
                             (intent('Wheel', parameter('count', 'Swift.Int', controlStyle=case('wheel'))), 'parameter controlStyle')):
            with self.subTest(words):
                made, said = self.made(STRENGTH, BREW, wrong)
                self.assertEqual(list(made['actions']), ['Brew'])
                self.assertIn('Siri and Shortcuts do not offer %s: this form is not translated on Linux yet: %s' % (wrong['typeName'][4:], words), said)

    def test_what_this_file_does_not_foresee_stops_no_build(self):
        inside = [intent(name) for name in ('Tea.Add', 'Milk.Add')]
        made, said = self.made(STRENGTH, BREW, *inside)
        self.assertEqual(list(made['actions']), ['Brew'])
        for name in ('Tea.Add', 'Milk.Add'):
            self.assertIn('do not offer %s: this form is not translated on Linux yet: two types have this name' % name, said)
        empty = intent('Empty', more=[fixed('parameterSummary', call('AppIntents.IntentParameterSummary<App.Empty>'))])
        made, said = self.made(STRENGTH, BREW, empty, intent('Odd', more=[fixed('authenticationPolicy', {'valueKind': 'Enum', 'value': 'x'})]))
        self.assertEqual(list(made['actions']), ['Brew'])
        self.assertIn('do not offer Empty', said)
        self.assertIn('do not offer Odd', said)

    def test_what_a_parameter_may_say(self):
        def facts(**named):
            return [one for name, (kind, value) in sorted(named.items()) for one in ('LNValueType' + name, {kind: value if kind == 'array' else {'wrapper': value}})]
        text = lambda key: {'alternatives': [], 'key': key}
        for kind, words, expected, capabilities in (
                ('Foundation.Date', {}, [], 0), ('Foundation.Date', {'kind': case('date')}, facts(MetadataKeyDateFormat=('int', 0)), 0), ('App.Strength', {'default': case('strong')}, facts(SpecificMetadataKeyDefaultValue=('string', 'strong')), 1),
                ('Swift.Int', {'default': raw('2'), 'controlStyle': case('stepper'), 'inclusiveRange': {'valueKind': 'Tuple', 'value': [raw('1'), raw('9')]}}, facts(
                    SpecificMetadataKeyDefaultValue=('int', 2), MetadataKeyNumberControlStyle=('int', 0), MetadataKeyNumberRangeType=('int', 0), MetadataKeyNumberLowerBound=('double', 1), MetadataKeyNumberUpperBound=('double', 9)), 1),
                ('Swift.Double', {'default': raw('0.5')}, facts(SpecificMetadataKeyDefaultValue=('double', 0.5)), 1), ('Swift.Bool', {'default': raw('true')}, facts(SpecificMetadataKeyDefaultValue=('int', 1)), 1),
                ('Swift.Bool', {'displayName': call('AppIntents.Bool.IntentDisplayName', true=raw('Yes'), false=raw('No'))}, facts(MetadataKeyBoolTrueDisplayName=('staticDeferredLocalizedString', text('Yes')), MetadataKeyBoolFalseDisplayName=('staticDeferredLocalizedString', text('No'))), 0),
                ('Swift.String', {'inputOptions': call('Swift.String.IntentInputOptions', capitalizationType=case('sentences'), multiline=raw('true'), autocorrect=NIL)}, facts(MetadataKeyStringMultiline=('int', 1), MetadataKeyStringCapitalizationType=('int', 2)), 0),
                ('AppIntents.IntentFile', {'supportedTypeIdentifiers': {'valueKind': 'Array', 'value': [raw('public.image')]}}, facts(MetadataKeyFileSupportedTypes=('array', {'elements': [{'string': {'wrapper': 'public.image'}}]})), 0)):
            with self.subTest(kind, words=sorted(words)):
                made, said = self.made(STRENGTH, intent('One', parameter('it', kind, **words)))
                self.assertEqual(said, '')
                it = made['actions']['One']['parameters'][0]
                self.assertEqual((it['typeSpecificMetadata'], it['capabilities']), (expected, capabilities))

    def test_what_a_case_is_called_is_its_raw_value(self):
        other = record('Heat', 'AppEnum', cases=[{'name': 'low', 'rawValue': 'l'}], properties=[fixed('typeDisplayRepresentation', raw('Heat')), fixed('allCases', {'valueKind': 'Array', 'value': [case('low')]}),
                                                                                             fixed('caseDisplayRepresentations', {'valueKind': 'Dictionary', 'value': [{'key': case('low'), 'value': raw('Low')}]})])
        made, said = self.made(other, intent('One', parameter('heat', 'App.Heat', default=case('low'))))
        self.assertEqual((said, made['enums'][0]['cases'][0]['identifier'], made['actions']['One']['parameters'][0]['typeSpecificMetadata'][1]), ('', 'l', {'string': {'wrapper': 'l'}}))

    def test_an_entity_with_its_query_and_an_intent_that_opens_it(self):
        def leaf(query):
            return [record('Leaf', 'AppEntity', properties=[fixed('typeDisplayRepresentation', call('AppIntents.TypeDisplayRepresentation', name=raw('Leaf'), numericFormat=NIL)), fixed('defaultQuery', call('App.LeafQuery')),
                                                           {'label': 'name', 'type': 'Swift.String', 'isStatic': 'false', 'propertyWrappers': [{'type': 'AppIntents.EntityProperty', 'arguments': []}], **call('AppIntents.EntityProperty<Swift.String>', title=raw('Name'))}]),
                    record('LeafQuery', query, aliases=[{'typeAliasName': 'Entity', 'substitutedTypeName': 'App.Leaf'}, {'typeAliasName': 'Result', 'substitutedTypeName': 'Swift.Array<App.Leaf>'}])]
        opens = intent('Look', parameter('target', 'App.Leaf'), protocols=('AppIntent', 'OpenIntent', 'SystemIntent'))
        for query, able, options in (('EntityQuery', 66, 1), ('EntityStringQuery', 70, 2), ('EnumerableEntityQuery', 67, 1)):
            with self.subTest(query):
                made, said = self.made(*leaf(query), opens)
                self.assertEqual(said, '')
                self.assertEqual((made['queries']['LeafQuery']['capabilities'], made['actions']['Look']['parameters'][0]['dynamicOptionsSupport']), (able, options))
                self.assertEqual([(one['identifier'], one['title']['key'], one['valueType']) for one in made['entities']['Leaf']['properties']], [('name', 'Name', {'primitive': {'wrapper': {'typeIdentifier': 0}}})])
                look = made['actions']['Look']
                self.assertEqual((look['systemProtocols'], look['openAppWhenRun'], look['supportedModes'], look['typeSpecificMetadata'][3]), (['com.apple.link.systemProtocol.OpenEntity'], True, 2, {'string': {'wrapper': 'Leaf'}}))
        self.assertIn('Look: this form is not translated on Linux yet: parameter value type App.Leaf', self.made(opens)[1])
        # One that says it does not open the app was written as one that does.
        quiet = self.made(*leaf('EntityQuery'), intent('Look', parameter('target', 'App.Leaf'), protocols=('AppIntent', 'OpenIntent', 'SystemIntent'), more=[fixed('openAppWhenRun', raw('false'))]))[0]
        self.assertEqual((quiet['actions']['Look']['openAppWhenRun'], quiet['actions']['Look']['supportedModes']), (False, 1))

    def test_a_sentence_that_depends_on_a_parameter(self):
        def says(*words):
            return {'valueKind': 'Builder', 'value': {'members': [{'kind': 'buildExpression', 'element': {'valueKind': 'InitCall', 'value': {'type': 'AppIntents.IntentParameterSummary<App.One>', 'arguments': [
                {'label': '', 'valueKind': 'InterpolatedStringLiteral', 'value': {'segments': list(words)}}]}}}]}}
        def made_with(kind, *args):
            node = {'valueKind': 'InitCall', 'value': {'type': 'AppIntents.' + kind + '<App.One>', 'arguments': [{'label': label, **value} for label, value in args]}}
            made, said = self.made(STRENGTH, intent('One', parameter('strength', 'App.Strength'), more=[fixed('parameterSummary', node)]))
            self.assertEqual(said, '')
            return made['actions']['One']['actionConfiguration']
        path, strong = {'valueKind': 'KeyPath', 'value': {'path': '$strength'}}, {'enumeration': {'identifier': 'Strength', 'value': 'strong'}}
        inner = made_with('ParameterSummaryWhenCondition', ('', path), ('', case('equalTo')), ('', case('strong')), ('', says(raw('Strong '), path)), ('otherwise', says(raw('Mild'))))['whenClause']['wrapper']
        self.assertEqual(inner['condition'], {'comparisonOperator': 2, 'parameterIdentifier': 'strength', 'value': strong})
        self.assertEqual([inner[one]['actionSummary']['wrapper']['summaryString']['formatString'] for one in ('when', 'otherwise')], ['Strong ${strength}', 'Mild'])
        cases = {'valueKind': 'Builder', 'value': {'members': [{'kind': 'buildExpression', 'element': {'valueKind': 'InitCall', 'value': {'type': 'AppIntents.' + kind + '<App.One>', 'arguments': [{'label': '', **one} for one in args]}}} for kind, args in (
            ('ParameterSummaryCaseCondition', [case('strong'), says(raw('Strong'))]), ('ParameterSummaryDefaultCaseCondition', [says(raw('Any'))]))]}}
        inner = made_with('ParameterSummarySwitchCondition', ('', path), ('', cases))['switchStatement']['wrapper']
        self.assertEqual([(one['isDefaultCase'], one.get('value', {}).get('array', {}).get('values')) for one in inner['cases']], [(False, [strong]), (True, None)])

    def test_a_shortcut_without_its_intent_says_so(self):
        made, said = self.made(SHORTCUTS)
        self.assertIn('shortcut refers to omitted intent Brew', said)
        self.assertEqual(made, None)

    def test_a_module_without_intents_gets_no_folder_and_old_records_go(self):
        self.assertIsNotNone(self.made(STRENGTH, BREW)[0])
        self.assertEqual(self.made(), (None, ''))
        self.assertFalse((self.dir / 'App.app/Metadata.appintents').exists())

    def test_a_type_that_two_files_speak_of(self):
        half = {**BREW, 'properties': BREW['properties'][:2]}
        self.assertEqual(self.made(STRENGTH, half, BREW), self.made(STRENGTH, BREW))
        self.assertIn('conflicting extracted type: App.Brew', self.made(STRENGTH, BREW, {**BREW, 'mangledTypeName': 'other'}, code=1)[1])

    def test_a_call_that_is_not_understood_stops(self):
        self.assertIn('error: App Intents: the argument x', self.tool('appintentsmetadataprocessor', 'x', code=1)[1])
        self.assertIn('error: App Intents: the call has no --module-name', self.tool('appintentsmetadataprocessor', '--output', self.dir, code=1)[1])
        self.assertIn('read out of its program', self.tool('appintentsmetadataprocessor', '--output', self.dir, '--module-name', 'App', code=1)[1])


class Phrases(Case):
    def test_each_phrase_has_to_name_the_app(self):
        def catalog(**units):
            return json.dumps({'version': '1.0', 'strings': {'Brew with ${applicationName}': {'localizations': {language: value for language, value in units.items()}}}})
        for name, text, wrong in (
                ('A.strings', '/* tea */ "Brew with ${applicationName}" = "Tee mit ${applicationName}"; // x\n', None), ('B.strings', '"Brew with ${applicationName}" = "Tee";', 'Tee'),
                ('C.xcstrings', catalog(de={'stringUnit': {'state': 'translated', 'value': 'Tee mit ${applicationName}'}}), None), ('D.xcstrings', catalog(de={'stringUnit': {'state': 'new', 'value': 'Tee'}}), None),
                ('E.xcstrings', catalog(de={'stringSet': {'state': 'translated', 'values': ['Tee mit ${applicationName}', 'Nur Tee']}}), 'Nur Tee')):
            for encoding in ('utf-8', 'utf-16') if name.endswith('.strings') else ('utf-8',):
                with self.subTest(name, encoding=encoding):
                    said, wrongly = self.tool('appshortcutstringsprocessor', '--source-file', self.file(name, text.encode(encoding)), code=1 if wrong else 0)
                    self.assertEqual(said, '' if wrong else '[]\n')
                    self.assertEqual('the phrase "%s" does not name the app' % wrong in wrongly, bool(wrong))
        self.assertIn('is not "key" = "value";', self.tool('appshortcutstringsprocessor', '--source-file', self.file('F.strings', '"a" "b";'), code=1)[1])
        self.assertIn('without its strings', self.tool('appshortcutstringsprocessor', '--source-file', self.file('G.xcstrings', '[]'), code=1)[1])

    def test_the_language_models_of_an_older_build_go(self):
        app = self.dir / 'App.app'
        for name in ('Metadata.appintents/root.ssu.yaml', 'de.lproj/nlu.appintents/model', 'de.lproj/Localizable.strings'):
            self.file(app / name, 'x')
        self.tool('appintentsnltrainingprocessor', '--product-path', app, '--temp-dir-path', self.dir / 'temp', '--infoplist-path', 'x', '--archive-ssu-assets')
        self.assertEqual(sorted(str(one.relative_to(app)) for one in app.rglob('*') if one.is_file()), ['de.lproj/Localizable.strings'])
        self.assertTrue((self.dir / 'temp/root.ssu.yaml').is_file(), 'the engine waits for this file')


if __name__ == '__main__':
    support.unittest.main()
