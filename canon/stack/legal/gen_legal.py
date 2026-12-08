#!/usr/bin/env python3
"""canon4.34: LICENSE and THIRD-PARTY-NOTICES for a Frostline kit, from components.json, checked against the kit itself.

  gen_legal.py --kit KIT.tar --darling DARLING_TREE --indium INDIUM_TREE --out DIR

Every component's required kit paths must match the kit listing; every native binary (ELF or Mach-O) and every archive in the kit
must belong to a component or to Frostline's own (ours_native); otherwise it refuses (exit 3), so a new vendored file
cannot ship without its notice. Licence texts are read from where they live (the host's common-licenses, the Darling tree,
Indium's LICENSE, the kit's own files)."""
import argparse
import fnmatch
import json
import sys
import tarfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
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


def notices(d, offer, texts, route):
    """THIRD-PARTY-NOTICES for the kit of ROUTE: the components it holds and its section B (components.json)."""
    series = offer['series']
    n = ['THIRD-PARTY-NOTICES', '===================', '',
         'DRAFT FOR LEGAL REVIEW. Generated by canon/stack/legal/gen_legal.py from components.json and checked against the kit it',
         'ships in: every component below is in that kit, and every native binary and archive in it is either listed here or',
         'built by Frostline from its own source.', '']
    if route != 'download':
        n += ['This is the %s kit\'s notice (canon/stack/kit/kit_variant.py makes that kit from the download kit).' % route, '']
    n += ['The Darling fork (core/artifacts) is described in LICENSE, section 2.', '', 'A. The run kit', '--------------', '']
    used = set()
    for c in d['run_kit']:
        if route not in c.get('routes', ROUTES):
            continue
        n += ['%s  %s' % (c['name'], c['version'].replace('@SERIES@', series)), '  Licence: %s' % c['licence'], '  Upstream: %s' % c['url'],
              '  %s' % c['copyright'], '  In the kit: %s' % ', '.join(c['paths'])]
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
    for k in ('Apache-2.0', 'MIT', 'BSD-2-Clause', 'BSD-3-Clause', '0BSD', 'LGPL-2.1'):
        if k in used:
            n += ['=' * 100, k, '=' * 100, '', texts[k].rstrip(), '']
            if k == 'Apache-2.0':
                n += [LLVM_EXC.rstrip(), '', RLE.rstrip(), '']
    return '\n'.join(n) + '\n'


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--kit', required=True)
    ap.add_argument('--darling', required=True)
    ap.add_argument('--indium', required=True)
    ap.add_argument('--out', required=True)
    ap.add_argument('--no-check', action='store_true', help='write the files without checking the kit (bootstrap only)')
    a = ap.parse_args()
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
    if problems and not a.no_check:
        print('\n'.join(problems), file=sys.stderr)
        return 3
    texts = {k: text(v, a, tar) for k, v in d['texts'].items()}
    texts['MIT'] = texts.get('MIT') or MIT
    texts['BSD-2-Clause'] = texts.get('BSD-2-Clause') or BSD2
    texts['BSD-3-Clause'] = texts.get('BSD-3-Clause') or BSD3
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
