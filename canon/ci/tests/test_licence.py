"""Frostline's own code is GPL-3.0-only (founder, 2026-12-07); every place that states the licence says so, and the
files that keep another licence are the ones LICENSE names."""

import hashlib
import json
import re
import subprocess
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
    'runtime/arm-tpidrro-kernel/': {'GPL-2.0'},
    'runtime/indium-metal/msl/tests/angle-': {'BSD-3-Clause'},
    'runtime/indium-metal/lab/tests/viewport-origin/': {'0BSD'},
    'runtime/indium-metal/msl/': {'0BSD'},
    'runtime/indium-metal/census/': {'0BSD'},
    'runtime/indium-metal/lab/': {'0BSD'},
    'canon/darling/tests/': {'0BSD'},
    'canon/valtools/indium-metal-lab/': {'0BSD'},
    'canon/valtools/lab3-v58/fixture/': {'MIT'},
    'canon/stack/scoreboard/fixtures/': {'CC0'},
}
# Files whose header names a third-party component's licence, not their own.
MENTIONS = {
    'canon/go/tools/typescript.py': {'Apache-2.0'},
    'canon/valtools/c4378/mklayer65.sh': {'Apache-2.0'},
    'runtime/indium-metal/lab/probes/mapprobe43/build.sh': {'BSD-2-Clause'},
    'runtime/indium-metal/msl/flmslc.py': {'Apache-2.0'},
    'runtime/indium-metal/FLIndiumMetal.mm': {'0BSD', 'MIT'},
    'runtime/indium-metal/msl/tests/angle-three-lightprobe.metal': {'MIT'},
}
# Third-party trees and licence files themselves: section 1 names them, their contents are not scanned.
NOT_SCANNED = ('canon/go/vendor/', 'canon/darling/series/', 'runtime/indium-metal/third_party/astcenc/', 'canon/stack/legal/',
               'LICENSE', 'COPYING', 'THIRD-PARTY-NOTICES', 'canon/ci/tests/test_licence.py')
# Licence prose without a short name; a file whose header has it must be named in LICENSE section 1 on its own.
LICENCE_PROSE = re.compile(r'LICENSE file at the root|Permission is hereby granted|either version 2|Apache License')
THIRD_PARTY_FILES = ('runtime/indium-metal/msl/make-metallib.py',)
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
        for path in (LEGAL / 'LICENSE', REPO / 'LICENSE'):
            self.assertTrue(path.read_text().startswith(head), f'regenerate {path.relative_to(REPO)} from LICENSE.head')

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
        for folder in (*OTHER_LICENCE_DIRS, *DARLING_COPY_DIRS, *NOT_SCANNED[:3], *THIRD_PARTY_FILES):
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

if __name__ == '__main__':
    unittest.main()
