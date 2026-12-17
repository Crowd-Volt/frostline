"""flmslc trust boundary (security: the MSL compiler runs outside the guest's Landlock domain, as the guest's own host user).

Pool tests, no compiler needed (compile_msl is replaced where a request is served):
- flmsl_service.kit_plugin: only the kit's root-owned copy whose digest matches meta.json; a plugin planted in the cache, a
  link, a foreign owner, a writable directory, a wrong digest or source are refused; start() never names the cache's plugin
  and never passes FLMSL_* through;
- flmsl_service.ensure_cache: STATE/flmsl/<receipt>/{req,tmp} are private real directories; a planted link is refused and
  nothing is created through it;
- flmslc serve: requests are untrusted (no link, FIFO or oversize file; identifier macros; name = key of the contents, else
  dropped with no result); results go through a pinned cache descriptor with O_EXCL|O_NOFOLLOW, so a link in the cache
  cannot redirect a write; each request compiles in its own scratch in CACHE/tmp; the compile worker has no socket of any kind (seccomp), no
  system call from 463 up, and the cache keeps a byte cap, shared ones within their rescan windows;
  the prelude is precompiled by a confined child into CACHE/pch, which workers read and never write; a new cache prewarms
  from the newest other cache's kept requests, each read and compiled as untrusted as any request;
- run.py msl_request_folder: the grant is refused for a link or a foreign directory anywhere from STATE/flmsl to req/, and
  without the guest write guard; source_guard.checked_output refuses a grant through a non-root link.
"""
import contextlib
import errno
import hashlib
import importlib.util
import io
import json
import os
import resource
import signal
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[3]
MSL = ROOT / 'runtime/indium-metal/msl'


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


FS = _load('flmsl_service_under_test', MSL / 'flmsl_service.py')
FC = _load('flmslc_under_test', MSL / 'flmslc.py')
SG = _load('source_guard_under_test', ROOT / 'runtime/arm-cpu-query/source_guard.py')
UID = os.getuid()
ME = (0, UID)   # the tests' stand-in for root: the files are this user's


def sha(b):
    return hashlib.sha256(b).hexdigest()


class Tmp(unittest.TestCase):
    def setUp(self):
        self.old_umask = os.umask(0o022)
        self.td = Path(tempfile.mkdtemp(prefix='flt-'))
        os.chmod(self.td, 0o755)

    def tearDown(self):
        os.umask(self.old_umask)
        subprocess.run(['rm', '-rf', '--', str(self.td)], check=False)


class KitPlugin(Tmp):
    PLUGIN = b'\x7fELF fake plugin'

    def setUp(self):
        super().setUp()
        # The pool's temp folders (/tmp/fpc-*/wN) are not a root-owned chain; only the directories ABOVE this test's folder are
        # taken as trusted here. Every directory inside the test kit still goes through the real check.
        above, p = set(), self.td.parent
        while True:
            st = os.stat(p)
            above.add((st.st_dev, st.st_ino))
            if p == p.parent:
                break
            p = p.parent
        real = FS._trusted_dir
        patcher = mock.patch.object(FS, '_trusted_dir', side_effect=lambda st, owners: (st.st_dev, st.st_ino) in above or real(st, owners))
        patcher.start()
        self.addCleanup(patcher.stop)

    def kit(self, plugin=PLUGIN, meta=None):
        home = self.td / 'kit'
        d = home / 'prebuilt-native' / FS.plugin_dir_name(MSL)
        d.mkdir(parents=True)
        for p in (home, home / 'prebuilt-native', d):
            os.chmod(p, 0o755)
        (d / 'flmsl-plugin.so').write_bytes(plugin)
        doc = {'step': 'flmsl-plugin', 'source_sha256': sha((MSL / 'flmsl-plugin.cpp').read_bytes()), 'sha256': sha(plugin)}
        doc.update(meta or {})
        (d / 'meta.json').write_text(json.dumps(doc))
        for f in ('flmsl-plugin.so', 'meta.json'):
            os.chmod(d / f, 0o644)
        return home, d

    def test_the_kit_plugin_is_accepted(self):
        home, d = self.kit()
        self.assertEqual(FS.kit_plugin(home, MSL, owners=ME), str(d.resolve() / 'flmsl-plugin.so'))

    def test_a_plugin_the_launch_user_owns_is_refused(self):
        home, _ = self.kit()
        with self.assertRaises(FS.Refused):
            FS.kit_plugin(home, MSL)   # root only: the guest runs as this user

    def test_a_directory_of_another_owner_is_untrusted(self):
        st, real = os.stat(self.td), FS._trusted_dir_real
        self.assertTrue(real(st, ME))
        self.assertFalse(real(st, (0,)) if UID else real(st, (12345,)))

    def test_wrong_digest_or_source_is_refused(self):
        home, d = self.kit(meta={'sha256': '0' * 64})
        with self.assertRaisesRegex(FS.Refused, 'digest'):
            FS.kit_plugin(home, MSL, owners=ME)
        (d / 'meta.json').write_text(json.dumps({'step': 'flmsl-plugin', 'source_sha256': '1' * 64, 'sha256': sha(self.PLUGIN)}))
        with self.assertRaisesRegex(FS.Refused, 'source'):
            FS.kit_plugin(home, MSL, owners=ME)

    def test_a_linked_plugin_file_is_refused(self):
        home, d = self.kit()
        real = self.td / 'elsewhere.so'
        real.write_bytes(self.PLUGIN)
        os.unlink(d / 'flmsl-plugin.so')
        os.symlink(real, d / 'flmsl-plugin.so')
        with self.assertRaises(FS.Refused):
            FS.kit_plugin(home, MSL, owners=ME)

    def test_writable_directory_or_file_is_refused(self):
        home, d = self.kit()
        os.chmod(d, 0o775)
        with self.assertRaisesRegex(FS.Refused, 'untrusted directory'):
            FS.kit_plugin(home, MSL, owners=ME)
        os.chmod(d, 0o755)
        os.chmod(d / 'flmsl-plugin.so', 0o664)
        with self.assertRaisesRegex(FS.Refused, 'untrusted kit file'):
            FS.kit_plugin(home, MSL, owners=ME)

    def test_start_never_uses_a_plugin_planted_in_the_cache(self):
        home, d = self.kit()
        state = self.td / 'state'
        state.mkdir(mode=0o755)
        cache = FS.ensure_cache(state, FS.cache_dir(state, MSL))
        planted = cache / 'flmsl-plugin.so'
        planted.write_bytes(b'guest code')
        seen = {}

        def popen(argv, env, **kw):
            seen.update(argv=argv, env=env)
            return mock.Mock()
        with mock.patch.dict(os.environ, {'FLMSL_PLUGIN': str(planted), 'FLMSL_OPT': '/tmp/evil-opt'}), \
                mock.patch.object(FS, 'kit_plugin', side_effect=lambda h, m, owners=(0,): FS.__dict__['_real_kit_plugin'](h, m, owners=ME)), \
                mock.patch.object(FS.subprocess, 'Popen', side_effect=popen):
            FS.start(MSL, state, home)
        argv, env = seen['argv'], seen['env']
        self.assertEqual(argv[argv.index('--plugin') + 1], str(d.resolve() / 'flmsl-plugin.so'))
        self.assertNotIn(str(planted), ' '.join(argv))
        self.assertFalse([k for k in env if k.startswith('FLMSL_')])
        self.assertEqual(env['TMPDIR'], str(cache / 'tmp'))

    def test_start_refuses_without_the_kit_plugin(self):
        state = self.td / 'state'
        state.mkdir(mode=0o755)
        with mock.patch.object(FS.subprocess, 'Popen') as popen, self.assertRaises(FS.Refused):
            FS.start(MSL, state, self.td / 'nokit')
        popen.assert_not_called()

    def test_check_reports_the_missing_plugin(self):
        r = FS.check(MSL, self.td / 'nokit')
        self.assertFalse(r['usable'])
        self.assertIn('plugin', r['hint'] if not r['missing'] else r['plugin'])


FS._real_kit_plugin = FS.kit_plugin
FS._trusted_dir_real = FS._trusted_dir


class Cache(Tmp):
    def state(self):
        s = self.td / 'state'
        s.mkdir(mode=0o755)
        return s

    def test_cache_is_made_private_under_state_flmsl(self):
        s = self.state()
        cache = FS.ensure_cache(s, FS.cache_dir(s, MSL))
        self.assertEqual(cache.parent, s / 'flmsl')
        for p in (s / 'flmsl', cache, cache / 'req', cache / 'tmp'):
            st = os.lstat(p)
            self.assertTrue(stat.S_ISDIR(st.st_mode))
            self.assertEqual(stat.S_IMODE(st.st_mode), 0o700)
        self.assertNotIn('tmp', FS.cache_dir(s, MSL).relative_to(s).parts[:1])   # not in the guest's STATE/tmp

    def test_planted_links_are_refused_and_nothing_is_made_through_them(self):
        for where in ('flmsl', 'receipt', 'req'):
            s = self.state()
            cache = FS.cache_dir(s, MSL)
            target = self.td / ('target-' + where)
            target.mkdir()
            if where == 'flmsl':
                os.symlink(target, s / 'flmsl')
            else:
                (s / 'flmsl').mkdir(mode=0o700)
                if where == 'receipt':
                    os.symlink(target, cache)
                else:
                    cache.mkdir(mode=0o700)
                    os.symlink(target, cache / 'req')
            with self.assertRaises(OSError, msg=where):
                FS.ensure_cache(s, cache)
            self.assertEqual(list(target.iterdir()), [], where)
            subprocess.run(['rm', '-rf', '--', str(s)], check=True)

    def test_a_shared_directory_is_refused(self):
        s = self.state()
        cache = FS.cache_dir(s, MSL)
        (s / 'flmsl').mkdir(mode=0o700)
        cache.mkdir()
        os.chmod(cache, 0o777)
        with self.assertRaises(FS.Refused):
            FS.ensure_cache(s, cache)

    def test_the_cache_must_be_state_flmsl_receipt(self):
        s = self.state()
        for bad in (s / 'tmp' / ('flmsl-' + FS.receipt(MSL)), s / 'flmsl' / 'x' / FS.receipt(MSL), s / 'flmsl' / '..'):
            with self.assertRaises(FS.Refused):
                FS.ensure_cache(s, bad)


