"""DisplayHost's side of the messages a later runtime build renamed or renumbered (24B8117, 24C64), and proof that the default
runtime's side is what it was: every old method, type string and number is still there and is still tried first."""
import ctypes
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

RUNTIME = Path(__file__).resolve().parents[4] / 'runtime'
DISPLAY = (RUNTIME / 'arm-display/display.c').read_text()
ARBITER = (RUNTIME / 'arm-display/keyboard_arbiter.m').read_text()
OBSERVER = (RUNTIME / 'arm-hid-delivery/hid_observer.m').read_text()
DELIVERY = (RUNTIME / 'arm-hid-delivery/hid_delivery.m').read_text()
COMPLEX = 0x80000000   # MACH_MSGH_BITS_COMPLEX


def section(text, start, end):
    i = text.index(start)
    return text[i:text.index(end, i)]


@unittest.skipUnless(shutil.which('cc'), 'no C compiler')
class ScreenInfoRequest(unittest.TestCase):
    """the screen-info request is a bare 24-byte header; its number moved by one"""

    @classmethod
    def setUpClass(cls):
        body = section(DISPLAY, 'static int fl_screen_info_request(', '\n}\n') + '\n}\n'
        cls.dir = tempfile.TemporaryDirectory()
        src, lib = Path(cls.dir.name) / 'q.c', Path(cls.dir.name) / 'q.so'
        src.write_text('#include <stdint.h>\n#define MACH_MSGH_BITS_COMPLEX 0x80000000u\n%s'
                       'int ask(int32_t i,uint32_t s,uint32_t b){return fl_screen_info_request(i,s,b);}\n' % body)
        subprocess.run(['cc', '-shared', '-fPIC', '-Wall', '-Werror', '-o', lib, src], check=True)
        cls.ask = ctypes.CDLL(str(lib)).ask
        cls.ask.argtypes = (ctypes.c_int32, ctypes.c_uint32, ctypes.c_uint32)

    @classmethod
    def tearDownClass(cls):
        cls.dir.cleanup()

    def test_both_numbers_are_the_request(self):
        self.assertEqual((self.ask(6001012, 24, 0x1513), self.ask(6001013, 24, 0x1513)), (1, 1))

    def test_a_neighbour_with_an_argument_is_refused(self):
        self.assertEqual(self.ask(6001013, 36, 0x13), 0)    # the default runtime's SetCloneRotationDisabled: 36 bytes
        self.assertEqual(self.ask(6001012, 40, 0x1513), 0)  # the later builds' SetFlipBookSuppressed: it carries a string
        for number in (6001011, 6001014, 6001112, 0):
            self.assertEqual(self.ask(number, 24, 0x1513), 0, number)

    def test_a_complex_message_is_refused(self):
        self.assertEqual([self.ask(n, 24, COMPLEX | 0x1513) for n in (6001012, 6001013)], [0, 0])

    def test_the_receive_loop_uses_it(self):
        self.assertIn('int known=fl_screen_info_request(request.h.msgh_id,request.h.msgh_size,request.h.msgh_bits);', DISPLAY)


class HidObserverShapes(unittest.TestCase):
    OLD = (('serverSels', 'setObservesDeferringResolutions:', 'setObservesDeferringChainIdentities:'),
           ('serverTypes', '@24@0:8@16', 'v24@0:8@16'),
           ('clientSels', 'didUpdateDeferringObservations:', 'didUpdateDeferringChains:'),
           ('clientTypes', 'Vv24@0:8@16', 'Vv24@0:8@16'))
    NEW = (('changesServerSels', 'setObservesDeferringChanges:', 'setReachabilityObservationTargets:'),
           ('changesServerTypes', '@24@0:8@16', 'v24@0:8@16'),
           ('changesClientSels', 'didUpdateDeferringChains:withReply:', 'reachableObservedTargetsDidChange:forTargets:'),
           ('changesClientTypes', 'Vv32@0:8@16@?24', 'Vv32@0:8@16@24'))

    def test_the_two_shapes_are_these(self):
        for name, a, b in self.OLD + self.NEW:
            self.assertIn('const char *%s[]={"%s","%s"};' % (name, a, b), OBSERVER)

    def test_a_mix_of_the_two_shapes_is_refused(self):
        self.assertIn('if(!(exactProtocol(server,serverSels,serverTypes) && exactProtocol(client,clientSels,clientTypes)) &&\n'
                      '       !(exactProtocol(server,changesServerSels,changesServerTypes) && '
                      'exactProtocol(client,changesClientSels,changesClientTypes)))return EPROTO;', OBSERVER)

    def test_the_renamed_subscription_is_checked_as_the_old_one(self):
        body = section(OBSERVER, '- (NSArray *)setObservesDeferringChanges:(NSNumber *)observes {', '\n}\n')
        self.assertIn('NSSet *snapshot=[self setObservesDeferringResolutions:observes];', body)
        self.assertIn('return snapshot?@[]:nil;', body)      # never an answer where the old form gives none
        self.assertIn("else if([result count])e=ENOTSUP;", OBSERVER)   # so an empty array leaves nothing out


class HidDeliveryShapes(unittest.TestCase):
    def test_six_methods_or_exactly_the_seven_that_were_read(self):
        self.assertIn('if(count!=6 && !(count==7 && match.types && !strcmp(match.types,"B32@0:8@16@24")))return EPROTO;', DELIVERY)
        self.assertEqual(len(re.findall(r'^- \(BOOL\)authenticationMessage:.*\{$', DELIVERY, re.M)), 1)

    def test_no_authentication_message_ever_matches(self):
        body = section(DELIVERY, '- (BOOL)authenticationMessage:(id)message matchesDeferringNamespacePredicate:(id)predicate {', '\n}\n')
        self.assertEqual(re.findall(r'return (\w+);', body), ['NO'])
        # in every build of this file, not only the tolerant one
        self.assertLess(DELIVERY.index(body), DELIVERY.index('/* lab 3 0177: diagnostic description queries'))


class KeyboardArbiter(unittest.TestCase):
    def test_every_call_of_every_build_is_listed(self):
        listed = section(ARBITER, '@protocol FLKeyboardArbitration', '@end')
        for selector in ('pointIsWithinKeyboardContent:', 'setAllVisibleFrames:', 'requestDismissalOfFocusedKeyboard'):
            self.assertIn(selector, listed)
        self.assertEqual(listed.count('\n- ('), 23 + 1)
        self.assertIn('- (void)requestDismissalOfFocusedKeyboard { FL_LOG(nil); }', ARBITER)


if __name__ == '__main__':
    unittest.main()
