"""iOS's libnotify in DisplayHost (runtime/arm-display/launcher.c linux_display_notify_client). DisplayHost is up before the phone's notifyd, and the
library looks its server up once for a process: the first question came too early and every later call failed with status 9 (MEASURED iOS 26.5), so
no "applications changed" was ever heard. The library is off until the first use. Host-only.
Run: python3 -m unittest canon/stack/runner/tests/test_notify_client.py"""
import unittest
from pathlib import Path

RUNTIME = Path(__file__).resolve().parents[4] / 'runtime'
USES = (('arm-display/springboard_services_server.h', 'notify_register_dispatch('),
        ('arm-frontboard-provider/host_scene.m', 'notify_register_check('))


class TheNotificationClient(unittest.TestCase):
    def test_it_is_off_before_anything_can_ask(self):
        text = (RUNTIME / 'arm-display/launcher.c').read_text()
        main = text[text.index('int main(int argc,char **argv) {'):]
        self.assertEqual(main.splitlines()[1].strip(), 'linux_display_notify_client(0);')

    def test_each_use_switches_it_on_first(self):
        for path, call in USES:
            text = (RUNTIME / path).read_text()
            with self.subTest(path):
                self.assertEqual(text.count(call), 1)
                self.assertIn('linux_display_notify_client(1);', text[text.index(call) - 400:text.index(call)])


if __name__ == '__main__':
    unittest.main()
