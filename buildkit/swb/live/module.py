"""One module of the app that runs, as the build compiled it: what its files name, and how one of them is compiled alone."""
import os
import re
import shlex
import subprocess
import threading
from pathlib import Path

REPLACEABLE = '-enable-implicit-dynamic'                        # a frontend word of the build: its functions can be replaced later
OPTIMISED = {'-O', '-Osize', '-Ounchecked'}                     # then a function has copies in its callers, and they would stay the old ones


def reaches(text, owner, name, static=True):
    """Whether TEXT, a file, can mean the member NAME of the type OWNER: as `x.name`, as a value given to it, `Owner(name: 1)`, or by its bare name in an
    extension. Only a member of the type itself (STATIC) is ever written without an x: `f(.name)`. As livediff's reaches()."""
    t, n = re.escape(owner), re.escape(name)
    if re.search(r'\bextension\s+(\w+\s*\.\s*)*%s\b|=\s*%s\b(?!\s*[(<])' % (t, t), text):
        return bool(re.search(r'\b%s\b' % n, text))
    if re.search((r'' if static else r'(?m)([\w)\]}">!`\\/]\s*|\?|^\s*)') + r'\.\s*`?%s\b' % n, re.sub(r'(?<![\w.])self\s*\.\s*%s\b' % n, '', text)):
        return True
    for call in re.finditer(r'(\b%s\s*(<[^()]*>)?|\.init)\s*\(' % t, text):
        depth, at = 1, call.end()
        while at < len(text) and depth:
            depth += {'(': 1, ')': -1}.get(text[at], 0)
            at += 1
        if re.search(r'\b%s`?\s*:' % n, text[call.end():at]):
            return True
    return False


def errors(said):
    """The errors in what a compiler SAID, each once"""
    found = [dict(file=m[1], line=int(m[2]), column=int(m[3]), message=m[4]) for m in re.finditer(r'^(\S.*?):(\d+):(\d+): error: (.*)$', said, re.M)]
    return [one for i, one in enumerate(found) if one not in found[:i]]


