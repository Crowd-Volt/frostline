"""lab 2 t140: launch.py forwards a caller's plain run-time switch to run.py for every switch the runner reads (derived from the
runner's source), not a hand list. Host-only; nothing is launched."""
import importlib.util
import json
import re
import tempfile
import unittest
from pathlib import Path
from unittest import mock
from _names import RUNNER_PY

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location('launch_under_test', HERE.parent / 'launch.py')
launch = importlib.util.module_from_spec(spec)
spec.loader.exec_module(launch)
spec = importlib.util.spec_from_file_location('gen_switches', HERE.parent / 'gen_switches.py')
gen = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gen)
RUNNER = HERE.parents[3] / RUNNER_PY


class RunnerSwitches(unittest.TestCase):
    def test_the_list_is_the_one_the_runner_s_source_gives(self):
        if not RUNNER.is_file():
            self.skipTest(RUNNER_PY + ' is outside this buildkit-only copy')
        self.assertEqual((HERE.parent / 'switches.json').read_text(), gen.listing(RUNNER),
                         'a switch came or went: run python3 canon/stack/runner/gen_switches.py')
        self.assertEqual(gen.RUNNER, RUNNER)

    def test_a_launch_does_not_parse_the_runner(self):
        with mock.patch('ast.parse', side_effect=AssertionError('a launch parsed a source file')):
            self.assertGreater(len(launch.runner_switches()), 100)

    def test_the_kit_carries_the_list(self):
        self.assertIn("put('stack/runner/switches.json', S / 'runner/switches.json')\n", (HERE.parents[1] / 'kit/make_kit412.py').read_text())

    def test_a_kit_without_the_list_says_so(self):
        with mock.patch.object(launch, '__file__', '/nonexistent/launch.py'), self.assertRaisesRegex(FileNotFoundError, 'switches.json'):
            launch.runner_switches()

    def test_glass_switches_are_forwarded(self):
        if not RUNNER.is_file():
            self.skipTest(RUNNER_PY + ' is outside this buildkit-only copy')
        names = launch.runner_switches()
        for k in ('FROSTLINE_GLASS_NATIVE', 'FROSTLINE_GLASS_DIAG_DIR', 'FROSTLINE_GLASS_LENS', 'FROSTLINE_GLASS_DIAG',
                  'FROSTLINE_HOST_HOME', 'FROSTLINE_UITEST_TARGET_JOB', 'DARLINGSERVER_NOFILE', 'FROSTLINE_PACING_GRID'):
            self.assertIn(k, names)

    def test_the_tab_bar_s_drawing_switches_are_forwarded(self):
        # both came into the runner's table (#297) while the list was already made: they must be in the list a kit carries, not only in the source
        if not RUNNER.is_file():
            self.skipTest(RUNNER_PY + ' is outside this buildkit-only copy')
        for k in ('FROSTLINE_SW_BENT', 'FROSTLINE_SW_OPACITY_PAIR'):
            self.assertIn(k, gen.runner_switches(RUNNER))
            self.assertIn(k, launch.runner_switches())

    def test_the_stack_of_a_server_that_dies_is_forwarded(self) -> None:
        self.assertIn('DARLINGSERVER_FATAL_BACKTRACE', launch.runner_switches())

    def test_the_accessibility_seed_veto_is_forwarded(self):
        # fix-ax-usable: #2184's FROSTLINE_UITEST_AX_SEED=0 was read from os.environ only, so a caller's veto never reached
        # run.py through `frostline up` on an installed kit (MEASURED ax-ab-spacequest)
        if not RUNNER.is_file():
            self.skipTest(RUNNER_PY + ' is outside this buildkit-only copy')
        self.assertIn('FROSTLINE_UITEST_AX_SEED', launch.runner_switches())

    def test_every_fl_switch_name_is_visible(self):
        if not RUNNER.is_file():
            self.skipTest(RUNNER_PY + ' is outside this buildkit-only copy')
        # a switch read through a name launch.py cannot see would be dropped on the installed route (the t139 glass case)
        unresolved = []
        names = gen.runner_switches(RUNNER, unresolved)
        self.assertEqual(unresolved, [], 'fl_switch calls with a name launch.py cannot read (run.py lines)')
        for k in ('DARLINGSERVER_STRICT', 'DARLING_EXPORT_STALE_RETIRE', 'DARLING_TIMER_CANCEL_REARM', 'FROSTLINE_DYLD_HEAL',
                  'FROSTLINE_UITEST_TERMINATE', 'FROSTLINE_EXTENSION_PREWARM'):
            self.assertIn(k, names)

    def test_loader_variables_stay_out(self):
        with tempfile.TemporaryDirectory() as d:
            r = Path(d) / 'run.py'
            r.write_text("x = fl_switch('FROSTLINE_A', '1')\ny = env.get('FROSTLINE_CHILD_ENV_DYLD_INSERT_LIBRARIES')\n"
                         "z = env.get('FROSTLINE_CHILD_ENV_FROSTLINE_B')\nfor k in ('DARLING_C', 'DARLING_D'):\n    v = fl_switch(k)\n"
                         "for k, w in (('FROSTLINE_E', 1),):\n    v = fl_switch(k)\nv = fl_switch(other)\n")
            unresolved = []
            self.assertEqual(gen.runner_switches(r, unresolved), {'FROSTLINE_A', 'FROSTLINE_B', 'DARLING_C', 'DARLING_D', 'FROSTLINE_E'})
            self.assertEqual(unresolved, [8])

    def test_switch_values(self):
        ok = ('0', '1x', '/Volumes/SystemRoot/run/x/gd', '10,20,30,40,5', 'com.apple.A.Service')
        bad = ("a'b", 'a b', 'x\ny', 'x' * 201)
        self.assertTrue(all(re.fullmatch(launch.SWITCH_VALUE, v) for v in ok))
        self.assertFalse(any(re.fullmatch(launch.SWITCH_VALUE, v) for v in bad))


