#!/usr/bin/env python3
"""canon4.34: LICENSE and THIRD-PARTY-NOTICES for a Frostline kit, from components.json, checked against the kit itself.

  gen_legal.py --kit KIT.tar --darling DARLING_TREE --indium INDIUM_TREE --out DIR
  gen_legal.py --check | --refresh

Every component's required kit paths must match the kit listing; every native binary (ELF or Mach-O) and every archive in the kit
must belong to a component or to Frostline's own (ours_native), and every Go module a Go binary's build information names
(the standard library as go@VERSION) must be in the go_modules of a component that covers that binary; otherwise it refuses
(exit 3), so a new vendored file or Go module cannot ship without its notice. Licence texts are read from where they live (the host's common-licenses, the Darling tree,
Indium's LICENSE, the kit's own files).

--check and --refresh need no kit: they render both kit routes' notices from the repository's components.json and
SOURCE-OFFER.json and compare them with (--check, exit 1 on a difference) or write them over (--refresh) the checked-in
files and the top-level copy. The licence texts (section D) cannot be read without the host, Darling and Indium trees, so
these two modes take them from the checked-in notices' own section D (MIT and the BSD texts are inline here, REPO: texts
are read from the repository); a licence that neither checked-in notice holds yet needs a run with --kit. Both also refuse
(exit 1) a Go module the repository vendors or requires (canon/go/vendor/modules.txt, the kit workers' go.mod) that no
component lists, a third-party licence file in the repository that no component's source names (repo_problems), and a package
in a source_only build's generated licence list whose licence is not one of BUNDLE_LICENCES or that carries no licence text
(bundle_problems)."""
import argparse
import difflib
import fnmatch
import json
import os
import re
import subprocess
import sys
import tarfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
# each kit route's notice: the download kit's, and the import-only kit's (kit_variant.py puts it in that kit)
ROUTES = {'download': 'THIRD-PARTY-NOTICES', 'import-only': 'THIRD-PARTY-NOTICES.import-only'}
MIT = """Permission is hereby granted, free of charge, to any person obtaining a copy of this software and associated
documentation files (the "Software"), to deal in the Software without restriction, including without limitation the
rights to use, copy, modify, merge, publish, distribute, sublicense, and/or sell copies of the Software, and to permit
persons to whom the Software is furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all copies or substantial portions of the
Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED TO THE
WARRANTIES OF MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE AUTHORS OR
COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR
OTHERWISE, ARISING FROM, OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE SOFTWARE.
"""
BSD2 = """Redistribution and use in source and binary forms, with or without modification, are permitted provided that the
following conditions are met:

1. Redistributions of source code must retain the above copyright notice, this list of conditions and the following
   disclaimer.
2. Redistributions in binary form must reproduce the above copyright notice, this list of conditions and the following
   disclaimer in the documentation and/or other materials provided with the distribution.

THIS SOFTWARE IS PROVIDED BY THE COPYRIGHT HOLDERS AND CONTRIBUTORS "AS IS" AND ANY EXPRESS OR IMPLIED WARRANTIES,
INCLUDING, BUT NOT LIMITED TO, THE IMPLIED WARRANTIES OF MERCHANTABILITY AND FITNESS FOR A PARTICULAR PURPOSE ARE
DISCLAIMED. IN NO EVENT SHALL THE COPYRIGHT HOLDER OR CONTRIBUTORS BE LIABLE FOR ANY DIRECT, INDIRECT, INCIDENTAL,
SPECIAL, EXEMPLARY, OR CONSEQUENTIAL DAMAGES (INCLUDING, BUT NOT LIMITED TO, PROCUREMENT OF SUBSTITUTE GOODS OR SERVICES;
LOSS OF USE, DATA, OR PROFITS; OR BUSINESS INTERRUPTION) HOWEVER CAUSED AND ON ANY THEORY OF LIABILITY, WHETHER IN
CONTRACT, STRICT LIABILITY, OR TORT (INCLUDING NEGLIGENCE OR OTHERWISE) ARISING IN ANY WAY OUT OF THE USE OF THIS
SOFTWARE, EVEN IF ADVISED OF THE POSSIBILITY OF SUCH DAMAGE.
"""
BSD3 = """Redistribution and use in source and binary forms, with or without modification, are permitted provided that the
following conditions are met:

1. Redistributions of source code must retain the above copyright notice, this list of conditions and the following
   disclaimer.
2. Redistributions in binary form must reproduce the above copyright notice, this list of conditions and the following
   disclaimer in the documentation and/or other materials provided with the distribution.
3. Neither the name of the copyright holder nor the names of its contributors may be used to endorse or promote
   products derived from this software without specific prior written permission.

THIS SOFTWARE IS PROVIDED BY THE COPYRIGHT HOLDERS AND CONTRIBUTORS "AS IS" AND ANY EXPRESS OR IMPLIED WARRANTIES,
INCLUDING, BUT NOT LIMITED TO, THE IMPLIED WARRANTIES OF MERCHANTABILITY AND FITNESS FOR A PARTICULAR PURPOSE ARE
DISCLAIMED. IN NO EVENT SHALL THE COPYRIGHT HOLDER OR CONTRIBUTORS BE LIABLE FOR ANY DIRECT, INDIRECT, INCIDENTAL,
SPECIAL, EXEMPLARY, OR CONSEQUENTIAL DAMAGES (INCLUDING, BUT NOT LIMITED TO, PROCUREMENT OF SUBSTITUTE GOODS OR SERVICES;
LOSS OF USE, DATA, OR PROFITS; OR BUSINESS INTERRUPTION) HOWEVER CAUSED AND ON ANY THEORY OF LIABILITY, WHETHER IN
CONTRACT, STRICT LIABILITY, OR TORT (INCLUDING NEGLIGENCE) ARISING IN ANY WAY OUT OF THE USE OF THIS SOFTWARE, EVEN IF
ADVISED OF THE POSSIBILITY OF SUCH DAMAGE.
"""
LLVM_EXC = """---- LLVM Exceptions to the Apache 2.0 License ----

As an exception, if, as a result of your compiling your source code, portions of this Software are embedded into an
Object form of such source code, you may redistribute such embedded portions in such Object form without complying with
the conditions of Sections 4(a), 4(b) and 4(d) of the License.

In addition, if you combine or link compiled forms of this Software with software that is licensed under the GPLv2
("Combined Software") and if a court of competent jurisdiction determines that the patent provision (Section 3), the
indemnity provision (Section 9) or other Section of the License conflicts with the conditions of the GPLv2, you may
retroactively and prospectively choose to deem waived or otherwise exclude such Section(s) of the License, but only in
their entirety and only with respect to the Combined Software.
"""
RLE = """### Runtime Library Exception to the Apache 2.0 License: ###

As an exception, if you use this Software to compile your source code and portions of this Software are embedded into
the binary product as a result, you may redistribute such product without providing attribution as would otherwise be
required by Sections 4(a), 4(b) and 4(d) of the License.
"""


