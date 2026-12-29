"""lab 3 v192: iOS 27.2 LaunchServices registration (KeePassium -10661 on 24B8117).

1. The resource view keeps a relative link that dangles in the runtime itself (24B8117: System/Library/Frameworks/
   ServiceExtensions.framework -> ../PrivateFrameworks/ServiceExtensions.framework). With --view-ls-bundles the view
   materialises Frameworks, and the strict resolution of that entry raised FileNotFoundError, so no 27.2 launch could seed the
   LaunchServices store. The two install/after tests live with the view's own tests (runtime/ui-runtime-inputs) and run here.
2. The registration helper falls back to -registerContainerizedApplicationWithInfoDictionaries:... (an array of installer
   dictionaries) when the legacy -registerApplicationDictionary: refuses, as it always does on 24B8117.
Run: python3 -m unittest canon/stack/tools/tests/test_ios27_ls_registration.py"""

import importlib.util
import re
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[4]
RUNTIME = REPO / "runtime"
if not (
    RUNTIME / "ui-runtime-inputs/resource_view.py"
).is_file():  # a lab stack tree: the kit layout
    RUNTIME = REPO / "frostline/runtime"
spec = importlib.util.spec_from_file_location(
    "test_resource_view_ios27", RUNTIME / "ui-runtime-inputs/test_resource_view.py"
)
assert spec is not None and spec.loader is not None
TRV = importlib.util.module_from_spec(spec)
spec.loader.exec_module(TRV)
VIEW_TESTS = (
    "test_runtime_dangling_link_is_kept_as_the_runtime_has_it",
    "test_after_detects_a_changed_runtime_dangling_link",
)


def load_tests(
    loader: unittest.TestLoader, standard_tests: unittest.TestSuite, pattern: str | None
) -> unittest.TestSuite:
    suite = unittest.TestSuite(TRV.ResourceViewTests(name) for name in VIEW_TESTS)
    suite.addTests(loader.loadTestsFromTestCase(RegistrationFallback))
    return suite


class RegistrationFallback(unittest.TestCase):
    def setUp(self) -> None:
        self.src = (RUNTIME / "linux-ls-register/ls_register.m").read_text()

    def test_modern_entry_point_follows_a_refused_legacy_call(self) -> None:
        legacy = self.src.index("ok = [ws registerApplicationDictionary:d];")
        modern = self.src.index(
            "registerContainerizedApplicationWithInfoDictionaries:operationUUID:requestContext:saveObserver:registrationError:"
        )
        self.assertLess(legacy, modern)
        self.assertRegex(
            self.src[modern : modern + 600],
            r"if \(!ok && \[ws respondsToSelector:modern\]\)",
        )

    def test_modern_call_takes_an_array_of_installer_dictionaries(self) -> None:
        call = re.search(
            r"objc_msgSend\)\(ws, modern, (.+?), \[NSUUID UUID\], nil, nil, &me\)",
            self.src,
        )
        assert call is not None
        self.assertEqual(call.group(1), "installs")

    def test_modern_call_gets_the_app_first_and_a_record_for_each_extension(
        self,
    ) -> None:
        """iOS 27 reads no nested list: without a record of its own an extension is not known, and never starts"""
        block = self.src[
            self.src.index("NSMutableArray *installs") : self.src.index("id promise = ")
        ]
        self.assertTrue(
            block.startswith(
                "NSMutableArray *installs = [NSMutableArray arrayWithObject:d];"
            )
        )
        self.assertRegex(
            block,
            r"for \(NSString \*xid in plugins\) \{\s*NSMutableDictionary \*x = \[plugins\[xid\] mutableCopy\];\s*"
            r'x\[@"ApplicationType"\] = @"PluginKitPlugin";\s*\[installs addObject:x\];',
        )

    def test_the_legacy_call_gets_what_it_always_got(self) -> None:
        """iOS 26 registers with the first call: the app's dictionary with the nested list, no array"""
        self.assertIn('if (plugins.count) d[@"_LSBundlePlugins"] = plugins;', self.src)
        self.assertLess(
            self.src.index("ok = [ws registerApplicationDictionary:d];"),
            self.src.index("NSMutableArray *installs"),
        )


if __name__ == "__main__":
    unittest.main()
