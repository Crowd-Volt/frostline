"""lab 2 C183 (t155): ActivityKit's daemons (liveactivitiesd, chronod) are system demand jobs like the C82 set, with the off token
noliveact. Read from launch.py's source (it imports the kit's config at import time).
Run: python3 -m unittest canon/stack/tools/tests/test_liveactivities_jobs.py"""
import ast
import unittest
from pathlib import Path

SRC = Path(__file__).resolve().parents[2] / 'runner/launch.py'
TREE = ast.parse(SRC.read_text())


def _const(name):
    for node in TREE.body:
        if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == name for t in node.targets):
            return ast.literal_eval(node.value) if not isinstance(node.value, ast.Call) else ast.literal_eval(node.value.args[0])
    raise AssertionError(name + ' not found')


class LiveActivitiesJobs(unittest.TestCase):
    def test_both_daemons_are_system_demand_jobs(self):
        jobs = _const('SYSTEM_DEMAND_JOBS')
        self.assertIn('com.apple.liveactivitiesd', jobs)
        self.assertIn('com.apple.chronod', jobs)

    def test_off_token_is_accepted_and_used(self):
        self.assertIn('noliveact', _const('ACCEPTED_TOKENS'))
        self.assertIn("left_out = ('com.apple.liveactivitiesd', 'com.apple.chronod') if 'noliveact' in tokens else ()", SRC.read_text())


if __name__ == '__main__':
    unittest.main()