def text(spec, a, tar):
    if spec == 'INLINE':
        return None
    kind, _, rel = spec.partition(':')
    if kind == 'DARLING':
        return (Path(a.darling) / rel).read_text(errors='replace')
    if kind == 'INDIUM':
        return (Path(a.indium) / rel).read_text(errors='replace')
    if kind == 'KITFILE':
        return tar.extractfile(rel).read().decode(errors='replace')
    if kind == 'REPO':   # a file of the repository itself: never outside it, never through a link (SEC-oss-repo LOW-2)
        path = REPO / rel
        if path.is_symlink() or not path.resolve().is_relative_to(REPO.resolve()) or not path.is_file():
            raise ValueError('texts %s: not a regular file inside the repository' % spec)
        return path.read_text(errors='replace')
    return Path(spec).read_text(errors='replace')


def native_or_archive(tar, m):
    if not m.isfile() or m.size < 4:
        return None
    head = tar.extractfile(m).read(8)
    if head[:4] == b'\x7fELF':
        return 'ELF'
    if head[:4] in (b'\xcf\xfa\xed\xfe', b'\xce\xfa\xed\xfe', b'\xca\xfe\xba\xbe'):
        return 'Mach-O'
    if head[:2] == b'\x1f\x8b' or head[:6] == b'\xfd7zXZ\x00' or head[:4] == b'PK\x03\x04' or head[:3] == b'BZh':
        return 'archive' if not m.name.endswith('.xz') or '/setup/' not in m.name else None
    return None


FIXED_TEXTS = ('Apache-2.0', 'MIT', 'BSD-2-Clause', 'BSD-3-Clause', '0BSD', 'LGPL-2.1')