# lab 3 v176: every rollback switch reaches every consumer.
# The images a consumer name stands for, as the sources run.py compiles into them (the step names are checked below).
PIECES = tuple('linux-ui-observer/%s.m' % x for x in   # test_app_code_pieces.py: where each is linked
               ('log_objects', 'runloop_fairness', 'symbol_names', 'gradient_space', 'rb_shadow_guard', 'two_screens_keyboard',
                'ci_context', 'gl_texture_limit', 'gl_clip_edge'))
CONSUMER_SOURCES = {
    'DisplayHost': ('arm-iohid-transport/iohid_touch_injector.m', 'arm-frontboard-provider/host_scene.m',
                    'arm-genuine-ca/genuine_ca_output.m', 'arm-genuine-ca/sw_raster_pool.h', 'arm-genuine-ca/sw_minify.h',
                    'arm-genuine-ca/sw_opacity_pair.h',
                    'arm-display/glass/glass_ca.c', 'arm-display/glass/hint_cache.h'),
    # text_input.m and the two headers it includes with a switch of their own
    'app': ('app-runner/text_input.m', 'app-runner/touch_beat.h', 'linux-ui-observer/glass/glass_hint.m', *PIECES),   # LinuxUIObserver.dylib
    'hosted': ('app-runner/text_input.m', 'app-runner/touch_beat.h', 'app-runner/ax_test_answers.h', 'linux-ui-observer/glass/glass_hint.m', *PIECES),   # FrostlineHostedTree.dylib
    'service': ('linux-ui-observer/log_objects.m',),                                                # FrostlineXPCServiceRole.dylib
    'core': ('../canon/darling/series/0389-D406-an-app-is-told-of-the-network-that-there-is.patch',   # libsystem_kernel, in every process
             '../canon/darling/series/0454-D471-an-idle-workloop-holds-no-thread.patch',
             '../canon/darling/series/0455-D472-a-thread-that-is-done-with-one-workloop-serves-the-next.patch'),
}
CONSUMER_STEPS = {'DisplayHost': ('iohid-touch-compile', 'genuine-ca-compile'), 'app': ('text-input-compile',),
                  'hosted': ('hosted-tree-compile',)}


