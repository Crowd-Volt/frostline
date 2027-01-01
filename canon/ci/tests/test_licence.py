"""Frostline's own code is GPL-3.0-only (founder, 2026-12-07); every place that states the licence says so, and the
files that keep another licence are the ones LICENSE names."""

import hashlib
import importlib.util
import json
import re
import subprocess
import tempfile
import tomllib
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
LEGAL = REPO / 'canon/stack/legal'
# sha256 of the FSF's gpl-3.0.txt (also Debian's /usr/share/common-licenses/GPL-3)
GPL3_SHA256 = '3972dc9744f6499f0f9b2dbf76696f2ae7ad8af9b23dde66d6af86c9dfb36986'
# Licence names a file header may carry (its first HEADER_BYTES), and where LICENSE section 1 says each is allowed.
# Some folders are not in the public export: the test names them without requiring them to exist.
LICENCE_TOKEN = re.compile(r'\b(0BSD|CC0|MIT|GPL-2\.0|GPLv2|LGPL[-0-9.]*|MPL-2\.0|Apache-2\.0|BSD-[23]-Clause|ISC)\b')
HEADER_BYTES = 800
OTHER_LICENCE_DIRS = {
    'runtime/indium-metal/msl/tests/angle-': {'BSD-3-Clause'},
    'runtime/indium-metal/lab/tests/viewport-origin/': {'0BSD'},
    'runtime/indium-metal/msl/': {'0BSD'},
    'runtime/indium-metal/census/': {'0BSD'},
    'runtime/indium-metal/lab/': {'0BSD'},
    'canon/darling/tests/': {'0BSD'},
    'canon/valtools/lab3-v58/fixture/': {'MIT'},
    'canon/stack/scoreboard/fixtures/': {'CC0'},
    'canon/go/cli/reviewflow/wrapper.js': {'MIT'},
    'canon/go/review': {'MIT'},
    'buildkit/swb/compat/': {'Apache-2.0'},
    'buildkit/fl-ibtool/': {'MIT'},
    'buildkit/swb/text_names.py': {'MIT'},
    'buildkit/macros/Sources/SwiftDataMacros/Checks.swift': {'MIT'},
    'buildkit/macros/Sources/AppIntentsMacros/EntityProperty.swift': {'MIT'},
    'buildkit/macros/Sources/AppIntentsMacros/UnionValue.swift': {'MIT'},
    'buildkit/swb/kotlin/flb.init.gradle': {'MIT'},
    'buildkit/metal/more_functions.h': {'0BSD'},
}
# Files whose header names a third-party component's licence, not their own.
MENTIONS = {
    'canon/go/tools/typescript.py': {'Apache-2.0'},
    'buildkit/assets/UPSTREAM': {'MIT'},
    'buildkit/toolchain/versions.env': {'Apache-2.0'},
    'buildkit/metal/UPSTREAM': {'0BSD'},
    'canon/valtools/c4378/mklayer65.sh': {'Apache-2.0'},
    'runtime/indium-metal/lab/probes/mapprobe43/build.sh': {'BSD-2-Clause'},
    'runtime/indium-metal/msl/flmslc.py': {'Apache-2.0'},
    'runtime/indium-metal/FLIndiumMetal.mm': {'0BSD', 'MIT'},
    'runtime/indium-metal/msl/tests/angle-three-lightprobe.metal': {'MIT'},
}
# Third-party trees and licence files themselves: section 1 names them, their contents are not scanned.
NOT_SCANNED = ('canon/go/vendor/', 'canon/darling/series/', 'runtime/indium-metal/third_party/astcenc/',
               'buildkit/macros/Sources/FoundationMacros/', 'buildkit/NOTICE', 'canon/stack/legal/',
               'LICENSE', 'COPYING', 'THIRD-PARTY-NOTICES', 'canon/ci/tests/test_licence.py', 'canon/go/codemode/runpolicy/internal/yaml/')
# Licence prose without a short name; a file whose header has it must be named in LICENSE section 1 on its own.
LICENCE_PROSE = re.compile(r'LICENSE file at the root|Permission is hereby granted|either version 2|Apache License')
THIRD_PARTY_FILES = ('runtime/indium-metal/msl/make-metallib.py', 'buildkit/swb/pods/CompilerPlugin.swift')
# Whole Darling files (their header says "This file is part of Darling") outside a patch; LICENSE section 1 names each folder.
DARLING_COPY_DIRS = ('canon/darling/tests/identity/fixtures/',)
PATCH_SUFFIXES = ('.patch', '.diff')
# Docs, data and captured results describe third-party components; only code and fixtures carry a licence header.
DATA_SUFFIXES = ('.md', '.json', '.txt', '.lock', '.log', '.sha256', '.csv', '.png', '.jpg')