def notices(d, offer, texts, route):
    """THIRD-PARTY-NOTICES for the kit of ROUTE: the components it holds and its section B (components.json)."""
    series = offer['series']
    n = ['THIRD-PARTY-NOTICES', '===================', '',
         'Generated by canon/stack/legal/gen_legal.py from components.json and checked against the kit it ships in: every',
         'component below is in that kit or says that it is not, and every native binary and archive in the kit is either listed',
         'here or built by Frostline from its own source. This list is not legal advice.', '']
    if route != 'download':
        n += ['This is the %s kit\'s notice (canon/stack/kit/kit_variant.py makes that kit from the download kit).' % route, '']
    n += ['The Darling fork (core/artifacts) is described in LICENSE, section 2.', '', 'A. The run kit', '--------------', '']
    used = set()
    for c in d['run_kit']:
        if route not in c.get('routes', ROUTES):
            continue
        n += ['%s  %s' % (c['name'], c['version'].replace('@SERIES@', series)), '  Licence: %s' % c['licence'], '  Upstream: %s' % c['url'],
              '  %s' % c['copyright'], '  In the kit: %s' % (', '.join(c['paths']) or 'no, see the note')]
        if c.get('optional_paths'):
            n.append('  Optional in the kit: %s' % ', '.join(c['optional_paths']))
        if c.get('note'):
            n.append('  Note: %s' % c['note'])
        if '@SERIES@' in c['version']:
            for source in offer.get('patch_sources', []):
                n.append('  Patch source: {patch} {repository}@{commit} ({licence})'.format(**source))
        n.append('')
        if c.get('text'):
            used.add(c['text'])
        used.update(c.get('extra_texts', ()))
    n += ['B. Data in the run kit derived from Apple material (not code, and not a licence grant)',
          '-------------------------------------------------------------------------------------', '']
    n += ['- ' + x for x in d['apple_derived_data'][route] + d['apple_derived_data']['both']]
    n += ['', d['apple_runtime'][route], '',
          'C. The build kit (archives built by buildkit/toolchain/dist.sh; separate from the run kit)',
          '------------------------------------------------------------------------------------------', '']
    for c in d['build_kit']:
        n += ['%s  %s' % (c['name'], c['version']), '  Licence: %s' % c['licence'], '  Upstream: %s' % c['url'],
              '  %s' % c['copyright'], '  In: %s' % c['where'], '']
        used.add(c['text'])
    n += ['D. Licence texts', '----------------', '']
    for k in FIXED_TEXTS:
        if k in used:
            n += ['=' * 100, k, '=' * 100, '', texts[k].rstrip(), '']
            if k == 'Apache-2.0':
                n += [LLVM_EXC.rstrip(), '', RLE.rstrip(), '']
    for k in sorted(used - set(FIXED_TEXTS)):   # a component's further texts (extra_texts), in a fixed order
        n += ['=' * 100, k, '=' * 100, '', texts[k].rstrip(), '']
    return '\n'.join(n) + '\n'


GO_BUILDINFO = b'\xff Go buildinf:'
GO_MARK = b'runtime.goexit'   # in every Go binary's function table, stripped (-s -w) or not


def _go_buildinfo(data, at):
    """(version, module text) of the build information blob at AT, or None when AT holds no well-formed Go 1.18+ blob."""
    if at % 16 or len(data) < at + 33 or not data[at + 15] & 2:
        return None

    def string(pos):
        size, shift = 0, 0
        while True:
            if pos >= len(data) or shift > 28:
                raise ValueError('a length runs off the blob')
            b = data[pos]
            pos += 1
            size |= (b & 0x7f) << shift
            shift += 7
            if not b & 0x80:
                if pos + size > len(data):
                    raise ValueError('a string runs off the blob')
                return data[pos:pos + size].decode(errors='replace'), pos + size

    try:
        version, pos = string(at + 32)
        info, _ = string(pos)
    except ValueError:
        return None
    return (version, info) if re.fullmatch(r'go\d+\.\d+(?:\.\d+)?\S*', version) else None


# The one replace by a local folder a kit binary may carry (Go records it as "=> ./goru (devel)"): goru-worker/build.sh copies
# the pinned module out of the module cache, checks the copy against go.sum and adds the generated javascript.wasm, so the
# binary carries that module and its notice is the pinned one's. Any other local replace is a problem.
LOCAL_REPLACE = {('./stack/tools/frostline-goru', 'github.com/caffeineduck/goru'): './goru'}
GORU_BUILD = 'canon/stack/tools/goru-worker/build.sh'


def go_modules(data):
    """The modules a Go binary's build information names, as path@version (a replaced module by its replacement, a replace by
    a local folder as "path@version => FOLDER": go_binary_problems allows only LOCAL_REPLACE), and the
    standard library as go@VERSION; None when no 16-byte-aligned, well-formed Go 1.18+ blob is in DATA. Every occurrence of
    the magic is tried, as Go's own reader does, since a program that imports debug/buildinfo carries it as a constant too
    """
    found, at = None, data.find(GO_BUILDINFO)
    while at >= 0 and found is None:
        found = _go_buildinfo(data, at)
        at = data.find(GO_BUILDINFO, at + 1)
    if found is None:
        return None
    version, info = found
    if len(info) >= 33 and info[-17] == '\n':
        info = info[16:-16]   # the runtime's sentinels around the module text
    mods = ['go@' + version]
    for line in info.split('\n'):
        f = line.split('\t')
        if f[0] == 'dep' and len(f) >= 3:
            mods.append('%s@%s' % (f[1], f[2]))
        elif f[0] == '=>' and len(f) >= 3 and len(mods) > 1:
            local = f[1].startswith(('./', '../', '/'))
            mods[-1] = '%s => %s' % (mods[-1], f[1]) if local else '%s@%s' % (f[1], f[2])
    return mods