class Module:
    """One module of the app that runs: its sources as they were built, and how a file of it is compiled alone."""

    def __init__(self, tools, record, out, began=None):
        self.tools, self.out, self.name = tools, out, record['name']
        self.args, self.cwd, self.objects = record['args'], record['cwd'], record['objects']
        self.replaceable = REPLACEABLE in self.args and not OPTIMISED & set(self.args)
        self.command, self.one = None, threading.Lock()
        self.files = [f for f in record['files'] if f.endswith('.swift') and os.path.isfile(f)]
        made = '/dd/Build/'.join((self.objects or '').split('/dd/Build/')[:-1])         # the folder of the build's own files: nobody edits what it wrote
        self.base = {f: Path(f).read_text(errors='replace') for f in self.files if not made or not f.startswith(made + '/dd/')}
        # Saved while the app was being built: nobody knows which text it has. A file that was moved here (`mv A.swift.bak A.swift`) keeps its old time of
        # writing, and its other time is new
        self.unknown = {f for f in self.base if began and max(os.stat(f).st_mtime, os.stat(f).st_ctime) >= began}
        self.words = {f: set(re.findall(r'\w+', text)) for f, text in self.base.items()}  # what each file names, as the app was built
        self.now, self.told = {}, {}                            # of the files that were saved since: {file: (its text, what it names)}, {file: what livediff said of it}
        self.good = {}                                          # {file: its text as it last went into the app}
        self.touched = {}                                       # {file: members that were replaced in this process}: they are in each later patch of that file
        self.types = ''

    def names(self, file, name, now=False, static=True):
        """Whether FILE, as the app was built or as it is NOW, may mean NAME by something. A member of a struct or enum is written `Type.name`, and then a use
        of it is told from the same word for something else (reaches)."""
        owner, _, last = name.rpartition('.')
        text, words = now and self.now.get(file) or (self.base[file], self.words[file])
        return last in words and (not owner or reaches(text, owner, last, static))

    def read(self, file):
        text = Path(file).read_text(errors='replace')
        self.now[file] = text, set(re.findall(r'\w+', text))

    def holds(self, file):
        """Whether FILE has the text that this module knows of it: a script wrote it again as it was, or somebody saved it without a change"""
        if file not in self.base or file in self.unknown:
            return False
        try:
            return Path(file).read_text(errors='replace') == (self.now[file][0] if file in self.now else self.base[file])
        except OSError:
            return False

    def joins(self, file):
        """FILE is a new one of this module: the app was built without it."""
        self.base.setdefault(file, '')
        self.words.setdefault(file, set())

    def saved(self):
        """When a file of it was last written, in whole minutes: a fresh checkout has one time for all."""
        try:
            return max([int(os.stat(f).st_mtime // 60) for f in self.base] or [0])
        except OSError:
            return 0

    def list_types(self):
        self.types = subprocess.run([self.tools.livediff(), '--list-types', *self.files], capture_output=True, text=True, check=True).stdout.strip()

    def _frontend(self):
        """The compiler proper for one file, asked of the driver once: without a driver each patch is 0.15 s faster."""
        keep, i = [], 0
        while i < len(self.args):
            if self.args[i] == '-Xfrontend' and self.args[i + 1] == REPLACEABLE:            # nobody replaces a patch
                i += 2
                continue
            if self.args[i] == '-application-extension':        # it only forbids what an extension may not call, and a patch runs in the app
                i += 1
                continue
            keep.append(self.args[i])
            i += 1
        keep[keep.index('-module-name') + 1] = 'FLBPatch'
        source, made = self.out / (self.name + '-p.swift'), self.out / (self.name + '-p.o')
        source.write_text('')
        words = [self.tools.swift / 'swiftc', *keep, '-parse-as-library', '-suppress-warnings', '-disable-bridging-pch', '-I', self.out / 'modules', '-I', self.objects, '-c', source, '-o', made, '-###']
        done = subprocess.run([str(word) for word in words], capture_output=True, text=True, cwd=self.cwd, env=self.tools.env)
        if done.returncode:
            raise OSError('the compiler does not say how it compiles %s: %s' % (self.name, done.stderr[-600:]))
        self.command = shlex.split(done.stdout.strip().splitlines()[-1])
        self.command[0] = str(self.tools.swift / 'swift-frontend')
        self.stands_for = (str(source), str(made))

    def parse(self, file):
        """What is wrong with FILE before anybody asks what it means: a bracket too few, a string that does not end"""
        words, args = [], iter(self.args)
        for word in args:
            if word in ('-swift-version', '-enable-upcoming-feature', '-enable-experimental-feature', '-D'):
                words += [word, next(args)]
            elif word == '-enable-bare-slash-regex' or word.startswith('-D'):
                words.append(word)
        return errors(subprocess.run([str(self.tools.swift / 'swift-frontend'), '-parse', *words, file], capture_output=True, text=True, env=self.tools.env).stderr)

    def compile(self, texts, name, nice=0, shown=None):
        """TEXTS, one or the list of what belongs together, as the module NAME. SHOWN: the file for what others may see of it."""
        with self.one:
            if not self.command:
                self._frontend()
        texts = [texts] if isinstance(texts, str) else texts
        sources = [str(self.out / ('%s%s.swift' % (name, '_%d' % i if i else ''))) for i in range(len(texts))]
        made = self.out / (name + '.o')
        for source, text in zip(sources, texts):
            Path(source).write_text(text)
        command = [w.replace(self.stands_for[0], sources[0]).replace(self.stands_for[1], str(made)) for w in self.command]
        command[command.index('-module-name') + 1] = name
        if len(sources) > 1 or shown:  # not one file with the others beside it, but all of them at once
            at = command.index(sources[0])
            command[at - (command[at - 1] == '-primary-file'):at + 1] = sources
        if shown:
            command += ['-emit-module-path', str(shown)]
        done = subprocess.run((['nice', '-n', str(nice)] if nice else []) + command, capture_output=True, text=True, cwd=self.cwd, env=self.tools.env)
        if not done.returncode:
            return dict(object=made)
        return dict(errors=errors(done.stderr) or [dict(message=done.stderr[-1500:])])

    @property
    def sdk(self):
        return self.args[self.args.index('-sdk') + 1]

    @property
    def minimum(self):
        return re.search(r'-ios([0-9.]+)-', self.args[self.args.index('-target') + 1])[1]


def by_name(records):
    """One module a name: where an extension has the same package built once more for itself, the app's own. An extension's modules come last: a file that both
    compile is the app's."""
    found = {}
    for record in sorted(records.values(), key=lambda r: '-application-extension' in r['args']):
        found.setdefault(record['name'], record)
    return found
