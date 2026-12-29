"""The whole plan of an installed launch: every argument and variable the runner gets. The default runtime's is held by a file.

launch.py's own main() runs on a fake kit (no Apple bytes) as `frostline up` runs it: it binds the kit to the machine record, builds
the runner's flags and writes the launch plan. What it wrote is compared with fixtures/launch-plan-26.5.json, which was recorded
from launch.py as it was before a second runtime could be started. A change made for another runtime moves nothing here.

A runtime that brings its own library cache (iOS 27.2 does) differs from it by the rows named below and by nothing else.
A change that is meant for the default runtime: read the difference this test prints, then
  python3 canon/stack/runner/tests/test_launch_plan.py --record"""
import hashlib
import json
import os
import re
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

STACK = Path(__file__).resolve().parents[2]
REPO = STACK.parents[1]
sys.path.insert(0, str(STACK / 'runtimes/tests'))
import fake_runtime as F   # noqa: E402

GOLDEN = Path(__file__).resolve().parent / 'fixtures/launch-plan-26.5.json'
UNIT = 'ios-linux-app-h85-I-20261203T061636Z-f1b97d'
DEFAULT = 'ios-26.5-23F77-arm64'
DERIVED = ('runtime', 'runtime-transfer', 'font', 'coreglyphs', 'extra-fonts', 'icu', 'textinputui', 'additions', 'additions-glass', 'additions-car',
           'additions-xct')
# what `frostline up` and `frostline test` ask for: a plain launch, a device with an app's saved data, the switches that choose files
CASES = {'plain': '', 'device': 'device+services+webkit', 'no-cache': 'nodyldcache+nolc', 'dark-scale-1': 'uisdark+screenscale.1+lang.de',
         'ui-test': ''}   # `frostline test` of a UI test: the staged app is Xcode's runner, the app under test lies beside it

# runs in a process of its own: launch.py reads FROSTLINE_HOME and _STATE when it is imported
CHILD = '''
import importlib.util, os, subprocess, sys, types
from pathlib import Path
spec = importlib.util.spec_from_file_location('launch', sys.argv[1])
launch = importlib.util.module_from_spec(spec)
spec.loader.exec_module(launch)
def run(cmd, **kw):   # nothing is started: the unit, its reset and its status answer "done", and no file is read ahead
    return subprocess.CompletedProcess(cmd, 0, '', '')
launch.subprocess = types.SimpleNamespace(**{**vars(subprocess), 'run': run, 'Popen': lambda *a, **k: None})
launch._wait_child = lambda *a, **k: 0
import frostline_launch   # the namespace service of the machine this runs on is never asked: a launch asks it for its mounts only
frostline_launch.mount_request = lambda argv, uid=None: (0, '')
frostline_launch.proto.call = lambda *a, **k: sys.exit('this test asked the namespace service: %r' % (a,))
import frostline_runtimes
if os.environ.get('CATALOG'):   # a kit that has a second runtime
    frostline_runtimes.DESCRIPTORS = Path(os.environ['CATALOG'])
sys.argv = ['launch.py'] + sys.argv[2:]
launch.main()
'''


def sha(data):
    return hashlib.sha256(data).hexdigest()