def runner_defs(src, *names):
    """The named module-level statements of run.py (ast), executed alone: the pure parts under test, without importing run.py."""
    import ast
    tree = ast.parse(src)
    ns = {}
    for st in tree.body:
        target = st.name if isinstance(st, (ast.FunctionDef,)) else \
            (st.targets[0].id if isinstance(st, ast.Assign) and isinstance(st.targets[0], ast.Name) else None)
        if target in names:
            exec(compile(ast.Module(body=[st], type_ignores=[]), 'run.py', 'exec'), ns)
    return ns


class DarlingserverSwitches(unittest.TestCase):
    """B10 (input under load): darlingserver's switches with their defaults. DARLING_TIMER_CANCEL_REARM is on unless the caller
    turns it off: D254's no-re-arm cancel left timed waits (the touch injector's step sleep) without a wakeup under load."""

    def setUp(self):
        if not RUNNER.is_file():
            self.skipTest(RUNNER_PY + ' is outside this buildkit-only copy')
        self.src = RUNNER.read_text(errors='replace')
        self.ns = runner_defs(self.src, 'DARLINGSERVER_SWITCHES', 'project_darlingserver_switches', 'fl_switch')

    def project(self, values=None, argv=None):
        env, record = {}, {}
        if argv is None:
            get = lambda n, d='': (values or {}).get(n, d)   # noqa: E731
            self.ns['project_darlingserver_switches'](get, env, record)
        else:   # the real fl_switch, reading --child-env FROSTLINE_CHILD_ENV_<NAME>=V from argv
            import os
            import sys
            saved, sys.argv = sys.argv, ['run.py'] + argv
            self.ns['os'], self.ns['sys'] = os, sys
            try:
                self.ns['project_darlingserver_switches'](self.ns['fl_switch'], env, record)
            finally:
                sys.argv = saved
        return env, record

    def test_cancel_rearm_is_on_by_default(self):
        env, record = self.project()
        self.assertEqual(env, {'DARLING_TIMER_CANCEL_REARM': '1'})
        self.assertEqual(record['darlingserver_switches'], {'DARLING_TIMER_CANCEL_REARM': '1'})

    def test_a_caller_can_turn_it_off_on_both_routes(self):
        self.assertEqual(self.project({'DARLING_TIMER_CANCEL_REARM': '0'})[0]['DARLING_TIMER_CANCEL_REARM'], '0')
        env, _ = self.project(argv=['--child-env', 'FROSTLINE_CHILD_ENV_DARLING_TIMER_CANCEL_REARM=0'])
        self.assertEqual(env['DARLING_TIMER_CANCEL_REARM'], '0')
        self.assertNotIn('FROSTLINE_CHILD_ENV_DARLING_TIMER_CANCEL_REARM', env)

    def test_switches_without_a_default_stay_unset(self):
        env, _ = self.project({'DARLING_EXPORT_STALE_RETIRE': '0'})
        self.assertEqual(env, {'DARLING_EXPORT_STALE_RETIRE': '0', 'DARLING_TIMER_CANCEL_REARM': '1'})
        self.assertNotIn('DARLINGSERVER_MEMORY_ENTRY_DEFAULT_SHARE', env)

    def test_every_name_is_forwarded_and_the_runner_projects_into_its_own_environment(self):
        names = launch.runner_switches()
        for name, _default in self.ns['DARLINGSERVER_SWITCHES']:
            self.assertIn(name, names, name + ': launch.py would not forward the plain name')
        # darlingserver inherits the runner's environment (h.Server), so the projection targets os.environ
        self.assertIn('project_darlingserver_switches(fl_switch, os.environ, record)', self.src)

    def test_darlingserver_reads_only_one_as_on(self):
        # dtape_timer_init: e && e[0] == '1' && !e[1]. The default must be exactly that spelling.
        patch = (HERE.parents[3] / 'canon/darling/series/0235-D254-timer-cancel-never-rearms.patch').read_text()
        self.assertIn('dtape_timer_cancel_rearm = e && e[0] == \'1\' && !e[1];', patch)
        self.assertIn(('DARLING_TIMER_CANCEL_REARM', '1'), self.ns['DARLINGSERVER_SWITCHES'])

    def test_the_ways_back_of_the_one_thread_reach_the_server(self):
        # D460 names both; the front cuts the caller's environment to env_keep, and the runner passes on what its table has
        patch = (HERE.parents[3] / 'canon/darling/series/0443-D460-one-thread-receives-the-calls-and-runs-them.patch').read_text()
        kept = json.loads((HERE.parents[1] / 'tools/verbs.json').read_text())['env_keep']
        for name, value in (('DARLINGSERVER_WORKER', '1'), ('DARLINGSERVER_LOOK', '0')):
            self.assertIn('getenv("%s")' % name, patch)
            self.assertIn(name, kept)
            self.assertEqual(self.project({name: value})[0].get(name), value)
            self.assertNotIn(name, self.project()[0])


