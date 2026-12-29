"""The start of the app, Metro's own words, flb's Metro and somebody else's, and the hook in the app."""
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
from pathlib import Path
from unittest.mock import patch

from js_support import Follow, Packager, inspector, metro, refresh
from on_time import Timed


class Start(unittest.TestCase):
    """The app was started, and its first page has not come."""

    def start(self, up, printed=None):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = Path(folder.name).resolve()
        self.a = root / 'App.tsx'
        self.a.write_text('x')
        metro = self.r_metro = Packager(root)
        self.addCleanup(metro.s.close)
        metro.places = {4: dict(file=str(self.a), lineNumber=18, column=35)}

        def evaluated(words):
            if words == inspector.HOOK.read_text() and printed:
                metro.printed(printed, 4)
            return 'http://h/index.bundle' if 'SourceCode' in words else up() if 'getFiberRoots(id)' in words else 'on'

        metro.evaluated = evaluated
        self.said, self.news = [], threading.Condition()
        self.r = refresh.Refresh(metro.port, time.time, lambda what: Follow.tell(self, what), [root], 'dev.bare', poll=0.005)
        self.addCleanup(self.r.close)
        self.r.started()

    def test_an_error_before_anybody_listened_is_named_and_a_save_from_before_is_not_shown(self):
        self.start(lambda: False, "ReferenceError: Property 'greting' doesn't exist")
        said = Follow.wait(self, 'on', 'error')
        self.assertEqual((said['when'], said['errors']), ('run', [dict(file=str(self.a), line=18, column=36, message="ReferenceError: Property 'greting' doesn't exist")]))
        self.r.saved([self.a], self.r.since - 1)
        said = Follow.wait(self, 'on', 'error', 'error')
        self.assertEqual((said['errors'][0]['line'], said['id']), (18, 1))
        self.assertIn('seconds', said)

    def test_a_save_from_before_waits_for_the_page(self):
        there = []
        self.start(lambda: bool(there), 'Error: a warning of the app')
        self.r.unseen += 60
        self.r.saved([self.a], self.r.since - 1)
        time.sleep(0.3)
        self.assertEqual([s['state'] for s in self.said], ['on'])
        there.append(1)
        said = Follow.wait(self, 'on', 'shown')
        self.assertIn('started after', said['restarted'])

    def test_a_save_in_the_last_moment_of_the_start_waits_for_its_update(self):
        self.start(lambda: True)
        self.r.saved([self.a], self.r.since - 0.1)
        time.sleep(0.4)
        self.assertEqual([s['state'] for s in self.said], ['on'])
        Follow.wait(self, 'on', 'shown')

    def test_a_mend_that_came_while_the_app_started_is_brought_to_a_page_that_never_came(self):
        """The app had its bundle with the mistake, and only flb's own place at Metro got the mend: nobody else would bring it."""
        up = []
        self.start(lambda: bool(up), "ReferenceError: Property 'greting' doesn't exist")
        metro = self.r_metro
        code = metro.code(7, 'App.tsx')
        metro.send(metro.hot, dict(type='update-start', body=dict(isInitialUpdate=True)))
        metro.send(metro.hot, dict(type='update', body=dict(isInitialUpdate=True, revisionId='2', added=[], deleted=[], modified=[dict(module=[7, code], sourceURL='http://h/App.tsx')])))
        time.sleep(2.5)
        self.assertEqual(len(metro.brought), 1, [s['state'] for s in self.said])

    def test_an_app_that_never_puts_up_a_page(self):
        self.start(lambda: False)
        self.r.unseen -= 14.8
        self.assertIn('no page', Follow.wait(self, 'on', 'error')['errors'][0]['message'])


