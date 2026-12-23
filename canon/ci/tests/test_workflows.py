"""Workflow fork-safety tests: no self-hosted runner job can execute untrusted fork PR code, and every whitelisted
workflow passes export.py check 6 (workflows)."""
import importlib.util
import re
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
WF_DIR = REPO / '.github/workflows'
WL_FILE = REPO / 'canon/ci/export/WHITELIST'

spec = importlib.util.spec_from_file_location('export_tool_wf', HERE.parent / 'export.py')
ex = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ex)

# Exact repository-ownership check that blocks fork pull_request runs before a runner is assigned.
FORK_GUARD = 'github.event.pull_request.head.repo.full_name == github.repository'
ALLOWED_GUARDS = (
    FORK_GUARD,
    "github.event_name != 'pull_request' || " + FORK_GUARD,
    'github.event_name != "pull_request" || ' + FORK_GUARD,
)


def parse_jobs(text):
    """Minimal indentation-based parser for top-level `jobs:` entries -> {job_id: {'runs_on': [...], 'if': str|None}}."""
    lines = ex._yaml_text(text.encode('utf-8') if isinstance(text, str) else text)
    jobs = {}
    in_jobs = False
    job_indent = None
    cur_job = None
    i = 0
    while i < len(lines):
        line = lines[i]
        stripped = line.strip()
        if not stripped:
            i += 1
            continue
        indent = len(line) - len(line.lstrip())
        if indent == 0:
            in_jobs = stripped == 'jobs:'
            cur_job = None
            job_indent = None
            i += 1
            continue
        if not in_jobs:
            i += 1
            continue
        if job_indent is None:
            job_indent = indent
        if indent == job_indent and stripped.endswith(':'):
            cur_job = stripped[:-1].strip()
            jobs[cur_job] = {'runs_on': [], 'if': None}
            i += 1
            continue
        if cur_job is not None and indent > job_indent:
            m_if = re.match(r'^(\s*)if:\s*(.+)$', line)
            if m_if and len(m_if.group(1)) == job_indent + 2:
                jobs[cur_job]['if'] = m_if.group(2).strip()
            m_ro = re.match(r'^(\s*)runs-on:\s*(.*)$', line)
            if m_ro and len(m_ro.group(1)) == job_indent + 2:
                ro_indent, val = len(m_ro.group(1)), m_ro.group(2).strip()
                tokens = []
                if val:
                    tokens = [t.strip().strip('\'"') for t in re.split(r'[\[\],]', val) if t.strip()]
                else:
                    j = i + 1
                    while j < len(lines):
                        later = lines[j]
                        if later.strip() and len(later) - len(later.lstrip()) <= ro_indent:
                            break
                        cleaned = re.sub(r'^\s*-\s*', '', later)
                        tokens += [t.strip().strip('\'"') for t in re.split(r'[\[\],]', cleaned) if t.strip()]
                        j += 1
                jobs[cur_job]['runs_on'] = tokens
        i += 1
    return jobs


def _guard_ok(expr):
    if not expr:
        return False
    norm = re.sub(r'\s+', ' ', expr.strip())
    if norm.startswith('${{') and norm.endswith('}}'):
        norm = norm[3:-2].strip()
    return norm in ALLOWED_GUARDS


def audit_workflow(path, text):
    """Returns a list of fork-safety findings for one workflow YAML."""
    findings = []
    lines = ex._yaml_text(text.encode('utf-8') if isinstance(text, str) else text)
    has_top_permissions = any(re.match(r'^permissions:\s*', line) for line in lines)
    if not has_top_permissions:
        findings.append('%s: missing workflow-level permissions:' % path)
    for n, line in enumerate(lines, 1):
        if re.search(r'\bpull_request_target\b', line):
            findings.append('%s:%d: uses pull_request_target' % (path, n))
        if re.search(r'\bworkflow_run\b', line):
            findings.append('%s:%d: uses workflow_run' % (path, n))
    jobs = parse_jobs(text)
    if not jobs:
        findings.append('%s: no jobs parsed' % path)
    for job_id, info in jobs.items():
        runs_on = info['runs_on']
        if not runs_on:
            findings.append('%s: job %r has no runs-on' % (path, job_id))
            continue
        is_hosted = all(ex.HOSTED_LABEL.match(tok) for tok in runs_on)
        if not is_hosted and not _guard_ok(info['if']):
            findings.append('%s: non-hosted job %r (runs-on=%r) lacks fork-PR guard `if:` (got %r)' % (
                path, job_id, runs_on, info['if']))
    return findings