def go_binary_problems(d, name, data):
    """Each Go module the kit binary NAME links that no component covering NAME lists. A Go binary whose build information
    cannot be read is refused (it fails closed), unless the component that covers it is an upstream release binary whose
    modules are its upstream's to list (go_modules_upstream, with why)."""
    covering = _covering(d, name)
    # an upstream release binary is skipped only by its exact path, never a glob (SEC-oss-repo delta: a broad glob would wave
    # one of Frostline's own Go programs through)
    if any(c.get('go_modules_upstream') and name in c['paths'] + c.get('optional_paths', []) for c in covering):
        return []
    mods = go_modules(data)
    if mods is None:
        return ['%s is a Go binary whose build information cannot be read (built before Go 1.18, or stripped of it)' % name] \
            if GO_MARK in data else []
    listed = {m for c in covering for m in c.get('go_modules', ())}
    problems = []
    for m in mods:
        module, _, folder = m.partition(' => ')
        if folder and LOCAL_REPLACE.get((name, module.rpartition('@')[0])) != folder:
            problems.append('Go module %s in %s is replaced by the local folder %s: only LOCAL_REPLACE may be' % (module, name, folder))
        elif module not in listed:
            problems.append('Go module %s in %s is in no component that covers it (components.json go_modules)' % (module, name))
    return problems


# The kit's Go programs built from canon/go (make_kit412 put_front and put_core; cmd/frostline/build.sh and
# cmd/frostline-core/build.sh build them with CGO_ENABLED=0 -mod=vendor): kit path -> (package, GOOS, GOARCH).
FRONT_TARGETS = ('darwin-amd64', 'darwin-arm64', 'linux-amd64', 'linux-arm64')   # make_kit412.FRONT_TARGETS (a test keeps them equal)
GO_PROGRAMS = {'./libexec/frostline-client/frostline-' + t: ('./cmd/frostline',) + tuple(t.split('-')) for t in FRONT_TARGETS}
GO_PROGRAMS['./libexec/frostline-core'] = ('./cmd/frostline-core', 'linux', 'arm64')
# The kit's other Go programs are each their own module: what their go.mod requires is what they link.
GO_MOD_PROGRAMS = {'./stack/tools/frostline-goru': 'canon/stack/tools/goru-worker/go.mod',
                   './stack/tools/frostline-resident': 'canon/stack/tools/resident-worker/go.mod'}
NOT_PROGRAMS = ('.txt', '.json', '.md')   # a component's notice and data files beside its program
GO_LIST = ('go', 'list', '-deps', '-f',
           '{{with .Module}}{{if not .Main}}{{.Path}}@{{.Version}}{{with .Replace}} => {{.Path}}{{end}}{{end}}{{end}}')


def _covering(d, name):
    return [c for c in d['run_kit'] if any(fnmatch.fnmatch(name, g) for g in c['paths'] + c.get('optional_paths', []))]


def program_modules(root=REPO, run=subprocess.run):
    """({kit path: [path@version]} of every Go program the kit ships, from the module graph (go list -deps for the programs
    built from canon/go, go.mod requires for the others), [problems]). A failed or empty go list and a replace are problems:
    nothing is skipped."""
    found, problems, mod = {}, [], root / 'canon/go/go.mod'   # the toolchain is go.mod's, as every kit build pins it (12-17 .45:
    pin = re.search(r'^go (\S+)$', mod.read_text(), re.M) if mod.is_file() else None   # 'local' ran lab 3's go 1.25.5)
    for name, (package, goos, goarch) in sorted(GO_PROGRAMS.items()):
        env = dict(os.environ, GOOS=goos, GOARCH=goarch, CGO_ENABLED='0', GOFLAGS='-mod=vendor', GOWORK='off', GOENV='off',
                   GOTOOLCHAIN='go' + pin.group(1) if pin else 'local')
        try:
            r = run(list(GO_LIST) + [package], cwd=root / 'canon/go', env=env, capture_output=True, text=True)
        except OSError as e:
            problems.append('%s: go list cannot run (%s): the Go toolchain is needed to read its module graph' % (name, e))
            continue
        mods = sorted({line for line in r.stdout.splitlines() if line})
        if r.returncode:
            problems.append('%s: go list %s failed: %s' % (name, package, r.stderr.strip()[-300:]))
            continue
        if not mods:   # every program links golang.org/x/sys at least: an empty graph is a broken go (SEC-3239 F3)
            problems.append('%s: go list %s printed no module' % (name, package))
        problems += ['%s: %s is replaced: teach program_modules to read it before it lands' % (name, m) for m in mods if ' => ' in m]
        found[name] = [m for m in mods if ' => ' not in m]
    for name, rel in sorted(GO_MOD_PROGRAMS.items()):
        path = root / rel
        if not path.is_file():
            problems.append('%s: %s is missing' % (name, rel))
            continue
        found[name] = sorted('%s@%s' % m.groups() for word, rest in _go_mod_lines(path.read_text()) if word == 'require'
                             for m in [re.fullmatch(r'(\S+) (v\S+)', rest)] if m)
    return found, problems


