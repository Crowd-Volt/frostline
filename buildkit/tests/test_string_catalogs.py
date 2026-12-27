"""swb/bin/xcstringstool: which table each text of a string catalog goes to, plurals, and the Swift names of strings."""
import contextlib
import io
import json
import plistlib
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import support

m = vars(support.load('swb/bin/xcstringstool', 'xcstringstool'))


def unit(s): return {'stringUnit': {'state': 'translated', 'value': s}}
def plural(**values): return {'variations': {'plural': {k: unit(v) for k,v in values.items()}}}
def compile_loc(loc, key='toy %lld'):
    return m['entries']({'sourceLanguage': 'en', 'strings': {key: {'localizations': {'en': loc}}}})['en']

class Catalog(unittest.TestCase):
    def test_missing_source_translation_does_not_emit_key(self):
        result=m['entries']({'sourceLanguage':'en','strings':{
            'toy':{'localizations':{'fr':unit('jouet')}},
            'manual':{'extractionState':'manual','localizations':{'fr':unit('manuel')}},
            'explicit':{'localizations':{'en':unit('explicit')}}}})
        self.assertEqual(result['en'][0],{'explicit':'explicit','manual':'manual'})
        self.assertEqual(result['fr'][0],{'toy':'jouet','manual':'manuel'})

    def compile_tables(self, catalog):
        with tempfile.TemporaryDirectory() as d:
            f, out = Path(d) / 'Localizable.xcstrings', Path(d) / 'out'
            f.write_text(json.dumps(catalog))
            self.assertEqual(m['main'](['compile', '--output-directory', str(out), str(f)]), 0)
            return {str(path.relative_to(out)): plistlib.loads(path.read_bytes()) for path in out.rglob('*') if path.is_file()}

    def test_source_table_written_for_explicit_values_equal_to_keys(self):
        got = self.compile_tables({'sourceLanguage': 'en', 'strings': {
            '%@/min': {'extractionState': 'manual', 'localizations': {'en': unit('%@/min'), 'de': unit('%@/Min')}},
            'Cancel': {'localizations': {'de': unit('Abbrechen')}}}})
        self.assertEqual(got['en.lproj/Localizable.strings'], {'%@/min': '%@/min'})
        self.assertIn('de.lproj/Localizable.strings', got)

    def test_new_source_values_left_out(self):
        new = {'stringUnit': {'state': 'new', 'value': '%1$@ %2$@'}}
        got = self.compile_tables({'sourceLanguage': 'en', 'strings': {
            'AMOUNT': {'extractionState': 'extracted_with_value', 'localizations': {'en': new}},
            'a': {'extractionState': 'manual', 'localizations': {'en': unit('a')}}}})
        self.assertEqual(got['en.lproj/Localizable.strings'], {'a': 'a'})
        got = self.compile_tables({'sourceLanguage': 'en', 'strings': {
            'AMOUNT': {'localizations': {'en': new, 'de': unit('%1$@ %2$@')}}}})
        self.assertNotIn('en.lproj/Localizable.strings', got)
        self.assertIn('de.lproj/Localizable.strings', got)

    def test_no_source_table_without_source_entries(self):
        got = self.compile_tables({'sourceLanguage': 'en', 'strings': {'Copy': {'localizations': {'es': unit('Copiar')}}}})
        self.assertEqual(sorted(got), ['es.lproj/Localizable.strings'])

    def test_should_translate_false_preserves_existing_localizations(self):
        result=m['entries']({'sourceLanguage':'en','strings':{
            'toy':{'shouldTranslate':False,'localizations':{'fr':unit('jouet')}}}})
        self.assertEqual(result['fr'][0],{'toy':'jouet'})
        self.assertEqual(result['en'][0],{})

    def test_device(self):
        self.assertEqual(compile_loc({'variations': {'device': {'iphone': unit('Phone'), 'ipad': unit('Tablet')}}})[1]['toy %lld'],
                         {'NSStringDeviceSpecificRuleType': {'iphone': 'Phone', 'ipad': 'Tablet'}})

    def test_device_other_is_strings_fallback(self):
        strings, sdict = compile_loc({'variations': {'device': {'iphone': unit('Phone'), 'other': unit('Device')}}})
        self.assertEqual(strings, {'toy %lld': 'Device'})
        self.assertEqual(sdict['toy %lld'], {'NSStringDeviceSpecificRuleType': {'iphone': 'Phone'}})

    def test_plural(self):
        value = compile_loc(plural(one='%lld item', other='%lld items'))[1]['toy %lld']
        self.assertEqual(value['NSStringLocalizedFormatKey'], '%#@value@')
        self.assertEqual(value['value']['NSStringFormatValueTypeKey'], 'lld')
        self.assertEqual(value['value']['other'], '%lld items')

    def test_substitution_positions(self):
        loc = dict(stringUnit=unit('%#@count@ total')['stringUnit'], substitutions={
            'count': dict(argNum=2, formatSpecifier='lld', **plural(one='%arg item', other='%arg items'))})
        value = compile_loc(loc)[1]['toy %lld']
        self.assertEqual(value['NSStringLocalizedFormatKey'], '%2$#@count@ total')
        self.assertEqual(value['count']['one'], '%2$lld item')

    def test_unsigned_plural_formats_preserve_value_type(self):
        for fmt in ('u', 'lu', 'llu'):
            with self.subTest(fmt=fmt):
                value = compile_loc(plural(one='One %'+fmt+' tile', other='Many %'+fmt+' tiles'))[1]['toy %lld']
                self.assertEqual(value['value']['NSStringFormatValueTypeKey'], fmt)
                self.assertEqual(value['value']['other'], 'Many %'+fmt+' tiles')

    def test_named_float_precision_and_long_substitution(self):
        loc = dict(stringUnit=unit('%#@distance@ units, %#@count@ entries')['stringUnit'], substitutions={
            'distance': dict(argNum=1, formatSpecifier='.1f', **plural(one='%arg', other='%arg')),
            'count': dict(argNum=2, formatSpecifier='ld', **plural(one='%arg', other='%arg'))})
        value = compile_loc(loc)[1]['toy %lld']
        self.assertEqual(value, {
            'NSStringLocalizedFormatKey': '%1$#@distance@ units, %2$#@count@ entries',
            'distance': {'NSStringFormatSpecTypeKey': 'NSStringPluralRuleType',
                         'NSStringFormatValueTypeKey': 'f', 'one': '%1$.1f', 'other': '%1$.1f'},
            'count': {'NSStringFormatSpecTypeKey': 'NSStringPluralRuleType',
                      'NSStringFormatValueTypeKey': 'ld', 'one': '%2$ld', 'other': '%2$ld'}})
        loc['substitutions']['distance']['formatSpecifier'] = 'unsafe'
        with self.assertRaisesRegex(ValueError, 'unsupported variation'):
            compile_loc(loc)

    def test_reject_unimplemented_shapes_with_key_and_variation(self):
        for loc, kind in [({'variations': {'device': {'iphone': plural(other='items')}}}, 'device.iphone'),
                          ({'variations': {'width': {}}}, 'width'),
                          (dict(substitutions={}), 'substitutions'),
                          (plural(one='item'), 'categories')]:
            with self.subTest(loc=loc), self.assertRaisesRegex(ValueError, 'toy.*' + kind): compile_loc(loc)

