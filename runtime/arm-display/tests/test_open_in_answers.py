"""Which apps this one may take data from: the one question of profiled's service that the display host answers (runningboard_stub.m
FrostlineOpenInAnswers). Without an answer an app got nothing from its own extension. The service runs on a phone only, so these read
the source: the message by its exact name (NSXPC finds it by name and type), nothing else, and a place in the registry."""
import re
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]
STUB = (HERE / 'runningboard_stub.m').read_text()
DISPLAY = (HERE / 'display.c').read_text()
WIRE = (HERE / 'bootstrap_wire.h').read_text()


def selectors(declaration):
    return [''.join(re.findall(r'(\w+:)\(', line)) for line in declaration.splitlines() if line.startswith('- (')]


class OpenInAnswersTest(unittest.TestCase):
    def test_exactly_this_question_is_in_the_protocol(self):
        # the name as ManagedConfiguration sends it; any other message must fail at once, as it does without the service
        protocol = STUB[STUB.index('@protocol FrostlineOpenInAnswers\n'):]
        self.assertEqual(selectors(protocol[:protocol.index('@end')]), [
            'allowedImportFromAppBundleIDs:importingAppBundleID:importingIsManaged:completion:'])

    def test_a_device_without_a_management_profile_allows_all_that_was_asked_about(self):
        body = STUB[STUB.index('@implementation FrostlineOpenIn\n'):]
        body = body[:body.index('\n@end')]
        self.assertEqual(body.count('if (reply) reply(ids, nil);'), 1)
        self.assertEqual(body.count('reply('), 1)
        self.assertIn('interfaceWithProtocol:@protocol(FrostlineOpenInAnswers)]', body)

    def test_the_service_has_its_name_and_the_registry_has_room_for_all(self):
        self.assertIn('cv_open_in_service_start(uis_copy_listener_port,&oi):-1;', DISPLAY)
        self.assertIn('bootstrap_registry_add("com.apple.managedconfiguration.profiled.public",oi)', DISPLAY)
        names = set(re.findall(r'bootstrap_registry_add\("([^"]+)"', DISPLAY))
        self.assertLessEqual(len(names), int(re.search(r'#define BOOTSTRAP_REGISTRY_MAX (\d+)', WIRE)[1]))


if __name__ == '__main__':
    unittest.main()