def candidates() -> list[str]:
    """Tracked files that name a licence or Darling anywhere (git grep is the fast filter; the header test is below)."""
    result = subprocess.run(['git', '-C', str(REPO), 'grep', '-lIzE', '-e', LICENCE_TOKEN.pattern.replace('\\b', ''),
                             '-e', 'This file is part of Darling', '-e', LICENCE_PROSE.pattern, '--', '.'], capture_output=True, text=True)
    if result.returncode not in (0, 1):
        raise AssertionError(f'git grep failed: {result.stderr.strip()}')
    return [rel for rel in result.stdout.split('\0') if rel]


def header(rel: str) -> str:
    try:
        with open(REPO / rel, 'rb') as f:
            return f.read(HEADER_BYTES).decode(errors='replace')
    except (FileNotFoundError, IsADirectoryError):
        return ''


def allowed_ids(rel: str) -> set[str]:
    folders = [folder for folder in OTHER_LICENCE_DIRS if rel.startswith(folder)]
    return (OTHER_LICENCE_DIRS[max(folders, key=len)] if folders else set()) | MENTIONS.get(rel, set())


def named(section: str, path: str) -> bool:
    return re.search(re.escape(path.rstrip('/')) + r'(?![\w/-])', section) is not None


def section_one(text: str) -> str:
    return text.split('\n2. ', 1)[0]