class PluralForms(unittest.TestCase):
    def test_literal_suffix_is_not_part_of_the_conversion(self):
        for value, fmt in [('%dkg', 'd'), ('%ldboxes', 'ld'), ('%1$lldunits', 'lld'),
                           ('%1$dkrát', 'd'), ('%d%%', 'd')]:
            with self.subTest(value=value):
                entry = compile_loc(plural(one=value, other=value))[1]['toy %lld']
                self.assertEqual(entry['value']['NSStringFormatValueTypeKey'], fmt)
                self.assertEqual(entry['value']['one'], value)
                self.assertEqual(entry['value']['other'], value)

    def test_positional_normalization_preserves_adjacent_literal_text(self):
        entry = compile_loc(plural(other='%@owns %ldkg'))[1]['toy %lld']
        self.assertEqual(entry['NSStringLocalizedFormatKey'], '%2$#@value@')
        self.assertEqual(entry['value']['other'], '%1$@owns %2$ldkg')

    def test_numeric_key_and_manual_forms(self):
        # what the key looks like does not choose the type
        for fmt in ('d','ld','lld'):
            for key in ('synthetic.quantity', 'Inventory %'+fmt, 'Different %d'):
                with self.subTest(fmt=fmt,key=key):
                    result=compile_loc(plural(one='%'+fmt+' crate',other='%'+fmt+' crates'),key)[1][key]
                    self.assertEqual(result,{'NSStringLocalizedFormatKey':'%#@value@','value':{
                        'NSStringFormatSpecTypeKey':'NSStringPluralRuleType','NSStringFormatValueTypeKey':fmt,
                        'one':'%'+fmt+' crate','other':'%'+fmt+' crates'}})

    def test_positional_and_multiple_arguments(self):
        for key in ('synthetic.quantity','Inventory %1$lld','Inventory %lld %@'):
            for other in ('%1$lld crates','%1$lld crates owned by %2$@'):
                with self.subTest(key=key,other=other):
                    result=compile_loc(plural(one='One crate',other=other),key)[1][key]
                    self.assertEqual(result['value']['NSStringFormatValueTypeKey'],'lld')
                    self.assertEqual(result['value']['other'],other)
                    self.assertEqual(result['NSStringLocalizedFormatKey'],'%#@value@')

    def test_translated_manual_key(self):
        result=m['entries']({'sourceLanguage':'en','strings':{'synthetic.quantity':{
            'extractionState':'manual','localizations':{'en':plural(other='%lld crates'),
                'fr':plural(other='%lld caisses')}}}})
        for lang,text in [('en','%lld crates'),('fr','%lld caisses')]:
            self.assertEqual(result[lang][1]['synthetic.quantity']['value']['other'],text)

    def test_a_plural_without_a_number_says_why(self):
        for key,value in [('Inventory %@','%@ crates'),('synthetic.quantity','%@ crates'),('synthetic.quantity','several crates')]:
            with self.subTest(key=key,value=value),self.assertRaisesRegex(ValueError,
                r'Plural variation requires referencing the number in the string.*separate top-level strings.*\(en: '+re.escape(key)+r'\)'):
                compile_loc(plural(one='One crate',other=value),key)

    def test_a_format_that_is_not_known_is_named(self):
        for value in ('%02lld crates','%.2f crates','%*lld crates','%2$lld crates','%lld / %lld crates'):
            with self.subTest(value=value),self.assertRaisesRegex(ValueError,'toy.*plural.other'):
                compile_loc(plural(other=value))

    def test_plural_only_inventory_and_atomic_failure(self):
        with tempfile.TemporaryDirectory() as td:
            root=Path(td);cat=root/'Inventory.xcstrings';out=root/'out'
            def write(value):
                cat.write_text(json.dumps({'sourceLanguage':'en','strings':{'synthetic.quantity':{
                    'extractionState':'manual','localizations':{'en':plural(other=value)}}}}))
            write('%lld crates')
            m['main'](['compile','--output-directory',str(out),str(cat)])
            self.assertEqual([p.name for p in out.rglob('*') if p.is_file()],['Inventory.stringsdict'])
            bad=root/'Rejected.xcstrings';write('several crates');cat.rename(bad)
            out2=root/'rejected-out'
            for args in ([],['--dry-run']):
                with self.assertRaisesRegex(ValueError,'Plural variation requires referencing'):
                    m['main'](['compile',*args,'--output-directory',str(out2),str(bad)])
                self.assertFalse(out2.exists())
                failed=subprocess.run([sys.executable,str(support.ROOT / 'swb/bin/xcstringstool'),
                    'compile',*args,'--output-directory',str(out2),str(bad)],capture_output=True,text=True)
                self.assertNotEqual(failed.returncode,0)
                self.assertIn('xcstringstool: error: Plural variation requires referencing',failed.stderr)

