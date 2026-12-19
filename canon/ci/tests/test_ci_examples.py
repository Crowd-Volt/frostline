"""canon/ci/examples: the CI example is generic and fork-safe.

The example workflow runs on a self-hosted runner, so it must never run a fork's pull request there, never use a
PR-controlled privileged helper, never trust "the newest artifact with this name", and never carry one app's private
names, paths, hosts or results. Tests read the files as text, so they hold for any edit that reintroduces one of them."""
import re
import shutil
import subprocess
import unittest
from pathlib import Path

EXAMPLES = Path(__file__).resolve().parents[1] / 'examples'
WORKFLOW = EXAMPLES / 'maestro-suite.yml'
BENCH = EXAMPLES / 'bench'
FORK_GUARD = 'github.event.pull_request.head.repo.full_name == github.repository'
# One private app's names, hosts, identifiers and measurements must not come back. Case-insensitive.
PRIVATE = re.compile(
    r'demoapp|morten|\bmkt[_-]|cve2e|ios-visual-shell|visual-session|hermesc|expo[-_ ]|fingerprint|'
    r'\bapp-backend\b|native-visual|whos-interested|wallet-|quick-help|sale-detail|\bd8ps_v6\b|\bcobalt\b.*\$|'
    r'\$\s?0\.\d{3}|\b\d{3}(\.\d)? ?s\b.*\bpass', re.I)


def example_files():
    return sorted(p for p in EXAMPLES.iterdir() if p.is_file())


def bench_files():
    return sorted(p for p in BENCH.rglob('*') if p.is_file())


def workflow_text():
    return '\n'.join(line for line in WORKFLOW.read_text().splitlines() if not line.lstrip().startswith('#'))


ROOT = Path(__file__).resolve().parents[3]
# the public repository, as action.yml's kit-repository default names it (the action's own home)
PUBLIC_REPO = re.search(r'kit-repository:(?:\n.*?)*?\n\s+default: (\S+)', (ROOT / 'action.yml').read_text()).group(1)
ACTION_REF = re.compile(re.escape(PUBLIC_REPO) + r'@([A-Za-z0-9._-]+)')


def action_refs():
    """(path, ref) of every `uses: OWNER/REPO@REF` of the public repository a user copies: README, docs and the examples."""
    files = [ROOT / 'README.md', *sorted((ROOT / 'docs').glob('*.md')), *sorted(p for p in EXAMPLES.rglob('*') if p.is_file())]
    return [(f, m.group(1)) for f in files if f.suffix in ('.md', '.yml', '.yaml') for m in ACTION_REF.finditer(f.read_text())]


class ActionRef(unittest.TestCase):
    def test_every_copied_action_ref_is_one_real_release_tag(self):
        """One place to bump at a release (RELEASE-DRIVER.md, "The public action tag"): every example names the same tag,
        and it is a release tag (vX.Y.Z, or alpha-X.Y.Z before 0.1.0), never an invented version that no release carries."""
        refs = action_refs()
        self.assertTrue(refs, f'no {PUBLIC_REPO}@REF found in README, docs or examples')
        self.assertEqual(len({ref for _, ref in refs}), 1, [(str(f.relative_to(ROOT)), ref) for f, ref in refs])
        self.assertRegex(refs[0][1], r'^(v\d+\.\d+\.\d+|alpha-\d+\.\d+\.\d+(\.\d+)?)$')
        pins = re.findall(r'FROSTLINE_VERSION=(\S+)', (ROOT / 'SKILL.md').read_text())
        self.assertEqual(set(pins), {refs[0][1]}, 'SKILL.md must install the release the action examples pin')
        for licence in (ROOT / 'LICENSES.md', ROOT / 'canon/stack/legal/LICENSE.head'):
            offered = re.findall(r'release tagged (\S+?)\)', licence.read_text())
            self.assertEqual(set(offered), {refs[0][1]}, f'{licence.relative_to(ROOT)}: the source offer names another tag')


