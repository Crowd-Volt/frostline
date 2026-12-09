"""metal-16 (AUDIT-spawn-env-dumps fix 1): the hosted jobs' environment snapshot (launcher.c daemon_env_snapshot) is taken
while spawn_daemons runs, before app_child_environment() puts the app child's environment (--secret-env values, the
FROSTLINE_CHILD_ENV_* conversions, __mldr_secret_argv) into DisplayHost's own. Before, spawn_daemons took it only when it
kept a job (daemon_count > 0); with every listed job skipped (device-split tags, malformed entries), the first extension job
the app started (share sheet, document picker) took it lazily from the live environment, secrets included, and every later
dump of every job wrote them to frames/. Now spawn_daemons takes it whatever the count, then seals it: a job spawned after
that without a snapshot is refused with a stderr line, never given the live environment.

launcher.c needs the simulator SDK, which no check runner has (the Runtime compile job builds it), so this reads the
source: the eager capture is unconditional and the seal and refusal are in place."""
import re
import unittest
from pathlib import Path

SOURCE = (Path(__file__).resolve().parents[1] / 'launcher.c').read_text()


def body(signature):
    start = SOURCE.index(signature)
    depth, i = 0, SOURCE.index('{', start)
    while True:
        depth += {'{': 1, '}': -1}.get(SOURCE[i], 0)
        if depth == 0:
            return SOURCE[start:i + 1]
        i += 1


class DaemonEnvSnapshot(unittest.TestCase):
    def test_spawn_daemons_takes_the_snapshot_whatever_the_count(self):
        b = body('static int spawn_daemons(char **argv) {')
        captures = [line for line in b.split('\n') if re.search(r'\bdaemon_env_capture\(\)', line)]
        self.assertTrue(captures, 'spawn_daemons takes the snapshot')
        self.assertFalse([line for line in captures if 'daemon_count' in line.split('/*')[0]], captures)
        self.assertIn('daemon_env_sealed=1', b.replace(' ', ''))

    def test_a_job_after_the_seal_without_a_snapshot_is_refused(self):
        b = body('static long daemon_spawn(int idx) {')
        self.assertIn('if(!daemon_env_snapshot&&!daemon_env_sealed)daemon_env_capture_locked();', b.replace(' ', ''))
        self.assertIn('job-env-refused', b)
        self.assertNotRegex(b, r'\n\s*daemon_env_capture_locked\(\);')   # no unconditional lazy capture


def code(text):
    """text without C comments, so a note never satisfies a check"""
    return re.sub(r'/\*.*?\*/', '', text, flags=re.S)


SPAWNERS = ('int main(int argc,char **argv) {', 'static int early_children_main(int argc,char **argv) {',
            'static int app_child_wait_loop(const char *mldr,char **child_argv,long child) {')


class SecretArgvDroppedAfterEachSpawn(unittest.TestCase):
    """REV F2: app_child_environment() sets __mldr_secret_argv for the app child's exec only. Each clone of the app child
    (early, late and app-only paths, and an app-only respawn) is followed at once by secret_argv_spawned(), which unsets it,
    before anything else runs: the environment snapshot the early path restores, the wait, or the next respawn."""

    def test_secret_argv_spawned_unsets_the_variable(self):
        self.assertIn('unsetenv("__mldr_secret_argv");', code(body('static void secret_argv_spawned(int keep) {')))

    def test_each_app_spawn_is_followed_by_secret_argv_spawned(self):
        seen = 0
        for signature in SPAWNERS:
            b = code(body(signature))
            parts = b.split('linux_display_spawn_child(')[1:]
            self.assertTrue(parts, signature)
            for after in parts:
                seen += 1
                rest = after[after.index(';') + 1:]
                self.assertIn('secret_argv_spawned(', rest, signature)
                between = re.sub(r'\s|free\(\w+\);', '', rest[:rest.index('secret_argv_spawned(')])
                self.assertEqual(between, '', '%s: between the spawn and secret_argv_spawned' % signature.split('(')[0])
        self.assertEqual(seen, 4)   # early, app-only, late, app-only respawn

    def test_the_early_path_drops_it_before_its_environment_snapshot(self):
        b = code(body(SPAWNERS[1]))
        self.assertLess(b.index('secret_argv_spawned('), b.index('char **children=env_snapshot();'))

    def test_the_device_host_never_holds_it(self):
        b = code(body('static int device_host_loop(int argc,char **argv) {'))
        self.assertNotIn('app_child_environment(', b)
        self.assertNotIn('__mldr_secret_argv', b)


class SnapshotBeforeChildEnvironment(unittest.TestCase):
    """SEC L2: on every path the hosted jobs' snapshot (spawn_daemons) is taken before app_child_environment() adds the
    app child's environment, and app_child_environment() runs nowhere else."""

    def test_spawn_daemons_runs_first_on_every_path(self):
        for signature in SPAWNERS[:2]:
            b = code(body(signature))
            self.assertLess(b.index('spawn_daemons(argv)'), b.index('app_child_environment()'), signature)
            between = b[b.index('spawn_daemons(argv)'):b.index('app_child_environment()')]
            self.assertNotRegex(between, r'\bif\(rc=spawn_daemons|else', signature)

    def test_the_device_host_returns_before_it(self):
        b = code(body(SPAWNERS[0]))
        self.assertLess(b.index('if(device_host)return device_host_loop('), b.index('app_child_environment()'))

    def test_called_only_on_those_paths(self):
        calls = [m.start() for m in re.finditer(r'\bapp_child_environment\(\)', code(SOURCE))]
        self.assertEqual(len(calls), 2)   # main and early_children_main (the definition takes void)


if __name__ == '__main__':
    unittest.main()