class Symbols(unittest.TestCase):
    def test_arguments_and_plural_defaults(self):
        with tempfile.TemporaryDirectory() as tmp:
            cat = Path(tmp) / 'Localizable.xcstrings'
            cat.write_text(json.dumps({'sourceLanguage':'en', 'strings': {
                'followers %lld %@': {'extractionState':'manual', 'localizations': {'en': {
                    'stringUnit': {'value':'%#@count@'}, 'substitutions': {'count': {
                        'formatSpecifier':'lld', 'variations': {'plural': {'other': unit('%2$@ followers')}}}}}}},
                'hello %@': {'extractionState':'manual', 'localizations': {'en': unit('Hello %@')}}}}))
            m['main'](['generate-symbols', '--language', 'swift', '--output-directory', tmp, str(cat)])
            generated = (Path(tmp) / 'GeneratedStringSymbols_Localizable.swift').read_text()
            self.assertIn('_ arg1: Int, _ arg2: String', generated)
            self.assertIn('defaultValue: "\\(arg2) followers"', generated)
            self.assertIn('defaultValue: "Hello \\(arg1)"', generated)

class SymbolOverloads(unittest.TestCase):
    def generate(self, keys):
        with tempfile.TemporaryDirectory() as tmp:
            cat = Path(tmp) / 'Localizable.xcstrings'
            cat.write_text(json.dumps({'sourceLanguage': 'en', 'strings': {
                k: {'extractionState': 'manual', 'localizations': {'en': unit(k)}} for k in keys}}))
            m['main'](['generate-symbols', '--language', 'swift', '--output-directory', tmp, str(cat)])
            return (Path(tmp) / 'GeneratedStringSymbols_Localizable.swift').read_text()

    def test_property_and_parameterized_overload_both_survive(self):
        text = self.generate(['Restore snapshot', 'Restore snapshot %@'])
        self.assertIn('static var restoreSnapshot:', text)
        self.assertIn('static func restoreSnapshot(_ arg1: String)', text)

    def test_strings_without_a_symbol_are_named_and_the_others_have_theirs(self):
        said = io.StringIO()
        with contextlib.redirect_stderr(said): text = self.generate(['items', 'Items', 'demo 界面主题', 'demo 离线语音包', '设置', 'Other', 'Restore %@', 'a %2$@'])
        self.assertEqual([line.split('static ')[1].split('(')[0].split(':')[0] for line in text.splitlines() if 'static ' in line], ['var other', 'func restore'])
        self.assertEqual([line.split('Localizable.xcstrings: ')[1] for line in said.getvalue().splitlines() if ': warning: no Swift' in line], ['warning: no Swift symbol for a string: ' + reason for reason in (
            "key 'a %2$@': noncontiguous format arguments", "key '设置': unsupported symbol identifier", "'Items', 'items' would all be .items", "'demo 界面主题', 'demo 离线语音包' would all be .demo")])
        self.assertIn("    // no Swift symbol for a string: 'Items', 'items' would all be .items\n", text)

