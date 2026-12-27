"""swb/build.py: what it gives to swift-build, and what it does when that stops. The engine, the compiler and the project reader are stand-ins."""
import json
import os
import stat
import unittest.mock

import support

MAKES = '''
import os
out = sys.argv[sys.argv.index('-o') + 1] if '-o' in sys.argv else sys.argv[-1] if '-output' in sys.argv else sys.argv[2] if 'rcs' in sys.argv else None
print('/kit/clang/21') if '-print-resource-dir' in sys.argv else open(out, 'w').close()
'''


class Building(support.Case):
    def setUp(self):
        super().setUp()
        self.tools = self.kit()
        for name in ('swift/usr/bin/clang', 'swift/usr/bin/llvm-ar', 'swb/bin/lipo'):
            self.stand_in(self.tools / name, MAKES)
        self.stand_in(self.tools / 'swb/project.py')
        self.engine = self.stand_in(self.tools / 'bin/swbuild', 'import os; json.dump(dict(os.environ), open(%r, "w"))' % str(self.dir / 'environment'))
        given = {'SDK': str(self.tools / 'sdk/default/SDK'), 'SDK_VERSION': '27.3', 'IOSSIM_RT': '/kit/rt.a'}
        patch = unittest.mock.patch.dict(os.environ, given)
        patch.start()
        self.addCleanup(patch.stop)
        self.build = support.load(self.tools / 'swb/build.py')

    def one(self):
        return self.build.Build(str(self.dir / 'App.xcodeproj'), 'App', str(self.dir / 'work'), 'Debug')

    def settings(self):
        path = self.one().settings()
        return path, dict(line.split(' = ', 1) for line in path.read_text().splitlines())

    def test_the_settings(self):
        path, given = self.settings()
        swift, c, cxx = (given['OTHER_%sFLAGS[sdk=iphonesimulator*]' % one] for one in ('SWIFT_', 'C', 'CPLUSPLUS'))
        self.assertIn('-Xcc -fno-define-target-os-macros', swift, 'Swift would not see TARGET_OS_SIMULATOR')
        for flags in swift, c:
            self.assertIn('-idirafter "%s"' % (self.dir / 'work/case-names') if flags is c else '-Xcc -idirafter -Xcc "%s"' % (self.dir / 'work/case-names'), flags)
        for flags in c, cxx:                                    # C++ reads the first only as long as no project sets the second
            self.assertTrue(flags.startswith('$(inherited) ') and flags.endswith('$(FL_BEFORE_15_$(IPHONEOS_DEPLOYMENT_TARGET:base:base))'), flags)
        self.assertEqual([given.get('FL_BEFORE_15_%d' % major) for major in (12, 14, 15)], ['-Wno-error=#warnings'] * 2 + [None])
        self.assertEqual((given['SWIFT_ENABLE_EXPLICIT_MODULES'], given['DISABLE_TASK_SANDBOXING']), ('NO', 'YES'))
        self.assertTrue(all(value.startswith('$(inherited)') for name, value in given.items() if name.startswith('OTHER_')), 'the project loses its own flags')
        (self.tools / 'sdks.txt').write_text('27.3=2730:24X1\n')
        other, given = self.settings()
        self.assertNotEqual(path, other, 'swift-build reads a file of one name once')
        self.assertEqual((given['XCODE_VERSION_ACTUAL'], given['XCODE_PRODUCT_BUILD_VERSION']), ('2730', '24X1'))

    def test_what_a_session_sets_does_not_reach_the_engine(self):
        with unittest.mock.patch.dict(os.environ, {'SSH_CONNECTION': 'a', 'CLAUDE_CODE_SESSION_ID': 'b', 'INVOCATION_ID': 'c', 'MY_TOKEN': 'd'}):
            self.assertEqual(self.one().run(), 0)
        seen = json.loads((self.dir / 'environment').read_text())
        self.assertEqual([seen.get(name) for name in ('SSH_CONNECTION', 'CLAUDE_CODE_SESSION_ID', 'INVOCATION_ID', 'MY_TOKEN', 'SPM_CUDA')], [None, None, None, 'd', '0'])
        plans = self.dir / 'work/dd/Build/Intermediates.noindex/XCBuildData'
        self.assertEqual(stat.S_IMODE(plans.stat().st_mode), 0o700, 'the plans hold MY_TOKEN')

    def test_an_engine_that_crashed_is_started_once_more_with_a_new_plan(self):
        plan = 'work/dd/Build/Intermediates.noindex/XCBuildData/plan'
        for does, code in (('import os; os.kill(os.getpid(), 11)', 139), ('print("build system has crashed"); sys.exit(1)', 1)):
            self.file(plan)
            self.stand_in(self.engine, does)
            (self.dir / 'bin').mkdir(exist_ok=True)
            self.assertEqual(self.one().run(), code)
            self.assertEqual(len(self.said(self.engine)), 2)
            self.assertFalse((self.dir / plan).exists())
            os.unlink(str(self.engine) + '.said')
        self.stand_in(self.engine, 'print(\'{"kind":"error"}\'); sys.exit(1)')
        self.assertEqual(self.one().run(), 1)
        self.assertEqual(len(self.said(self.engine)), 1, 'an error in the code is no crash')

    def test_a_circle_of_targets_is_no_success(self):
        self.stand_in(self.engine, 'print("Cycle in dependencies between targets \'A\' and \'B\'")')
        self.assertEqual(self.one().run(), 1)

    def test_another_kit_compiles_everything_again(self):
        made = self.file('work/dd/Build/Products/old')
        self.assertEqual(self.one().run(), 0)
        self.assertTrue(made.exists())
        (self.tools / 'VERSION').write_text('another kit')
        self.assertEqual(self.one().run(), 0)
        self.assertFalse(made.exists())


if __name__ == '__main__':
    support.unittest.main()
