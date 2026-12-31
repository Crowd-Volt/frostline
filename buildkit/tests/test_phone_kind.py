"""Which iPhone and which iOS flb starts: --device-type and --runtime. The phone is the stand-in of test_flb.py."""
import json
import sys
from argparse import Namespace

import test_flb
from support import Case, load, unittest

flb = load('flb')


class Kind(Case):
    def setUp(self):
        super().setUp()
        self.phone = self.stand_in(self.dir / 'bin/frostline', test_flb.Phone.DOES % str(self.dir / 'state.json'))
        environment = unittest.mock.patch.dict('os.environ', {'FROSTLINE': str(self.phone), 'FLB_CACHE': str(self.dir)})
        environment.start()
        self.addCleanup(environment.stop)

    def did(self):
        return [words[2] for words in self.said(self.phone) if words[2] != 'app']

    def test_a_phone_of_the_kind_that_was_asked_for(self):
        duo = ['--device-type', 'iphone-duo', '--runtime', '27.2-duo']
        self.addCleanup(flb.KIND.clear)
        flb.show('/a.app', 'a-1', 'flb')
        flb.KIND[:] = duo
        self.assertEqual(flb.show('/a.app', 'a-1', 'flb'), 'started')       # another phone is there: it cannot become this one
        self.assertEqual(flb.show('/a.app', 'a-1', 'flb'), 'updated')
        flb.KIND.clear()
        self.assertEqual(flb.show('/a.app', 'a-1', 'flb'), 'updated')       # who says nothing goes on with the phone that is there
        self.assertEqual(self.did(), ['status', 'up', 'status', 'down', 'up', 'status', 'relaunch', 'status', 'relaunch'])
        self.assertEqual([words[7:-1] for words in self.said(self.phone) if words[2] == 'up'], [[], duo])

    def test_an_app_that_starts_anew_does_so_on_the_kind_of_phone_that_is_there(self):
        duo = ['--device-type', 'iphone-duo', '--runtime', '27.2-duo']
        self.addCleanup(flb.KIND.clear)
        flb.KIND[:] = duo
        flb.show('/a.app', 'a-1', 'flb', ['--one=1'])
        flb.KIND.clear()
        flb.show('/a.app', 'a-1', 'flb', ['--one=1'])
        flb.show('/a.app', 'a-1', 'flb')
        self.assertEqual(self.did(), ['status', 'up', 'status', 'down', 'up', 'status', 'down', 'up'])
        self.assertEqual([words[7:11] for words in self.said(self.phone) if words[2] == 'up'], [duo] * 3)

    def test_the_words_for_the_kind_of_phone(self):
        self.addCleanup(flb.KIND.clear)
        seen = []
        for words in (['run', '.', '--device-type', 'iphone-duo', '--runtime', '27.2-duo'], ['test', '--runtime', '27.2'], ['run'], ['build']):
            with unittest.mock.patch.object(sys, 'argv', ['flb', *words]):
                parser = flb.the_words()
            options = parser.parse_args(words)
            options.call = lambda _: seen.append([*flb.KIND])
            with unittest.mock.patch.object(flb, 'the_words', lambda: Namespace(parse_args=lambda options=options: options)):
                flb.main()
        self.assertEqual(seen, [['--device-type', 'iphone-duo', '--runtime', '27.2-duo'], ['--runtime', '27.2'], [], []])

    def test_with_metro_the_phone_goes_on_as_it_is_too(self):
        self.addCleanup(flb.KIND.clear)
        app = self.file('My.app/My', 'one').parent
        flb.KIND[:] = ['--device-type', 'iphone-duo']
        flb.show_with_metro(app, 'a-1', 'flb', 8081)
        up = [words[2:] for words in self.said(self.phone) if words[2:4] == ['rn', 'up']]
        self.assertEqual(up, [['rn', 'up', 'a-1', '--port', '8081', '--up-option=--device-type=iphone-duo', '--json']])

    def test_half_of_the_words_is_the_phone_that_is_there(self):
        air = ['--device-type', 'iphone-air', '--runtime', '27.2']
        self.addCleanup(flb.KIND.clear)
        flb.KIND[:] = air
        flb.show('/a.app', 'a-1', 'flb')
        for half in (air[:2], air[2:]):
            flb.KIND[:] = half
            self.assertEqual(flb.show('/a.app', 'a-1', 'flb'), 'updated', half)
        flb.KIND[:] = ['--device-type', 'iphone-17']                        # another phone: what is not said is Frostline's own choice, as at the first start
        self.assertEqual(flb.show('/a.app', 'a-1', 'flb'), 'started')
        self.assertEqual([words[7:-1] for words in self.said(self.phone) if words[2] == 'up'], [air, flb.KIND])

    def test_dev_is_still_short_for_device(self):
        for words in (['run', '.'], ['test'], ['dev']):
            with unittest.mock.patch.object(sys, 'argv', ['flb', *words]):
                parser = flb.the_words()
            for short in ('--d', '--de', '--dev', '--devi', '--devic', '--device'):
                options = parser.parse_args([*words, short, 'a-phone', '--device-type', 'iphone-air'])
                self.assertEqual((options.device, options.device_type), ('a-phone', 'iphone-air'), short)
            self.assertNotEqual(parser.parse_args(words).device, None)
            self.assertNotIn('--devi ', parser.format_help())
