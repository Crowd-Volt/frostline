"""A record launch (variant token pbrec) cannot choose the toolchain or where its record goes.

pbrec only switches recording on: the record folder is the account's fixed FL_TMP/frostline-prebuilt-record (no environment
override), and a record launch drops --prebuilt-store, so run.py compiles with the compiler lane it resolves from root's
/etc/frostline/native-build (native_root need=True), never from a path the caller gives."""
import re
import unittest
from pathlib import Path

LAUNCH = Path(__file__).resolve().parents[1] / 'launch.py'


class RecordLaunchFlags(unittest.TestCase):
    def setUp(self) -> None:
        self.text = LAUNCH.read_text()

    def test_pbrec_is_an_allowlisted_token_that_only_turns_recording_on(self) -> None:
        allow = self.text[:self.text.index("'pbrec'") + 8]
        self.assertIn("'pbrec'", allow)
        record = [line for line in self.text.splitlines() if "'--prebuilt-record'" in line and 'flags +=' in line]
        self.assertEqual(record, ["    flags += ['--prebuilt-record', str(FL_TMP / 'frostline-prebuilt-record'),"])

    def test_no_environment_names_the_record_folder(self) -> None:
        self.assertNotIn('FROSTLINE_PREBUILT_RECORD', self.text)
        self.assertNotRegex(self.text, r"environ[^\n]*prebuilt")

    def test_a_record_launch_drops_the_prebuilt_store(self) -> None:
        store = [line.strip() for line in self.text.splitlines() if "'--prebuilt-store'" in line]
        self.assertEqual(len(store), 1, store)
        self.assertRegex(store[0], re.escape("([] if '--prebuilt-record' in flags else ['--prebuilt-store', str(FL_HOME / 'prebuilt')])"))


if __name__ == '__main__':
    unittest.main()