class CiExamples(unittest.TestCase):
    def test_the_example_workflow_exists_under_a_neutral_name(self):
        self.assertTrue(WORKFLOW.is_file(), 'canon/ci/examples/maestro-suite.yml')
        for path in example_files():
            self.assertNotRegex(path.name.lower(), r'demoapp|morten', path.name)

    def test_no_private_app_identifiers_hosts_or_results(self):
        for path in example_files():
            for n, line in enumerate(path.read_text().splitlines(), 1):
                self.assertIsNone(PRIVATE.search(line), '%s:%d: %s' % (path.name, n, line.strip()))

    def test_the_job_never_runs_a_fork_on_the_self_hosted_runner(self):
        text = workflow_text()
        self.assertNotRegex(text, r'pull_request_target|workflow_run')
        self.assertIn('self-hosted', text)
        job = re.search(r'^  e2e:\n((?:    .*\n|\n)+)', text, re.M).group(1)
        guard = re.search(r'^    if: (.+)$', job, re.M)
        self.assertIsNotNone(guard, 'the self-hosted job has no `if:`')
        self.assertIn(FORK_GUARD, guard.group(1))
        # the guard must not be weakened by an `or` that lets a fork through
        self.assertEqual(guard.group(1).strip(), "github.event_name != 'pull_request' || " + FORK_GUARD)

    def test_checkout_keeps_no_token_and_the_workspace_is_clean(self):
        text = workflow_text()
        step = re.search(r'uses: actions/checkout@\S+[^\n]*\n((?:\s+with:\n(?:\s{10}.*\n)+)?)', text)
        self.assertIsNotNone(step)
        self.assertIn('persist-credentials: false', step.group(1))
        self.assertIn('clean: true', step.group(1))

    def test_no_secrets_and_least_privilege_tokens(self):
        text = workflow_text()
        self.assertNotIn('secrets.', text)
        perms = re.search(r'^permissions:\n((?:  .*\n)+)', text, re.M).group(1)
        self.assertEqual(sorted(re.findall(r'^  (\w[\w-]*): (\w+)', perms, re.M)),
                         [('actions', 'read'), ('contents', 'read')])

    def test_no_sticky_cache_and_no_checkout_script_runs_privileged(self):
        text = workflow_text()
        self.assertNotRegex(text, r'/var/cache|/srv/|YARN_CACHE_FOLDER=/|sudo')
        # the privileged helper is a file of the image, never of the workspace
        self.assertRegex(text, r'RESET_FIXTURES: /opt/')
        self.assertNotRegex(text, r'\.github/frostline/\S*(reset|backend)')
        script = (EXAMPLES / 'reset-fixtures.sh').read_text()
        self.assertIn('image', script.lower())

    def test_the_app_build_comes_from_a_trusted_producer_run(self):
        text = workflow_text()
        # not "the newest artifact with this name"
        self.assertNotRegex(text, r'actions/artifacts\?name=')
        run = re.search(r'gh run list\b[^\n]*\\?\n?[^\n]*', text)
        self.assertIsNotNone(run, 'the producer run is selected by `gh run list`')
        listing = text[text.index('gh run list'):text.index('gh run download')]
        for needed in ('--workflow', '--branch', '--event push', '--status success'):
            self.assertIn(needed, listing)
        self.assertIn('gh run download "$run_id"', text)


class BenchExample(unittest.TestCase):
    """canon/ci/examples/bench: the public bench prints a labelled table and JSON record, takes the price as an input,
    and names no private app, host or result."""

    def test_no_private_app_identifiers_hosts_or_results(self):
        self.assertTrue(bench_files())
        for path in bench_files():
            for n, line in enumerate(path.read_text().splitlines(), 1):
                self.assertIsNone(PRIVATE.search(line), '%s:%d: %s' % (path.relative_to(EXAMPLES), n, line.strip()))

    def test_output_shape_against_the_fake_cli(self):
        self.assertIsNotNone(shutil.which('jq'), 'the bench and its test need jq')
        r = subprocess.run(['bash', str(BENCH / 'test' / 'run.sh')], capture_output=True, text=True, timeout=600)   # a hang bound: ~90 s of it is sleep and spawns
        self.assertEqual(r.returncode, 0, (r.stdout + r.stderr)[-3000:])
        self.assertNotIn('FAIL', r.stdout)
        self.assertTrue(r.stdout.rstrip().endswith('PASS'), r.stdout[-2000:])


if __name__ == '__main__':
    unittest.main()