def program_problems(d, root=REPO, run=subprocess.run):
    """Each module a Go program of the kit links (its module graph, not the kit) that no component covering its kit path lists,
    a program no component gives the Go standard library's notice, and a Go program of the kit (a path of that component) that
    no graph here reads. THIRD-PARTY-NOTICES is generated from components.json (--check), so a module missing here is a missing
    notice."""
    found, problems = program_modules(root, run)
    for name, mods in sorted(found.items()):
        covering = _covering(d, name)
        listed = {m for c in covering for m in c.get('go_modules', ())}
        problems += ['Go module %s, which %s links, is in no component that covers it: add it to components.json with its '
                     'licence (THIRD-PARTY-NOTICES lacks it)' % (m, name) for m in mods if m not in listed]
        if not any(m.startswith('go@') for m in listed):
            problems.append('%s: no component that covers it lists the Go standard library (go@VERSION)' % name)
    # any path of a component that lists Go modules is a Go program, unless an upstream lists its modules
    programs = {p for c in d['run_kit'] if c.get('go_modules') and not c.get('go_modules_upstream') for p in c['paths']
                if not p.endswith(NOT_PROGRAMS)}
    problems += ['%s is a Go program of the kit (its component lists Go modules) that program_modules does not read: add it to '
                 'GO_PROGRAMS or GO_MOD_PROGRAMS' % p for p in sorted(programs - set(GO_PROGRAMS) - set(GO_MOD_PROGRAMS))]
    # the build-time replaces are LOCAL_REPLACE's, so a new one is a change here that review sees
    build = root / GORU_BUILD
    replaces = re.findall(r"-replace[= ]+'?([^'=\s]+)=([^'\s]+)", build.read_text()) if build.is_file() else None
    allowed = [(module, folder) for (_, module), folder in LOCAL_REPLACE.items()]
    if replaces != allowed:
        problems.append('%s replaces %s at build time; gen_legal.py LOCAL_REPLACE allows %s' % (GORU_BUILD, replaces, allowed))
    return problems


# the repository's own licence files, the vendor folder (each module there is listed by go_modules, below), the private trees
OWN_LICENCE_FILES = ('COPYING', 'LICENSE', 'LICENSES.md', 'NOTICE', 'THIRD-PARTY-NOTICES')   # LICENSES.md: the kit's LICENSE, as text
NOT_THIRD_PARTY = ('canon/stack/legal/', 'canon/go/vendor/', 'canon/valtools/')
# LICENSE*, LICENCE*, COPYING*, COPYRIGHT*, NOTICE*, UNLICENSE, MIT-LICENSE and the like, and REUSE's LICENSES/ folder
LICENCE_FILE = re.compile(r'(?:^|/)(?:[A-Za-z0-9.]+-)*(?:UN)?(?:LICEN[CS]E|COPYING|COPYRIGHT|NOTICE)[^/]*$|(?:^|/)LICENSES/.+$', re.I)
# code and patches are never licence files, whatever their name says (a patch titled "...-without-copying.patch")
NOT_LICENCE_SUFFIXES = ('.patch', '.diff', '.py', '.go', '.c', '.h', '.m', '.mm', '.cpp', '.sh', '.js', '.ts', '.swift', '.json', '.yml',
                        '.yaml', '.toml')
