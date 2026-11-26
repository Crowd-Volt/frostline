"""cv-ci r5: which hosted jobs the device host keeps across app generations. A cleared relaunch (Maestro clearState /
clearKeychain, `relaunch --clear-state`) moves the app home away and seeds a new one while the device host stays up. A job
that holds state in that home open must be a generation job, or the next generation still sees the old state. MEASURED
(4.38, 2026-11-26): with securityd in the device host, an app signed in before the cleared relaunch was still signed in
after it (3 of 3 fixed runs came up signed out)."""

import importlib.util
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[4]
spec = importlib.util.spec_from_file_location('provider_runner_device_jobs', ROOT / 'runtime/demoapp-launch/run.py')
runner = importlib.util.module_from_spec(spec)
spec.loader.exec_module(runner)


class DeviceHostJobs(unittest.TestCase):
    def test_the_keychain_daemon_is_a_generation_job(self):
        tags = runner.DEVICE_HOST_TAGS.split(',')
        self.assertNotIn('securityd', tags)   # its keychain database lives in the app home a cleared relaunch replaces
        self.assertIn('lsd', tags)            # what the device host is for: LaunchServices stays up across relaunches


if __name__ == '__main__':
    unittest.main()
