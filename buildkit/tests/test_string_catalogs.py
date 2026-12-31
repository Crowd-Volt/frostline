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

    def test_the_names_of_arguments_do_not_reach_the_phone(self):
        """The system would show them: Hi %1$(name)@"""
        got = self.compile_tables({'sourceLanguage': 'en', 'strings': {
            'greeting': {'localizations': {'en': unit('Hi %1$(name)@, %2$(days left)05lld of 100%'), 'de': unit('%%(a)@ (b)')}},
            'by %(person)@': {'extractionState': 'manual'},
            'files': {'localizations': {'en': plural(one='%(count)lld file', other='%(count)lld files')}},
            'both': {'localizations': {'en': {**unit('%1$(owner)@ has %#@cups@'), 'substitutions': {'cups': {'argNum': 2, 'formatSpecifier': 'lld', **plural(other='%arg of %1$(owner)@')}}}}}}})
        self.assertEqual(got['en.lproj/Localizable.strings'], {'greeting': 'Hi %1$@, %2$05lld of 100%', 'by %(person)@': 'by %@'})
        self.assertEqual(got['de.lproj/Localizable.strings'], {'greeting': '%%(a)@ (b)'})
        found = got['en.lproj/Localizable.stringsdict']
        self.assertEqual((found['files']['value']['one'], found['files']['value']['NSStringFormatValueTypeKey']), ('%lld file', 'lld'))
        self.assertEqual((found['both']['NSStringLocalizedFormatKey'], found['both']['cups']['other']), ('%1$@ has %2$#@cups@', '%2$lld of %1$@'))

    def test_a_new_text_of_a_key_that_is_in_no_code(self):
        """It was left out, and the app would have shown the key"""
        new = {'stringUnit': {'state': 'new', 'value': 'Hello'}}
        got = self.compile_tables({'sourceLanguage': 'en', 'strings': {
            **{state: {'extractionState': state, 'localizations': {'en': new}} for state in ('manual', 'migrated', 'stale', 'extracted_with_value')}, 'code': {'localizations': {'en': new}},
            'set': {'extractionState': 'manual', 'localizations': {'en': {'stringSet': {'state': 'new', 'values': ['a', 'b']}}}}, 'moved': {'extractionState': 'migrated'}}})
        self.assertEqual(got, {'en.lproj/Localizable.strings': {'manual': 'Hello', 'migrated': 'Hello', 'moved': 'moved', '#!SET#!_set[0]': 'a', '#!SET#!_set[1]': 'b'}})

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
        for loc, kind in [({'variations': {'device': {'iphone': {'variations': {'width': {}}}}}}, 'device.iphone'),
                          ({'variations': {'width': {'20': plural(other='%lld')}}}, 'width.20'),
                          ({'variations': {'season': {}}}, 'season'),
                          (dict(substitutions={}), 'substitutions')]:
            with self.subTest(loc=loc), self.assertRaisesRegex(ValueError, 'toy.*' + kind): compile_loc(loc)

class PluralForms(unittest.TestCase):
    def test_literal_suffix_is_not_part_of_the_conversion(self):
        for value, fmt in [('%dkg', 'd'), ('%ldboxes', 'ld'), ('%1$lldunits', 'lld'),
                           ('%1$dkrát', 'd'), ('%d%%', 'd'), ('%%d of %lld', 'lld')]:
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
                failed=subprocess.run([sys.executable,str(support.ROOT / 'swb/bin/xcstringstool'),
                    'compile',*args,'--output-directory',str(out2),str(bad)],capture_output=True,text=True)
                self.assertNotEqual(failed.returncode,0)
                self.assertFalse(out2.exists())
                self.assertIn(f'{bad}: error: Plural variation requires referencing',failed.stderr)