GO_MODS = ('canon/go/vendor/modules.txt', 'canon/stack/tools/goru-worker/go.mod', 'canon/stack/tools/resident-worker/go.mod')
# The licences a source_only build's generated list (licence_list) may name, each one SPDX identifier: permissive licences
# whose terms the list meets by carrying each package's own LICENSE, COPYING and NOTICE text. Anything else
# (copyleft, an SPDX expression, a missing licence field) is refused until a person reviews it and changes this set.
BUNDLE_LICENCES = frozenset({'MIT', 'ISC', '0BSD', 'BSD-2-Clause', 'BSD-3-Clause', 'Apache-2.0', 'OFL-1.1'})
# review/canvas/vite.config.ts licenses() writes the list: a header line that counts the packages, then for each package, after
# a rule, its `name version (licence)` line (the licence field of its package.json) and its licence files' text.
BUNDLE_HEAD = re.compile(r'Third-party code in this build \((\d+) packages\)')
BUNDLE_RULE = '\n\n' + '-' * 72 + '\n\n'
BUNDLE_ENTRY = re.compile(r'(\S+) (\S+) \(([^()\n]*)\)')


def _go_mod_lines(text):
    """(directive, rest) of each line of a go.mod, a block's lines under its directive; comments dropped."""
    block = None
    for raw in text.splitlines():
        line = raw.split('//')[0].strip()
        if not line:
            continue
        if block:
            if line == ')':
                block = None
            else:
                yield block, line
            continue
        word, _, rest = line.partition(' ')
        if rest.strip() == '(':
            block = word
        else:
            yield word, rest.strip()


def repo_go_modules(root=REPO):
    """({path@version: where} for every module the kit's Go programs vendor or require, with go@goVERSION per go directive,
    [lines it does not understand]). A replace is not followed but refused, so nothing is skipped."""
    found, unknown = {}, []
    for rel in GO_MODS:
        path = root / rel
        if not path.is_file():
            continue
        if rel.endswith('modules.txt'):
            for line in path.read_text().splitlines():
                if not line.startswith('# '):
                    continue
                m = re.fullmatch(r'# (\S+) (v\S+)', line)
                if m:
                    found.setdefault('%s@%s' % m.groups(), rel)
                else:
                    unknown.append('%s: %s' % (rel, line))
            continue
        for word, rest in _go_mod_lines(path.read_text()):
            if word == 'require':
                m = re.fullmatch(r'(\S+) (v\S+)', rest)
                if m:
                    found.setdefault('%s@%s' % m.groups(), rel)
                else:
                    unknown.append('%s: require %s' % (rel, rest))
            elif word == 'go':
                found.setdefault('go@go' + rest, rel)
            elif word not in ('module', 'toolchain'):
                unknown.append('%s: %s %s' % (rel, word, rest))
    return found, unknown


def bundle_problems(rel, text):
    """What a build's generated list of the packages it bundles (REL, its text TEXT) breaks: a package whose licence is not one
    of BUNDLE_LICENCES, a package with no licence text, a line that is not the list's, a header that miscounts the packages."""
    head, _, rest = text.partition(BUNDLE_RULE)
    count = BUNDLE_HEAD.fullmatch(head)
    if not count:
        return ['%s: not a bundle licence list (its first line is not "Third-party code in this build (N packages)")' % rel]
    parts = rest.rstrip('\n').split(BUNDLE_RULE) if rest.strip() else []
    problems = [] if int(count[1]) == len(parts) else ['%s: the header counts %s packages, the list holds %d' % (rel, count[1], len(parts))]
    for part in parts:
        first, _, body = part.partition('\n\n')
        entry = BUNDLE_ENTRY.fullmatch(first)
        if not entry:
            problems.append('%s: %r is not a "name version (licence)" line' % (rel, first[:100]))
        elif entry[3] not in BUNDLE_LICENCES:
            problems.append('%s: %s %s is under %s, which is not one of %s: review it, then drop the package or add the licence '
                            'to BUNDLE_LICENCES' % (rel, entry[1], entry[2], entry[3] or 'no licence', ', '.join(sorted(BUNDLE_LICENCES))))
        elif not body.strip():
            problems.append('%s: %s %s carries no licence text (its package has no LICENSE, COPYING or NOTICE file)'
                            % (rel, entry[1], entry[2]))
    return problems


