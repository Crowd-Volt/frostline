"""What the tests of the live edits share: a comparer, a compiler and a linker that only answer, and an engine that uses them. No kit and no phone."""
import json
import re
import sys
import tempfile
import unittest
from pathlib import Path

from support import load

flb = load('flb')
engine, tools = flb.ours('live.engine'), flb.ours('live.tools')

TOOL = '''#!%s
import json, sys
a = sys.argv[1:]
if a[0] == '--list-types': print(','.join(w.split()[1] for f in a[1:] for w in open(f) if w.startswith('type '))); sys.exit()
option = lambda name: a[a.index(name) + 1] if name in a else ''
before, after = open(a[-2]).read(), open(a[-1]).read()
if 'cannot' in after: print(json.dumps(dict(verdict='relaunch', reason='it cannot'))); sys.exit()
if before == after: print(json.dumps(dict(verdict='same'))); sys.exit()
named = lambda start, text, other: [w[4:] for w in text.split() if w.startswith(start) and w not in other.split()]
told = dict(came=named('new_', after, before) + named('pub_', after, before), went=named('new_', before, after), elsewhere=named('own_', after, before), shared=named('pub_', after, before), statics=[])
told['new'] = [dict(name=n, hash=after, words=[]) for n in told['came']]
if not before: print(json.dumps(dict(told, verdict='same', patch=after))); sys.exit()
marks = '' if '--plain' in a else ' marked'
print(json.dumps(dict(told, verdict='replace', standIns=['Page'] if 'page' in after.split() else [], patch=after + marks + ' touched:' + option('--touched') + ' types:' + option('--types'), members=['M.f'], changed=['M.f'],
                      parts=[] if '--plain' in a else [dict(id=int(option('--marks-from')) + i, part='M.f', file='A.swift', line=i, when='M.f is called', text=w, block=w, words=w.split(':')) for i, w in enumerate((after.split() * 2)[:2])])))
''' % sys.executable
LINKER = '''#!%s
import sys
a = sys.argv[1:]; out = a[a.index('-o') + 1]
if any(b'nolink' in open(f, 'rb').read() for f in a if f.endswith('.o')): sys.exit('undefined symbol')
open(out, 'wb').write(b'|'.join(open(f, 'rb').read() for f in a if f.endswith('.o')))
''' % sys.executable
COMPILER = '''#!%s
import sys
a = sys.argv[1:]
if '-###' in a: print('/x/swift-frontend ' + ' '.join(w for w in a if w != '-###')); sys.exit()
if a[0] == '-parse': sys.exit(a[-1] + ":4:9: error: expected ')' in expression list" if 'half' in open(a[-1]).read() else 0)
source, out = next(w for w in a if w.endswith('.swift')), a[a.index('-o') + 1]; text = '+'.join(open(w).read() for w in a if w.endswith('.swift'))
if 'ours' in text: sys.exit(source + ':2:7: error: no such type')
if 'hidden_by_' in text and 'types:Row' in text: sys.exit(source + ":1:9: error: 'Row' is not a member type of class 'Kit.%%s'" %% text.split('hidden_by_')[1].split()[0])
if 'bad' in text or ('shy' in text and 'marked' in text): sys.exit(source.replace(source, '/p/A.swift') + ':3:%%d: error: no such thing' %% (9 if 'marked' in text else 5))
open(out, 'w').write(a[a.index('-module-name') + 1] + ':' + text)
if '-emit-module-path' in a: open(a[a.index('-emit-module-path') + 1], 'w').write('shown')
folder = a[a.index('-I') + 1]
for line in text.splitlines():
    if line.startswith('import FLB'): open(folder + '/' + line.split()[1] + '.swiftmodule').close()
''' % sys.executable


class Pretend(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.kit = self.root / 'kit'
        self.project = self.root / 'app'
        self.project.mkdir()
        self.folder = self.root / 'work dir'
        self.folder.mkdir()
        for name, text in (('swift/usr/bin/swiftc', COMPILER), ('swift/usr/bin/swift-frontend', COMPILER), ('llvm23/bin/ld64.lld', LINKER), ('livediff', TOOL)):
            path = self.kit / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
            path.chmod(0o755)
        self.tools = tools.Tools(self.kit, self.root / 'cache')
        self.tools.livediff = lambda: self.kit / 'livediff'
        self.tools.requirements = lambda sdk: self.root / 'asked'
        self.a, self.b = self.project / 'A.swift', self.project / 'B.swift'
        self.a.write_text('one')
        self.b.write_text('two')
        self.engine = self.new()

    def new(self):
        return engine.Engine(self.tools, self.root / 'state')

    def line(self, name, *files, more='', rule=None):
        listed = self.root / (name + '.SwiftFileList')
        listed.write_text(''.join(str(f).replace(' ', '\\ ') + '\n' for f in files))
        words = (
            "builtin-SwiftDriver -- /kit/swiftc -module-name %s -Onone -Xfrontend -enable-implicit-dynamic -Xfrontend -enable-private-imports -g -j8 -num-threads 4 -target arm64-apple-ios17.0-simulator -sdk /sdk @%s -output-file-map /o/%s/map.json -c %s"
            % (name, listed, name, more)
        )
        return json.dumps(dict(ruleInfo=rule or 'SwiftDriver %s normal' % name, commandLineDisplayString="    cd '%s'\n    " % self.folder + words)) + '\n'

    def base(self, *lines):
        log = self.root / 'live.log'
        log.write_text('not json\n' + ''.join(lines))
        return self.engine.base(log, self.project)

    def begin(self):
        return self.base(self.line('App', self.a, self.b))

    def patch(self, *files):
        """The modules of the patch for FILES (without the redraw), each with the texts it is made of."""
        r = self.engine.edit(files)
        self.assertEqual(r['verdict'], 'patch', r)
        return [
            sorted((re.sub(' (marked|types:.*?|touched:.*?)(?= |$|\\+)', '', one.split(':', 1)[1])).strip().split('+'))
            for one in Path(r['image']).read_text().split('|')[:-1]
        ]