class LicenceTest(unittest.TestCase):
    def test_copying_is_the_gpl3_text(self) -> None:
        self.assertEqual(hashlib.sha256((REPO / 'COPYING').read_bytes()).hexdigest(), GPL3_SHA256)

    def test_license_head_names_gpl3_only(self) -> None:
        head = section_one((LEGAL / 'LICENSE.head').read_text())
        self.assertIn('SPDX: GPL-3.0-only', head)
        self.assertNotIn('TODO', head)

    def test_license_is_generated_from_head(self) -> None:
        series = json.loads((LEGAL / 'SOURCE-OFFER.json').read_text())['series']
        head = (LEGAL / 'LICENSE.head').read_text().replace('@SERIES@', series)
        self.assertTrue((LEGAL / 'LICENSE').read_text().startswith(head), 'regenerate canon/stack/legal/LICENSE from LICENSE.head')

    def test_the_repository_licence_is_the_plain_gpl3_text(self) -> None:
        """GitHub names a repository's licence from its root LICENSE (licensee): only the unmodified GPL-3.0 text is detected,
        so the root LICENSE is COPYING byte for byte, and the map of which licence covers which part is LICENSES.md."""
        self.assertEqual((REPO / 'LICENSE').read_bytes(), (REPO / 'COPYING').read_bytes(), 'LICENSE must be a copy of COPYING')

    def test_licenses_md_is_the_kit_licence_map(self) -> None:
        """LICENSES.md is the kit's LICENSE (the map, the source offer and the licence texts) in one text block, so GitHub shows
        it as written (a bare <id> or an indented line would render as HTML or code); regenerate it from canon/stack/legal/LICENSE."""
        want = '```text\n' + (LEGAL / 'LICENSE').read_text() + '```\n'
        self.assertEqual((REPO / 'LICENSES.md').read_text(), want,
                         "regenerate LICENSES.md: { printf '```text\\n'; cat canon/stack/legal/LICENSE; printf '```\\n'; } > LICENSES.md")

    def test_every_patch_that_names_the_commit_it_came_from_is_in_the_source_offer(self) -> None:
        """the kit's notices print SOURCE-OFFER.json's patch_sources, and nothing else in a kit says where a Darling patch came from.
        A patch says it in its message, as OWNER/REPOSITORY COMMIT; one whose origin is ours may name a commit that it did not take."""
        offered = {(row['patch'], row['repository'], row['commit']) for row in json.loads((LEGAL / 'SOURCE-OFFER.json').read_text())['patch_sources']}
        named = re.compile(r'\b((?:x86sim|darlinghq)/darling[a-z-]*)[ @]([0-9a-f]{7,40})\b')
        missing, seen = [], 0
        for patch in sorted((REPO / 'canon/darling/series').glob('*.patch')):
            message = patch.read_text(errors='replace').split('\n---\n', 1)[0]
            if re.search(r'^Origin: (?:ours|Frostline)\b', message, re.M):
                continue
            number = patch.name.split('-')[1]
            for repository, commit in named.findall(message):
                seen += 1
                if not any(d == number and r == repository and c.startswith(commit) for d, r, c in offered):
                    missing.append('%s: %s %s' % (number, repository, commit))
        self.assertGreater(seen, 40)
        self.assertEqual(missing, [])

    def test_the_public_legal_files_hold_no_placeholder(self) -> None:
        for rel in ('NOTICE', 'LICENSE', 'LICENSES.md', 'SECURITY.md', 'CONTRIBUTING.md', 'canon/stack/legal/LICENSE.head',
                    'canon/stack/legal/SOURCE-OFFER.json', 'THIRD-PARTY-NOTICES', 'canon/stack/legal/THIRD-PARTY-NOTICES',
                    'canon/stack/legal/THIRD-PARTY-NOTICES.import-only'):
            text = (REPO / rel).read_text()
            for word in ('TODO(', 'TODO-', 'invite-only', 'DRAFT', 'draft for legal'):
                self.assertNotIn(word, text, rel)

    def test_notice_and_license_name_one_copyright_holder(self) -> None:
        holder = (REPO / 'NOTICE').read_text().splitlines()[1]
        self.assertRegex(holder, r'^Copyright \(C\) 2026 \S.* and the Frostline contributors$')
        self.assertIn(holder, section_one((LEGAL / 'LICENSE.head').read_text()))

    def test_pyproject_licence(self) -> None:
        project = tomllib.loads((REPO / 'pyproject.toml').read_text())['project']
        self.assertEqual(project['license'], 'GPL-3.0-only')
        for name in project['license-files']:
            self.assertTrue((REPO / name).is_file(), name)

    def test_docs_state_gpl3_only(self) -> None:
        for name in ('README.md', 'CONTRIBUTING.md'):
            text = (REPO / name).read_text()
            self.assertIn('GPL-3.0-only', text, name)
            self.assertNotIn('pending legal review', text, name)

    def test_other_licences_are_named_in_license(self) -> None:
        section = section_one((LEGAL / 'LICENSE.head').read_text())
        for folder in (*OTHER_LICENCE_DIRS, *DARLING_COPY_DIRS, *NOT_SCANNED[:5], *THIRD_PARTY_FILES):
            self.assertTrue(named(section, folder), f'LICENSE section 1 does not name {folder}')
        for rel in candidates():
            if rel.startswith(NOT_SCANNED) or rel.endswith(PATCH_SUFFIXES + DATA_SUFFIXES) or '/results/' in rel:
                continue
            text = header(rel)
            if rel.startswith(DARLING_COPY_DIRS) and 'This file is part of Darling' in text:
                continue
            for token in set(LICENCE_TOKEN.findall(text)):
                self.assertIn(token, allowed_ids(rel), f'{rel} names {token} in its header; name it in LICENSE section 1')
            if 'This file is part of Darling' in text:
                self.fail(f'{rel} is a Darling file; name its folder in LICENSE section 1')
            if LICENCE_PROSE.search(text) and rel not in THIRD_PARTY_FILES:
                self.fail(f'{rel} states a licence in prose; name it in LICENSE section 1 and THIRD_PARTY_FILES')

    def test_allowed_ids_take_the_longest_folder(self) -> None:
        self.assertEqual(allowed_ids('runtime/indium-metal/msl/tests/angle-cube.metal'), {'BSD-3-Clause'})
        self.assertEqual(allowed_ids('runtime/indium-metal/msl/x.cpp'), {'0BSD'})
        self.assertEqual(allowed_ids('runtime/indium-metal/other.mm'), set())
        self.assertEqual(allowed_ids('canon/x.py'), set())
        self.assertTrue(named('a runtime/indium-metal (x)', 'runtime/indium-metal/'))
        self.assertFalse(named('runtime/indium-metal/third_party/astcenc', 'runtime/indium-metal/'))