class RollbackSwitches(unittest.TestCase):
    def setUp(self):
        if not RUNNER.is_file():
            self.skipTest(RUNNER_PY + ' is outside this buildkit-only copy')
        self.src = RUNNER.read_text(errors='replace')
        self.ns = runner_defs(self.src, 'ROLLBACK_SWITCHES', 'ROLLBACK_ALIASES', 'project_rollback_switches', 'fl_switch')
        self.table = self.ns['ROLLBACK_SWITCHES']
        self.runtime = HERE.parents[3] / 'runtime'

    def test_every_switch_is_discovered_and_projected_plain(self):
        names = launch.runner_switches()
        self.assertTrue(self.table)
        for name, value, consumers in self.table:
            self.assertIn(name, names, name + ': launch.py would not forward the plain name')
            for form in ('plain', 'child-env'):
                env, record = {}, {}
                if form == 'plain':
                    get = lambda n, d='': {name: value}.get(n, d)   # noqa: E731
                else:   # the real fl_switch, reading --child-env FROSTLINE_CHILD_ENV_<NAME>=V from argv
                    import os
                    import sys
                    saved = sys.argv
                    sys.argv = ['run.py', '--child-env', 'FROSTLINE_CHILD_ENV_%s=%s' % (name, value)]
                    self.ns['os'], self.ns['sys'] = os, sys
                    get = self.ns['fl_switch']
                try:
                    self.ns['project_rollback_switches'](get, env, record)
                finally:
                    if form != 'plain':
                        sys.argv = saved
                self.assertEqual(env.get(name), value, (name, form))
                self.assertNotIn('FROSTLINE_CHILD_ENV_' + name, env, (name, form))
                self.assertEqual(record['rollback_switches'][name], value)
            env = {}
            self.ns['project_rollback_switches'](lambda n, d='': d, env, {})   # unset: nothing
            self.assertEqual(env, {})
        self.assertIn('project_rollback_switches(fl_switch, env, record)', self.src)

    def test_documented_aliases_project_the_rollback_value(self):
        # v177 review: FROSTLINE_PACING_REST_BEAT_MS=0 is the design's off value; it reaches DisplayHost as 1000
        rows = {name: value for name, value, _ in self.table}
        aliases = self.ns['ROLLBACK_ALIASES']
        self.assertIn('0', aliases['FROSTLINE_PACING_REST_BEAT_MS'])
        for name, spellings in aliases.items():
            for alias in spellings:
                env, record = {}, {}
                self.ns['project_rollback_switches'](lambda n, d='', a=alias, k=name: a if n == k else d, env, record)
                self.assertEqual(env, {name: rows[name]}, (name, alias))
        env = {}
        self.ns['project_rollback_switches'](lambda n, d='': '2500' if n == 'FROSTLINE_PACING_REST_BEAT_MS' else d, env, {})
        self.assertEqual(env, {})   # any other value keeps the default

    def test_every_consumer_reads_the_switch(self):
        for name, value, consumers in self.table:
            self.assertTrue(consumers, name)
            for c in consumers:
                self.assertIn(c, CONSUMER_SOURCES, (name, c))
                readers = [f for f in CONSUMER_SOURCES[c] if (self.runtime / f).is_file() and
                           ('getenv("%s")' % name) in (self.runtime / f).read_text(errors='replace')]
                self.assertTrue(readers, '%s: no %s source reads getenv("%s")' % (name, c, name))
        for c, steps in CONSUMER_STEPS.items():   # and those sources are what run.py compiles into that image
            for step in steps:
                self.assertTrue("command('%s'" % step in self.src, (c, step))
        for c, files in CONSUMER_SOURCES.items():   # compiled sources only (a header is read through its includer)
            for f in files:
                if f.endswith(('.m', '.c')) and (self.runtime / f).is_file():
                    self.assertTrue(Path(f).name in self.src, '%s: run.py compiles no %s' % (c, f))

    def test_the_value_in_the_table_is_the_one_the_source_takes_as_back(self):
        # a '1' for a '0' reached the process under the right name and switched nothing
        watch = (self.runtime / 'arm-iohid-transport/fl_dir_watch.h').read_text()
        self.assertIn('w->forced = poll_switch && !strcmp(poll_switch, "1");', watch)
        others = {   # what is compared as a number: the value, and the line that takes it
            'FROSTLINE_PACING_REST_BEAT_MS': ('1000', 'if(restBeatMs<1000)restBeatMs=1000;'),
            'FROSTLINE_RB_MIN_SCALE': ('0', 'if (e) g_min = atof(e); if (g_min <= 0) return;'),
            'DARLING_NETPATH': ('0', "known = value && value[0] == '0' && !value[1] ? 2 : 1;"),
            'FROSTLINE_WL_PUMP_REST': ('0', "wl_watch_off=v && v[0]=='0';"),
            'FROSTLINE_WL_HELPERS': ('0', "wl_helpers_off=v && v[0]=='0';"),
        }
        for name, value, consumers in self.table:
            read = 0
            for f in {f for c in consumers for f in CONSUMER_SOURCES[c]}:
                path = self.runtime / f
                src = path.read_text(errors='replace') if path.is_file() else ''
                for m in re.finditer(r'getenv\("%s"\)' % name, src):
                    read += 1
                    line = src[src.rfind('\n', 0, m.start()) + 1 : src.index('\n', m.end())]
                    if 'fl_dir_watch_init(' in line:
                        self.assertEqual(value, '1', name)
                    elif name in others:
                        self.assertEqual(value, others[name][0], name)
                        self.assertIn(others[name][1], src[m.start() : m.end() + 200], name)
                    else:
                        var = re.search(r'(\w+) ?= ?$', src[: m.start()])
                        self.assertTrue(var, (name, f, line))
                        self.assertRegex(src[m.end() : m.end() + 260], r'str(casec|c)mp\(%s, ?"%s"\)' % (var[1], re.escape(value)), (name, f))
            self.assertTrue(read, name)

    def test_a_piece_in_a_shared_list_has_its_switch_here(self):
        # else FROSTLINE_CHILD_ENV_NAME=0 switches it off in an app started by hand, and under a UI test it stays on
        lists = runner_defs(self.src, 'APP_CODE_PIECES', 'APP_SCREEN_PIECES')
        rows = {name: set(consumers) for name, _, consumers in self.table}
        without = set()
        for piece in lists['APP_CODE_PIECES'] | lists['APP_SCREEN_PIECES']:
            switches = set(re.findall(r'getenv\("(\w+)"\)', (self.runtime / 'linux-ui-observer' / piece).read_text()))
            if switches:   # one of them turns the piece off; the others are for looking into it
                places = {'app', 'hosted'} | ({'service'} if piece in lists['APP_CODE_PIECES'] else set())
                self.assertEqual([rows[s] for s in switches if s in rows], [places], (piece, switches))
            else:
                without.add(piece)
        self.assertEqual(without, {'swift_deadline.m', 'motion_sim.m'})   # nobody wants pauses that return at once; sensors: `device motion rest`

    def test_the_launcher_hands_displayhost_environment_to_every_child(self):
        launcher = (self.runtime / 'arm-display/launcher.c').read_text(errors='replace')
        child = (self.runtime / 'arm-display/linux_child.c').read_text(errors='replace')
        cap = launcher[launcher.index('static void daemon_env_capture_locked(void) {'):]
        cap = cap[:cap.index('\n}') + 2]
        self.assertIn('v[i]=strdup(environ[i])', cap)          # the daemons' snapshot copies the whole environment
        self.assertNotIn('strncmp', cap)                         # unfiltered
        call = launcher.index('daemon_env_capture();   /* lab 2 C16: before any child-only environment')   # metal-16: any count
        unwrap = launcher.index('if(!strncmp(*e,"FROSTLINE_CHILD_ENV_",20))')
        self.assertLess(call, unwrap, 'the snapshot must be taken before the app-only unwrap')
        self.assertIn('linux_call(221,(long)mldr,(long)args,(long)environ,0,0)', child)   # the app child: the whole environment