class Before(unittest.TestCase):
    """A mistake that is there before the app starts."""

    def ask(self, status, body, entry='App.tsx'):
        import http.server

        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        app = Path(folder.name).resolve()
        (app / 'App.tsx').write_text('x')
        asked = []

        class Metro(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                asked.append(self.path)
                self.send_response(status)
                self.end_headers()
                self.wfile.write(json.dumps(body).encode())

            def log_message(self, *a):
                pass

        server = http.server.HTTPServer(('127.0.0.1', 0), Metro)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return app, inspector.first_bundle(server.server_address[1], dict(app_dir=app, js_root=app, expo=False), 'dev.bare'), asked

    def test_it_is_named(self):
        app, errors, asked = self.ask(
            500, dict(type='TransformError', filename='App.tsx', lineNumber=18, column=6, message='SyntaxError: App.tsx: Expected corresponding JSX closing tag for <Counter>. (18:6)')
        )
        self.assertEqual((errors[0]['file'], errors[0]['line'], errors[0]['column']), (str(app / 'App.tsx'), 18, 7))
        self.assertTrue(asked[0].startswith('/index.bundle?platform=ios&dev=true'))
        self.assertIn('app=dev.bare', asked[0])

    def test_a_good_bundle_and_an_entry_of_another_name(self):
        self.assertEqual(self.ask(200, 'code')[1], [])
        self.assertEqual(self.ask(404, dict(type='UnableToResolveError', message='Unable to resolve module ./index from /nowhere/.: x'))[1], [])


class Words(unittest.TestCase):
    def test_the_name_of_a_module(self):
        for code, name in (
            ('__d(function(g){},622,[],"src/theme.ts",{"622":[0],"0":[]});', 'src/theme.ts'),
            ('__d(function (g) {\n x("a", {"b":1});\n},0,[1,2],"App.tsx",{"0":[]});\n//# sourceMappingURL=http://x/a.map\n//# sourceURL=http://x/a.bundle', 'App.tsx'),
            ('__d(function(g){},6,{"0":1,"paths":{}},"src/a b.ts");', 'src/a b.ts'),
            ('__d(function(g){},6,[])', None),
        ):
            self.assertEqual(refresh.Refresh._name(code), name)

    def test_pictures_and_tables_ask_metro_first_but_not_those_of_the_native_app(self):
        with tempfile.TemporaryDirectory() as folder:
            app = Path(folder)
            (app / 'app.json').write_text('{"icon": "./assets/icon.png"}')
            for name, asked in (
                ('assets/photo.png', True),
                ('src/words.json', True),
                ('tsconfig.json', True),
                ('assets/icon.png', False),
                ('app.json', False),
                ('package.json', False),
                ('ios/App/a.png', False),
                ('App.xcassets/a.png', False),
                ('ios/Podfile', False),
                ('a.swift', False),
            ):
                self.assertEqual(metro.may_be_bundled(app, app / name), asked, name)

    def test_what_expo_writes_when_it_starts_is_no_save(self):
        with tempfile.TemporaryDirectory() as d:
            log = Path(d) / 'metro.log'
            log.write_text('TypeScript: The tsconfig.json#include property has been updated')
            files = [Path(d) / n for n in ('expo-env.d.ts', 'tsconfig.json', 'App.tsx', 'eas.json')]
            ours = types.SimpleNamespace(since=time.time(), took=1, log=log)
            for f in files:
                f.write_text('x')
            asked = lambda server=None: [f.name for f in files if metro.written_by_tools(f, server)]
            self.assertEqual((asked(ours), asked()), (['expo-env.d.ts', 'tsconfig.json'], ['expo-env.d.ts']))
            os.utime(files[1], (time.time() + 60,) * 2)
            self.assertEqual(asked(ours), ['expo-env.d.ts'], 'saved later, by a person')
            log.write_text('')
            os.utime(files[1])
            self.assertEqual(asked(ours), ['expo-env.d.ts'])

    def test_metros_own_environment(self):
        with patch.dict(os.environ, clear=True):
            env = metro.environment(dict(PATH='/bin', CI='1', FL_SWB_DIR='x', FROSTLINE_DEVICE='d', EXPO_TOKEN='t', NODE_OPTIONS='--max-old-space-size=4096'))
        self.assertEqual(
            env, dict(PATH='/bin', EXPO_TOKEN='t', EXPO_UNSTABLE_BONJOUR='0', EXPO_NO_TELEMETRY='1', NODE_OPTIONS='--max-old-space-size=4096 --dns-result-order=ipv4first', BROWSER='none')
        )


class Server(Timed):
    """The project's Metro: a stand-in that answers /status, with a worker."""

    def setUp(self):
        # Any free port: other tests of this machine use Metro's own ones
        ports = patch.object(metro, 'PORTS', ())
        ports.start()
        self.addCleanup(ports.stop)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.app = Path(folder.name).resolve() / 'my app'
        self.app.mkdir()
        self.bin = self.app / 'bin'
        self.bin.mkdir()

    def start(self, env):
        return metro.Metro(self.app, self.app, False, env, self.app / 'log', seconds=20)

    def node(self, text):
        """`node -e ...` says where React Native lies, and `node cli.js start --port N` is Metro."""
        (self.bin / 'node').write_text(
            '#!%s\nimport os, sys\nif sys.argv[1] == "-e": print(os.getcwd() + "/rn"); sys.exit()\nport = int(sys.argv[sys.argv.index("--port") + 1])\n%s' % (sys.executable, text)
        )
        (self.bin / 'node').chmod(0o755)
        return dict(os.environ, PATH='%s:%s' % (self.bin, os.environ['PATH']))

    SERVES = 'import http.server, subprocess\nw = subprocess.Popen(["sleep", "300"]); open("worker", "w").write(str(w.pid))\nclass S(http.server.BaseHTTPRequestHandler):\n def do_GET(s): s.send_response(200); s.send_header("X-React-Native-Project-Root", os.getcwd().replace(" ", "%20")); s.end_headers(); s.wfile.write(b"packager-status:running")\n def log_message(s, *a): pass\nhttp.server.HTTPServer(("127.0.0.1", port), S).serve_forever()\n'

    def test_it_runs_beside_flb_and_ends_whole(self):
        m = self.start(self.node(self.SERVES))
        self.addCleanup(m.end)
        self.assertTrue(m.runs())
        worker = int((self.app / 'worker').read_text())
        self.assertNotEqual(os.getpgid(m.p.pid), os.getpgid(0))
        m.end()
        self.assertFalse(m.runs())
        for _ in range(100):
            try:
                state = Path('/proc/%d/stat' % worker).read_text().rsplit(')', 1)[1].split()[0]
            except OSError:
                break
            if state == 'Z':
                break
            time.sleep(0.02)
        else:
            self.fail('its worker is still there')

    def test_it_ends_when_flb_is_killed(self):
        env = self.node(self.SERVES)
        flb_ = subprocess.Popen(
            [
                sys.executable,
                '-B',
                '-c',
                'import sys, time; sys.path.insert(0, %r); from live import metro; import os; m = metro.Metro(%r, None, False, dict(os.environ), %r, seconds=20); print(m.p.pid, flush=True); time.sleep(60)'
                % (str(Path(metro.__file__).parent.parent), str(self.app), str(self.app / 'log')),
            ],
            env=env,
            stdout=subprocess.PIPE,
            text=True,
        )
        self.addCleanup(flb_.stdout.close)
        server = int(flb_.stdout.readline())
        flb_.kill()
        flb_.wait()
        until = time.monotonic() + 5

        def there():
            try:
                return Path('/proc/%d/stat' % server).read_text().rsplit(')', 1)[1].split()[0] != 'Z'
            except OSError:
                return False

        while there() and time.monotonic() < until:
            time.sleep(0.02)
        left = there()
        try:
            os.killpg(server, 9)  # the stand-in's worker does not listen to its parent as Metro's do
        except ProcessLookupError:
            pass
        self.assertFalse(left, 'Metro is still there')

    def test_why_it_did_not_start(self):
        with self.assertRaisesRegex(OSError, 'ended while it started: Error: Cannot find module babel-preset-x'):
            self.start(self.node('print("starting\\n\\nError: Cannot find module babel-preset-x\\n  at y"); sys.exit(1)\n'))

    def test_a_port_that_somebody_takes_in_the_same_moment(self):
        """Two `flb dev` of two projects see the same free port. The one that loses takes the next; one that ends for another reason does not start again."""
        with socket.create_server(('127.0.0.1', 0)) as taken:
            ports, real = [taken.getsockname()[1]], metro.free_port
            with patch.object(metro, 'free_port', side_effect=lambda: ports.pop() if ports else real()):
                m = self.start(self.node(self.SERVES))
            self.addCleanup(m.end)
            self.assertNotEqual(m.port, taken.getsockname()[1])
            self.assertTrue(m.runs())
        with patch.object(metro, 'free_port', wraps=metro.free_port) as asked, self.assertRaises(OSError):
            self.start(self.node('sys.exit("no babel here")\n'))
        self.assertEqual(asked.call_count, 1)

    def test_react_natives_own_words_for_a_taken_port(self):
        """React Native's command line looks at the port itself, and ends before anything says EADDRINUSE."""
        ports, real = [metro.free_port()], metro.free_port
        first = ports[0]
        with patch.object(metro, 'free_port', side_effect=lambda: ports.pop() if ports else real()):
            m = self.start(
                self.node(
                    'if port == %d: sys.exit("error: Another process is running on port %%d. Please terminate this process and try again, or use another port with \\"--port\\"." %% port)\n%s'
                    % (first, self.SERVES)
                )
            )
        self.addCleanup(m.end)
        self.assertNotEqual(m.port, first)
        self.assertTrue(m.runs())

    def test_a_port_that_somebody_holds_is_left(self):
        with socket.create_server(('127.0.0.1', 0)) as s, patch.object(metro, 'PORTS', (s.getsockname()[1],)):
            self.assertNotEqual(metro.free_port(), s.getsockname()[1])


class SomebodyElsesMetro(unittest.TestCase):
    """flb dev against a Metro that the person started, and that ends in the middle."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.packager = Packager(self.root)
        self.addCleanup(self.packager.s.close)
        self.port = self.packager.port

    def test_only_this_projects_and_this_accounts_is_taken(self):
        """The JavaScript of another project, or of somebody else, is as wrong as an old one."""
        self.assertEqual(metro.running([self.root], (self.port,)), self.port)
        self.assertIsNone(metro.running([self.root / 'other', None], (self.port,)), "another project's")
        with patch.object(metro, '_of_this_account', return_value=False):
            self.assertIsNone(metro.running([self.root], (self.port,)), "another account's")

    def test_whether_it_is_still_there(self):
        gone = metro.gone
        self.assertFalse(gone([self.root], self.port))
        self.assertTrue(gone([self.root / 'other'], self.port), "another project's")
        with patch.object(metro, '_of_this_account', return_value=False):
            self.assertTrue(gone([self.root], self.port), "another account's")
        with socket.create_server(('127.0.0.1', 0)) as slow, patch.object(metro.urllib.request.OpenerDirector, 'open', side_effect=TimeoutError):
            self.assertFalse(gone([self.root], slow.getsockname()[1]), 'it is busy')
        with socket.create_server(('127.0.0.1', 0)) as s:
            port = s.getsockname()[1]
        self.assertTrue(gone([self.root], port))


@unittest.skipUnless(shutil.which('node'), 'no node here')
class Hook(unittest.TestCase):
    """The words that go into the app, run by node with a small React in their way."""

    def run_js(self, js):
        r = subprocess.run(
            [
                'node',
                '-e',
                '''
          const said = []; globalThis.__flb = s => said.push(JSON.parse(s)); globalThis.requestAnimationFrame = f => setTimeout(f, 1);
          const families = new Map(); const reg = (t, f) => { families.set(t, f); return t; };
          globalThis.__ReactRefresh = { getFamilyByType: t => families.get(t), performReactRefresh() { flush(); }, performFullRefresh() {} };
          const renderer = { scheduleRefresh(root, update) { change(root, update); } }; globalThis.__REACT_DEVTOOLS_GLOBAL_HOOK__ = { renderers: new Map([[1, renderer]]) };
          const modules = new Map(); globalThis.__r = () => {}; __r.getModules = () => modules; globalThis.__d = () => {}; let flush = () => {}, change = () => {};
          const state = { next: null, queue: { lastRenderedReducer: 0 } }, fiber = (type, more) => Object.assign({ type, elementType: type, memoizedState: null, child: null, sibling: null, return: null, alternate: null }, more);
          const own = (a, ...kids) => { a.child = kids[0] || null; kids.forEach((k, i) => { k.return = a; k.sibling = kids[i + 1] || null; }); return a; };
          function App() {} function Counter() {} function Library() {} const fApp = { current: App }, fCounter = { current: Counter }, fLibrary = { current: Library }; reg(App, fApp); reg(Counter, fCounter); reg(Library, fLibrary);
          modules.set(1, { isInitialized: true, verboseName: 'src/Counter.tsx', publicModule: { exports: { __esModule: true, Counter } } }); modules.set(2, { isInitialized: true, verboseName: 'node_modules/x/index.js', publicModule: { exports: { Library } } });
          const root = { current: own(fiber(null), own(fiber(App), fiber(Counter, { memoizedState: state }), fiber(Library, { memoizedState: state }))) }; const update = { updatedFamilies: new Set([fApp]), staleFamilies: new Set() };
          globalThis.globalEvalWithSourceUrl = code => (0, eval)(code); console.log = () => {}; const answer = eval(require('fs').readFileSync(0, 'utf8')); flush = () => renderer.scheduleRefresh(root, update);
          %s
          setTimeout(() => { process.stdout.write(JSON.stringify({ answer, said })); }, 300);'''
                % js,
            ],
            input=inspector.HOOK.read_text(),
            capture_output=True,
            text=True,
            timeout=20,
        )
        self.assertEqual(r.returncode, 0, r.stderr)
        d = json.loads(r.stdout)
        self.assertEqual(d['answer'], 'on')
        return d['said']

    def test_a_refresh_that_keeps_the_state(self):
        one, two = '__d(0, 7, [], "src/App.tsx");', '__d(0, 8, [], "src/w\u00f6rter \U0001f600.ts");'
        said = self.run_js('globalEvalWithSourceUrl(%s); globalEvalWithSourceUrl(%s); __ReactRefresh.performReactRefresh();' % (json.dumps(one), json.dumps(two)))
        self.assertEqual([s['k'] for s in said], ['refreshed', 'took', 'drawn'])
        self.assertEqual(said[1]['all'], [[refresh.Refresh._key(one), 1, 'src/App.tsx'], [refresh.Refresh._key(two), 2, 'src/w\u00f6rter \U0001f600.ts']])
        self.assertEqual((said[0]['evals'], said[2]['evals']), (2, 2))
        self.assertEqual(said[2]['roots'], [dict(mounted=True, anew=[], updated=['App'], again=[])])

    def test_a_refresh_is_told_before_the_page_is_drawn(self):
        """Drawing it can take seconds. Without this word flb took it for a file that no page uses yet."""
        said = self.run_js("change = () => { said.push({ k: 'drawing' }); }; __ReactRefresh.performReactRefresh();")
        self.assertEqual([s['k'] for s in said], ['refreshed', 'drawing', 'drawn'])

    def test_the_other_fiber_of_the_same_component_is_the_same_state(self):
        said = self.run_js(
            'change = r => { const old = r.current.child.child, now = fiber(Counter, { memoizedState: state, alternate: old }); own(r.current.child, now, old.sibling); }; __ReactRefresh.performReactRefresh();'
        )
        self.assertEqual(said[-1]['roots'][0]['anew'], [])

    def test_state_that_began_again_names_the_projects_components_only(self):
        said = self.run_js('change = r => own(r.current.child, fiber(Counter, { memoizedState: state }), fiber(Library, { memoizedState: state })); __ReactRefresh.performReactRefresh();')
        self.assertEqual(said[-1]['roots'][0]['anew'], ['Counter'])

    def test_a_component_that_nobody_registered_begins_again_with_each_save_of_its_file(self):
        """A bare React Native 0.88 project registers only what its files export: another function of the same name is new to React. A library's own one is the
        same function as before."""
        js = 'function Toggle() {} const old = Toggle; function Inner() {} root.current.child = null; own(root.current, own(fiber(App), fiber(old, { memoizedState: state }), fiber(Inner, { memoizedState: state }))); { const Toggle = { Toggle() {} }.Toggle; change = r => own(r.current.child, fiber(%s, { memoizedState: state }), fiber(Inner, { memoizedState: state })); } __ReactRefresh.performReactRefresh();'
        self.assertEqual(self.run_js(js % 'Toggle')[-1]['roots'][0]['anew'], ['Toggle'])
        self.assertEqual(self.run_js(js % 'old')[-1]['roots'][0]['anew'], [])

    def test_a_store_that_is_read_is_no_state_of_the_component(self):
        said = self.run_js('delete state.queue.lastRenderedReducer; change = r => own(r.current.child, fiber(Counter, { memoizedState: state })); __ReactRefresh.performReactRefresh();')
        self.assertEqual(said[-1]['roots'][0]['anew'], [])

    def test_what_an_error_took_away_and_the_mend_brought_back(self):
        said = self.run_js(
            'change = r => { r.current.child = null; }; __ReactRefresh.performReactRefresh(); change = r => own(r.current, own(fiber(App), fiber(Counter, { memoizedState: state }))); __ReactRefresh.performReactRefresh();'
        )
        self.assertEqual([[x['anew'] for x in s['roots']] for s in said if s['k'] == 'drawn'], [[[]], [['Counter']]])

    def test_a_page_that_is_gone_and_comes_back(self):
        said = self.run_js(
            'const page = root.current.child; change = r => { r.current.child = null; }; __ReactRefresh.performReactRefresh(); setTimeout(() => { change = () => {}; __ReactRefresh.performReactRefresh(); }, 80); setTimeout(() => { root.current.child = page; __ReactRefresh.performReactRefresh(); }, 170);'
        )
        self.assertEqual([s['empty'] for s in said if s['k'] == 'drawn'], [True, True, False])

    def test_the_error_page_is_no_page_of_the_app(self):
        """It is a root of its own. The app's root is empty while it shows, and the notes at the bottom of a page that is there have another name."""

        def up(js):
            return self.run_js(
                'function _LogBoxInspectorContainer() {} function LogBoxInspectorContainer() {} function LogBoxPolyfillDOM() {} function ErrorToastContainer() {} __REACT_DEVTOOLS_GLOBAL_HOOK__.getFiberRoots = () => new Set(roots); let roots = [root]; const page = (...kids) => ({ current: own(fiber(null), own(fiber(Library), ...kids)) }); %s; said.push({ up: eval(%s) });'
                % (js, json.dumps(inspector.App.UP))
            )[-1]['up']

        self.assertTrue(up(''))
        self.assertFalse(up('roots = [{ current: fiber(null) }]'))
        for name in ('_LogBoxInspectorContainer', 'LogBoxInspectorContainer', 'LogBoxPolyfillDOM', 'ErrorToastContainer'):
            self.assertFalse(up('roots = [{ current: fiber(null) }, page(fiber(%s))]' % name))
            self.assertTrue(up('roots = [root, page(fiber(%s))]' % name))
            self.assertTrue(up('roots = [page(fiber(App), fiber(%s))]' % name), 'beside the page')

    def test_a_component_with_other_hooks_is_named(self):
        said = self.run_js(
            'update.staleFamilies = new Set([fCounter]); change = r => own(r.current.child, fiber(Counter), fiber(Library, { memoizedState: state })); __ReactRefresh.performReactRefresh();'
        )
        self.assertEqual((said[-1]['roots'][0]['again'], said[-1]['roots'][0]['anew']), (['Counter'], []))

    def test_the_hook_is_the_same_when_it_is_asked_again(self):
        """The answer says how the app names what it ran. Another answer the second time, and flb waits for names that never come."""
        again = 'process.stdout.write; const second = eval(require("fs").readFileSync(%s, "utf8")); said.push({ k: "second", second });'
        with tempfile.NamedTemporaryFile('w', suffix='.js') as f:
            f.write(inspector.HOOK.read_text())
            f.flush()
            self.assertEqual(self.run_js(again % json.dumps(f.name))[-1]['second'], 'on')

    BARE = 'delete globalThis.__flbHook; delete globalThis.globalEvalWithSourceUrl; { const d = globalThis.__d; globalThis.ran = []; globalThis.__d = (...a) => { ran.push(a[1] + a[0]()); }; } eval(require("fs").readFileSync(%s, "utf8")); '

    def test_a_project_without_a_function_for_updates_names_them_by_their_text_too(self):
        """A bare React Native 0.88 has none, and Metro's client runs the code itself. By its number alone a module's newer text looked like the older one."""
        one = '__d(function () { return "a"; }, 7, [], "App.tsx");'
        client = 'globalThis.globalEvalWithSourceUrl ? globalEvalWithSourceUrl(%s, "u") : (0, eval)(%s); said.push({ k: "ran", ran });' % ((json.dumps(one),) * 2)
        with tempfile.NamedTemporaryFile('w', suffix='.js') as f:
            f.write(inspector.HOOK.read_text())
            f.flush()
            said = self.run_js(self.BARE % json.dumps(f.name) + client)
        self.assertEqual([s for s in said if s['k'] == 'took'][0]['all'], [[refresh.Refresh._key(one), 1, 'App.tsx']])
        self.assertEqual(next(s for s in said if s['k'] == 'ran')['ran'], ['7a'])

    def test_what_is_brought_runs_once_and_the_newest_text_of_each_module_alone(self):
        code = lambda n, word: '__d(function () { return "%s"; }, %d, [], "x%d.ts");' % (word, n, n)
        a, b, c = code(7, 'old'), code(7, 'new'), code(8, 'other')
        every = [[n, refresh.Refresh._key(x), x, 'u'] for n, x in ((7, a), (8, c), (7, b))]
        with tempfile.NamedTemporaryFile('w', suffix='.js') as f:
            f.write(inspector.HOOK.read_text())
            f.flush()
            said = self.run_js(
                self.BARE % json.dumps(f.name)
                + 'globalEvalWithSourceUrl(%s, "u"); const n = __flbHook.bring(%s), m = __flbHook.bring(%s); said.push({ k: "ran", ran, n: JSON.parse(n), m: JSON.parse(m) });'
                % (json.dumps(c), json.dumps(every), json.dumps(every))
            )
        last = next(s for s in said if s['k'] == 'ran')
        self.assertEqual(last['ran'], ['8other', '7new'])
        self.assertEqual((last['n'], last['m']), ({refresh.Refresh._key(a): 0, refresh.Refresh._key(b): 1, refresh.Refresh._key(c): 1},) * 2)

    def test_a_page_that_does_not_use_it_and_errors(self):
        said = self.run_js(
            'update.updatedFamilies = new Set([{ current: function Other() {} }]); __ReactRefresh.performReactRefresh(); console.error(new TypeError("no")); console.error("a warning"); console.error(Object.assign(new Error("syntax"), { preventSymbolication: true })); __ReactRefresh.performFullRefresh("why");'
        )
        self.assertFalse(said[-1]['roots'][0]['mounted'])
        self.assertEqual([(s['k'], s['name'], s['message']) for s in said if 'name' in s], [('thrown', 'TypeError', 'no'), ('uncompiled', 'Error', 'syntax')])
        self.assertIn(dict(k='full', reason='why'), said)


if __name__ == '__main__':
    unittest.main()