def put(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    data = data if isinstance(data, bytes) else (data if isinstance(data, str) else json.dumps(data)).encode()
    path.write_bytes(data)
    return sha(data)


class FakeKit:
    """An unpacked kit, a machine set up for it, and one staged app."""

    def __init__(self, root):
        self.root, self.home, self.state = root, root / 'kit', root / 'state'
        self.state.mkdir(mode=0o700)
        layer = self.state / 'cache/runtimes' / DEFAULT
        (layer.with_name(DEFAULT + '.tools')).mkdir(parents=True)
        base = {'path': str(layer), 'inventory_sha256': 'e' * 64, 'receipt_sha256': put(layer / 'receipt.json', {'layer': DEFAULT})}
        derived = {}
        for name in DERIVED:
            d = self.state / 'derived' / name
            derived[name] = {'path': str(d), 'receipt_sha256': put(d / 'receipt.json', {'tree': name, 'manifest_sha256': 'a' * 64})}
        put(self.state / 'machine.json', {'kit_recipe_sha256': '6' * 64, 'kit_version': '9.9.9', 'runtime_base': base, 'derived': derived})

        run_py = (REPO / 'runtime/app-runner/run.py').read_bytes()
        put(self.home / 'frostline/PROVIDER-HEAD', 'f' * 40 + '\n')
        put(self.home / 'frostline/runtime/ui-runtime-inputs/resource_view.py', 'LS_VIEW_RULES = "rules"\n')
        put(self.home / 'core/core.template.json', {'build': {'artifacts': {}}})
        put(self.home / 'core/fastloop-build-receipt.template.json', {})
        for d in ('stack/tools', 'stack/devices'):
            (self.home / d).parent.mkdir(parents=True, exist_ok=True)
            (self.home / d).symlink_to(REPO / 'canon' / d)
        runner = self.home / 'stack/runner/run.py'
        entry = {'path': '${HOME}/stack/runner/run.py', 'sha256': put(runner, '# entry\n'),
                 'implementation_sha256': put(self.home / 'frostline/runtime/app-runner/run.py', run_py)}
        serve = self.home / 'frostline/runtime/arm-dnssd/serve.py'
        recipe = {'kind': 'frostline-canon3-recipe', 'version': '9.9.9', 'kit': {'recipe_content_sha256': '6' * 64}, 'core': {},
                  'runner': entry, 'xct_runner': entry, 'rnskia_include': {'path': '${HOME}/stack/rnskia/cpp/skia'},
                  'dns_sd_serve': {'path': '${HOME}/frostline/runtime/arm-dnssd/serve.py', 'sha256': put(serve, '# serve\n')},
                  'runtime_base': {'inventory_sha256': 'e' * 64, 'runtime_version': '26.5', 'runtime_build': '23F77'}}
        for key, name in (('additions', 'additions'), ('additions_glass', 'additions-glass'), ('additions_car', 'additions-car'),
                          ('additions_xct', 'additions-xct')):
            recipe[key] = {'receipt_sha256': derived[name]['receipt_sha256']}
        self.recipe_sha = put(self.home / 'stack/core.json', recipe)
        app = self.state / 'frostline-apps/dev.frostline.Plan-1'
        put(app / 'expanded/Plan.app/Info.plist', b'<?xml version="1.0"?><plist version="1.0"><dict><key>CFBundleExecutable</key><string>Plan'
            b'</string><key>CFBundleIdentifier</key><string>dev.frostline.Plan</string></dict></plist>')
        put(app / 'expanded/Plan.app/Plan', b'\xcf\xfa\xed\xfe' + bytes(28))
        self.app, self.app_sha = app, put(app / 'receipt.json', {'app_name': 'Plan.app', 'bundle_id': 'dev.frostline.Plan', 'kind': 'app'})

    def ui_test(self):
        """The run config that `frostline test` writes for a UI test (frostline_test.prepare): the staged app runs it on Target.app."""
        target = self.app / 'target/Target.app'
        put(target / 'Info.plist', b'<?xml version="1.0"?><plist version="1.0"><dict><key>CFBundleExecutable</key><string>Target'
            b'</string><key>CFBundleIdentifier</key><string>dev.frostline.Target</string></dict></plist>')
        put(target / 'Target', b'\xcf\xfa\xed\xfe' + bytes(28))
        config = self.app / 'config.json'
        put(config, {'mode': 'hosted', 'arguments': [], 'env': {}, 'child_env': {'XCTestBundlePath': '@APP@/PlugIns/PlanUITests.xctest'},
                     'ui_target': {'app_name': 'Target.app', 'bundle_id': 'dev.frostline.Target', 'executable': 'Target', 'path': str(target)},
                     'blueprint': 'PlanUITests', 'app_receipt_sha256': self.app_sha, 'input': str(self.app)})
        return ['--xct', str(config)]

    def own_cache_runtime(self, trees, listed=None):
        """A second runtime that brings its own library cache, set up on this machine: TREES are derived, LISTED have a folder in the kit."""
        listed = trees if listed is None else listed
        d = F.with_own_cache(F.fake(status='opt-in'))
        d['pins']['base_layer']['inventory_sha256'] = '9' * 64
        F.kit_tree(self.root / 'second', {F.DEFAULT_KEY: F.doc(F.DEFAULT_KEY), F.FAKE_KEY: d})
        layer = self.state / 'cache/runtimes' / (F.FAKE_SETUP_KEY + '.simruntime/Contents/Resources')
        layer.with_name('Resources.tools').mkdir(parents=True)   # a folder of that name offers no way to another cache
        base = {'path': str(layer), 'inventory_sha256': '9' * 64, 'receipt_sha256': put(layer / 'receipt.json', {'inventory_sha256': '9' * 64})}
        derived = {}
        for name in set(trees) | set(listed):
            tree = self.state / 'derived/runtimes' / F.FAKE_SETUP_KEY / name
            derived[name] = {'path': str(tree), 'receipt_sha256': put(tree / 'receipt.json', {'tree': name, 'of': F.FAKE_SETUP_KEY})}
            if name in listed:
                put(self.home / 'derive/runtimes' / F.FAKE_SETUP_KEY / name / 'layout.json', {'receipt_sha256': derived[name]['receipt_sha256']})
        machine = json.loads((self.state / 'machine.json').read_text())
        put(self.state / 'machine.json', dict(machine, runtimes={F.FAKE_SETUP_KEY: {
            'kit_recipe_sha256': '6' * 64, 'kit_version': '9.9.9', 'runtime_base': base, 'derived': {k: derived[k] for k in trees}}}))
        return {'CATALOG': str(self.root / 'second/stack/runtimes'), 'FROSTLINE_RUNTIME_ASKED': F.FAKE_SETUP_KEY}

    def plan(self, variant, more=(), **asked):
        """What launch.py writes for this variant, with this run's own paths, names and digests of our own sources taken out."""
        prefix = self.state / 'dn-12345678/p'
        prefix.mkdir(parents=True, mode=0o700, exist_ok=True)
        build = self.state / 'arm-dnssd/build.json'
        build_sha = put(build, {'prefix': str(prefix)})
        argv = ['--build-record', str(build), '--build-sha256', build_sha, '--recipe', str(self.home / 'stack/core.json'),
                '--recipe-sha256', self.recipe_sha, '--app-directory', str(self.app), '--app-receipt-sha256', self.app_sha]
        argv += [*(['--variant', variant] if variant else []), *more]
        env = {'PATH': '/usr/bin:/bin', 'HOME': str(self.root), 'FROSTLINE_HOME': str(self.home), 'FROSTLINE_STATE': str(self.state),
               'FROSTLINE_LAUNCH_UNIT': UNIT, 'PYTHONDONTWRITEBYTECODE': '1', **asked}
        r = subprocess.run([sys.executable, '-B', '-c', CHILD, str(STACK / 'runner/launch.py'), *argv], env=env, capture_output=True, text=True, timeout=60)
        plans = list((self.state / 'controller-runs').glob('*/launch.json'))
        if r.returncode or len(plans) != 1:
            raise AssertionError('launch.py exit %d, %d plans\n%s' % (r.returncode, len(plans), (r.stdout + r.stderr)[-3000:]))
        plan = json.loads(plans[0].read_text())
        child = plan['argv'][plan['argv'].index('--child-env-file') + 1] if '--child-env-file' in plan['argv'] else None
        plan = {'argv': plan['argv'], 'env': plan['env'], 'child_env': json.loads(Path(child).read_text()) if child else None}
        text = json.dumps(plan)
        for old, new in ((str(self.home), 'KIT'), (str(self.state), 'STATE'), (str(STACK), 'STACK'), (UNIT[len('ios-linux-'):], 'UNIT'), (build_sha, 'BUILD')):
            text = text.replace(old, new)
        text = re.sub(r'\d{8}T\d{6}Z-[0-9a-f]{4}\b', 'RUN', text)
        plan = json.loads(re.sub(r'dn-(?!12345678)[0-9a-f]{8}\b', 'dn-NEW', text))
        for i, a in enumerate(plan['argv'][:-1]):   # how many processors this machine has, and what our own files hash to
            if a in ('-c', '--cpu-list'):
                plan['argv'][i + 1] = 'CPUS'
            elif a == '--core-sha256':
                plan['argv'][i + 1] = 'CORE'
        return plan


def plans():
    out = {}
    for name, variant in CASES.items():
        with tempfile.TemporaryDirectory() as t:
            kit = FakeKit(Path(t).resolve())
            out[name] = kit.plan(variant, kit.ui_test() if name == 'ui-test' else ())
    return out


class TheDefaultRuntimesLaunch(unittest.TestCase):
    maxDiff = None

    def test_every_argument_and_variable_is_the_recorded_one(self):
        want, got = json.loads(GOLDEN.read_text()), plans()
        self.assertEqual(sorted(got), sorted(want))
        for name in want:
            with self.subTest(name):
                for part in ('argv', 'env', 'child_env'):
                    self.assertEqual(got[name][part], want[name][part])

    def test_the_record_is_a_real_launch(self):   # a harness that lost the runtime would hold nothing
        for name, plan in json.loads(GOLDEN.read_text()).items():
            a = plan['argv']
            self.assertEqual(a[a.index('--runtime-base-layer') + 1], 'STATE/cache/runtimes/' + DEFAULT, name)
            for flag in ('--runtime-composition', '--font-input', '--glyph-input', '--extra-font-input', '--icu-input', '--textinputui-input'):
                self.assertIn(flag, a, name)
            self.assertEqual('--dyld-cache-tools' in a, name != 'no-cache', name)
            self.assertEqual('--xct' in a, name == 'ui-test', name)


def rows(argv):
    """The flags after the runner's name, each with its value: a list, so that one given twice counts twice."""
    out = []
    for a in argv[argv.index('KIT/stack/runner/run.py') + 1:]:
        if a.startswith('--') or not out:
            out.append((a,))
        else:
            out[-1] += (a,)
    return out


class AnIPad(unittest.TestCase):
    def test_only_its_scale_and_its_profile_differ_from_an_iphones(self):
        with tempfile.TemporaryDirectory() as t:
            new = FakeKit(Path(t).resolve()).plan('devicetype.ipad-a16')
        old = json.loads(GOLDEN.read_text())['plain']
        a, b = rows(old['argv']), rows(new['argv'])
        change = [(x, y) for x, y in zip(a, b, strict=True) if x != y]
        self.assertEqual([y for _, y in change], [('--screen-scale', '2'), ('--device-profile', 'STACK/devices/ipad-a16.json')])
        self.assertEqual(change[0][0], ('--screen-scale', '3'))
        self.assertEqual((new['env'], new['child_env']), (old['env'], old['child_env']))


class AnAppWithSDL2(unittest.TestCase):
    """The device's scale, and SDL's own word that keeps the game's canvas at one pixel a point (launch.sdl2_canvas_env)."""
    WORD = 'FROSTLINE_CHILD_ENV_SDL_VIDEO_HIGHDPI_DISABLED'

    def plan(self, variant='', **asked):
        with tempfile.TemporaryDirectory() as t:
            kit = FakeKit(Path(t).resolve())
            lib = b'/System/Library/Frameworks/OpenGLES.framework/OpenGLES\0'
            size = (24 + len(lib) + 7) & ~7
            head = struct.pack('<IiiIIIII', 0xfeedfacf, 0x0100000c, 0, 2, 1, size, 0, 0) + struct.pack('<IIIIII', 0xc, size, 24, 0, 0, 0)
            put(kit.app / 'expanded/Plan.app/Plan', (head + lib).ljust(32 + size, b'\0') + b'SDL_VIDEO_HIGHDPI_DISABLED'.ljust(8192, b'\0'))
            plan = kit.plan(variant, **asked)
        return dict(r for r in rows(plan['argv']) if len(r) == 2)['--screen-scale'], (plan['child_env'] or {}).get(self.WORD)

    def test_the_word_goes_with_the_scale_that_the_launch_chose(self):
        self.assertEqual(self.plan(), ('3', '1'))
        self.assertEqual(self.plan(**{self.WORD: '0'}), ('3', '0'))
        self.assertEqual(self.plan('screenscale.3'), ('3', None))   # asked for: the game gets what it asks SDL for
        self.assertEqual(self.plan('screenscale.1'), ('1', None))


class ARuntimeThatBringsItsOwnCache(unittest.TestCase):
    """Its libraries lie in one cache inside the sealed layer. The runner gets that layer, the trees setup made for it, no composed
    runtime and no way to build or find another cache."""
    TREES = ('additions', 'additions-car', 'font')
    VARIANT = 'runtime.' + F.FAKE_SETUP_KEY

    def kit(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        return FakeKit(Path(t.name).resolve())

    def plan(self, trees=TREES, listed=None, variant=VARIANT):
        kit = self.kit()
        return kit.plan(variant, **kit.own_cache_runtime(trees, listed))

    def test_only_these_rows_differ_from_the_default(self):
        old, new = json.loads(GOLDEN.read_text())['plain'], self.plan()
        a, b = rows(old['argv']), rows(new['argv'])
        gone, come = [r for r in a if r not in b], [r for r in b if r not in a]
        own = ['--runtime-base-layer', '--runtime-base-layer-receipt', '--runtime-additions', '--runtime-additions-receipt', '--font-input',
               '--font-receipt']
        jobs = [r for r in come if r[0] == '--launchd-demand-job']   # from iOS 27 on another service asks whether an app may notify
        self.assertEqual([r[1:] for r in jobs], [('com.apple.usernotificationsd',)])
        sheets = [r for r in come if r[0] == '--system-sheet']       # and the question for the contacts has a second page, an app of iOS's
        self.assertEqual([r[1:] for r in sheets], [('/Applications/LimitedAccessPromptView.app',)])
        jobs += sheets
        come = [r for r in come if r not in jobs]
        self.assertEqual([r[0] for r in come], own)
        self.assertEqual(sorted(r[0] for r in gone), sorted(own + [
            '--runtime-composition', '--runtime-receipt', '--dyld-cache-root', '--dyld-cache-tools', '--glyph-input', '--glyph-receipt',
            '--extra-font-input', '--extra-font-receipt', '--icu-input', '--icu-receipt', '--textinputui-input', '--textinputui-receipt']))
        self.assertEqual([r[0] for r in a if r not in gone], [r[0] for r in b if r not in come and r not in jobs])   # the rest in the same order
        values = dict(r for r in come if len(r) == 2)
        folder = 'STATE/derived/runtimes/%s/' % F.FAKE_SETUP_KEY
        self.assertEqual(values['--runtime-base-layer'], 'STATE/cache/runtimes/%s.simruntime/Contents/Resources' % F.FAKE_SETUP_KEY)
        self.assertEqual((values['--runtime-additions'], values['--font-input']), (folder + 'additions-car', folder + 'font'))
        self.assertNotIn(DEFAULT, json.dumps(new))   # nothing of the default runtime's layer
        self.assertEqual({k: v for k, v in old['env'].items() if new['env'].get(k) != v},
                         {'FROSTLINE_RUNTIME_TRANSFER': 'STATE/derived/runtime-transfer'})
        self.assertEqual(set(new['env']) - set(old['env']), set())

    def test_a_tree_made_from_a_list_that_is_no_file_is_handed_over(self):
        flags = [r[0] for r in rows(self.plan(self.TREES, listed=('additions', 'additions-car'))['argv'])]
        self.assertIn('--font-input', flags)
        self.assertNotIn('--icu-input', flags)

    def test_every_tree_that_setup_made_is_handed_over(self):
        flags = [r[0] for r in rows(self.plan(self.TREES + ('coreglyphs', 'extra-fonts', 'icu', 'textinputui'))['argv'])]
        for flag in ('font', 'glyph', 'extra-font', 'icu', 'textinputui'):
            self.assertIn('--%s-input' % flag, flags)
            self.assertIn('--%s-receipt' % flag, flags)

    def test_a_listed_tree_this_machine_lacks_is_refused(self):
        with self.assertRaisesRegex(AssertionError, r'lacks its icu files on this box: run `frostline setup --runtime %s`' % F.FAKE_SETUP_KEY):
            self.plan(self.TREES, listed=self.TREES + ('icu',))

    def test_a_kit_without_additions_for_it_is_refused(self):
        with self.assertRaisesRegex(AssertionError, r'this kit has no additions for this iOS runtime'):
            self.plan(('font',))


if __name__ == '__main__':
    if sys.argv[1:2] == ['--record']:
        GOLDEN.write_text(json.dumps(plans(), indent=1, sort_keys=True) + '\n')
    else:
        unittest.main()