def request(source, macros=None):
    macros = macros or {}
    return FC.request_key(source, macros), json.dumps({'source': source, 'macros': macros})


class Requests(Tmp):
    def req(self):
        r = self.td / 'req'
        r.mkdir(mode=0o700, exist_ok=True)
        return os.open(r, os.O_RDONLY | os.O_DIRECTORY)

    def test_the_layers_key_is_recomputed(self):
        # FLIndiumMetal.mm fl_msl_key: sha256(source + "\n<k>=<v>" for sorted k)
        self.assertEqual(FC.request_key('src', {'B': '2', 'A': '1'}), sha(b'src\nA=1\nB=2'))
        self.assertEqual(FS.request_key('src', {'B': '2', 'A': '1'}), FC.request_key('src', {'B': '2', 'A': '1'}))
        fd = self.req()
        try:
            key, body = request('kernel void f() {}', {'N': '4'})
            (self.td / 'req' / (key + '.json')).write_text(body)
            self.assertEqual(FC.read_request(fd, key + '.json'), (key, 'kernel void f() {}', {'N': '4'}))
        finally:
            os.close(fd)

    def test_a_request_under_another_key_is_refused(self):
        fd = self.req()
        try:
            key, body = request('kernel void f() {}')
            other = request('kernel void g() {}')[0]
            (self.td / 'req' / (other + '.json')).write_text(body)
            with self.assertRaisesRegex(ValueError, 'key'):
                FC.read_request(fd, other + '.json')
        finally:
            os.close(fd)

    def test_link_fifo_oversize_and_bad_macros_are_refused(self):
        fd = self.req()
        try:
            key, body = request('kernel void f() {}')
            outside = self.td / 'outside.json'
            outside.write_text(body)
            os.symlink(outside, self.td / 'req' / (key + '.json'))
            with self.assertRaises(OSError) as e:
                FC.read_request(fd, key + '.json')
            self.assertEqual(e.exception.errno, errno.ELOOP)
            os.unlink(self.td / 'req' / (key + '.json'))
            os.mkfifo(self.td / 'req' / (key + '.json'))
            old = signal.signal(signal.SIGALRM, lambda *a: (_ for _ in ()).throw(TimeoutError('FIFO open blocked')))
            signal.alarm(5)
            try:
                with self.assertRaisesRegex(ValueError, 'regular'):
                    FC.read_request(fd, key + '.json')
            finally:
                signal.alarm(0)
                signal.signal(signal.SIGALRM, old)
            os.unlink(self.td / 'req' / (key + '.json'))
            big = 'x' * (FC.MAX_REQUEST + 1)
            bkey, bbody = request(big)
            (self.td / 'req' / (bkey + '.json')).write_text(bbody)
            with self.assertRaisesRegex(ValueError, 'bytes'):
                FC.read_request(fd, bkey + '.json')
            real_fstat = os.fstat
            with mock.patch.object(FC.os, 'fstat', side_effect=lambda f: os.stat_result((stat.S_IFREG | 0o644,) + tuple(real_fstat(f))[1:6] + (10,) + tuple(real_fstat(f))[7:])):
                with self.assertRaisesRegex(ValueError, 'larger'):   # grew after fstat: the read is capped too
                    FC.read_request(fd, bkey + '.json')
            for macros in ({'-fplugin=/x.so': '1'}, {'A': 1}, ['A']):
                src = 'kernel void f() {}'
                mkey = FC.request_key(src, macros) if isinstance(macros, dict) and all(isinstance(v, str) for v in macros.values()) else key
                (self.td / 'req' / (mkey + '.json')).write_text(json.dumps({'source': src, 'macros': macros}))
                with self.assertRaisesRegex(ValueError, 'macros', msg=repr(macros)):
                    FC.read_request(fd, mkey + '.json')
            with self.assertRaisesRegex(ValueError, 'name'):
                FC.read_request(fd, '../x.json')
        finally:
            os.close(fd)


def _fake_compile_record(entry):
    """In the compile worker (Landlock: writes only its request's scratch): one JSON line per compile in compiles.jsonl
    there, which _keep_records moves to CACHE/tmp before the scratch goes."""
    with open(os.path.join(FC.tempfile.gettempdir(), 'compiles.jsonl'), 'a') as f:
        f.write(json.dumps(entry) + '\n')


_DROP = FC._drop_scratch


def _keep_records(scratch, log):
    for name in ('compiles.jsonl', 'grandchild.pid'):
        made = Path(scratch) / name
        with contextlib.suppress(PermissionError):   # a swept scratch shut by its mode: nothing of ours in it
            if made.is_file():
                with open(Path(scratch).parent / name, 'a') as f:
                    f.write(made.read_text())
    _DROP(scratch, log)


class Serve(Tmp):
    """serve() for real on a temporary cache, one scan (the watch's wait ends it), compile_msl replaced. The replacement runs
    in the real compile worker (fork, limits, Landlock), so it records what it saw in CACHE/tmp/compiles.jsonl."""

    def cache(self):
        c = self.td / 'cache'
        c.mkdir(mode=0o700)
        (c / 'req').mkdir(mode=0o700)
        return c

    def fake_clang(self, script='printf "%s\\n" "$@" > "$out"'):
        """A stand-in clang for prepare_pch: sh, writing its last argument (the .pch). Its prefix (tool/) is what
        sandbox_roots adds for it, outside the folders the Landlock tests probe."""
        tool = self.td / 'tool' / 'bin'
        tool.mkdir(parents=True, exist_ok=True)
        clang, text = tool / 'clang', '#!/bin/sh\nfor out; do :; done\n' + script + '\n'
        if not clang.exists() or clang.read_text() != text:   # the same clang keeps its stamp (prepare_pch names it)
            clang.write_text(text)
            clang.chmod(0o755)
        return str(clang)

    def serve(self, cache, compile_result=None, compile_error=None, compile_fn=None, extra=(), clang=None):
        class Stop(Exception):
            pass

        class FakeWatch:
            def drain(self):
                return False, False

            def wait(self, **kw):
                raise Stop()

            def close(self):
                pass

        class FakeWM:
            IN_CREATE, IN_MOVED_TO = 0x100, 0x80

            def PathWatch(self, targets):
                return FakeWatch()

        def fake_compile(src, macros=None, **kw):
            req = os.path.join(os.path.dirname(os.path.dirname(FC.tempfile.gettempdir())), 'req')
            _fake_compile_record({'src': src, 'macros': macros, 'tmp': FC.tempfile.gettempdir(), 'limited': FC.LIMITED,
                                  'claimed': not any(os.path.lexists(os.path.join(req, n)) for n in [FC.request_key(src, macros or {}) + '.json'])})
            if compile_fn:
                return compile_fn(src, macros)
            if compile_error:
                raise FC.CompileError(compile_error)
            return compile_result or b'MTLB', {}, []
        with mock.patch.object(FC, '_load_watch_module', return_value=FakeWM()), \
                mock.patch.object(FC, '_drop_scratch', side_effect=_keep_records), \
                mock.patch.object(FC, 'compile_msl', side_effect=fake_compile), mock.patch.dict(os.environ), \
                mock.patch.object(FC.tempfile, 'tempdir', None), mock.patch.dict(FC.PCH), \
                mock.patch.object(FC, 'CLANG', clang or self.fake_clang()):
            for e in extra:
                e.start()
            try:
                FC.serve(str(cache), '/kit/flmsl-plugin.so')
            except Stop:
                rec = cache / 'tmp' / 'compiles.jsonl'
                return [json.loads(l) for l in rec.read_text().splitlines()] if rec.exists() else []
            finally:
                for e in extra:
                    e.stop()
        raise AssertionError('serve returned')

    def results(self, c):
        return sorted(p.name for p in c.iterdir() if p.name not in ('req', 'tmp', 'pch', 'serve.log'))

    def test_a_valid_request_compiles_in_the_cache_scratch(self):
        c = self.cache()
        key, body = request('kernel void f() {}')
        (c / 'req' / (key + '.json')).write_text(body)
        compiles = self.serve(c)
        own = Path(compiles[0]['tmp'])
        self.assertEqual(own.parent, c / 'tmp')
        self.assertFalse(own.exists())
        self.assertTrue(compiles[0]['limited'])
        self.assertEqual(FC.PLUGIN, '/kit/flmsl-plugin.so')
        self.assertEqual((c / (key + '.metallib')).read_bytes(), b'MTLB')
        self.assertFalse((c / 'req' / (key + '.json')).exists())

    def test_a_link_in_the_cache_cannot_redirect_a_result_write(self):
        c = self.cache()
        key, body = request('kernel void f() { bad }')
        (c / 'req' / (key + '.json')).write_text(body)
        victims = {}
        for ext in ('.metal', '.macros.json', '.err'):
            v = self.td / ('victim' + ext)
            v.write_text('host file')
            os.symlink(v, c / (key + ext))
            victims[ext] = v
        os.symlink(self.td / 'victim-tmp', c / ('.%s.metal.%d.tmp' % (key, os.getpid())))
        self.serve(c, compile_error='expected failure')
        for ext, v in victims.items():
            self.assertEqual(v.read_text(), 'host file', ext)
            self.assertFalse((c / (key + ext)).is_symlink(), ext)
        self.assertEqual((c / (key + '.metal')).read_text(), 'kernel void f() { bad }')
        self.assertEqual((c / (key + '.err')).read_text(), 'expected failure')
        self.assertFalse((self.td / 'victim-tmp').exists())

    def test_an_untrusted_request_is_dropped_without_a_result(self):
        c = self.cache()
        key, body = request('kernel void f() {}')
        other = request('kernel void g() {}')[0]
        (c / 'req' / (other + '.json')).write_text(body)
        outside = self.td / 'outside.json'
        outside.write_text(body)
        os.symlink(outside, c / 'req' / (key + '.json'))
        (c / 'req' / ('%s.json.123.tmp' % key)).write_text('partial')
        compiles = self.serve(c)
        self.assertEqual(compiles, [])
        self.assertEqual(self.results(c), [])
        self.assertEqual(sorted(p.name for p in (c / 'req').iterdir()), ['%s.json.123.tmp' % key])
        self.assertEqual(outside.read_text(), body)
        self.assertIn('BADREQ', (c / 'serve.log').read_text())

    def test_serve_refuses_a_linked_or_shared_cache(self):
        c = self.cache()
        link = self.td / 'link'
        os.symlink(c, link)
        with self.assertRaises(OSError):
            self.serve(link)
        os.chmod(c, 0o777)
        with self.assertRaises(PermissionError):
            self.serve(c)

    def test_serve_takes_the_plugin_only_as_an_argument(self):
        with mock.patch.object(FC, 'serve') as serve:
            FC.main(['serve', '/c', '--plugin', '/kit/p.so'])
            serve.assert_called_once_with('/c', '/kit/p.so')
            serve.reset_mock()
            with self.assertRaises(SystemExit):
                FC.main(['serve', '/c'])
            serve.assert_not_called()