def gen_legal():
    spec = importlib.util.spec_from_file_location('gen_legal', LEGAL / 'gen_legal.py')
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def buildinfo(version: str, deps: list[tuple[str, str]], tail: str = '') -> bytes:
    """A Go binary's build information blob (Go 1.18+ inline format), as `go version -m` reads it."""
    def string(text: str) -> bytes:
        raw, n, size = text.encode(), b'', len(text.encode())
        while True:
            n += bytes([(size & 0x7f) | (0x80 if size > 0x7f else 0)])
            size >>= 7
            if not size:
                return n + raw
    info = 'path\tfrostline/cmd/x\nmod\tfrostline\t(devel)\t\n' + ''.join('dep\t%s\t%s\th1:x=\n' % d for d in deps) + tail
    head = b'\xff Go buildinf:' + bytes([8, 2]) + bytes(16)
    return b'\x7fELF' + bytes(12) + head + string(version) + string('0' * 16 + info + '1' * 16)


class ThirdPartyNoticesTest(unittest.TestCase):
    """THIRD-PARTY-NOTICES names every Go module the kit's programs link and every third-party tree in the repository."""

    def setUp(self) -> None:
        self.g = gen_legal()
        self.d = json.loads((LEGAL / 'components.json').read_text())

    def test_repository_has_no_unlisted_component(self) -> None:
        self.assertEqual(self.g.repo_problems(self.d), [])

    def test_the_go_ports_and_vendored_modules_are_listed(self) -> None:
        listed = {m for c in self.d['run_kit'] for m in c.get('go_modules', ())}
        for module in ('golang.org/x/sys@v0.42.0', 'modernc.org/sqlite@v1.48.1', 'go@go1.25.14'):
            self.assertIn(module, listed)
        sources = [s for c in self.d['run_kit'] for s in c.get('source', ())]
        self.assertIn('canon/go/codemode/runpolicy/internal/yaml/', sources)
        notices = (REPO / 'THIRD-PARTY-NOTICES').read_text()
        for name in ('golang.org/x/sys', 'PyYAML', 'Kirill Simonov', 'modernc.org/libc LICENSE-3RD-PARTY.md', 'SQLite Is Public Domain'):
            self.assertIn(name, notices)

    def test_an_unlisted_module_a_stale_one_and_an_unnamed_licence_file_fail(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'canon/go/vendor').mkdir(parents=True)
            (root / 'canon/go/vendor/modules.txt').write_text('# example.org/new v1.2.3\n## explicit\n# example.org/kept v1.0.0\nexample.org/kept\n')
            d = {'run_kit': [{'go_modules': ['example.org/kept@v1.0.0', 'example.org/gone@v0.1.0'], 'source': ['third/ok/']}],
                 'build_kit': []}
            problems = self.g.repo_problems(d, root, ['third/ok/LICENSE', 'third/new/LICENSE.txt', 'LICENSE', 'canon/go/vendor/x/LICENSE'])
        self.assertEqual(len(problems), 3, problems)
        self.assertIn('example.org/new@v1.2.3', problems[0])
        self.assertIn('example.org/gone@v0.1.0', problems[1])
        self.assertIn('third/new/LICENSE.txt', problems[2])

    def test_a_build_s_licence_list_names_only_allowed_licences_with_their_text(self) -> None:
        """the page's bundled npm packages: every package on the generated list is under one licence of the
        allow-set and carries its text; nothing about them is written by hand"""
        def listing(*entries: tuple[str, str]) -> str:
            rule = '\n\n' + '-' * 72 + '\n\n'
            return 'Third-party code in this build (%d packages)%s%s\n' % (len(entries), rule, rule.join(
                head + ('\n\n' + text if text else '') for head, text in entries))

        ok = ('react 19.1.0 (MIT)', 'MIT License\n\nCopyright (c) Meta'), ('@fontsource-variable/inter 5.3.2 (OFL-1.1)', 'SIL OPEN FONT LICENSE')
        page = {'name': 'page', 'build': 'page/', 'licence_list': 'page/dist/licenses.txt', 'why': 'bundled'}
        d = {'run_kit': [], 'build_kit': [], 'source_only': [page]}
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'canon/go/vendor').mkdir(parents=True)
            (root / 'canon/go/vendor/modules.txt').write_text('')
            (root / 'page/dist').mkdir(parents=True)
            tracked = ['page/package.json', 'page/dist/licenses.txt']

            def problems(*entries: tuple[str, str], text: str | None = None, files: list[str] = tracked) -> list[str]:
                (root / 'page/dist/licenses.txt').write_text(listing(*entries) if text is None else text)
                return self.g.repo_problems(d, root, files)

            self.assertEqual(problems(*ok), [])
            for head, why in (('left-pad 1.3.0 (GPL-3.0-only)', 'GPL-3.0-only'), ('dual 1.0.0 (MIT OR GPL-2.0)', 'MIT OR GPL-2.0'),
                              ('nolicence 1.0.0 (undefined)', 'undefined'), ('empty 1.0.0 ()', 'no licence')):
                found = problems(*ok, (head, 'some text'))
                self.assertEqual(len(found), 1, found)
                self.assertIn(head.split(' (')[0], found[0])
                self.assertIn('is under %s, which is not one of' % why, found[0])
            found = problems(*ok, ('bare 2.0.0 (ISC)', ''))
            self.assertEqual(len(found), 1, found)
            self.assertIn('bare 2.0.0 carries no licence text', found[0])
            found = problems(text=listing(*ok).replace('(2 packages)', '(3 packages)'))
            self.assertIn('the header counts 3 packages, the list holds 2', found[0])
            self.assertIn('not a bundle licence list', problems(text='MIT\n')[0])
            # the list is the build's only licence file: another one beside it is unlisted third-party code
            (root / 'page/dist/LICENSE-extra').write_text('GPL')
            found = problems(*ok, files=[*tracked, 'page/dist/LICENSE-extra'])
            self.assertEqual(len(found), 1, found)
            self.assertIn('page/dist/LICENSE-extra is a third-party licence file', found[0])
            # a tree with the build must hold its list; a tree without it (the public export) has nothing of it to read
            self.assertIn('page/ holds no page/dist/licenses.txt', problems(*ok, files=['page/package.json'])[0])
            self.assertEqual(problems(*ok, files=['README.md']), [])
            # a written licence is refused: the list is the record
            page['licence'] = 'MIT'
            self.assertIn('never a written licence', problems(*ok)[0])
        mine = [c for c in self.d['source_only'] if c.get('build') == 'review/canvas/']
        self.assertEqual([(c['licence_list'], 'licence' in c) for c in mine], [('review/canvas/dist/licenses.txt', False)])

    def test_a_go_binary_links_only_listed_modules(self) -> None:
        blob = buildinfo('go1.25.14', [('golang.org/x/sys', 'v0.42.0'), ('example.org/new', 'v1.0.0')])
        self.assertEqual(self.g.go_modules(blob), ['go@go1.25.14', 'golang.org/x/sys@v0.42.0', 'example.org/new@v1.0.0'])
        problems = self.g.go_binary_problems(self.d, './libexec/frostline-core', blob)
        self.assertEqual(len(problems), 1, problems)
        self.assertIn('example.org/new@v1.0.0', problems[0])
        # the same module in a binary no component covers for it: the darwin front does not carry the SQLite stack
        sqlite = buildinfo('go1.25.14', [('modernc.org/sqlite', 'v1.48.1')])
        self.assertEqual(len(self.g.go_binary_problems(self.d, './libexec/frostline-client/frostline-darwin-arm64', sqlite)), 1)
        self.assertEqual(self.g.go_binary_problems(self.d, './libexec/frostline-core', sqlite), [])
        self.assertIsNone(self.g.go_modules(b'\x7fELF' + bytes(64)))

    def test_an_unreadable_go_binary_fails_closed_and_the_real_blob_is_found(self) -> None:
        """SEC-oss-repo MED-2: a Go binary with no readable blob is refused; a copy of the magic before the blob is skipped"""
        stripped = b'\x7fELF' + bytes(60) + b'..runtime.goexit..'
        self.assertEqual(len(self.g.go_binary_problems(self.d, './libexec/frostline-core', stripped)), 1)
        self.assertEqual(self.g.go_binary_problems(self.d, './stack/tools/frostline-tsc/tsc', stripped), [])   # upstream's
        blob = buildinfo('go1.25.14', [('golang.org/x/sys', 'v0.42.0')])
        decoy = b'\x7fELF' + bytes(11) + b'\xff Go buildinf:\x08\x00' + bytes(16)   # a constant, flags without bit 2
        padded = decoy + bytes(-len(decoy) % 16) + blob[16:]   # the real blob after it, 16-byte aligned
        self.assertEqual(self.g.go_modules(padded), ['go@go1.25.14', 'golang.org/x/sys@v0.42.0'])
        self.assertIsNone(self.g.go_modules(b'\xff Go buildinf:\x08\x02' + bytes(16) + b'\xff\xff\xff\xff\xff\x7f'))

    def test_a_replace_or_an_unread_line_and_a_failed_git_fail_the_check(self) -> None:
        """SEC-oss-repo MED-3: nothing is skipped silently"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'canon/go/vendor').mkdir(parents=True)
            (root / 'canon/go/vendor/modules.txt').write_text('# example.org/a v1.0.0 => ../a\n')
            (root / 'canon/stack/tools/goru-worker').mkdir(parents=True)
            (root / 'canon/stack/tools/goru-worker/go.mod').write_text(
                'module m\n\ngo 1.25.14\n\nrequire (\n\texample.org/b v1.2.0 // indirect\n)\n\nreplace example.org/b => ../b\n')
            d = {'run_kit': [{'go_modules': ['go@go1.25.14', 'example.org/b@v1.2.0']}], 'build_kit': []}
            problems = self.g.repo_problems(d, root)   # no git repository there: git ls-files fails
        self.assertEqual(len(problems), 3, problems)
        self.assertIn('example.org/a v1.0.0 => ../a', problems[0])
        self.assertIn('replace example.org/b => ../b', problems[1])
        self.assertIn('git ls-files failed', problems[2])

    def test_the_kit_go_programs_link_only_listed_modules(self) -> None:
        """Each Go program the kit ships, read from its module graph: every module it links has a notice"""
        self.assertEqual(self.g.program_problems(self.d), [])

    def test_a_module_the_graph_links_and_no_covering_component_lists_fails(self) -> None:
        """listed for the front but not for the core: the core links it, so the core's notice is missing"""
        d = json.loads(json.dumps(self.d))
        for c in d['run_kit']:
            if 'github.com/google/uuid@v1.6.0' in c.get('go_modules', ()):
                c['paths'].remove('./libexec/frostline-core')
        problems = self.g.program_problems(d)
        self.assertEqual(problems, ['Go module github.com/google/uuid@v1.6.0, which ./libexec/frostline-core links, is in no '
                                    'component that covers it: add it to components.json with its licence (THIRD-PARTY-NOTICES '
                                    'lacks it)'])

    def test_a_failed_go_list_a_replace_and_an_unread_program_fail_closed(self) -> None:
        def run(code, out):
            return lambda args, **kw: subprocess.CompletedProcess(args, code, out, 'no Go here')
        found, problems = self.g.program_modules(run=run(1, ''))
        self.assertEqual(len(problems), len(self.g.GO_PROGRAMS), problems)
        self.assertIn('go list ./cmd/frostline failed: no Go here', problems[0])
        found, problems = self.g.program_modules(run=run(0, 'example.org/a@v1.0.0 => ../a\n'))
        self.assertIn('example.org/a@v1.0.0 => ../a is replaced', problems[0])
        d = json.loads(json.dumps(self.d))
        next(c for c in d['run_kit'] if 'go@go1.25.14' in c.get('go_modules', ()))['paths'].append('./libexec/frostline-new')
        self.assertIn('./libexec/frostline-new is a Go program of the kit', self.g.program_problems(d)[-1])

    def test_go_list_runs_the_toolchain_go_mod_names(self) -> None:
        """12-17 .45 canary: GOTOOLCHAIN=local ran lab 3's go 1.25.5, which refuses go.mod (go 1.25.14); the kit builds pin go.mod's"""
        seen = []
        self.g.program_modules(run=lambda args, **kw: seen.append(kw['env']['GOTOOLCHAIN']) or subprocess.CompletedProcess(args, 0, 'm@v1\n', ''))
        go = re.search(r'^go (\S+)$', (REPO / 'canon/go/go.mod').read_text(), re.M).group(1)
        self.assertEqual(set(seen), {'go' + go})
        self.assertIn('GOTOOLCHAIN=go%s ' % go, (REPO / 'canon/stack/kit/go-pins.sh').read_text())

    def test_the_front_targets_are_the_kit_builders(self) -> None:
        text = (REPO / 'canon/stack/kit/make_kit412.py').read_text()
        self.assertIn('FRONT_TARGETS = %r' % (self.g.FRONT_TARGETS,), text)

    def test_only_goru_may_be_replaced_by_a_local_folder(self) -> None:
        """goru-worker/build.sh builds the pinned goru from a copy checked against go.sum (=> ./goru (devel)): that binary's
        notice is the pinned one's. Every other local replace is refused."""
        goru = 'github.com/caffeineduck/goru', 'v0.1.7-0.20261122090942-9c6ed76a2274'
        blob = buildinfo('go1.25.14', [goru], '=>\t./goru\t(devel)\t\n')
        self.assertEqual(self.g.go_modules(blob), ['go@go1.25.14', '%s@%s => ./goru' % goru])
        self.assertEqual(self.g.go_binary_problems(self.d, './stack/tools/frostline-goru', blob), [])
        uuid = 'github.com/google/uuid', 'v1.6.0'
        for name, dep, folder in (('./libexec/frostline-core', uuid, './uuid-fork'), ('./libexec/frostline-core', uuid, '/home/x/fork'),
                                  ('./libexec/frostline-core', uuid, '../../escape'), ('./stack/tools/frostline-goru', goru, '/srv/evil-goru'),
                                  ('./stack/tools/frostline-goru', goru, '../goru'), ('./libexec/frostline-core', goru, './goru')):
            crafted = buildinfo('go1.25.14', [dep], '=>\t%s\t(devel)\t\n' % folder)
            problems = self.g.go_binary_problems(self.d, name, crafted)
            self.assertEqual(len(problems), 1, (name, folder, problems))
            self.assertIn('replaced by the local folder %s' % folder, problems[0])
        moved = buildinfo('go1.25.14', [uuid], '=>\texample.org/fork\tv9.0.0\th1:x=\n')   # a module replace: its own name
        self.assertEqual(self.g.go_modules(moved), ['go@go1.25.14', 'example.org/fork@v9.0.0'])
        self.assertEqual(len(self.g.go_binary_problems(self.d, './libexec/frostline-core', moved)), 1)

    def test_the_build_time_replaces_are_local_replaces(self) -> None:
        """a new `go mod edit -replace` in goru's build.sh fails --check until LOCAL_REPLACE names it"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            build = root / self.g.GORU_BUILD
            build.parent.mkdir(parents=True)
            run = lambda args, **kw: subprocess.CompletedProcess(args, 0, 'golang.org/x/sys@v0.42.0\n', '')   # noqa: E731
            text = (REPO / self.g.GORU_BUILD).read_text()
            build.write_text(text)
            (build.parent / 'go.mod').write_text((REPO / 'canon/stack/tools/goru-worker/go.mod').read_text())
            ok = [p for p in self.g.program_problems(self.d, root, run) if 'build time' in p]
            self.assertEqual(ok, [])
            build.write_text(text.replace("go mod edit -replace 'github.com/caffeineduck/goru=./goru'",
                                          "go mod edit -replace 'github.com/caffeineduck/goru=./goru' -replace 'golang.org/x/sys=./sys'"))
            self.assertEqual(len([p for p in self.g.program_problems(self.d, root, run) if 'build time' in p]), 1)

    def test_an_empty_go_list_and_a_program_whose_component_lacks_the_standard_library_fail(self) -> None:
        """SEC-3239 F3 (a go that prints nothing) and F4 (a new program listed only with its modules)"""
        found, problems = self.g.program_modules(run=lambda args, **kw: subprocess.CompletedProcess(args, 0, '', ''))
        self.assertEqual(len([p for p in problems if 'printed no module' in p]), len(self.g.GO_PROGRAMS), problems)
        d = json.loads(json.dumps(self.d))
        d['run_kit'].append({'name': 'new', 'paths': ['./libexec/frostline-new', './libexec/frostline-new-NOTICES.txt'],
                             'go_modules': ['example.org/new@v1.0.0']})
        unread = [p for p in self.g.program_problems(d) if 'does not read' in p]
        self.assertEqual(len(unread), 1, unread)
        self.assertIn('./libexec/frostline-new ', unread[0])

    def test_a_repo_text_never_reads_outside_the_repository(self) -> None:
        """SEC-oss-repo LOW-2"""
        for spec in ('REPO:../../../../etc/hostname', 'REPO:/etc/hostname'):
            with self.assertRaises(ValueError):
                self.g.text(spec, None, None)
        self.assertIn('Public Domain', self.g.text('REPO:canon/go/vendor/modernc.org/sqlite/SQLITE-LICENSE', None, None))


if __name__ == '__main__':
    unittest.main()