class DyldCacheSwitches(unittest.TestCase):
    """FROM-xct-dyld-cache (12-07): dyld_cache.py, which run.py loads, reads its switches from os.environ. The installed route
    gives run.py a fixed environment and the caller's switch as --child-env FROSTLINE_CHILD_ENV_<NAME>, so run.py copies each one
    the caller set into its own environment when it loads the module; a switch left out of that copy cannot be set on a box."""
    PATHS = {'FROSTLINE_HOME', 'FROSTLINE_STATE'}   # where the kit and the state are: the launcher's, not a caller's switch

    def setUp(self):
        import ast
        dyld = HERE.parents[3] / 'runtime/ui-runtime-inputs/dyld_cache.py'
        if not RUNNER.is_file() or not dyld.is_file():
            self.skipTest('the runtime is outside this buildkit-only copy')
        tree = ast.parse(dyld.read_text())
        consts = {st.targets[0].id: st.value.value for st in tree.body
                  if isinstance(st, ast.Assign) and isinstance(st.targets[0], ast.Name)
                  and isinstance(st.value, ast.Constant) and isinstance(st.value.value, str)}

        def is_environ(n):
            return isinstance(n, ast.Attribute) and n.attr == 'environ'

        read = set()
        for n in ast.walk(tree):
            key = None
            if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr == 'get' and is_environ(n.func.value):
                key = n.args[0]
            elif isinstance(n, ast.Subscript) and is_environ(n.value):
                key = n.slice
            if isinstance(key, ast.Constant):
                read.add(key.value)
            elif isinstance(key, ast.Name):
                read.add(consts[key.id])
        self.switches = read - self.PATHS
        self.src = RUNNER.read_text(errors='replace')
        runner = ast.parse(self.src)
        loops = [n for n in ast.walk(runner) if isinstance(n, ast.For) and 'FROSTLINE_DYLD_HEAL' in ast.unparse(n.iter)]
        self.assertEqual(len(loops), 1, 'one copy of the dyld_cache switches in run.py')
        self.loop = loops[0]

    def copy(self, argv):
        """run.py's copy, run with the real fl_switch: what the runner's environment holds after it"""
        import ast
        import sys
        environ = {}
        ns = runner_defs(self.src, 'fl_switch')
        ns['os'], ns['sys'] = type('os', (), {'environ': environ}), type('sys', (), {'argv': ['run.py', *argv]})
        exec(compile(ast.Module(body=[self.loop], type_ignores=[]), 'run.py', 'exec'), ns)
        return environ

    def test_every_switch_dyld_cache_reads_is_forwarded_and_copied(self):
        self.assertGreaterEqual(self.switches, {'FROSTLINE_DYLD_CARRY', 'FROSTLINE_DYLD_CARRY_LINEAGE', 'FROSTLINE_ROLLBACK_KIT_PATHS',
                                                'FROSTLINE_DYLD_PRUNE_KEEP_ROLLBACK', 'FROSTLINE_DYLD_HEAL'})
        forwarded = launch.runner_switches()
        for name in sorted(self.switches):
            self.assertIn(name, forwarded, name + ': launch.py would not forward the plain name')
            self.assertEqual(self.copy(['--child-env', 'FROSTLINE_CHILD_ENV_%s=0' % name]), {name: '0'}, name)

    def test_a_switch_the_caller_did_not_set_stays_unset(self):
        # FROSTLINE_ROLLBACK_KIT_PATHS set at all replaces the rollback kits dyld_cache protects
        self.assertEqual(self.copy([]), {})

if __name__ == '__main__':
    unittest.main()