def repo_problems(d, root=REPO, tracked=None):
    """What components.json misses in the repository: a vendored or required Go module no component (or source_only) lists,
    a go_modules entry nothing requires (a stale one hides a bump), a third-party licence file no component's source names,
    and what a source_only build's licence list breaks (bundle_problems). A build is third-party code the repository keeps
    that no kit carries: its only licence file is its generated licence_list, which is read whenever the tree holds the build
    (the public export leaves it out)."""
    problems = []
    listed = {m for c in d['run_kit'] + d.get('source_only', []) for m in c.get('go_modules', ())}
    found, unknown = repo_go_modules(root)
    problems += ['%s: a line gen_legal.py does not read (a replace, a retract or a local path): teach repo_go_modules to read it before it lands' % u
                 for u in unknown]
    problems += ['Go module %s (%s) is in no component: add it to components.json with its licence' % (m, where)
                 for m, where in sorted(found.items()) if m not in listed]
    problems += ['components.json lists Go module %s, which nothing in %s requires (stale)' % (m, ', '.join(GO_MODS))
                 for m in sorted(listed - set(found))]
    if tracked is None:
        r = subprocess.run(['git', '-C', str(root), 'ls-files', '-z'], capture_output=True, text=True)
        tracked = [p for p in r.stdout.split('\0') if p]
        if r.returncode or not tracked:   # never a vacuous pass (SEC-oss-repo MED-3)
            return problems + ['git ls-files failed in %s: the licence files cannot be listed (%s)' % (root, r.stderr.strip()[:200])]
    sources = [s for c in d['run_kit'] + d['build_kit'] for s in c.get('source', ())]
    builds = [c for c in d.get('source_only', []) if 'build' in c or 'licence_list' in c]
    lists = {c.get('licence_list') for c in builds}
    for rel in tracked:
        if not LICENCE_FILE.search(rel) or rel.endswith(NOT_LICENCE_SUFFIXES) or rel in OWN_LICENCE_FILES \
                or rel.startswith(NOT_THIRD_PARTY):
            continue
        if rel not in lists and not any(rel.startswith(s) for s in sources):
            problems.append('%s is a third-party licence file that no component names as its source: add the component' % rel)
    held = set(tracked)
    for c in builds:
        build, rel = c.get('build'), c.get('licence_list')
        if not (isinstance(build, str) and build.endswith('/') and isinstance(rel, str) and rel.startswith(build)) or 'licence' in c:
            problems.append('%s: a build names its folder (build, ending in /) and the licence list inside it (licence_list); '
                            'its licences come from that list, never a written licence' % c.get('name'))
            continue
        if not any(p.startswith(build) for p in held):
            continue   # this tree does not hold the build (the public export leaves review/canvas out)
        if rel not in held or not (root / rel).is_file():
            problems.append('%s: %s holds no %s: build it and commit the list' % (c.get('name'), build, rel))
            continue
        problems += bundle_problems(rel, (root / rel).read_text(encoding='utf-8', errors='replace'))
    return problems


SEP = '=' * 100
INLINE = {'MIT': MIT, 'BSD-2-Clause': BSD2, 'BSD-3-Clause': BSD3}


def section_d_texts(notice):
    """The licence texts of a rendered notice's section D, keyed as in components.json (the inverse of notices())."""
    _, found, tail = notice.partition('\nD. Licence texts\n----------------\n\n')
    if not found:
        raise ValueError('no section D')
    lines = tail.rstrip('\n').split('\n')
    heads = [i for i in range(len(lines) - 2) if lines[i] == SEP and lines[i + 2] == SEP]
    texts = {}
    for n, i in enumerate(heads):
        end = heads[n + 1] if n + 1 < len(heads) else len(lines)
        body = '\n'.join(lines[i + 4:end]).rstrip()
        k = lines[i + 1]
        if k == 'Apache-2.0':
            exceptions = '\n\n' + LLVM_EXC.rstrip() + '\n\n' + RLE.rstrip()
            if not body.endswith(exceptions):
                raise ValueError('Apache-2.0 in section D lacks the LLVM and runtime library exceptions')
            body = body[:-len(exceptions)]
        texts[k] = body
    return texts


def repo_notices():
    """{path: (checked-in text or None, rendered text)} for both routes' notices and the top-level copy, from repository
    inputs alone (see the module doc)."""
    offer = json.loads((HERE / 'SOURCE-OFFER.json').read_text())
    d = json.loads((HERE / 'components.json').read_text())
    current = {name: (HERE / name).read_text() if (HERE / name).is_file() else None for name in ROUTES.values()}
    inline = {k: body for k, body in INLINE.items() if d['texts'].get(k, 'INLINE') == 'INLINE'}
    texts = dict(inline)
    for k, spec in d['texts'].items():   # repository files are read where they are, in every mode
        if spec.startswith('REPO:'):
            texts[k] = text(spec, None, None)
    for name, notice in current.items():
        if notice is None:
            continue
        for k, body in section_d_texts(notice).items():
            if k in texts and d['texts'].get(k, '').startswith('REPO:') or k in inline:
                continue
            if texts.setdefault(k, body) != body:
                raise ValueError('the %s text differs between the checked-in notices: run gen_legal.py with --kit' % k)
    out = {}
    for route, name in ROUTES.items():
        try:
            out[HERE / name] = (current[name], notices(d, offer, texts, route))
        except KeyError as e:
            raise ValueError('no checked-in notice holds the %s text yet: run gen_legal.py with --kit' % e) from None
    top = REPO / ROUTES['download']
    out[top] = (top.read_text() if top.is_file() else None, out[HERE / ROUTES['download']][1])
    return out