class Symbols(unittest.TestCase):
    """The names of texts in code. Every form here is one that Xcode 27.2 writes: the member has the key and its arguments, never the text."""
    def generate(self, strings, table='Localizable'):
        """The members, {declaration: what is in it}; self.said has the warnings, self.text the file"""
        with tempfile.TemporaryDirectory() as tmp:
            cat, said = Path(tmp) / (table + '.xcstrings'), io.StringIO()
            strings = {key: {'extractionState': 'manual', **({'localizations': {'en': loc} if loc else {}} if not loc or 'localizations' not in loc else loc)} for key, loc in strings.items()}
            cat.write_text(json.dumps({'sourceLanguage': 'en', 'strings': strings}))
            with contextlib.redirect_stderr(said):
                m['main'](['generate-symbols', '--language', 'swift', '--output-directory', tmp, str(cat)])
            self.text = (Path(tmp) / f'GeneratedStringSymbols_{table}.swift').read_text()
            self.said = [line.split(': warning: ')[1] for line in said.getvalue().splitlines()]
            return {head: inside for head, inside in re.findall(r'static (?:var|func) (.*?):? (?:-> )?LocalizedStringResource \{\n *LocalizedStringResource\((.*)\)\n', self.text)}

    def names(self, *keys): return list(self.generate(dict.fromkeys(keys)))

    def test_a_text_and_its_arguments(self):
        made = self.generate({'welcome': unit('Hello'), 'hello %@': unit('Hello %@'), 'speed': unit('%2$(unit)@: %1$(value).1f'), 'progress': unit('%1$(done)lld / %2$(total)lld completed')})
        end = 'table: "Localizable", bundle: resourceBundleDescription'
        self.assertEqual(made, {'welcome': '"welcome", ' + end, 'hello(_ arg1: String)': '"hello %@", defaultValue: "\\(arg1)", ' + end,
                                'speed(value: Float, unit: String)': '"speed", defaultValue: "\\(value, specifier: "%.1f")\\(unit)", ' + end,
                                'progress(done: Int, total: Int)': '"progress", defaultValue: "\\(done, specifier: "%lld")\\(total, specifier: "%lld")", ' + end})
        self.assertEqual(self.said, [])

    def test_parts_that_are_counted_by_themselves(self):
        subs = {name: dict(argNum=number, formatSpecifier='lld', **plural(one='%arg ' + name, other='%arg ' + name + 's')) for number, name in enumerate(('step', 'walk'), 1)}
        followers = {'count': dict(formatSpecifier='lld', **plural(other='%2$@ followers'))}
        made = self.generate({'day.summary': dict(unit('%#@step@ in %#@walk@'), substitutions=subs), 'followers %lld %@': dict(unit('%#@count@'), substitutions=followers), '%lld left': plural(one='%lld is left')})
        self.assertEqual(list(made), ['left(_ arg1: Int)', 'daySummary(step: Int, walk: Int)', 'followers(count: Int, _ arg2: String)'])

    def test_texts_of_another_table_stand_in_a_type_of_its_name(self):
        self.generate({'notFound': None}, 'my-errors')
        self.assertIn('nonisolated extension LocalizedStringResource {\n    enum MyErrors {\n        static var notFound: LocalizedStringResource {', self.text)
        self.assertIn('table: "my-errors"', self.text)
        self.generate({'notFound': None})
        self.assertNotIn('enum', self.text)

    def test_names(self):
        for key, name in {'Restore snapshot': 'restoreSnapshot', 'HTMLView': 'htmlview', 'open URL now': 'openUrlNow', "don't stop": 'dontStop', '1st': '_1St', 'user_id': 'userId', '_x': '_X',
                          'Any': '`Any`', 'default': '`default`', 'open': '`open`', 'await': '`await`', '\u8bbe\u7f6e': '\u8bbe\u7f6e', 'caf\u00e9 au lait': 'caf\u00e9AuLait', '%lld %@ in %@': 'in', 'a.b-c': 'aBC'}.items():
            with self.subTest(key=key):
                self.assertEqual(self.generate({key: None}) and re.split(r'\(', self.names(key)[0])[0], '`in`' if name == 'in' else name)

    def test_the_same_name_with_and_without_arguments(self):
        self.assertEqual(self.names('Restore snapshot', 'Restore snapshot %@'), ['restoreSnapshot', 'restoreSnapshot(_ arg1: String)'])
        self.assertEqual(sorted(self.generate({'items': unit('%1$(count)lld'), 'Items': unit('%1$(total)lld')})), ['items(count: Int)', 'items(total: Int)'])

    def test_strings_without_a_name_are_told_and_the_others_have_theirs(self):
        self.assertEqual(self.names('items', 'Items', 'Other', 'Restore %@', 'a %2$@', '!', 'Type', 'at %p'), ['other', 'restore(_ arg1: String)'])
        self.assertEqual(self.said, ['no Swift symbol for a string: ' + why for why in (
            "key '!': nothing in it can stand in a name", "key 'Type': Type means something else in Swift", "key 'a %2$@': no language uses the argument 1",
            "key 'at %p': an argument %p has no type in Swift", "'Items', 'items' would all be .items")])

    def test_texts_that_do_not_agree(self):
        for text in ('%1$(first)lld %1$(second)lld', '%1$lld %1$@', '%(a)@ %(a)@'):
            with self.subTest(text=text):
                self.assertEqual(self.generate({'count': unit(text)}), {})
                self.assertIn('do not agree', self.said[0])
        self.assertEqual(list(self.generate({'count': unit('%1$(repeat)lld %1$(repeat)lld')})), ['count(`repeat`: Int)'])
        self.assertEqual(list(self.generate({'count': {'localizations': {'en': unit('%lld'), 'de': unit('%(anzahl)lld')}}})), ['count(_ arg1: Int)'])

    def test_a_key_with_quotes_and_lines(self):
        self.assertIn('LocalizedStringResource("a \\"b\\" \\\\ \\n c",', next(iter([self.generate({'a "b" \\ \n c': None}) and self.text])))

    def test_only_strings_that_were_added_by_hand(self):
        with tempfile.TemporaryDirectory() as tmp:
            cat = Path(tmp) / 'Localizable.xcstrings'
            cat.write_text(json.dumps({'sourceLanguage': 'en', 'strings': {'a': {}, 'b': {'extractionState': 'manual', 'generatesSymbol': False}, 'c': {'extractionState': 'stale'}}}))
            m['main'](['generate-symbols', '--language', 'swift', '--output-directory', tmp, str(cat)])
            self.assertNotIn('static', (Path(tmp) / 'GeneratedStringSymbols_Localizable.swift').read_text())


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

    def test_a_width_where_a_position_was_meant_stays_as_written(self):
        entry = self.compile('%1$@ and %3lld other', '%1$@ and %3lld others')
        self.assertEqual((entry['NSStringLocalizedFormatKey'], entry['value']['other']), ('%#@value@', '%1$@ and %3lld others'))


