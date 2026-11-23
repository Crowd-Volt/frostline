"""lab 3 v191: --host-system-cf links the guest /System/Library/Frameworks/CoreFoundation.framework (the path CF's
__copyAppleLocalizations opens with CFBundleCreate) to the runtime's own bundle through the HOST path of the resource view,
/Volumes/SystemRoot/<prefix>/runtime-resources/..., as SIMULATOR_ROOT does. The view's links are relative to its host location
and climb out of the prefix, so a target under the prefix root (/runtime-resources/...) does not resolve once the view links
the whole Frameworks directory (iOS 27.2): CFBundleCreate returned NULL and CF crashed in CFBundleGetInfoDictionary(NULL)."""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]
RUN_PY = (ROOT / 'runtime/demoapp-launch/run.py').read_text()


def block():
    m = re.search(r"        if args\.host_system_cf:  # lab 3 0180\n(.*?)\n        # The simulator service", RUN_PY, re.S)
    assert m, 'run.py has no host_system_cf block'
    return m.group(1)


class HostSystemCF(unittest.TestCase):
    def test_target_is_the_view_through_the_host_path(self):
        b = block()
        self.assertIn("cf_target = '/Volumes/SystemRoot' + str(Path(prefix).resolve() / "
                      "'runtime-resources/System/Library/Frameworks/CoreFoundation.framework')", b)
        self.assertNotIn("cf_target = '/runtime-resources/", b)   # the prefix-root path does not resolve through a linked Frameworks
        self.assertIn('os.symlink(cf_target, cf_link)', b)
        self.assertIn("'target': cf_target", b)   # the record says where it points

    def test_view_root_is_the_prefix_runtime_resources(self):
        # the link assumes the view sits at <prefix>/runtime-resources (record['resource_view']['view_root'], SIMULATOR_ROOT)
        self.assertIn("env['SIMULATOR_ROOT'] = env['IPHONE_SIMULATOR_ROOT'] = '/Volumes/SystemRoot' + record['resource_view']['view_root']",
                      RUN_PY)
        self.assertIn("Path(prefix) / 'runtime-resources'", RUN_PY)


if __name__ == '__main__':
    unittest.main()