class KeywordSymbols(unittest.TestCase):
    def test_reserved_member_names(self):
        with tempfile.TemporaryDirectory() as tmp:
            catalog=Path(tmp)/'Localizable.xcstrings'
            catalog.write_text(json.dumps({'sourceLanguage':'en','strings': {
                k:{'extractionState':'manual'} for k in ['default','repeat','class','ordinary']}}))
            m['main'](['generate-symbols','--language','swift','--output-directory',tmp,str(catalog)])
            output=(Path(tmp)/'GeneratedStringSymbols_Localizable.swift').read_text()
            for key in ['default','repeat','class']:self.assertIn('static var `'+key+'`:',output)
            self.assertIn('static var ordinary:',output)

class NamedSymbols(unittest.TestCase):
    def generate(self, values):
        with tempfile.TemporaryDirectory() as tmp:
            cat = Path(tmp)/'Localizable.xcstrings'
            cat.write_text(json.dumps({'sourceLanguage':'en','strings':{
                key:dict(extractionState='manual',localizations={'en':unit(value)}) for key,value in values.items()}}))
            m['main'](['generate-symbols','--language','swift','--output-directory',tmp,str(cat)])
            return (Path(tmp)/'GeneratedStringSymbols_Localizable.swift').read_text()

    def test_named_positional_formats_generate_labeled_function(self):
        text = self.generate({'progressCount':'%1$(finished)lld / %2$(total)lld completed',
                              'greeting':'Hello %1$(name)@'})
        self.assertIn('static func progressCount(`finished` arg1: Int, `total` arg2: Int)',text)
        self.assertIn('defaultValue: "\\(arg1) / \\(arg2) completed"',text)
        self.assertIn('static func greeting(`name` arg1: String)',text)
        self.assertNotIn('static var progressCount',text)

    def test_repeated_argument_labels_must_agree_and_unknown_formats_fail(self):
        for value in ['%1$(first)lld %1$(second)lld', '%1$(count)u', '%1$()lld']:
            with self.subTest(value=value): self.assertNotIn('static', self.generate({'count':value}))
        text=self.generate({'count':'%1$(repeat)lld %1$(repeat)lld'})
        self.assertIn('static func count(`repeat` arg1: Int)',text)

    def test_external_labels_participate_in_overload_identity(self):
        text = self.generate({'items':'%1$(count)lld', 'Items':'%1$(total)lld'})
        self.assertIn('static func items(`count` arg1: Int)',text)
        self.assertIn('static func items(`total` arg1: Int)',text)

    def test_a_key_made_of_plurals_gets_a_label_for_each(self):
        with tempfile.TemporaryDirectory() as tmp:
            cat = Path(tmp) / 'Localizable.xcstrings'
            subs = {name: dict(argNum=number, formatSpecifier='lld', **plural(one='%arg ' + name, other='%arg ' + name + 's')) for number, name in enumerate(('step', 'walk'), 1)}
            cat.write_text(json.dumps({'sourceLanguage': 'en', 'strings': {'day.summary': {'extractionState': 'manual', 'localizations': {
                'en': dict(stringUnit=unit('%#@step@ in %#@walk@')['stringUnit'], substitutions=subs)}}}}))
            m['main'](['generate-symbols', '--language', 'swift', '--output-directory', tmp, str(cat)])
            self.assertIn('static func daySummary(`step` arg1: Int, `walk` arg2: Int)', (Path(tmp) / 'GeneratedStringSymbols_Localizable.swift').read_text())


