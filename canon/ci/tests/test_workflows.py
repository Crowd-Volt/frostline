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


def parse_jobs(data):
    """{job_id: {'runs_on': [...], 'if': str|None}} of a workflow file, read by the export's own reader"""
    def of(node, key):
        return next((v for k, v in node.value if k.value == key), None)
    jobs = {}
    for name, job in getattr(of(ex.yaml_nodes(data), 'jobs'), 'value', []):
        runs_on, cond = of(job, 'runs-on'), of(job, 'if')
        jobs[name.value] = {'runs_on': ex._labels(runs_on) if runs_on else [], 'if': cond.value if cond else None}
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
    data = text.encode('utf-8') if isinstance(text, str) else text
    nodes = list(ex.yaml_walk(ex.yaml_nodes(data)))
    if not any(keys == ('permissions',) for keys, _, _ in nodes):
        findings.append('%s: missing workflow-level permissions:' % path)
    for _, node, key in nodes:
        for one in [n for n in (key, node) if n is not None and n.id == 'scalar']:
            for trigger in re.findall(r'\b(?:pull_request_target|workflow_run)\b', one.value):
                findings.append('%s:%d: uses %s' % (path, one.start_mark.line + 1, trigger))
    jobs = parse_jobs(data)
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
        self.assertEqual(len(whats), 3, whats)   # its environment and its two permissions
        self.assertTrue(all('release signer alone' in w for w in whats), whats)

    def test_no_other_spelling_gets_them_through_in_another_file(self):
        """YAML has many ways to write the same key and value; GitHub reads them all"""
        base = ('name: x\non:\n  workflow_dispatch:\npermissions:\n  contents: read\njobs:\n  a:\n    runs-on: ubuntu-24.04\n%s'
                '    steps:\n      - run: "true"\n')
        self.assertEqual(self.findings((base % '').encode(), '.github/workflows/other.yml'), [])
        for block in ('    permissions:\n      id-token: write\n', '    permissions:\n      "id-token": write\n', "    permissions:\n      'id-token': write\n",
                      '    permissions:\n      id-token: "write"\n', '    permissions:\n      id-token : write\n', '    permissions:\n      ? id-token\n      : write\n',
                      '    "permissions":\n      id-token: write\n', '    permissions : {id-token: write}\n', '    permissions: {"id-token" : "write"}\n',
                      '    permissions:\n      "id\\x2dtoken": write\n', '    permissions:\n      id-token: !!str write\n', '    permissions:\n      id-token: >-\n        write\n',
                      '    permissions:\n      ID-Token: Write\n', '    env: &p\n      id-token: write\n    permissions: *p\n',
                      '    permissions: "write-all"\n', '    permissions: write-all # all\n', '    permissions:\n', '    permissions: [contents]\n'):
            with self.subTest(block=block):
                whats = [f['what'] for f in self.findings((base % block).encode(), '.github/workflows/other.yml')]
                self.assertTrue(any(w.startswith('permission') for w in whats), whats)
        for block in ('    environment: release\n', '    "environment": release\n', "    environment: 'release'\n", '    environment: {name: release}\n',
                      '    environment:\n      "name": Release\n      url: x\n', '    environment: ${{ inputs.where }}\n', '    environment: [release]\n'):
            with self.subTest(block=block):
                whats = [f['what'] for f in self.findings((base % block).encode(), '.github/workflows/other.yml')]
                self.assertTrue(whats and all(w.startswith('the environment release belongs to the release signer alone') for w in whats), whats)
        for block in ('    environment: preview\n', '    environment: {name: preview, url: x}\n'):
            self.assertEqual(self.findings((base % block).encode(), '.github/workflows/other.yml'), [])

    def test_a_file_that_can_be_read_in_two_ways_is_refused(self):
        good = 'on: push\npermissions: {}\njobs: {}\n'
        self.assertEqual(self.findings(good.encode(), '.github/workflows/other.yml'), [])
        for text in (good + 'permissions: write-all\n', good + 'Permissions: write-all\n', good + '---\n' + good, 'on: [push\n', '- on\n', '',
                     good + 'x: &a [1, *a]\n', good + 'a: &a [1, 2]\n' + ''.join('%s: &%s [%s]\n' % (b, b, ', '.join(['*' + a] * 9)) for a, b in zip('abcdefgh', 'bcdefghi')),
                     good + 'x: &a {b: 1}\ny: {<<: *a}\n', good + '? [a, b]\n: 1\n', good + '\x00'):
            with self.subTest(text=text):
                whats = [f['what'] for f in self.findings(text.encode(), '.github/workflows/other.yml')]
                self.assertTrue(whats and 'cannot be judged' in whats[0], whats)
        for data in (good.encode('utf-16'), b'\xff' + good.encode()):
            self.assertIn('cannot be judged', self.findings(data, '.github/workflows/other.yml')[0]['what'])

    def test_the_other_rules_read_every_spelling_too(self):
        good = 'on:\n  pull_request:\npermissions: {}\njobs:\n  a:\n    runs-on: ubuntu-24.04\n'
        for old, new, says in (('runs-on: ubuntu-24.04', '"runs-on": big', "runs-on 'big'"), ('runs-on: ubuntu-24.04', 'runs-on : [big]', "runs-on 'big'"),
                               ('runs-on: ubuntu-24.04', 'runs-on: {group: big}', 'runner group'), ('runs-on: ubuntu-24.04', 'runs-on:', "runs-on ''"),
                               ('runs-on: ubuntu-24.04', 'runs-on: [ubuntu-24.04, [big]]', 'runner group'),
                               ('runs-on: ubuntu-24.04', 'runs-on: "self\\x2dhosted"', 'self-hosted runner'),
                               ('  pull_request:', '  "pull_request\\x5ftarget":', 'pull_request_target trigger'), ('  pull_request:', '  - workflow_run', 'workflow_run trigger')):
            with self.subTest(new=new):
                whats = [f['what'] for f in self.findings(good.replace(old, new).encode(), '.github/workflows/other.yml')]
                self.assertTrue(any(says in w for w in whats), whats)
        only_the_job = good.replace('permissions: {}\n', '') + '    permissions: {}\n'
        self.assertIn('no workflow-level', self.findings(only_the_job.encode(), '.github/workflows/other.yml')[0]['what'])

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