def rule(kind, place=1, **texts):
    """What stands in a .stringsdict for a plural"""
    return {'NSStringLocalizedFormatKey': '%#@value@' if place == 1 else '%%%d$#@value@' % place,
            'value': {'NSStringFormatSpecTypeKey': 'NSStringPluralRuleType', 'NSStringFormatValueTypeKey': kind, **texts}}


def device(**values): return {'variations': {'device': values}}


def parts(value, **subs):
    return {**unit(value), 'substitutions': {name: dict(argNum=number, formatSpecifier=form, **plural(one='%arg one', other='%arg ' + name)) for name, (number, form) in subs.items()}}


WITHOUT, NUMBER, SAID = plural(other='people talk'), plural(one='%lld person', other='%lld people'), {'one': '%lld person', 'other': '%lld people'}


class AsXcode(unittest.TestCase):
    """Each answer here is the one of Xcode 27.3's xcstringstool to the same catalog."""
    def said(self, key, **localizations):
        warned = []
        try: made = m['entries']({'sourceLanguage': 'en', 'strings': {key: {'localizations': localizations}}}, warned.append)
        except m['Refused'] as refused: return refused.lines
        return made, warned

    def rules(self, key, **localizations):
        made, warned = self.said(key, **localizations)
        self.assertEqual(warned, [])
        return {language: tables[1].get(key) for language, tables in made.items()}

    def test_a_plural_without_its_number_takes_it_from_the_source_language(self):
        for key, en, ko, want in [
                ('%lld people', NUMBER, WITHOUT, rule('lld', other='people talk')),
                ('people.count', plural(one='%d person', other='%d people'), WITHOUT, rule('d', other='people talk')),       # the key is not asked
                ('%.1f people', plural(other='%.1f people'), WITHOUT, rule('f', other='people talk')),
                ('people.count', unit('%lld people'), WITHOUT, rule('lld', other='people talk')),
                ('people.count', unit('%@ has %lld'), WITHOUT, rule('lld', 2, other='people talk')),
                ('%lld people', {'stringUnit': {'state': 'new', 'value': '%lld people'}}, WITHOUT, rule('lld', other='people talk')),
                ('%lld people', device(iphone=unit('%lld iPhone people'), other=unit('%lld people')), WITHOUT, rule('lld', other='people talk')),
                ('%lld people', device(iphone=unit('people'), other=unit('%lld people')), WITHOUT, rule('lld', other='people talk')),
                ('%lld people', device(iphone=unit('%lld iPhone people')), WITHOUT, rule('lld', other='people talk')),
                ('%lld people', device(iphone=NUMBER, other=unit('humans')), WITHOUT, rule('lld', other='people talk')),
                ('%lld people', plural(one='%lld person', other='people'), WITHOUT, rule('lld', other='people talk')),
                ('%lld of %lld', unit('%lld of %lld'), WITHOUT, rule('lld', other='people talk')),                          # and no warning
                ('%lld people', NUMBER, plural(other=''), rule('lld', other='')),
                ('%lld people', NUMBER, plural(other='%d people talk'), rule('d', other='%d people talk')),                 # its own number wins
                ('%lld of %lld', plural(other='of %2$lld'), plural(other='%1$lld of them'), rule('lld', other='%1$lld of them')),
                ('%lld people', NUMBER, {'variations': {'plural': {}}}, None)]:
            with self.subTest(key=key, en=en, ko=ko): self.assertEqual(self.rules(key, en=en, ko=ko)['ko'], want)

    def test_a_number_that_is_not_the_first_argument_has_every_place_written(self):
        got = self.rules('%@ has %lld', en=plural(one='%@ has %lld', other='%1$@ has %2$lld'), ko=plural(other='%@ has things'))
        self.assertEqual(got, {'en': rule('lld', 2, one='%1$@ has %2$lld', other='%1$@ has %2$lld'), 'ko': rule('lld', 2, other='%1$@ has things')})
        self.assertEqual(self.rules('%lld of %lld', en=plural(other='of %2$lld'))['en'], rule('lld', 2, other='of %2$lld'))
        self.assertEqual(self.rules('%lld of %@', en=plural(other='%lld of %@'), ko=plural(other='of %@'))['ko'], rule('lld', other='of %@'))

    def test_the_forms_that_nobody_wrote_and_empty_ones_are_no_mistake(self):
        self.assertEqual(self.rules('%lld people', en=plural(one='%lld person'))['en'], rule('lld', one='%lld person'))
        self.assertEqual(self.rules('%lld people', en=plural(zero='', one='', other='%lld people'))['en'], rule('lld', zero='', one='', other='%lld people'))
        self.assertEqual(self.rules('%lld people', en=plural(one='%lld person', other='people'))['en'], rule('lld', one='%lld person', other='people'))

    def test_letters_widths_and_precisions(self):
        for form, kind in [*(('%' + one, one) for one in 'i u o x X D O U e E f F g G a A hd hhd ld qd jd zd zu td lf Lf llx'.split()),
                           ('%5lld', 'lld'), ('%02lld', 'lld'), ('%-5lld', 'lld'), ('%+lld', 'lld'), ('%.3lld', 'lld'), ('%5.1f', 'f'), ('%05.2f', 'f'), ('100% of %lld', 'lld')]:
            with self.subTest(form=form): self.assertEqual(self.rules(form + ' people', en=plural(other=form + ' people'))['en'], rule(kind, other=form + ' people'))

    def test_names_that_nobody_knows_are_written_as_they_are(self):
        self.assertEqual(self.rules('%lld people', en=plural(some='%lld some', other='%lld people'))['en'], rule('lld', some='%lld some', other='%lld people'))
        self.assertEqual(self.said('people', en=device(toaster=unit('toast'), other=unit('humans')))[0]['en'], ({'people': 'humans'}, {'people': {'NSStringDeviceSpecificRuleType': {'toaster': 'toast'}}}))
        self.assertEqual(self.said('people', en=device(other=unit('humans')))[0]['en'], ({'people': 'humans'}, {'people': {'NSStringDeviceSpecificRuleType': {}}}))
        self.assertEqual(self.said('people', en=device())[0]['en'], ({}, {}))

    def test_texts_for_a_width(self):
        self.assertEqual(self.rules('people', en={'variations': {'width': {'20': unit('people'), '40': unit('many people')}}})['en'], {'NSStringVariableWidthRuleType': {'20': 'people', '40': 'many people'}})

    def test_parts_that_are_no_number_and_none_at_all(self):
        self.assertEqual(self.rules('%@ people', en=parts('%#@people@ talk', people=(1, '@')))['en']['people']['NSStringFormatValueTypeKey'], '@')
        self.assertEqual(self.said('%lld people', en={**unit('%lld talk'), 'substitutions': {}})[0]['en'], ({'%lld people': '%lld talk'}, {}))

    def test_what_xcode_refuses(self):
        without = m['NO_NUMBER']
        for key, localizations, want in [
                ('%lld people', dict(ko=WITHOUT), [without + ' (ko: %lld people)']),
                ('%lld people', dict(en=unit('people'), ko=WITHOUT), [without + ' (ko: %lld people)']),
                ('%lld people', dict(en=plural(one='%lld person'), ko=plural(one='a person')), [without + ' (ko: %lld people)']),            # a plural without `other` is not asked
                ('%lld people', dict(en=device(iphone=unit('%lld iPhone people'), other=unit('people')), ko=WITHOUT), [without + ' (ko: %lld people)']),
                ('%lld of %.1f', dict(en=unit('%lld of %.1f'), ko=WITHOUT), [without + ' (ko: %lld of %.1f)']),
                *((form + ' people', dict(en=plural(other=form + ' people')), [without + ' (en: ' + form + ' people)']) for form in ('% lld', "%'lld", '%#x', '%*lld', '%.*f', '%c', '%s', '%p', '%C', '%S')),
                ('%lld people', dict(en=parts('%#@people@ talk', people=(1, 'lld')), ko=WITHOUT), [without + ' (ko: %lld people)']),
                ('people', dict(en=WITHOUT, ko=WITHOUT), [without + ' (en: people)', without + ' (ko: people)']),
                ('100%% %lld', dict(en=plural(other='100%% done')), [without + ' (en: 100%% %lld)']),
                ('%lld people', dict(en=plural(one='%arg person', other='%arg people')), [without + ' (en: %lld people)']),
                *(('%lld people', dict(en=plural(one=first + ' person', other=second + ' people')), [m['TWO_TYPES'] + ' (en: %lld people)']) for first, second in (('%d', '%lld'), ('%.1f', '%f'), ('%lld', '%5lld'))),
                ('%lld people', dict(en=device(iphone=WITHOUT, other=unit('humans'))), [without + ' (en: %lld people|==|device.iphone)']),
                ('%lld people', dict(en=device(iphone=NUMBER, other=NUMBER)), ['Fallback value cannot be further varied (en: %lld people|==|device.other)']),
                ('%lld people', dict(en={'variations': {'plural': {'one': unit('%lld person'), 'other': device(other=unit('%lld humans'))}}}),
                 ['Plural case cannot be further varied (en: %lld people|==|plural.other)']),
                ('%lld of %lld', dict(en=parts('%#@people@ and %#@things@', people=(1, 'lld'))), ["Referencing undefined substitution 'things' (en: %lld of %lld)"]),
                ('%lld people', dict(en={**unit('%#@people@ talk'), 'substitutions': {'people': {'argNum': 1, 'formatSpecifier': 'lld', 'variations': {'plural': {}}}}}),
                 ['No variations specified (en: %lld people|==|substitutions.people)'])]:
            with self.subTest(key=key, localizations=localizations): self.assertEqual(self.said(key, **localizations), want)

    def test_two_numbers_are_a_warning_and_the_first_counts(self):
        made, warned = self.said('%lld of %lld', en=plural(other='%lld of %lld'))
        self.assertEqual((made['en'][1]['%lld of %lld'], warned), (rule('lld', other='%lld of %lld'), [m['TWO_PLACES'].format('lld') + ' (en: %lld of %lld)']))
        made, warned = self.said('%lld of %lld', en=plural(one='of %2$lld', other='%1$lld people'))
        self.assertEqual((made['en'][1]['%lld of %lld'], len(warned)), (rule('lld', one='of %2$lld', other='%1$lld people'), 1))

    def test_a_plural_for_one_device(self):
        made, _ = self.said('%lld people', en=device(iphone=NUMBER, ipad=plural(other='%lld padders'), other=unit('%lld humans')))
        self.assertEqual(made['en'], ({'%lld people': '%lld humans'}, {'%lld people': {'NSStringDeviceSpecificRuleType': {'iphone': rule('lld', **SAID), 'ipad': rule('lld', other='%lld padders')}}}))

    def test_a_part_that_no_text_uses_is_a_warning(self):
        warning = m['UNUSED'].format('things') + ' (en: %lld of %lld|==|substitutions.things)'
        made, warned = self.said('%lld of %lld', en=parts('%#@people@ talk', people=(1, 'lld'), things=(2, 'lld')))
        self.assertEqual((sorted(made['en'][1]['%lld of %lld']), warned), (['NSStringLocalizedFormatKey', 'people'], [warning]))
        made, warned = self.said('%lld of %lld', en=parts('they talk', things=(2, 'lld')))
        self.assertEqual((made['en'], warned), (({}, {'%lld of %lld': 'they talk'}), [warning]))           # the plain text stands in the table of the plurals

    def test_every_mistake_is_told_with_its_file(self):
        with tempfile.TemporaryDirectory() as folder:
            files = [str(Path(folder, name + '.xcstrings')) for name in ('One', 'Two')]
            for file in files: Path(file).write_text(json.dumps({'sourceLanguage': 'en', 'strings': {'people': {'localizations': {'en': WITHOUT, 'ko': WITHOUT}}}}))
            said = io.StringIO()
            with contextlib.redirect_stderr(said): self.assertEqual(m['main'](['compile', '--output-directory', folder + '/out', *files]), 1)
            self.assertEqual(said.getvalue().splitlines(), [f"{file}: error: {m['NO_NUMBER']} ({language}: people)" for file in files for language in ('en', 'ko')])
            self.assertFalse(Path(folder, 'out').exists())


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