class TestRepoWorkflows(unittest.TestCase):
    def test_every_repo_workflow_is_fork_safe(self):
        self.assertTrue(WF_DIR.is_dir(), 'missing .github/workflows/')
        wfs = sorted(p for p in WF_DIR.iterdir() if p.is_file() and p.suffix in ('.yml', '.yaml'))
        self.assertTrue(wfs, 'expected at least one workflow in .github/workflows/')
        findings = []
        for wf in wfs:
            rel = wf.relative_to(REPO).as_posix()
            findings.extend(audit_workflow(rel, wf.read_text(encoding='utf-8')))
        self.assertEqual(findings, [], '\n'.join(findings))

    def test_whitelisted_workflows_pass_export_check_6(self):
        rules = ex.parse_whitelist(WL_FILE.read_text(encoding='utf-8'))
        files = {}
        for wf in sorted(WF_DIR.iterdir()):
            if not wf.is_file():
                continue
            rel = wf.relative_to(REPO).as_posix()
            if any(ex.covers(r, rel) for r in rules):
                files[rel] = wf.read_bytes()
        self.assertIn('.github/workflows/pr-check.yml', files)
        rep = ex.check_workflows(files)
        self.assertEqual((rep['status'], rep['findings']), ('PASS', []))


class TestWorkflowAuditor(unittest.TestCase):
    BASE = """name: Test
on:
  pull_request:
permissions:
  contents: read
jobs:
  build:
    runs-on: [self-hosted, linux, arm64]
    steps:
      - run: echo ok
"""

    def test_ungated_self_hosted_job_is_rejected(self):
        findings = audit_workflow('w.yml', self.BASE)
        self.assertTrue(any('lacks fork-PR guard' in f for f in findings), findings)

    def test_custom_runner_label_without_fork_guard_is_rejected(self):
        wf = self.BASE.replace('[self-hosted, linux, arm64]', 'my-private-arm-box')
        findings = audit_workflow('w.yml', wf)
        self.assertTrue(any('lacks fork-PR guard' in f for f in findings), findings)

    def test_gated_self_hosted_jobs_pass(self):
        for guard in ALLOWED_GUARDS:
            wf = self.BASE.replace('  build:\n', '  build:\n    if: %s\n' % guard)
            self.assertEqual(audit_workflow('w.yml', wf), [], guard)

    def test_pull_request_target_is_rejected_even_with_if_guard(self):
        wf = self.BASE.replace('pull_request:', 'pull_request_target:').replace(
            '  build:\n', '  build:\n    if: %s\n' % ALLOWED_GUARDS[1])
        findings = audit_workflow('w.yml', wf)
        self.assertTrue(any('pull_request_target' in f for f in findings), findings)

    def test_hosted_job_passes_without_fork_guard(self):
        wf = self.BASE.replace('[self-hosted, linux, arm64]', 'ubuntu-24.04')
        self.assertEqual(audit_workflow('w.yml', wf), [])


class TestReleaseSignWorkflow(unittest.TestCase):
    """check 6 lets id-token and contents write through in the release signer alone, and only byte for byte as reviewed. What the
    file has to say is test_release_publish.py's (Workflow)"""
    PATH = '.github/workflows/release-sign.yml'

    def setUp(self):
        self.text = (REPO / self.PATH).read_bytes()

    def findings(self, text, path=None):
        return ex.check_workflows({path or self.PATH: text})['findings']

    def test_the_release_signer_passes(self):
        self.assertEqual(self.findings(self.text), [])
        self.assertIn(b'      id-token: write\n      contents: write\n', self.text)

    def test_its_permissions_anywhere_else_are_refused(self):
        whats = [f['what'] for f in self.findings(self.text, '.github/workflows/other.yml')]
        self.assertEqual(len(whats), 2, whats)
        self.assertTrue(all('release signer alone' in w for w in whats), whats)

    def test_any_other_byte_in_it_is_refused(self):
        second = b'jobs:\n  extra:\n    permissions:\n      id-token: write\n    uses: somebody/else/.github/workflows/x.yml@main\n'
        for change in ((b'    environment: release\n', b''), (b'  workflow_dispatch:\n', b'  "push":\n  workflow_dispatch:\n'),
                       (b'  workflow_dispatch:\n', b'  push :\n  workflow_dispatch:\n'), (b'jobs:\n', second), (b'refs/heads/main', b'refs/heads/other'),
                       (b'# AGENTS:', b'# agents:'), (b' check \\\n', b' state \\\n')):
            with self.subTest(change=change):
                text = self.text.replace(*change)
                self.assertNotEqual(text, self.text)
                whats = [f['what'] for f in self.findings(text)]
                self.assertTrue(whats and all('SIGN_WORKFLOW_SHA256' in w for w in whats), whats)

    def test_a_broader_permission_is_refused_even_there(self):
        text = self.text.replace(b'      contents: write\n', b'      contents: write\n      packages: write\n')
        whats = [f['what'] for f in self.findings(text)]
        self.assertIn('permission packages: write is broader than read access to contents and pull-requests', whats)


if __name__ == '__main__':
    unittest.main()
