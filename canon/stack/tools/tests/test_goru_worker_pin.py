import hashlib
import os
from pathlib import Path
import tempfile
import unittest

import frostline_run as run


class GoruWorkerPin(unittest.TestCase):
    def test_replacement_is_refused_and_verified_descriptor_stays_pinned(self):
        with tempfile.TemporaryDirectory() as folder:
            binary = Path(folder) / 'frostline-goru'
            trusted = b'trusted worker'
            binary.write_bytes(trusted)
            binary.chmod(0o755)
            binary.with_suffix('.sha256').write_text(hashlib.sha256(trusted).hexdigest())
            with run._verified_goru(binary) as fd:
                replacement = binary.with_name('replacement')
                replacement.write_bytes(b'replacement')
                replacement.chmod(0o755)
                replacement.replace(binary)
                self.assertEqual(os.pread(fd, len(trusted), 0), trusted)
            with self.assertRaisesRegex(OSError, 'digest does not match'):
                with run._verified_goru(binary):
                    self.fail('opened a substituted worker')