def check_or_refresh(refresh):
    try:
        rendered = repo_notices()
    except ValueError as e:
        print('gen_legal: %s' % e, file=sys.stderr)
        return 3
    d = json.loads((HERE / 'components.json').read_text())
    problems = repo_problems(d) + program_problems(d)
    if problems:
        print('gen_legal: %s' % '\ngen_legal: '.join(problems), file=sys.stderr)
        return 1
    stale = []
    for path, (now, want) in rendered.items():
        if now == want:
            continue
        rel = str(path.relative_to(REPO))
        if refresh:
            path.write_text(want)
            print('gen_legal: rewrote %s' % rel)
            continue
        stale.append(rel)
        sys.stderr.writelines(difflib.unified_diff((now or '').splitlines(True), want.splitlines(True), rel, rel + ' (generated)'))
    if stale:
        print('gen_legal: stale against components.json and SOURCE-OFFER.json: %s. Run canon/stack/legal/gen_legal.py --refresh'
              % ', '.join(stale), file=sys.stderr)
        return 1
    return 0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--kit')
    ap.add_argument('--darling')
    ap.add_argument('--indium')
    ap.add_argument('--out')
    ap.add_argument('--no-check', action='store_true', help='write the files without checking the kit (bootstrap only)')
    repo = ap.add_mutually_exclusive_group()
    repo.add_argument('--check', action='store_true', help='exit 1 if a checked-in notice differs from what the repository generates')
    repo.add_argument('--refresh', action='store_true', help='rewrite the checked-in notices from the repository')
    a = ap.parse_args()
    kit_args = (a.kit, a.darling, a.indium, a.out)
    if a.check or a.refresh:
        if any(kit_args) or a.no_check:
            ap.error('--check and --refresh take no kit arguments')
        return check_or_refresh(a.refresh)
    if not all(kit_args):
        ap.error('--kit, --darling, --indium and --out are required (or --check / --refresh)')
    # The Darling series is written once, in SOURCE-OFFER.json (regenerated with every core): the notices take it from
    # there. Written by hand it stayed at "D01-D172" from canon4.34 to 4.37.8.2 while the kits shipped up to D248.
    offer = json.loads((HERE / 'SOURCE-OFFER.json').read_text())
    series = offer.get('series')
    if not series:
        print('SOURCE-OFFER.json has no "series"', file=sys.stderr)
        return 3
    d = json.loads((HERE / 'components.json').read_text())
    tar = tarfile.open(a.kit)
    members = tar.getmembers()
    names = [m.name for m in members]
    problems = []
    for c in d['run_kit']:
        for g in c['paths']:
            if not any(fnmatch.fnmatch(n, g) for n in names):
                problems.append('component %s: nothing in the kit matches %s' % (c['name'], g))
    covered = [g for c in d['run_kit'] for g in c['paths'] + c.get('optional_paths', [])] + d['ours_native'] + d.get('apple_derived_paths', [])
    natives = {}
    for m in members:
        k = native_or_archive(tar, m)
        if k:
            natives[m.name] = k
            if not any(fnmatch.fnmatch(m.name, g) for g in covered):
                problems.append('%s %s is in no component and not Frostline-built' % (k, m.name))
            if k in ('ELF', 'Mach-O'):
                problems += go_binary_problems(d, m.name, tar.extractfile(m).read())
    if problems and not a.no_check:
        print('\n'.join(problems), file=sys.stderr)
        return 3
    texts = {k: text(v, a, tar) for k, v in d['texts'].items()}
    for k, body in INLINE.items():
        texts[k] = texts.get(k) or body
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    lic = (HERE / 'LICENSE.head').read_text().replace('@SERIES@', series)
    lic += '\n' + '=' * 100 + '\nGNU GENERAL PUBLIC LICENSE, version 3\n' + '=' * 100 + '\n\n' + texts['GPL-3.0']
    lic += '\n' + '=' * 100 + '\nApple Public Source License 2.0 (src/external/xnu/APPLE_LICENSE)\n' + '=' * 100 + '\n\n' + texts['APSL-2.0']
    lic += '\n' + '=' * 100 + '\nsrc/external/libkqueue/LICENSE\n' + '=' * 100 + '\n\n' + texts['ISC-libkqueue']
    (out / 'LICENSE').write_text(lic)
    for route, name in ROUTES.items():
        (out / name).write_text(notices(d, offer, texts, route))
    print(json.dumps({'ok': True, 'natives_checked': len(natives), 'components': len(d['run_kit']), 'build_kit': len(d['build_kit'])}))
    return 0


if __name__ == '__main__':
    sys.exit(main())
