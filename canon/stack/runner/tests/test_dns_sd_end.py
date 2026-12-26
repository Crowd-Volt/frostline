"""The end of a launch's DNS-SD helper after its generations (run.py dns_sd_end): every launch stops it, not only an XCTest one,
so a run whose app ended before the bound does not wait out the helper's own deadline (the bound + 20 s)."""
import ast
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _names import RUNNER_PY  # noqa: E402

ROOT = Path(__file__).resolve().parents[4]
SOURCE = ROOT / RUNNER_PY


def load(path):
    spec = importlib.util.spec_from_file_location(path.stem, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


runner = load(SOURCE)

# a stand-in for serve.py: it lives for its own deadline unless a SIGTERM ends it first, and writes result.json either way
HELPER = r'''
import json, signal, sys, time
out, seconds = sys.argv[1], float(sys.argv[2])
def finish(how):
    with open(out + "/result.json", "w") as f:
        json.dump({"lifecycle_complete": how == "deadline", "host_dns_unchanged": True, "ended": how}, f)
    sys.exit(0)
signal.signal(signal.SIGTERM, lambda *_: finish("sigterm"))
print("ready", flush=True)
time.sleep(seconds)
finish("deadline")
'''


class DnsSdEnd(unittest.TestCase):
    def helper(self, seconds):
        out = tempfile.TemporaryDirectory()
        self.addCleanup(out.cleanup)
        proc = subprocess.Popen([sys.executable, '-c', HELPER, out.name, str(seconds)], stdout=subprocess.PIPE, text=True,
                                start_new_session=True)
        self.addCleanup(lambda: proc.poll() is None and proc.kill())
        self.assertEqual(proc.stdout.readline().strip(), 'ready')
        proc.stdout.close()
        return proc, {'dns_sd': {'seconds': seconds, 'out': out.name}}

    def test_a_run_that_ended_early_does_not_wait_for_the_helpers_deadline(self):
        proc, record = self.helper(120)
        t0 = time.monotonic()
        runner.dns_sd_end(proc, record)
        self.assertLess(time.monotonic() - t0, 10, 'the helper is stopped, not waited out')
        self.assertEqual(record['dns_sd']['early_stop'], {'serve_pid': proc.pid, 'sigterm': 'serve'})
        self.assertEqual(record['dns_sd']['exit'], 0)
        self.assertEqual(json.loads(Path(record['dns_sd']['result']['path']).read_text())['ended'], 'sigterm')

    def test_a_helper_that_already_ended_is_only_read(self):
        proc, record = self.helper(0)
        proc.wait(timeout=10)
        runner.dns_sd_end(proc, record)
        self.assertNotIn('early_stop', record['dns_sd'])
        self.assertTrue(record['dns_sd']['lifecycle_complete'])

    def test_a_helper_adopted_across_a_park_is_stopped_too(self):
        """a runner that parked and resumed holds the helper as frostline_resident.AdoptedChild, not a Popen: the same stop"""
        resident = load(ROOT / 'canon/stack/tools/frostline_resident.py')
        proc, record = self.helper(120)
        adopted = resident.AdoptedChild(proc.pid, pidfd=os.pidfd_open(proc.pid))   # the pidfd the park carried
        t0 = time.monotonic()
        runner.dns_sd_end(adopted, record)
        self.assertLess(time.monotonic() - t0, 10, 'the adopted helper is stopped, not waited out')
        self.assertEqual(record['dns_sd']['early_stop'], {'serve_pid': proc.pid, 'sigterm': 'serve'})
        self.assertEqual(record['dns_sd']['exit'], 0)
        self.assertEqual(json.loads(Path(record['dns_sd']['result']['path']).read_text())['ended'], 'sigterm')

    def test_the_stop_signals_its_own_child_and_reads_no_proc(self):
        """D314: the hold serve.py parks in is non-dumpable, so the tree's hidepid /proc hides it: the runner reads none of it and
        signals its own child, whose SIGTERM path stops mdnsd and writes result.json"""
        out = tempfile.TemporaryDirectory()
        self.addCleanup(out.cleanup)
        (Path(out.name) / 'result.json').write_text('{"lifecycle_complete": false}')
        serve = Mock(pid=400, **{'poll.return_value': None, 'wait.return_value': 0})
        record = {'dns_sd': {'seconds': 380, 'out': out.name}}
        read = Path.read_text
        seen = []
        with patch.object(Path, 'read_text', autospec=True, side_effect=lambda p, *a, **k: seen.append(str(p)) or read(p, *a, **k)), \
                patch.object(runner.os, 'kill') as kill:
            runner.dns_sd_end(serve, record)
        kill.assert_not_called()
        serve.send_signal.assert_called_once_with(runner.signal.SIGTERM)
        self.assertEqual(seen, [str(Path(out.name) / 'result.json')])
        self.assertEqual(record['dns_sd']['early_stop'], {'serve_pid': 400, 'sigterm': 'serve'})

    def test_the_generations_end_it_for_every_launch(self):
        """_generations calls dns_sd_end with no XCTest condition around it (before: `if xct and dns_process ...`)"""
        tree = ast.parse(SOURCE.read_text())
        gen = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == '_generations')
        calls = []

        def walk(node, conds):
            for child in ast.iter_child_nodes(node):
                if isinstance(child, ast.Call) and getattr(child.func, 'id', None) == 'dns_sd_end':
                    calls.append(conds)
                walk(child, conds + [ast.unparse(child.test)] if isinstance(child, ast.If) else conds)
        walk(gen, [])
        self.assertEqual(len(calls), 1, 'one end route')
        self.assertFalse([c for c in calls[0] if 'xct' in c], calls)


class NoResolverFile(unittest.TestCase):
    def test_a_machine_without_a_resolver_file_is_recorded_and_no_error(self):
        serve = load(ROOT / 'runtime/arm-dnssd/serve.py')
        with tempfile.TemporaryDirectory() as d:
            nowhere = Path(d, 'resolv.conf')
            self.assertEqual(serve.dns_input(nowhere), {'path': str(nowhere), 'missing': 'ENOENT', 'edited': False})
            nowhere.symlink_to(d + '/run/none')
            self.assertEqual(serve.dns_input(nowhere)['missing'], 'ENOENT')
            there = Path(d, 'there')
            there.write_text('nameserver 192.0.2.1\n')
            self.assertEqual(serve.dns_input(there)['bytes'], 21)


if __name__ == '__main__':
    unittest.main()