class Hostile(Serve):
    """Review #1514 F1/F2/N1/N5: nothing a request does stops the service, replays into a later service, runs without limits
    or reads outside the toolchain."""

    def two(self, c, first_name, first_body):
        (c / 'req' / first_name).write_text(first_body)
        key, body = request('kernel void ok() {}')
        (c / 'req' / ('f' * 64 + '.json')).write_text('x')   # sorted after: the scan goes on past the hostile one
        (c / 'req' / (key + '.json')).write_text(body)
        return key

    def test_a_nested_json_request_under_a_name_that_is_not_its_key_does_not_stop_the_service(self):
        c = self.cache()
        name = '0' * 64 + '.json'
        key = self.two(c, name, '[' * 200000)
        compiles = self.serve(c)
        self.assertEqual([x['src'] for x in compiles], ['kernel void ok() {}'])
        self.assertTrue((c / (key + '.metallib')).exists())
        self.assertEqual(sorted(p.name for p in (c / 'req').iterdir()), [], 'every request is claimed, the hostile one too')
        self.assertNotIn(name[:64] + '.err', self.results(c))
        self.assertIn('BADREQ 0000000000000000', (c / 'serve.log').read_text())

    def test_a_name_that_is_not_a_request_is_left_alone_and_nothing_is_compiled_for_it(self):
        c = self.cache()
        for name in ('junk.json', 'A' * 64 + '.json', '0' * 63 + '.json', '0' * 64 + '.json.tmp'):
            (c / 'req' / name).write_text('[' * 200000)
        self.assertEqual(self.serve(c), [])
        self.assertEqual(self.results(c), [])
        self.assertEqual(len(list((c / 'req').iterdir())), 4)

    def test_the_request_is_strict_utf8_json(self):
        src = 'kernel void f() {}'
        key = FC.request_key(src, {})
        body = json.dumps({'source': src, 'macros': {}})
        self.assertEqual(FC.parse_request(key + '.json', body.encode())[1], src)
        for bad in (body.encode('utf-16'), body.encode('utf-16-le'), body.encode('utf-32'), b'\xff' + body.encode()):
            with self.assertRaises(ValueError):   # UnicodeDecodeError is a ValueError
                FC.parse_request(key + '.json', bad)
        with self.assertRaises(RecursionError):   # the caller (the compile worker) catches it per request
            FC.parse_request(key + '.json', b'[' * 200000)

    def test_a_pathological_request_of_16_mib_is_refused_within_a_second_or_two(self):
        """Review #1514 r2 R1: the old depth pre-pass was quadratic on unterminated strings (~1 h at 1 MiB).

        The bound is on CPU, the service's own and its parse worker's (reaped before serve goes back to waiting): a quadratic
        pass is CPU. Wall time is not: on a loaded check runner it waited for a CPU, 3.9 s for a refusal that takes 0.3 s of
        CPU on arm64 and 0.1 s idle (12-10)."""

        def cpu() -> float:
            own, workers = resource.getrusage(resource.RUSAGE_SELF), resource.getrusage(resource.RUSAGE_CHILDREN)
            return own.ru_utime + own.ru_stime + workers.ru_utime + workers.ru_stime

        n = FC.MAX_REQUEST
        shapes = {'escaped quotes': b'\\"' * (n // 2), 'one open string': b'"' + b'\\"' * (n // 2 - 1), 'brackets': b'[' * n,
                  'quotes': b'"' * n, 'string of brackets': b'"' + b'[' * (n - 1)}
        for label, data in shapes.items():
            with self.subTest(shape=label):
                self.assertLessEqual(len(data), n)
                c = self.cache()
                name = '2' * 64 + '.json'
                (c / 'req' / name).write_bytes(data)
                t0 = cpu()
                self.assertEqual(self.serve(c), [])
                took = cpu() - t0
                self.assertLess(took, 3.0, label)
                self.assertFalse((c / 'req' / name).exists())
                self.assertEqual(self.results(c), [])
                self.assertIn('BADREQ 2222222222222222', (c / 'serve.log').read_text())
                subprocess.run(['rm', '-rf', str(c)], check=True)

    def test_the_request_is_parsed_in_the_worker_not_the_service(self):
        c = self.cache()
        key, body = request('kernel void f() {}')
        (c / 'req' / (key + '.json')).write_text(body)
        real = FC.parse_request

        def watched(name, data):
            _fake_compile_record({'parse_pid': os.getpid(), 'limited': FC.LIMITED})
            return real(name, data)
        compiles = self.serve(c, extra=[mock.patch.object(FC, 'parse_request', side_effect=watched)])
        self.assertNotEqual(compiles[0]['parse_pid'], os.getpid())
        self.assertTrue(compiles[0]['limited'])
        self.assertTrue((c / (key + '.metallib')).exists())

    def test_a_parser_crash_is_caught_and_the_request_is_gone(self):
        c = self.cache()
        name = '1' * 64 + '.json'
        key = self.two(c, name, '[' * 200000)
        self.serve(c)
        self.assertTrue((c / (key + '.metallib')).exists())
        self.assertFalse((c / 'req' / name).exists())
        self.assertIn("BADREQ 1111111111111111 'RecursionError", (c / 'serve.log').read_text())   # caught per request, in the worker

    def test_bad_macro_names_under_the_requests_own_key_get_an_err(self):
        c = self.cache()
        key, body = request('kernel void f() {}', {'1bad': 'x'})
        (c / 'req' / (key + '.json')).write_text(body)
        self.assertEqual(self.serve(c), [])
        self.assertEqual(self.results(c), [key + '.err'])

    def test_a_library_larger_than_the_cap_is_a_compile_error(self):
        c = self.cache()
        key, body = request('kernel void f() {}', {'N': '1'})
        (c / 'req' / (key + '.json')).write_text(body)
        self.serve(c, compile_result=b'M' * 5000, extra=[mock.patch.object(FC, 'MAX_LIBRARY', 4096)])
        self.assertEqual(self.results(c), [key + '.err', key + '.macros.json', key + '.metal'])
        self.assertIn('larger than 4096', (c / (key + '.err')).read_text())
        self.assertEqual((c / (key + '.metal')).read_text(), 'kernel void f() {}')
        self.assertEqual(json.loads((c / (key + '.macros.json')).read_text()), {'N': '1'})

    def test_the_service_reads_at_most_the_output_cap_from_the_worker(self):
        c = self.cache()
        key, body = request('kernel void f() {}')
        (c / 'req' / (key + '.json')).write_text(body)
        self.serve(c, compile_result=b'M' * 50000, extra=[mock.patch.object(FC, 'MAX_WORKER_OUTPUT', 4096)])
        self.assertEqual(self.results(c), [])
        self.assertIn('more than 4096 bytes', (c / 'serve.log').read_text())

    def test_a_worker_answer_for_another_key_is_not_written(self):
        c = self.cache()
        key, body = request('kernel void f() {}')
        (c / 'req' / (key + '.json')).write_text(body)
        real = FC.parse_request
        self.serve(c, extra=[mock.patch.object(FC, 'parse_request', side_effect=lambda n, d: ('e' * 64,) + real(n, d)[1:])])
        self.assertEqual(self.results(c), [])
        self.assertIn('another key', (c / 'serve.log').read_text())

    def test_the_request_is_claimed_before_it_is_compiled(self):
        c = self.cache()
        key, body = request('kernel void f() {}')
        (c / 'req' / (key + '.json')).write_text(body)
        compiles = self.serve(c, compile_error='x')
        self.assertTrue(compiles[0]['claimed'], 'a crash or hang mid-compile must not be replayed by a later service')

    def test_a_failed_result_write_is_logged_not_fatal(self):
        c = self.cache()
        bad, body = request('kernel void a() {}')
        (c / 'req' / (bad + '.json')).write_text(body)
        good, body = request('kernel void b() {}')
        (c / 'req' / (good + '.json')).write_text(body)
        real = FC._write_at

        def full(dir_fd, name, data):
            if name.startswith(bad):
                raise OSError(errno.ENOSPC, 'No space left on device')
            return real(dir_fd, name, data)
        self.serve(c, extra=[mock.patch.object(FC, '_write_at', side_effect=full)])
        self.assertEqual(self.results(c), [good + '.json', good + '.metallib'])
        self.assertIn('WRITEFAIL ' + bad[:16], (c / 'serve.log').read_text())

    def test_a_crash_while_reading_or_forking_is_not_fatal(self):
        c = self.cache()
        key, body = request('kernel void f() {}')
        (c / 'req' / (key + '.json')).write_text(body)
        self.serve(c, extra=[mock.patch.object(FC, 'read_request_bytes', side_effect=MemoryError('x'))])
        self.assertFalse((c / 'req' / (key + '.json')).exists())
        self.assertIn('BADREQ ' + key[:16], (c / 'serve.log').read_text())   # caught per request, not by the loop
        (c / 'req' / (key + '.json')).write_text(body)
        self.serve(c, extra=[mock.patch.object(FC, '_compile_isolated', side_effect=OSError(errno.EAGAIN, 'fork'))])
        self.assertFalse((c / 'req' / (key + '.json')).exists())
        self.assertEqual(self.results(c), [])
        self.assertIn('TRANSIENT ' + key[:16], (c / 'serve.log').read_text())

    def test_a_request_another_service_claimed_first_is_not_compiled_twice(self):
        c = self.cache()
        key, body = request('kernel void f() {}')
        (c / 'req' / (key + '.json')).write_text(body)
        real = os.unlink

        def race(name, dir_fd=None):   # the other service on this cache unlinks it between our read and our claim
            real(name, dir_fd=dir_fd)
            raise FileNotFoundError(errno.ENOENT, 'gone', name)
        self.assertEqual(self.serve(c, extra=[mock.patch.object(FC.os, 'unlink', side_effect=race)]), [])
        self.assertEqual(self.results(c), [])
        self.assertIn('TAKEN ' + key[:16], (c / 'serve.log').read_text())

    def test_a_failed_log_write_is_not_fatal(self):
        class Full:
            def write(self, text):
                raise OSError(errno.ENOSPC, 'No space left on device')
        FC._log(Full(), 'x')

    def test_a_crash_inside_the_loop_skips_the_request(self):
        c = self.cache()
        key, body = request('kernel void f() {}')
        (c / 'req' / (key + '.json')).write_text(body)
        self.serve(c, extra=[mock.patch.object(FC, 'serve_one', side_effect=MemoryError())])
        self.assertFalse((c / 'req' / (key + '.json')).exists())
        self.assertIn('ERROR', (c / 'serve.log').read_text())

    def test_a_transient_failure_caches_no_err(self):
        for exc in (FC.Transient('step timed out'), MemoryError(), OSError(errno.ENOSPC, 'full'), RuntimeError('killed')):
            with self.subTest(exc=type(exc).__name__):
                c = self.cache()
                key, body = request('kernel void f() {}')
                (c / 'req' / (key + '.json')).write_text(body)

                def boom(src, macros, exc=exc):
                    raise exc
                self.serve(c, compile_fn=boom)
                self.assertEqual(self.results(c), [])
                self.assertIn('TRANSIENT ' + key[:16], (c / 'serve.log').read_text())
                subprocess.run(['rm', '-rf', str(c)], check=True)

    def test_a_step_killed_by_a_signal_or_out_of_memory_is_transient_and_an_exit_1_is_a_compile_error(self):
        with self.assertRaises(FC.Transient):
            FC.run([sys.executable, '-c', 'import os, signal; os.kill(os.getpid(), signal.SIGKILL)'])
        with self.assertRaises(FC.Transient):
            FC.run([sys.executable, '-c', 'import sys; sys.stderr.write("LLVM ERROR: out of memory"); sys.exit(1)'])
        with self.assertRaises(FC.CompileError) as e:
            FC.run([sys.executable, '-c', 'import sys; sys.stderr.write("error: x"); sys.exit(1)'])
        self.assertNotIsInstance(e.exception, FC.Transient)
        with self.assertRaises(FC.Transient):
            FC.run([str(self.td / 'missing-tool')])

    def test_bad_macros_under_its_own_key_get_a_fast_err_and_under_another_key_nothing(self):
        c = self.cache()
        src, macros = 'kernel void f() {}', {'1BAD': '1'}
        key = FC.request_key(src, macros)
        (c / 'req' / (key + '.json')).write_text(json.dumps({'source': src, 'macros': macros}))
        other = '2' * 64
        (c / 'req' / (other + '.json')).write_text(json.dumps({'source': src, 'macros': macros}))
        self.assertEqual(self.serve(c), [])
        self.assertEqual(self.results(c), [key + '.err'])

    # ---- the compile worker's limits (F2)
    def test_a_step_has_a_wall_timeout_and_its_process_group_is_killed(self):
        c = self.cache()
        key, body = request('kernel void f() {}')
        (c / 'req' / (key + '.json')).write_text(body)
        pidfile = c / 'tmp' / 'grandchild.pid'

        def slow(src, macros):
            FC.run([sys.executable, '-c', 'import os, sys, time\nif os.fork() == 0:\n    open(sys.argv[1], "w").write(str(os.getpid())); time.sleep(60)\ntime.sleep(60)',
                    os.path.join(FC.tempfile.gettempdir(), 'grandchild.pid')])
            return b'MTLB', {}, []
        t0 = time.monotonic()
        self.serve(c, compile_fn=slow, extra=[mock.patch.object(FC, 'STEP_TIMEOUT', 2), mock.patch.object(FC, 'REQUEST_TIMEOUT', 15)])
        self.assertLess(time.monotonic() - t0, 12)
        self.assertEqual(self.results(c), [])
        self.assertIn('timed out after 2 s', (c / 'serve.log').read_text())
        pid = int(pidfile.read_text())
        for _ in range(50):
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                break
            time.sleep(0.1)
        else:
            self.fail('a step\'s child outlived the request')

    def test_a_request_has_a_wall_timeout_for_the_python_passes_too(self):
        c = self.cache()
        key, body = request('kernel void f() {}')
        (c / 'req' / (key + '.json')).write_text(body)

        def spin(src, macros):
            while True:
                pass
        t0 = time.monotonic()
        self.serve(c, compile_fn=spin, extra=[mock.patch.object(FC, 'REQUEST_TIMEOUT', 2)])
        self.assertLess(time.monotonic() - t0, 20)
        self.assertEqual(self.results(c), [])
        self.assertIn('request timed out', (c / 'serve.log').read_text())

    def test_the_worker_has_a_memory_limit(self):
        c = self.cache()
        key, body = request('kernel void f() {}')
        (c / 'req' / (key + '.json')).write_text(body)

        def hog(src, macros):
            import mmap, resource
            _fake_compile_record({'as': resource.getrlimit(resource.RLIMIT_AS)[0]})
            mmap.mmap(-1, 3 << 30)   # lazily backed: only the limit can refuse it
            return b'MTLB', {}, []
        compiles = self.serve(c, compile_fn=hog, extra=[mock.patch.object(FC, 'STEP_MEMORY', 2 << 30)])
        self.assertEqual(compiles[-1]['as'], 2 << 30)
        self.assertEqual(self.results(c), [])
        self.assertIn('TRANSIENT', (c / 'serve.log').read_text())

    def test_a_cap_counts_a_block_for_every_result_file(self):
        c = self.cache()
        for i in range(12):
            key, body = request('kernel void e%d() {}' % i)
            (c / 'req' / (key + '.json')).write_text(body)
        self.serve(c, compile_error='no', extra=[mock.patch.object(FC, 'CACHE_CAP', 8 * 3 * 4096)])
        files = self.results(c)
        self.assertLessEqual(len(files) * 4096, 8 * 3 * 4096)   # three small files a key: their bytes would never trim
        self.assertGreaterEqual(len(files), 6 * 3)
        self.assertIn('TRIM', (c / 'serve.log').read_text())

    def test_the_cache_keeps_at_most_its_keys(self):
        c = self.cache()
        for i in range(20):
            key, body = request('kernel void k%d() {}' % i)
            (c / 'req' / (key + '.json')).write_text(body)
        self.serve(c, extra=[mock.patch.object(FC, 'CACHE_KEYS', 8)])
        kept = {name[:64] for name in self.results(c)}
        self.assertLessEqual(len(kept), 8)
        self.assertGreaterEqual(len(kept), 6)

    def test_a_cache_far_from_its_caps_is_not_read_for_every_result(self):
        c = self.cache()
        for i in range(10):
            key, body = request('kernel void r%d() {}' % i)
            (c / 'req' / (key + '.json')).write_text(body)
        listed = []
        real = os.listdir

        def listing(at):
            if isinstance(at, int):   # the service reads req/ and the cache through descriptors
                listed.append(os.readlink('/proc/self/fd/%d' % at))
            return real(at)
        self.serve(c, extra=[mock.patch.object(FC.os, 'listdir', side_effect=listing)])
        self.assertEqual(len(self.results(c)), 20)   # each library and its request
        self.assertEqual(listed.count(str(c)), 1)

    def test_each_request_has_its_own_scratch_and_an_old_one_is_swept(self):
        c = self.cache()
        stale, fresh = c / 'tmp' / 'r-stale', c / 'tmp' / 'r-fresh'
        for d in (c / 'tmp', stale, fresh):
            d.mkdir(mode=0o700, exist_ok=True)
        (self.td / 'kept').write_text('host file')
        (stale / 'link').symlink_to(self.td)
        old = time.time() - FC.STALE_SCRATCH - 60
        os.utime(stale, (old, old))
        owns = []
        for i in range(2):
            key, body = request('kernel void s%d() {}' % i)
            (c / 'req' / (key + '.json')).write_text(body)
        compiles = self.serve(c)
        owns = {row['tmp'] for row in compiles}
        self.assertEqual(len(owns), 2)
        self.assertFalse(stale.exists())
        self.assertTrue(fresh.exists())   # another service's request may still be in it
        self.assertEqual((self.td / 'kept').read_text(), 'host file')
        self.assertFalse(any(os.path.exists(own) for own in owns))

    def test_no_scratch_shape_stops_the_sweep_or_stays(self):
        c = self.cache()
        (c / 'tmp').mkdir(mode=0o700)
        deep, locked, kept = c / 'tmp' / 'r-deep', c / 'tmp' / 'r-locked', self.td / 'kept'
        kept.mkdir()
        (kept / 'file').write_text('host file')
        kept.chmod(0o750)
        deep.mkdir()
        at = os.open(deep, os.O_RDONLY)
        for _ in range(1500):   # past Python's recursion limit and the descriptor limit; its path is longer than a name may be
            os.mkdir('a', dir_fd=at)
            below = os.open('a', os.O_RDONLY, dir_fd=at)
            os.close(at)
            at = below
        os.symlink(kept, 'link', dir_fd=at)
        os.close(at)
        (locked / 'no' / 'entry').mkdir(parents=True)
        (locked / 'no' / 'entry' / 'f').write_text('x')
        (locked / 'no' / 'way').symlink_to(kept)
        (locked / 'no' / 'entry').chmod(0)
        (locked / 'no').chmod(0)
        locked.chmod(0)
        old = time.time() - FC.STALE_SCRATCH - 60
        for d in (deep, locked):
            os.utime(d, (old, old))
        key, body = request('kernel void f() {}')
        (c / 'req' / (key + '.json')).write_text(body)
        self.serve(c)
        self.assertEqual(self.results(c), [key + '.json', key + '.metallib'])
        self.assertEqual(sorted(p.name for p in (c / 'tmp').iterdir()), ['compiles.jsonl'], (c / 'serve.log').read_text())
        self.assertEqual((stat.S_IMODE(kept.stat().st_mode), (kept / 'file').read_text()), (0o750, 'host file'))
        self.assertNotIn('SCRATCH', (c / 'serve.log').read_text())

    def test_a_scratch_that_cannot_be_removed_is_logged_not_fatal(self):
        c = self.cache()
        key, body = request('kernel void f() {}')
        (c / 'req' / (key + '.json')).write_text(body)
        with mock.patch.object(FC, '_remove_tree', side_effect=RecursionError('deep')):
            self.serve(c, extra=[mock.patch.object(FC, '_drop_scratch', _DROP)])
        self.assertEqual(self.results(c), [key + '.json', key + '.metallib'])
        self.assertIn('SCRATCH left', (c / 'serve.log').read_text())

    def test_a_worker_writes_no_file_past_its_cap(self):
        c = self.cache()
        key, body = request('kernel void f() {}')
        (c / 'req' / (key + '.json')).write_text(body)

        def big(src, macros):
            seen = 'ok'
            try:
                with open(os.path.join(FC.tempfile.gettempdir(), 'big'), 'wb') as f:
                    f.write(b'x' * 8192)
            except OSError as e:
                seen = errno.errorcode[e.errno]
            child = subprocess.run([sys.executable, '-I', '-c', 'import os\nwith open(os.environ["TMPDIR"] + "/b", "wb") as f: f.write(b"x" * 8192)'],
                                   capture_output=True).returncode
            _fake_compile_record({'seen': seen, 'child': child != 0})
            return b'MTLB', {}, []
        compiles = self.serve(c, compile_fn=big, extra=[mock.patch.object(FC, 'WORKER_FILE_CAP', 4096)])
        self.assertEqual((compiles[-1]['seen'], compiles[-1]['child']), ('EFBIG', True))

    def test_a_head_past_its_cap_is_not_parsed(self):
        c = self.cache()
        key, body = request('kernel void f() {}')
        (c / 'req' / (key + '.json')).write_text(body)
        self.serve(c, extra=[mock.patch.object(FC, 'MAX_HEAD', 16)])
        self.assertEqual(self.results(c), [])
        self.assertIn('a head of more than 16 bytes', (c / 'serve.log').read_text())

    def test_the_cache_keeps_its_cap_the_longest_written_keys_going_first(self):
        c = self.cache()
        keys = []
        for i in range(4):
            key, body = request('kernel void f%d() {}' % i)
            keys.append(key)
            (c / 'req' / (key + '.json')).write_text(body)
            self.serve(c, compile_fn=lambda src, macros: (b'M' * 1000, {}, []), extra=[mock.patch.object(FC, 'CACHE_CAP', 6 * 4096)])   # 3 keys: a library and its request each
            for kind in ('.metallib', '.json'):
                os.utime(c / (key + kind), (1000 + i, 1000 + i))
        self.assertEqual(self.results(c), sorted(k + kind for k in keys[2:] for kind in ('.metallib', '.json')))
        self.assertIn('TRIM 2 keys left the cache', (c / 'serve.log').read_text())

    def shared_cache_peaks(self, services, size, **caps):
        """SERVICES services take turns writing results of SIZE bytes into one cache, each with its own memory of it
        (_usage), as processes that share it have. -> the most keys and charged bytes the folder held"""
        c = self.td / ('shared-%d' % services)
        c.mkdir(mode=0o700)
        fd = os.open(c, os.O_RDONLY | os.O_DIRECTORY)
        self.addCleanup(os.close, fd)
        usages = [{} for _ in range(services)]
        most_keys = most_bytes = 0
        with mock.patch.multiple(FC, **caps):
            for i in range(400):
                with mock.patch.object(FC, '_usage', usages[i % services]):
                    self.assertTrue(FC._results(fd, io.StringIO(), '%064x' % i, [('%064x.err' % i, b'x' * size)]))
                names = os.listdir(c)
                most_keys = max(most_keys, len(names))
                most_bytes = max(most_bytes, sum(FC._charge((c / n).stat().st_size) for n in names))
        return most_keys, most_bytes

    def test_services_sharing_a_cache_pass_its_key_cap_by_no_more_than_their_rescan_windows(self):
        for n in (2, 4):
            keys, _ = self.shared_cache_peaks(n, 1, CACHE_KEYS=64)
            self.assertLessEqual(keys, 64 + (n - 1) * 64 // 8, '%d services' % n)

    def test_services_sharing_a_cache_pass_its_byte_cap_by_no_more_than_their_rescan_windows(self):
        cap = 64 * 4096
        for n in (2, 4):
            _, used = self.shared_cache_peaks(n, 1, CACHE_CAP=cap)
            self.assertLessEqual(used, cap + (n - 1) * cap // 8, '%d services' % n)

    def test_the_head_cap_fits_a_compile_error_however_it_is_escaped(self):
        c = self.cache()
        key, body = request('kernel void f() {}')
        (c / 'req' / (key + '.json')).write_text(body)
        message = '\U0001F600' * 70000   # JSON writes each as 12 bytes; the worker keeps 65536 characters
        self.serve(c, compile_error=message)
        self.assertEqual((c / (key + '.err')).read_text(encoding='utf-8'), message[:65536])

    def test_a_full_log_starts_over(self):
        c = self.cache()
        (c / 'serve.log').write_text('x' * 5000 + '\n')
        key, body = request('kernel void f() {}')
        (c / 'req' / (key + '.json')).write_text(body)
        self.serve(c, extra=[mock.patch.object(FC, 'LOG_CAP', 4096)])
        log = (c / 'serve.log').read_text()
        self.assertLess(len(log), 4096)
        self.assertNotIn('xxx', log)

    @unittest.skipUnless(sys.platform.startswith('linux') and os.uname().machine in FC._SECCOMP, 'seccomp')
    def test_the_worker_has_no_socket_of_any_kind(self):
        import ctypes, socket
        c = self.cache()
        key, body = request('kernel void f() {}')
        (c / 'req' / (key + '.json')).write_text(body)
        listening = socket.socket(socket.AF_UNIX)
        listening.bind(str(self.td / 'host.sock'))   # a pathname socket: what Landlock does not mediate (SEC-2147 A1)
        listening.listen(1)
        self.addCleanup(listening.close)
        made = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)   # a socket the worker would inherit
        self.addCleanup(made.close)

        held = (made.fileno(), listening.fileno())

        def probe(src, macros):
            seen = {}
            libc = ctypes.CDLL(None, use_errno=True)
            libc.syscall.restype = ctypes.c_long

            def io_uring():
                if libc.syscall(ctypes.c_long(425), ctypes.c_uint(1), ctypes.create_string_buffer(256)) < 0:
                    raise OSError(ctypes.get_errno(), 'io_uring_setup')
            # SEC-2148 B3/B4: refused whatever they name (a bad descriptor would answer EBADF without the filter)
            for nr in FC._SECCOMP[os.uname().machine][1]:
                if nr != 425:
                    got = libc.syscall(ctypes.c_long(nr), *[ctypes.c_long(-1)] * 6)
                    seen[str(nr)] = errno.errorcode[ctypes.get_errno()] if got < 0 else 'ok'
            for label, fd in (('socket', held[0]), ('listener', held[1])):
                try:
                    os.fstat(fd)
                    seen[label] = 'held'
                except OSError as e:
                    seen[label] = errno.errorcode[e.errno]
            for label, step in (('unix', lambda: socket.socket(socket.AF_UNIX)), ('udp', lambda: socket.socket(type=socket.SOCK_DGRAM)),
                                ('tcp', lambda: socket.socket()), ('netlink', lambda: socket.socket(16, socket.SOCK_RAW)),
                                ('pair', socket.socketpair), ('io_uring', io_uring)):
                try:
                    step()
                    seen[label] = 'ok'
                except OSError as e:
                    seen[label] = errno.errorcode[e.errno]
            # the compiler's own steps still start: a child process through the same filter
            seen['child'] = subprocess.run([sys.executable, '-I', '-c', 'import socket\ntry: socket.socket()\nexcept OSError as e: print(e.errno)'],
                                           capture_output=True, text=True).stdout.strip()
            _fake_compile_record({'seen': seen})
            return b'MTLB', {}, []
        compiles = self.serve(c, compile_fn=probe)
        calls = [str(nr) for nr in FC._SECCOMP[os.uname().machine][1] if nr != 425]
        want = dict.fromkeys('unix udp tcp netlink pair io_uring'.split() + calls, 'EPERM')
        self.assertEqual(compiles[-1]['seen'], dict(want, socket='EBADF', listener='EBADF', child=str(errno.EPERM)))

    @unittest.skipUnless(sys.platform.startswith('linux') and os.uname().machine in FC._SECCOMP, 'seccomp')
    def test_the_worker_makes_no_namespace_and_changes_no_files_mode(self):
        import ctypes, threading
        c = self.cache()
        key, body = request('kernel void f() {}')
        (c / 'req' / (key + '.json')).write_text(body)
        host = self.td / 'host-file'
        host.write_text('x')
        host.chmod(0o600)

        def probe(src, macros):
            libc = ctypes.CDLL(None, use_errno=True)
            libc.syscall.restype = ctypes.c_long
            clone = FC._SECCOMP[os.uname().machine][2]

            def call(*args):
                got = libc.syscall(*map(ctypes.c_long, args))
                if got == 0 and args[0] != 435:
                    os._exit(0)   # a child the filter let through
                return errno.errorcode[ctypes.get_errno()] if got < 0 else 'ok'
            seen = {'userns': call(clone, 0x10000000 | signal.SIGCHLD, 0, 0, 0, 0), 'netns': call(clone, 0x40000000 | signal.SIGCHLD, 0, 0, 0, 0),
                    'clone3': call(435, 0, 0)}
            for label, step in (('chmod', lambda: os.chmod(host, 0o777)), ('utime', lambda: os.utime(host, (1, 1))),
                                ('xattr', lambda: os.setxattr(host, 'user.fl', b'1'))):
                try:
                    step()
                    seen[label] = 'ok'
                except OSError as e:
                    seen[label] = errno.errorcode[e.errno]
            # threads and child processes still start (the C library falls back from clone3)
            thread = threading.Thread(target=lambda: seen.__setitem__('thread', 'ran'))
            thread.start()
            thread.join()
            seen['child'] = subprocess.run([sys.executable, '-I', '-c', 'print("ran")'], capture_output=True, text=True).stdout.strip()
            _fake_compile_record({'seen': seen})
            return b'MTLB', {}, []
        compiles = self.serve(c, compile_fn=probe)
        self.assertEqual(compiles[-1]['seen'], {'userns': 'EPERM', 'netns': 'EPERM', 'clone3': 'ENOSYS', 'chmod': 'EPERM',
                                                'utime': 'EPERM', 'xattr': 'EPERM', 'thread': 'ran', 'child': 'ran'})
        self.assertEqual(stat.S_IMODE(host.stat().st_mode), 0o600)

    @unittest.skipUnless(sys.platform.startswith('linux') and os.uname().machine in FC._SECCOMP, 'seccomp')
    def test_the_worker_has_none_of_the_newer_calls_that_change_a_files_attributes(self):
        import ctypes, struct
        c = self.cache()
        key, body = request('kernel void f() {}')
        (c / 'req' / (key + '.json')).write_text(body)
        host = self.td / 'host-folder'
        host.mkdir()
        host.chmod(0o700)

        def probe(src, macros):
            libc = ctypes.CDLL(None, use_errno=True)
            libc.syscall.restype = ctypes.c_long
            cwd, path = ctypes.c_long(-100), str(host).encode()   # AT_FDCWD

            def call(nr, *args):
                return errno.errorcode[ctypes.get_errno()] if libc.syscall(ctypes.c_long(nr), *args) < 0 else 'ok'

            class XattrArgs(ctypes.Structure):
                _fields_ = [('value', ctypes.c_uint64), ('size', ctypes.c_uint32), ('flags', ctypes.c_uint32)]
            # an access ACL of owner, group and other only is a mode: this one is 0722
            acl = struct.pack('<I', 2) + b''.join(struct.pack('<HHI', tag, bits, 0xFFFFFFFF) for tag, bits in ((1, 7), (4, 2), (0x20, 2)))
            value = ctypes.create_string_buffer(acl, len(acl))
            args = XattrArgs(ctypes.addressof(value), len(acl), 0)
            attr = ctypes.create_string_buffer(struct.pack('=QIIII', 0x80, 0, 0, 0, 0))   # struct file_attr: FS_XFLAG_NODUMP
            none, name = ctypes.c_long(0), b'system.posix_acl_access'
            _fake_compile_record({'seen': {
                'setxattrat': call(463, cwd, path, none, name, ctypes.byref(args), ctypes.c_long(ctypes.sizeof(args))),
                'removexattrat': call(466, cwd, path, none, name),
                'file_setattr': call(469, cwd, path, attr, ctypes.c_long(24), none),
                'not yet made': call(1000)}})
            return b'MTLB', {}, []
        compiles = self.serve(c, compile_fn=probe)
        self.assertEqual(compiles[-1]['seen'], dict.fromkeys(('setxattrat', 'removexattrat', 'file_setattr', 'not yet made'), 'ENOSYS'))
        self.assertEqual(stat.S_IMODE(host.stat().st_mode), 0o700)

    def test_the_filter_answers_enosys_to_every_call_from_463_up(self):
        def verdict(rows, arch, nr):   # the classic BPF the filter uses, run on one call's (arch, nr); args are zero
            data, at, a = {0: nr, 4: arch, 16: 0}, 0, 0
            while True:
                code, jt, jf, k = rows[at]
                at += 1
                if code == 0x06:
                    return k
                if code == 0x20:
                    a = data[k]
                else:
                    at += jt if {0x15: a == k, 0x35: a >= k, 0x45: bool(a & k)}[code] else jf
        enosys, eperm, allow = 0x00050000 | errno.ENOSYS, 0x00050000 | errno.EPERM, 0x7FFF0000
        for machine, (arch, calls, clone) in FC._SECCOMP.items():
            rows = FC._socket_filter(machine)
            self.assertEqual({verdict(rows, arch, nr) for nr in [*range(463, 1024), 0x3FFFFFFF]}, {enosys}, machine)
            self.assertEqual(verdict(rows, arch, 462), allow, machine)
            self.assertEqual({verdict(rows, arch, nr) for nr in calls}, {eperm}, machine)
            self.assertEqual(verdict(rows, arch ^ 1, 463), eperm, machine)
            if machine == 'x86_64':
                self.assertEqual(verdict(rows, arch, 0x40000000 + 463), eperm)

    def test_the_filter_refuses_another_architecture_and_x32(self):
        for machine, (arch, calls, clone) in FC._SECCOMP.items():
            rows = FC._socket_filter(machine)
            deny, allow = (0x06, 0, 0, 0x00050000 | errno.EPERM), (0x06, 0, 0, 0x7FFF0000)
            self.assertEqual(rows[:3], [(0x20, 0, 0, 4), (0x15, 1, 0, arch), deny])
            self.assertEqual(rows[-1], allow)
            self.assertEqual((0x35, 0, 1, 0x40000000) in rows, machine == 'x86_64')
            at = rows.index((0x15, 0, 4, clone))
            self.assertEqual(rows[at + 1:at + 5], [(0x20, 0, 0, 16), (0x45, 0, 1, FC._CLONE_NAMESPACES), deny, allow])
            self.assertNotIn(clone, calls)
            self.assertEqual(len(set(calls)), len(calls))
            for nr in calls:
                self.assertEqual(rows[rows.index((0x15, 0, 1, nr)) + 1], deny)
        with mock.patch.object(FC.os, 'uname', return_value=mock.Mock(machine='riscv64')):
            self.assertRaises(OSError, FC._no_sockets)

    @unittest.skipUnless(sys.platform.startswith('linux'), 'Landlock')
    def test_the_worker_reads_only_the_toolchain_and_writes_only_the_scratch(self):
        c = self.cache()
        key, body = request('kernel void f() {}')
        (c / 'req' / (key + '.json')).write_text(body)
        os.mkfifo(self.td / 'fifo')
        (self.td / 'secret').write_text('host file')

        def probe(src, macros):
            seen = {}
            for name, path, flags in [('fifo', self.td / 'fifo', os.O_RDONLY | os.O_NONBLOCK), ('zero', '/dev/zero', os.O_RDONLY),
                                      ('secret', self.td / 'secret', os.O_RDONLY), ('write-outside', self.td / 'new', os.O_WRONLY | os.O_CREAT),
                                      ('result', c / 'planted.metallib', os.O_WRONLY | os.O_CREAT),
                                      ('request', c / 'req' / 'x', os.O_WRONLY | os.O_CREAT),
                                      ('toolchain', sys.executable, os.O_RDONLY), ('stubs', os.path.join(FC.STUBS, 'metal_stdlib'), os.O_RDONLY),
                                      ('scratch', os.path.join(FC.tempfile.gettempdir(), 'w'), os.O_WRONLY | os.O_CREAT),
                                      ('shared-tmp', c / 'tmp' / 'w', os.O_WRONLY | os.O_CREAT), ('null', '/dev/null', os.O_WRONLY),
                                      ('pch', FC.PCH[False], os.O_RDONLY), ('pch-write', c / 'pch' / 'w', os.O_WRONLY | os.O_CREAT)]:
                try:
                    os.close(os.open(path, flags | os.O_CLOEXEC, 0o600))
                    seen[name] = 'ok'
                except OSError as e:
                    seen[name] = errno.errorcode[e.errno]
            _fake_compile_record({'seen': seen})
            return b'MTLB', {}, []
        compiles = self.serve(c, compile_fn=probe)
        self.assertEqual(compiles[-1]['seen'], {'fifo': 'EACCES', 'zero': 'EACCES', 'secret': 'EACCES', 'write-outside': 'EACCES',
                                                'result': 'EACCES', 'request': 'EACCES', 'toolchain': 'ok', 'stubs': 'ok',
                                                'scratch': 'ok', 'shared-tmp': 'EACCES', 'null': 'ok', 'pch': 'ok', 'pch-write': 'EACCES'})
        self.assertFalse((self.td / 'new').exists())

    @unittest.skipUnless(sys.platform.startswith('linux'), 'Landlock')
    def test_the_worker_signals_no_process_outside(self):
        import ctypes
        libc = ctypes.CDLL(None, use_errno=True)
        libc.syscall.restype = ctypes.c_long
        abi = libc.syscall(ctypes.c_long(444), None, ctypes.c_size_t(0), ctypes.c_uint(1))
        if abi < 6:
            self.skipTest('Landlock ABI %d does not scope signals' % abi)
        c = self.cache()
        key, body = request('kernel void f() {}')
        (c / 'req' / (key + '.json')).write_text(body)
        service = os.getpid()

        def probe(src, macros):
            try:
                os.kill(service, 0)
                seen = 'ok'
            except OSError as e:
                seen = errno.errorcode[e.errno]
            _fake_compile_record({'signal': seen})
            return b'MTLB', {}, []
        compiles = self.serve(c, compile_fn=probe)
        self.assertEqual(compiles[-1]['signal'], 'EPERM')

    def test_the_worker_runs_with_the_include_check_and_step_limits(self):
        c = self.cache()
        key, body = request('kernel void f() {}')
        (c / 'req' / (key + '.json')).write_text(body)

        def look(src, macros):
            _fake_compile_record({'roots': [os.path.realpath(r) for r in FC.INCLUDE_ROOTS], 'limited': FC.LIMITED})
            return b'MTLB', {}, []
        compiles = self.serve(c, compile_fn=look)
        self.assertEqual(compiles[-1], {'roots': [os.path.realpath(FC.STUBS), os.path.realpath(os.path.dirname(FC.PRELUDE))], 'limited': True})

    # ---- #include (F2): the preprocessor's dependency list and the directives left after preprocessing
    def test_an_include_of_a_fifo_a_device_or_a_host_file_is_refused(self):
        work = self.td / 'w'
        work.mkdir()
        (work / 'in.metal').write_text('x')
        os.mkfifo(self.td / 'fifo')
        (self.td / 'host.h').write_text('x')
        stub = os.path.join(FC.STUBS, 'metal_stdlib')
        with mock.patch.object(FC, 'INCLUDE_ROOTS', (FC.STUBS,)):
            for bad in (str(self.td / 'fifo'), '/dev/zero', str(self.td / 'host.h'), '/usr/include/stdio.h', FC.STUBS):
                with self.subTest(bad=bad):
                    (work / 'pre.d').write_text('in.o: %s/in.metal %s \\\n  %s\n' % (work, stub, bad.replace(' ', '\\ ')))
                    with self.assertRaisesRegex(FC.CompileError, 'refused'):
                        FC.check_includes(str(work / 'pre.d'), str(work))
            (work / 'pre.d').write_text('in.o: %s/in.metal \\\n  %s\n' % (work, stub))
            FC.check_includes(str(work / 'pre.d'), str(work))
        with mock.patch.object(FC, 'INCLUDE_ROOTS', (str(self.td),)):   # under a root but not a regular file
            (work / 'pre.d').write_text('in.o: %s\n' % (self.td / 'fifo'))
            with self.assertRaisesRegex(FC.CompileError, 'refused'):
                FC.check_includes(str(work / 'pre.d'), str(work))
            (work / 'pre.d').write_text('in.o: %s/in.metal\n' % work)
            (work / 'pre.d').unlink()
            with self.assertRaisesRegex(FC.CompileError, 'no dependency list'):
                FC.check_includes(str(work / 'pre.d'), str(work))

    def test_an_include_directive_made_by_macro_expansion_is_refused(self):
        for text in ('a;\n# include "/dev/zero"\n', '%:include <x>\n', '  #  import "y"\n', '#embed "/dev/zero"\n', '#\\\ninclude "z"\n'):
            with self.subTest(text=text), self.assertRaisesRegex(FC.CompileError, 'refused'):
                FC.refuse_include_directives(text)
        FC.refuse_include_directives('#pragma clang diagnostic push\nint include = 1;\n')


@unittest.skipUnless(__import__('shutil').which('clang-19'), 'needs clang-19 (lab 5): runs the real preprocessor in the worker')
class PrecompiledPrelude(Serve):
    """prepare_pch: the prelude is precompiled once per cache and flag set, by a child confined as a worker is; a failure
    leaves the compiles on -include."""

    def test_the_prelude_is_precompiled_once_per_flag_set_and_kept(self):
        c = self.cache()
        key, body = request('kernel void f() {}')
        (c / 'req' / (key + '.json')).write_text(body)

        def seen(src, macros):
            _fake_compile_record({'pch': {str(k): v for k, v in FC.PCH.items()}})
            return b'MTLB', {}, []
        compiles = self.serve(c, compile_fn=seen)
        made = sorted((c / 'pch').iterdir())
        self.assertEqual(len(made), 2)
        texts = [p.read_text().split('\n') for p in made]
        self.assertEqual(sorted('-fms-extensions' in t for t in texts), [False, True])
        for t in texts:
            self.assertIn('-emit-pch', t)
            self.assertIn(FC.PRELUDE, t)
        self.assertEqual(sorted(compiles[-1]['pch'].values()), [str(p) for p in made])
        self.assertEqual((c / 'serve.log').read_text().count(' PCH '), 2)
        stamps = [p.stat().st_mtime_ns for p in made]
        (c / 'req' / (key + '.json')).write_text(body)
        compiles = self.serve(c, compile_fn=seen)   # the same clang and prelude: kept, not built again
        self.assertEqual([p.stat().st_mtime_ns for p in sorted((c / 'pch').iterdir())], stamps)
        self.assertEqual(sorted(compiles[-1]['pch'].values()), [str(p) for p in made])
        self.assertEqual((c / 'serve.log').read_text().count(' PCH '), 2)
        (c / 'req' / (key + '.json')).write_text(body)
        compiles = self.serve(c, compile_fn=seen, clang=self.fake_clang('exit 1'))   # another clang: never the old ones
        self.assertEqual(compiles[-1]['pch'], {})
        self.assertEqual((c / 'serve.log').read_text().count('PCHFAIL'), 2)

    def test_a_failed_precompile_is_logged_and_the_compiles_go_on(self):
        c = self.cache()
        key, body = request('kernel void f() {}')
        (c / 'req' / (key + '.json')).write_text(body)

        def seen(src, macros):
            _fake_compile_record({'pch': dict(FC.PCH)})
            return b'MTLB', {}, []
        compiles = self.serve(c, compile_fn=seen, clang=self.fake_clang('exit 1'))
        self.assertEqual(compiles[-1], {'pch': {}})
        self.assertEqual(self.results(c), [key + '.json', key + '.metallib'])
        self.assertEqual((c / 'serve.log').read_text().count('PCHFAIL'), 2)
        self.assertEqual(list((c / 'pch').iterdir()), [])

    @unittest.skipUnless(sys.platform.startswith('linux'), 'Landlock')
    def test_the_precompile_writes_only_its_scratch(self):
        c = self.cache()
        escape = self.td / 'escape'
        self.serve(c, clang=self.fake_clang(f'true > {escape} 2>/dev/null; true > {c}/pch/planted 2>/dev/null; echo pch > "$out"'))
        self.assertFalse(escape.exists())
        self.assertEqual(sorted(p.read_text() for p in (c / 'pch').iterdir()), ['pch\n', 'pch\n'])

    def test_a_compile_uses_the_matching_pch_and_falls_back_when_clang_refuses_it(self):
        with mock.patch.dict(FC.PCH, {False: '/c/pch/a.pch', True: '/c/pch/b.pch'}):
            plain = [FC.CLANG, *FC.CODEGEN, '-include', FC.PRELUDE, '-S', '-emit-llvm', 'x.metal', '-o', 'x.ll']
            FC.use_pch(plain)
            self.assertEqual(plain[plain.index('-include-pch') + 1], '/c/pch/a.pch')
            self.assertNotIn('-include', plain)
            ms = [FC.CLANG, '-fms-extensions', *FC.CODEGEN, '-include', FC.PRELUDE, 'x.metal']
            FC.use_pch(ms)
            self.assertEqual(ms[ms.index('-include-pch') + 1], '/c/pch/b.pch')
            named = [FC.CLANG, *FC.CODEGEN, '-include', os.path.basename(FC.PRELUDE), 'x.metal']   # CompileOptions: as written
            FC.use_pch(named)
            self.assertNotIn('-include-pch', named)
            self.assertFalse(FC.drop_pch(plain, FC.CompileError("x.metal:3:1: error: unknown type name 'flot'")))
            self.assertTrue(FC.drop_pch(plain, FC.CompileError("fatal error: file '%s' has been modified since the precompiled "
                                                               "header '/c/pch/a.pch' was built" % FC.PRELUDE)))
            self.assertEqual(plain[plain.index('-include') + 1], FC.PRELUDE)
            self.assertFalse(FC.drop_pch(plain, FC.CompileError('precompiled')))

    @unittest.skipUnless(FC.shutil.which('clang-19'), 'clang-19')
    def test_the_precompiled_prelude_gives_the_same_ir_as_the_include(self):
        c = self.cache()
        (c / 'tmp').mkdir(mode=0o700)
        fd = os.open(c, os.O_RDONLY | os.O_DIRECTORY)
        with mock.patch.dict(FC.PCH), open(os.devnull, 'w') as log:
            try:
                FC.prepare_pch(str(c), fd, str(c / 'tmp'), log)
            finally:
                os.close(fd)
            self.assertEqual(sorted(FC.PCH), [False, True])
            src = self.td / 'x.metal'
            src.write_text('using namespace metal;\nextern "C" float4 k(float4 x) { return fract(x) * dot(x.xyz, float3(1.0f)); }\n')
            out = {}
            for way in ('include', 'pch'):
                command = [FC.CLANG, *FC.CODEGEN, '-include', FC.PRELUDE, '-S', '-emit-llvm', str(src), '-o', str(self.td / way)]
                if way == 'pch':
                    FC.use_pch(command)
                    self.assertIn('-include-pch', command)
                FC.run(command)
                out[way] = (self.td / way).read_text().split('\n', 2)[2]   # past the ModuleID and source_filename lines
            self.assertEqual(out['include'], out['pch'])


class Prewarm(Serve):
    """A new receipt's cache compiles, while req/ is idle, the requests the newest other cache of the state kept beside its
    libraries; each is read and compiled like a request, and nothing is compiled twice."""

    def receipts(self, *names):
        made = []
        for i, name in enumerate(names):
            c = self.td / 'flmsl' / name
            (c / 'req').mkdir(parents=True, mode=0o700)
            os.chmod(c, 0o700)
            os.utime(c, (2000 + i, 2000 + i))
            made.append(c)
        return made

    def keep(self, cache, src, at):
        key, body = request(src)
        (cache / (key + '.json')).write_text(body)
        (cache / (key + '.metallib')).write_bytes(b'MTLB')
        os.utime(cache / (key + '.json'), (at, at))
        return key

    def order(self, src, macros):
        _fake_compile_record({'order': src})
        return b'MTLB', {}, []

    def test_the_newest_other_caches_requests_compile_after_the_apps_oldest_first(self):
        old, newer, c = self.receipts('aaaaaaaaaaaa', 'bbbbbbbbbbbb', 'cccccccccccc')
        self.keep(old, 'kernel void stale() {}', 50)
        second = self.keep(newer, 'kernel void second() {}', 200)
        first = self.keep(newer, 'kernel void first() {}', 100)
        os.utime(old, (1000, 1000))   # the newest other cache is the one written last
        os.utime(newer, (3000, 3000))
        key, body = request('kernel void asked() {}')
        (c / 'req' / (key + '.json')).write_text(body)
        compiles = self.serve(c, compile_fn=self.order)
        self.assertEqual([r['order'] for r in compiles if 'order' in r], ['kernel void asked() {}', 'kernel void first() {}', 'kernel void second() {}'])
        self.assertEqual(self.results(c), sorted(k + kind for k in (key, first, second) for kind in ('.json', '.metallib')))
        log = (c / 'serve.log').read_text()
        self.assertIn('PREWARM 2 requests', log)
        self.assertEqual(len([l for l in log.splitlines() if l.split(' ')[1:2] == ['warm']]), 2)

    def test_a_key_compiled_already_or_taken_by_another_service_is_left(self):
        newer, c = self.receipts('bbbbbbbbbbbb', 'cccccccccccc')
        done = self.keep(newer, 'kernel void done() {}', 100)
        taken = self.keep(newer, 'kernel void taken() {}', 200)
        (c / (done + '.metallib')).write_bytes(b'MTLB')
        (c / 'tmp').mkdir(mode=0o700)
        (c / 'tmp' / ('warm-' + taken)).write_text('')
        self.assertEqual([r for r in self.serve(c, compile_fn=self.order) if 'order' in r], [])

    def test_a_kept_request_is_as_untrusted_as_any(self):
        newer, c = self.receipts('bbbbbbbbbbbb', 'cccccccccccc')
        key, body = request('kernel void real() {}')
        (newer / ('e' * 64 + '.json')).write_text(body)   # not its key: dropped in the worker
        (self.td / 'outside.json').write_text(body)
        os.symlink(self.td / 'outside.json', newer / (key + '.json'))   # a link: never read
        self.assertEqual([r for r in self.serve(c, compile_fn=self.order) if 'order' in r], [])
        self.assertEqual(self.results(c), [])
        self.assertIn('BADREQ eeeeeeeeeeeeeeee', (c / 'serve.log').read_text())

    def test_a_shared_or_linked_other_cache_is_not_read(self):
        newer, c = self.receipts('bbbbbbbbbbbb', 'cccccccccccc')
        self.keep(newer, 'kernel void k() {}', 100)
        os.chmod(newer, 0o770)
        self.assertEqual([r for r in self.serve(c, compile_fn=self.order) if 'order' in r], [])
        os.chmod(newer, 0o700)
        os.rename(newer, self.td / 'elsewhere')
        os.symlink(self.td / 'elsewhere', newer)
        self.assertEqual([r for r in self.serve(c, compile_fn=self.order) if 'order' in r], [])


class HostileClang(Tmp):
    """The real clang-19 preprocessor in the real compile worker: a FIFO, /dev/zero and a slow source end quickly."""

    def compile(self, src, **limits):
        scratch = self.td / 'tmp'
        scratch.mkdir(mode=0o700, exist_ok=True)
        with mock.patch.multiple(FC, **limits) if limits else mock.patch.object(FC, 'STEP_TIMEOUT', FC.STEP_TIMEOUT), \
                mock.patch.object(FC.tempfile, 'tempdir', str(scratch)):
            t0 = time.monotonic()
            key, body = request(src)
            r = FC._compile_isolated(key + '.json', body.encode(), str(scratch))
            return r, time.monotonic() - t0

    def test_a_fifo_include_is_refused_without_blocking(self):
        os.mkfifo(self.td / 'x.fifo')
        (status, msg, _), took = self.compile('#include "%s"\nkernel void f() {}\n' % (self.td / 'x.fifo'))
        self.assertEqual(status, 'error', msg)
        self.assertLess(took, 30)

    def test_a_dev_zero_include_is_refused(self):
        (status, msg, _), took = self.compile('#include "/dev/zero"\nkernel void f() {}\n')
        self.assertEqual(status, 'error', msg)
        self.assertLess(took, 30)

    def test_a_host_file_include_is_refused(self):
        (self.td / 'host.h').write_text('int x;\n')
        (status, msg, _), _ = self.compile('#include "%s"\nkernel void f() {}\n' % (self.td / 'host.h'))
        self.assertEqual(status, 'error', msg)
        (status, msg, _), _ = self.compile('#include "/usr/lib/os-release"\nkernel void f() {}\n')
        self.assertEqual(status, 'error', msg)
        self.assertIn('refused', msg)

    def test_a_macro_made_include_is_refused(self):
        (status, msg, _), _ = self.compile('#define H # include "/dev/zero"\nH\nkernel void f() {}\n')
        self.assertEqual(status, 'error', msg)
        self.assertIn('refused', msg)

    def test_a_slow_compile_times_out(self):
        bomb = '#define A0(x) x x\n' + ''.join('#define A%d(x) A%d(A%d(x))\n' % (i, i - 1, i - 1) for i in range(1, 40)) + 'A39(int)\n'
        # 1 s: the bomb grows clang by ~0.4 GB a second, and the timeout is the same kill at 1 s as at 3 (#3274: 1.2 GB at 3 s)
        (status, msg, _), took = self.compile(bomb, STEP_TIMEOUT=1, REQUEST_TIMEOUT=20)
        self.assertEqual(status, 'transient', msg)
        self.assertLess(took, 15)


class Grant(Tmp):
    @classmethod
    def setUpClass(cls):
        cls.runner = _load('runner_under_test_flmsl', ROOT / 'runtime/app-runner/run.py')

    def layout(self):
        out = self.td / 'R'
        cache = out / 'flmsl' / ('0123456789ab')
        (cache / 'req').mkdir(parents=True)
        for p in (out / 'flmsl', cache, cache / 'req'):
            os.chmod(p, 0o700)
        return out, cache

    def test_the_request_folder_is_granted(self):
        out, cache = self.layout()
        self.assertEqual(self.runner.msl_request_folder(cache, out), cache / 'req')

    def test_a_link_anywhere_from_flmsl_to_req_is_refused(self):
        for where in ('flmsl', 'cache', 'req'):
            out, cache = self.layout()
            (self.td / 'control').mkdir(exist_ok=True)
            p = {'flmsl': out / 'flmsl', 'cache': cache, 'req': cache / 'req'}[where]
            moved = self.td / ('moved-' + where)
            os.rename(p, moved)
            os.symlink(moved, p)
            with self.assertRaises(SystemExit, msg=where):
                self.runner.msl_request_folder(cache, out)
            subprocess.run(['rm', '-rf', '--', str(out), str(moved)], check=True)

    def test_a_foreign_or_shared_folder_or_another_place_is_refused(self):
        out, cache = self.layout()
        os.chmod(cache / 'req', 0o777)
        with self.assertRaises(SystemExit):
            self.runner.msl_request_folder(cache, out)
        os.chmod(cache / 'req', 0o700)
        with self.assertRaises(SystemExit):
            self.runner.msl_request_folder(cache, out, uid=UID + 1)
        other = out / 'tmp' / 'flmsl-0123456789ab'
        (other / 'req').mkdir(parents=True)
        for p in (out / 'tmp', other, other / 'req'):
            os.chmod(p, 0o700)
        os.symlink('tmp', out / 'flmsl2')
        for bad in (other, out / 'flmsl' / 'x0123456789ab', out / 'flmsl' / 'ABCDEF012345'):
            with self.assertRaisesRegex(SystemExit, 'must be', msg=str(bad)):
                self.runner.msl_request_folder(bad, out)

    def test_run_py_grants_req_only_with_the_guard_and_names_the_cache_for_the_layer(self):
        src = (ROOT / 'runtime/app-runner/run.py').read_text()
        self.assertIn("if not guard_guest_launch:\n            raise SystemExit('--msl-cache needs the guest write guard", src)
        self.assertIn("msl_requests = msl_request_folder(args.msl_cache, workspace.output_root())", src)
        self.assertIn("*(['--allow-output', str(msl_requests)] if msl_requests else []),", src)
        self.assertEqual(src.count("FROSTLINE_CHILD_ENV_FROSTLINE_INDIUM_MSL_CACHE'"), 2)
        launch = (ROOT / 'canon/stack/runner/launch.py').read_text()
        self.assertIn("flags += ['--msl-cache', str(cache)]", launch)
        self.assertNotIn('FROSTLINE_CHILD_ENV_FROSTLINE_INDIUM_MSL_CACHE', launch)


class GuardLinks(Tmp):
    def test_a_grant_through_a_user_link_is_refused(self):
        real = self.td / 'control'
        real.mkdir()
        os.symlink(real, self.td / 'req')
        with self.assertRaisesRegex(RuntimeError, 'link owned by uid'):
            SG.checked_output(self.td / 'req')
        sub = self.td / 'a'
        sub.mkdir()
        os.symlink(real, sub / 'b')
        (real / 'c').mkdir()
        with self.assertRaisesRegex(RuntimeError, 'link owned by uid'):
            SG.checked_output(sub / 'b' / 'c')

    def test_a_real_directory_and_root_links_are_accepted(self):
        fd = SG.checked_output(self.td)
        try:
            self.assertTrue(os.path.samestat(os.fstat(fd), os.stat(self.td)))
        finally:
            os.close(fd)
        root_links = [p for p in ('/bin', '/lib', '/sbin') if os.path.islink(p) and os.lstat(p).st_uid == 0]
        if root_links:
            os.close(SG.checked_output(root_links[0]))

    def test_a_root_link_that_leads_through_a_user_link_is_refused(self):
        real = self.td / 'real'
        (real / 'sub').mkdir(parents=True)
        os.symlink(real, self.td / 'userlink')
        os.symlink(self.td / 'userlink' / 'sub', self.td / 'rootlink')
        lstat = os.lstat

        def as_root(p):
            st = lstat(p)
            return os.stat_result((st.st_mode, st.st_ino, st.st_dev, st.st_nlink, 0) + tuple(st)[5:]) if str(p) == str(self.td / 'rootlink') else st
        with mock.patch.object(SG.os, 'lstat', side_effect=as_root):
            with self.assertRaisesRegex(RuntimeError, 'userlink is a link owned by uid'):
                SG.checked_output(self.td / 'rootlink')
            os.unlink(self.td / 'rootlink')
            os.symlink('real/sub', self.td / 'rootlink')   # a relative root link to a real directory is followed
            fd = SG.checked_output(self.td / 'rootlink')
            try:
                self.assertTrue(os.path.samestat(os.fstat(fd), os.stat(real / 'sub')))
            finally:
                os.close(fd)

    def test_the_walk_refuses_a_link_swapped_in_after_resolution(self):
        real = self.td / 'x'
        os.symlink(self.td, real)
        lstat = os.lstat
        # resolution sees a directory (lstat answers for the parent), then the link is there for the descriptor walk
        with mock.patch.object(SG.os, 'lstat', side_effect=lambda p: lstat(self.td) if str(p) == str(real) else lstat(p)):
            with self.assertRaisesRegex(RuntimeError, 'not a link-free directory'):
                SG.checked_output(real)

    def test_restrict_puts_write_rules_only_on_checked_descriptors(self):
        import inspect
        src = inspect.getsource(SG.restrict)   # restrict() itself needs Linux arm64 with Landlock (lab 5 llprobe.py)
        self.assertIn("fd=checked_output(path) if rights==write else os.open(path,os.O_PATH|os.O_CLOEXEC)", src)
        self.assertNotIn('resolve(', src)


if __name__ == '__main__':
    unittest.main()