class Operands(unittest.TestCase):
    def compile(self, one, other):
        return compile_loc(plural(one=one, other=other))[1]['toy %lld']

    def test_the_number_can_be_the_second_argument(self):
        for one in ('Count for %1$@: %2$lld token', 'Count for %@: %lld token'):
            entry = self.compile(one, one + 's')
            self.assertEqual(entry['NSStringLocalizedFormatKey'], '%2$#@value@')
            self.assertEqual(entry['value']['other'], 'Count for %1$@: %2$lld tokens')

    def test_the_first_argument_and_a_percent_sign_stay_as_written(self):
        entry = self.compile('%lld token for %2$@', '%lld tokens for %2$@')
        self.assertEqual((entry['NSStringLocalizedFormatKey'], entry['value']['other']), ('%#@value@', '%lld tokens for %2$@'))
        self.assertEqual(self.compile('%% %@ %lld token', '%% %@ %lld tokens')['value']['one'], '%% %1$@ %2$lld token')

    def test_the_cases_have_to_agree(self):
        with self.assertRaisesRegex(ValueError, 'inconsistent operand'):
            self.compile('%1$lld token', '%1$@ %2$lld tokens')

    def test_a_width_where_a_position_was_meant_stays_as_written(self):
        entry = self.compile('%1$@ and %3lld other', '%1$@ and %3lld others')
        self.assertEqual((entry['NSStringLocalizedFormatKey'], entry['value']['other']), ('%#@value@', '%1$@ and %3lld others'))


class Sets(unittest.TestCase):
    def test_a_set_of_texts_keeps_its_order(self):
        strings, _ = compile_loc({'stringSet': {'state': 'translated', 'values': ['Start', 'Begin']}}, 'phrases')
        self.assertEqual(strings, {'#!SET#!_phrases[0]': 'Start', '#!SET#!_phrases[1]': 'Begin'})

    def test_the_text_for_a_device_wins_over_a_set(self):
        strings, rules = compile_loc({'stringSet': {'state': 'translated', 'values': ['Start']}, 'variations': {'device': {'ipad': unit('Pad'), 'other': unit('All')}}}, 'phrases')
        self.assertEqual((strings, rules['phrases']), ({'phrases': 'All'}, {'NSStringDeviceSpecificRuleType': {'ipad': 'Pad'}}))

    def test_control_characters_are_written_as_they_are(self):
        self.assertIn(b'<string>a\x07b &amp; &lt;c&gt;</string>', m['table_xml']({'k': 'a\x07b & <c>'}))


if __name__ == '__main__':
    unittest.main()
