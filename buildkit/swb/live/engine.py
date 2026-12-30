"""The engine of the live edits of `flb dev`: an edit goes into the running app. It builds nothing and starts nothing.

    engine = Engine(tools, state)
    engine.base(log, folders)        the app that runs now was built from the sources as they are; LOG is that build's own, FOLDERS those of its sources
    engine.edit(files)               {'verdict': 'same'} | {'verdict': 'refused', 'reason'} | {'verdict': 'error', 'errors'} | {'verdict': 'patch', 'image', 'changed',
                                     'parts': [{'id', 'part', 'file', 'line', 'text', 'when', 'block'}], ...}
    engine.show(files, door)         edit(), and the patch goes to the app (door.py)
    engine.files()                   the Swift files of the app and what came beside them since: whoever watches them asks again and again
    engine.waiting()                 what is in the app and not in the picture: changed parts that have not run since. heard() keeps it: the app says when one runs
    engine.took(True)                the app has loaded that patch (False: it has not, and nothing of it counts)

livediff/ decides what may go live, file by file: only what it recognises. What it says came or went is looked for in all other files here (_meet), and files that
need each other are compiled as one module of the patch. A new file counts when it is certain that the next build takes it (folders.py). Each module of the
project is compiled with its own arguments, taken from the build's log; a log only holds what its build compiled, so they are kept over builds. The first patch
of a module takes up to half a minute (the compiler prepares what the module imports), each later one about half a second: warm() makes an empty one for each
while nobody waits."""
import difflib
import hashlib
import json
import os
import re
import shutil
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from live import door as door_
from live.folders import Folders
from live.module import Module, by_name
from live.tools import HERE, compiled

# What only a person sets off, in the words of livediff's when(): until then nothing of it can be missing on the screen. What opens a page is not one of these:
# that page may be open.
ACTS = {'the button is pressed', 'it is tapped', 'it is pressed long', 'the text is sent', 'the list is pulled down', 'a row is deleted', 'a row is moved', 'the gesture ends', 'the gesture goes on'}
TESTS = re.compile(r'\s*(?:@\w+(?:\([^)]*\))?\s+)*import\s+(XCTest|Testing)\b')
HIDDEN = r"is not a member type of \w+ '(?:[\w.]+\.)?%s'"      # the compiler, about `App.Row` where a type App hides the module App
IMPORTS = re.compile(r'^\s*(?:@\w+(?:\([^)]*\))?\s+)*import\s+(?:(?:struct|class|enum|func|protocol|typealias)\s+)?(\w+)', re.M)



def is_test(file):
    """Whether FILE always imports a library for tests, which no app has. One that does so under `#if` can be the app's."""
    depth = 0
    try:
        for line in re.sub(r'/\*.*?\*/|//[^\n]*', '', Path(file).read_text(errors='replace'), flags=re.S).splitlines() if file.endswith('.swift') else ():
            depth += bool(re.match(r'\s*#if\b', line)) - bool(re.match(r'\s*#endif\b', line))
            if not depth and TESTS.match(line):
                return True
    except OSError:
        pass
    return False


def _renew(parts, new):
    """PARTS, changed blocks of a patch, know themselves again in the next one by `block`. One that uses NEW code of the patch is only the same while that code
    is: a new function has no mark of its own, so a block that ran with the function as it was before has not run with this one."""
    for part in parts:
        words, seen = set(part.pop('words', ())), []
        while more := [n for n in new if n['name'] in words and n not in seen]:
            seen += more
            for n in more:
                words.update(n['words'])
        if seen:
            part['block'] += ':' + hashlib.sha256(' '.join(sorted(n['hash'] for n in seen)).encode()).hexdigest()[:16]


def right(waiting):
    return 'shown' if all(part.get('acts') for part in waiting) else 'waiting'


class Engine(Folders):
    HANDS = 3  # so many modules are got ready at a time, with less right to the processors than anything else

    def __init__(self, tools, state, changed=lambda waiting: None):
        """CHANGED(list) is called when the list of what waits became shorter without an edit."""
        self.changed, self.lock = changed, threading.RLock()
        self.tools = tools
        self.state = Path(state)
        self.turn = 0
        self.modules = {}
        self.pending = []
        self.warming = None
        self.marks = 0
        self.parts = {}
        self.early = set()
        self.folders = {}
        self.others = set()
        self.arrived = set()
        self.began = None
        self.projects = {}
        self.looking = threading.RLock()
        self.out = self.state / 'patches'
        self.out.mkdir(parents=True, exist_ok=True, mode=0o700)
        for old in self.out.glob('FLB*'):
            old.unlink()

    def note(self, log):
        """Every build says how it compiled what it compiled, also one whose app was not started, that failed or was stopped. All of it is kept, without the
        targets that are gone. The next build writes over the log, so begins() reads it before that."""
        kept = self.state / 'modules.json'
        try:
            records = json.loads(kept.read_text())
        except (OSError, ValueError):
            records = {}
        records.update(compiled(log))
        records = {rule: r for rule, r in records.items() if any(map(os.path.isfile, r['files']))}
        new = kept.with_suffix('.new')
        new.write_text(json.dumps(records))
        new.replace(kept)
        return records

    def begins(self, log, products):
        """A build is about to write over LOG, the words of the last one, and to work in PRODUCTS. Where nobody has followed its logs from the first one on, nobody
        knows how a module that is up to date was compiled: all of it is built again, once."""
        kept = self.state / 'modules.json'
        if not kept.exists():
            shutil.rmtree(products, ignore_errors=True)
            kept.write_text('{}')
        elif Path(log).is_file():
            self.note(log)

    def base(self, log, project, began=None):
        """The app that runs now was built from the sources as they were at BEGAN (none: as they are), and LOG is that build's own."""
        records = self.note(log)
        project = tuple(str(Path(p).resolve()) + '/' for p in ([project] if isinstance(project, (str, Path)) else project))
        self.modules = {
            name: Module(self.tools, r, self.out, began) for name, r in by_name(records).items() if any(f.startswith(project) and '/.build/' not in f for f in r['files'])
        }
        self.pending, self.parts, self.early, self.marks = [], {}, set(), 0         # the app has room for so many marks (FLBLive.m), and this is another one
        with self.looking:
            self._folders(began)
        with ThreadPoolExecutor(4) as several:
            list(several.map(Module.list_types, self.modules.values()))
        # A patch is compiled against the modules of the app that runs. The next real build writes others in their place while this app goes on.
        kept = self.out / 'modules'
        shutil.rmtree(kept, ignore_errors=True)
        kept.mkdir()
        for m in self.modules.values():
            made = Path(m.objects or '/nonexistent') / (m.name + '.swiftmodule')
            if made.is_file():
                shutil.copy2(made, kept / made.name)
        # A type with a module's own name hides the module: `Account.Row` then means something inside the class Account. Patches of such a module go without the
        # aliases.
        every = {name for m in self.modules.values() for name in m.types.split(',')}
        for m in self.modules.values():
            if m.name in every:
                m.types = ''
        return dict(
            modules=len(self.modules),
            live=sum(m.replaceable for m in self.modules.values()),
            unknown=sorted({f for m in self.modules.values() for f in m.unknown} | self.arrived),
        )

    def _compare(self, module, file, *more):
        before = self.out / 'before.swift'
        before.write_text(module.base[file])
        words = [self.tools.livediff(), '--module', module.name, '--touched', ','.join(module.touched.get(file, ())), '--types', module.types,
                 '--requirements', self.tools.requirements(module.sdk), *more, before, file]
        done = subprocess.run([str(word) for word in words], capture_output=True, text=True)
        try:
            return json.loads(done.stdout)
        except ValueError:
            return dict(verdict='relaunch', reason='the comparison failed: ' + done.stderr[-200:])

    def holds(self, files):
        """Those of FILES that were written again and have the text that they had"""
        return [file for file in files for module in [self._of(file)] if module and module.holds(file)]

    def edit(self, files):
        """FILES as they are now, against the app that runs. All of them go live, or none."""
        try:
            return self._edit(files)
        except OSError as error:
            self.pending = []
            return dict(verdict='refused', reason='the patch cannot be made: %s' % error)

    def _edit(self, files):
        start, asked, said = time.time(), [], {}
        self.pending = []
        self.files()
        no = lambda reason: dict(verdict='refused', reason=reason)
        for file in map(str, files):  # of the whole save first: a file may name what another one of it brings
            name, module = Path(file).name, self._of(file)
            if not module and is_test(file):                    # no module of the app has it: it changes no picture
                continue
            if file in self.projects:
                if self._only_new_files(file):
                    continue
                return no('the project itself changed')
            if file in self.arrived and os.path.isfile(file):
                module = self._home(file)
                if isinstance(module, str):
                    return no('%s is new, and %s' % (name, module))
                module.joins(file)
            if not module:
                return no('%s is new, or no Swift file of the app' % name)
            if not module.replaceable:
                return no('the module %s was not built for live edits' % module.name)
            if not os.path.isfile(file):
                return no('%s is gone' % name)
            if file in module.unknown:
                return no('%s was saved while the app was being built' % name)
            module.read(file)
            asked.append((module, file))
        pairs = []
        while asked:
            for module, file in asked:
                one = self._compare(module, file, '--marks-from', self.marks)
                if one['verdict'] == 'relaunch':
                    wrong = [e for m, f in asked for e in m.parse(f)]           # a bracket too few is the person's to hear at once, and the build would take its time
                    return dict(verdict='error', errors=wrong) if wrong else no(one['reason'])
                said[file] = module.told[file] = one
                self.marks += len(one.get('parts', ()))
            why, pairs = self._meet(said)
            if why:
                return no(why)
            asked = list(dict.fromkeys((self._of(f), f) for pair in pairs for f in pair if f not in said))
        compared = time.time()
        own = lambda pair: self._of(pair[0]) is self._of(pair[1])
        across = [p for p in pairs if not own(p)]
        there = [f for f in said if 'patch' in said[f]]
        # what nobody uses yet waits for who does
        used = {f for g in self._together(there, pairs) if any(said[f]['verdict'] == 'replace' for f in g) for f in g}
        groups = self._together([f for f in there if f in used], filter(own, pairs))
        if not groups:
            return dict(verdict='same')
        self.turn += 1
        of = [self._of(g[0]) for g in groups]
        made, plain = self._made(groups, of, said, across)
        # A library can bring a type with the module's name too (a Kotlin class Tally in the app Tally), and only the compiler sees it. See base().
        hidden = {m for m, one in zip(of, made) if m.types and any(re.search(HIDDEN % re.escape(m.name), e['message']) for e in one.get('errors', ()))}
        if hidden:
            for m in hidden:
                m.types = ''
            return self._edit(files)
        for part in (part for i in plain for f in groups[i] for part in said[f].get('parts', ())):
            part['id'] = -1
        errors = [e for one in made for e in one.get('errors', [])]
        used = [f for g in groups for f in g]
        all_ = lambda key: [x for f in used for x in said[f].get(key, ())]
        pages = all_('standIns')
        # A page that is drawn by a stand-in (livediff) is other code than the person's: what does not compile there may be right in the app. Only the build
        # knows. So with what one module of the patch has from another one.
        if errors and pages:
            return no('%s cannot be drawn anew in the running app (%s)' % (' and '.join(pages), errors[0]['message'].splitlines()[-1][:200]))
        if errors and any(a in used and b in used for a, b in across):
            return no('what is new in one module and used in another does not go into the running app (%s)' % errors[0]['message'].splitlines()[-1][:200])
        theirs = [e for e in errors if e.get('file') and not e['file'].startswith(str(self.out) + os.sep)]
        # Every line of the person's stands in the patch under its own place. What is left is flb's text around it: that is no mistake of theirs, and they
        # cannot open that file.
        if errors and not theirs:
            return no('it does not compile as a change of the running app, and that need not be a mistake in what you wrote (%s)' % errors[0]['message'].strip().splitlines()[-1][:200])
        if errors:
            return dict(verdict='error', errors=[self._explained(e) for e in theirs])
        done = time.time()
        image, why = self._link([one['object'] for one in made], 'FLBLive%d' % self.turn, of[0])
        if why:
            return no('the patch does not link: ' + why)
        for group in groups:
            _renew([part for f in group for part in said[f].get('parts', ())], [new for f in group for new in said[f].get('new', ())])
        self.pending = [(self._of(f), f, said[f].get('members', []), said[f].get('parts', [])) for f in used]
        return dict(
            verdict='patch',
            image=str(image),
            changed=all_('changed'),
            parts=all_('parts'),
            anew=all_('anew'),
            inside=pages,
            compare_ms=round((compared - start) * 1000),
            compile_ms=round((done - compared) * 1000),
            link_ms=round((time.time() - done) * 1000),
        )

    def _explained(self, error):
        """The compiler gives up on some mistakes in a long body, a misspelt colour for one: it names the line where the body begins, and asks for a bug report.
        The real build says no more. What flb knows is which lines are new since the file last went into the app: these are named then, the first of them as the
        place."""
        module = self._of(error['file'])
        if not module or not error['message'].startswith('failed to produce diagnostic'):
            return error
        now = module.now[error['file']][0].splitlines()
        was = module.good.get(error['file'], module.base[error['file']]).splitlines()
        new = [(j1, max(j2, j1 + 1)) for word, _, _, j1, j2 in difflib.SequenceMatcher(None, was, now, autojunk=False).get_opcodes() if word != 'equal' and j1 < len(now)]
        new = [r for r in new if r[1] >= error['line']] or new
        words = 'the compiler cannot say what is wrong in the code that begins on line %d (its words: failed to produce diagnostic for expression)' % error['line']
        if not new:
            return dict(error, message=words)
        said = ['line %d: %s' % (a + 1, now[a].strip()[:120]) if b == a + 1 else 'lines %d to %d' % (a + 1, b) for a, b in new[:5]]
        said += ['%d more places' % (len(new) - 5)] * (len(new) > 5)
        at = new[0][0]
        return dict(error, line=at + 1, column=len(now[at]) - len(now[at].lstrip()) + 1, message='%s. New since it last compiled: %s' % (words, '; '.join(said)))

    def _meet(self, said):
        """What each file that was saved since the app was built brings and takes away, against all others: why that cannot go live, or the pairs of files that
        are compiled together. Who names something new needs it in the same patch, also when one of the two is from an earlier save: there is one of each new
        thing in the app, and all that use it have the same."""
        pairs = []
        for module in self.modules.values():
            for file, one in module.told.items():
                for what, name in [(what, name) for what in ('came', 'went', 'elsewhere') for name in one.get(what, ())]:
                    for m in self.modules.values() if name in one['shared'] else [module]:
                        for f in m.base:
                            if f == file or file not in said and f not in said:
                                continue
                            static = name in one['statics']
                            built, now = what != 'went' and m.names(f, name, static=static), m.names(f, name, True, static)
                            if built or now and what != 'came':
                                return '%s %s, and %s names it' % (name, dict(came='is new', went='is gone', elsewhere='changed')[what], Path(f).name), []
                            if now:
                                pairs.append((file, f))
        return None, pairs

    def _made(self, groups, of, said, across):
        """The object file of each group, a module of the patch, and the redraw's; and which groups are without marks. ACROSS: (a file with something new, a
        file of another module that names it): that module comes first."""
        name = lambda i: 'FLBPatch%d_%d%s' % (self.turn, i, 'p' if i in plain else '')
        plain = set()
        made = {}
        at = {f: i for i, g in enumerate(groups) for f in g}
        needs = {i: {at[a] for a, b in across if at.get(b) == i and a in at} for i in range(len(groups))}
        shown = lambda i: self.out / 'modules' / (name(i) + '.swiftmodule')

        def make(i):
            if i is None:
                return of[0].compile((HERE / 'app/Redraw.swift').read_text(), 'FLBRedraw%d' % self.turn)
            texts = [(self._compare(of[i], f, '--plain') if i in plain else said[f])['patch'] for f in groups[i]]
            first = ''.join('import %s\n' % name(n) for n in needs[i])
            return of[i].compile([first + text for text in texts], name(i), shown=shown(i) if any(i in n for n in needs.values()) else None)

        def run(left):
            while left:
                now = [i for i in left if i is None or not needs[i] & set(left)] or left
                with ThreadPoolExecutor(3) as several:
                    made.update(zip(now, several.map(make, now)))
                left = [i for i in left if i not in now]

        run([*range(len(groups)), None])
        # The person's fault, or that of our marks: without them the compiler says which, and with the right columns.
        plain |= {i for i in needs if 'errors' in made[i]}  # and who needs one of them: it did not find it
        run(sorted(plain))
        return [made[i] for i in [*needs, None]], plain

    def _of(self, file):
        return next((m for m in self.modules.values() if file in m.base), None)

    @staticmethod
    def _together(files, pairs):
        """FILES in groups: the two of a pair are in one."""
        group = {f: [f] for f in files}
        for a, b in pairs:
            if a in group and b in group and group[a] is not group[b]:
                group[a] += group[b]
                for f in group[b]:
                    group[f] = group[a]
        return [g for f, g in group.items() if g[0] == f]

    def _ran(self, ran):
        """RAN, the app's answer, taken into the list of what changed; what has not run since is not in the picture."""
        self.early.update(ran)
        for part in self._listed():
            part['ran'] = part['ran'] or part['id'] in self.early
        return [
            dict({key: part[key] for key in ('part', 'file', 'line', 'text', 'when')}, id=part['save'], acts=part['when'] in ACTS)
            for part in self._listed()
            if not part['ran']
        ]

    def _listed(self):
        return [part for parts in self.parts.values() for part in parts]

    def _marks(self, more=()):
        return [part['id'] for part in [*self._listed(), *more] if part['id'] >= 0]

    def show(self, files, door, save=0):
        """edit() of the save with the number SAVE, and what became of it in the app behind DOOR. 'shown': what is on the screen is right. Every changed part of
        this app has run since its patch came, but for those in 'waiting', and they are what only a person sets off (`acts`: a button's action). 'waiting':
        others have not run either, so the picture does not have them. Each names 'when' it runs and as 'id' the save it came with. Or a verdict of edit(), or
        'lost' with a reason: nobody knows what the app runs now, so only a real build may be shown next."""
        made = self.edit(files)
        if made['verdict'] != 'patch':
            return made
        try:
            said = door.load(Path(made['image']), self._marks(made['parts']))
        except door_.Gone as gone:
            self.took(False)
            return dict(verdict='lost', reason=str(gone))
        # The patch was still on its way in when the app answered, or it was in and the redraw threw: it may be in the app, or half of it.
        if said.get('late') or 'load_ms' in said and 'error' in said:
            self.took(False)
            return dict(verdict='lost', reason=said['error'])
        if 'error' in said:
            self.took(False)
            return dict(verdict='refused', reason='the app does not load the patch: ' + said['error'])
        with self.lock:
            ran = said.get('ran', [])
            self._ran(ran)
            self.took(True, save)
            made.pop('parts')
            waiting = self._ran(ran)
        if 'redraw' in said:
            return dict(made, verdict='refused', reason='the new code is in the app, and nothing drew it: ' + said['redraw'])
        return dict(made, verdict=right(waiting), waiting=waiting, **{k: said[k] for k in ('load_ms', 'draw_ms', 'frame_ms') if k in said})

    def heard(self, ran):
        """The app says by itself that changed parts ran (door.py): a person opened that page since."""
        with self.lock:
            before = self.waiting()
            after = self._ran(ran)
        if after != before:
            self.changed(after)

    def waiting(self):
        """What is in the app and not in the picture."""
        with self.lock:
            return self._ran([])

    def took(self, yes, save=0):
        """A patch holds every change of its files since the build, so its parts take the place of the earlier ones. A block that ran in the patch before and is
        the same has run."""
        if yes:
            for module, file, ids, parts in self.pending:
                module.touched.setdefault(file, set()).update(ids)
                before = {part['block']: part for part in self.parts.get(file, [])}
                new = dict(ran=False, save=save)
                self.parts[file] = [dict(part, **{key: before.get(part['block'], new)[key] for key in new}) for part in parts]
                if file in module.now:
                    module.good[file] = module.now[file][0]
        self.pending = []

    def stop(self):
        self.warming = None

    def _link(self, objects, name, module):
        """The patch NAME of OBJECTS, or why it does not link. Everything but the system library is looked up when it is loaded: to read SwiftUI's list of
        symbols took 0.17 s."""
        image = self.out / (name + '.bundle')
        words = [self.tools.linker, '-arch', 'arm64', '-platform_version', 'ios-simulator', module.minimum, '26.0', '-bundle', '-undefined', 'dynamic_lookup', '-adhoc_codesign',
                 '-ignore_auto_link', '-syslibroot', module.sdk, '-lSystem', *objects, '-o', image]
        done = subprocess.run([str(word) for word in words], capture_output=True, text=True, env=self.tools.env)
        for one in objects:
            one.unlink(missing_ok=True)
        return image, done.stderr[-300:] if done.returncode else None

    def try_redraw(self, door):
        """Before the first edit: can this app load a patch, and can it be drawn again? None, or why not. The redraw uses private functions of Apple's
        (app/Redraw.swift)."""
        try:
            module = next(m for m in self.modules.values() if m.replaceable)
            self.turn += 1
            made = module.compile((HERE / 'app/Redraw.swift').read_text(), 'FLBRedraw%d' % self.turn)
            if 'errors' in made:
                return 'the redraw does not compile: ' + made['errors'][0]['message'][:200]
            image, no = self._link([made['object']], 'FLBLive%d' % self.turn, module)
            if no:
                return 'the redraw does not link: ' + no
            said = door.load(image)
        except (OSError, door_.Gone) as error:
            return str(error)
        return said.get('error') or said.get('redraw')

    def warm(self, say=lambda what: None):
        """An empty patch for each module, so that the compiler has the frameworks ready for the first real one. The module somebody wrote in last comes first,
        then the largest. What is ready is noted beside it: a build that empties the compiler's cache takes the note away too. A later base() ends it."""
        turn, noting = object(), threading.Lock()
        self.warming = turn

        def ready(m):
            kept = (Path(m.args[m.args.index('-module-cache-path') + 1]) if '-module-cache-path' in m.args else self.state) / 'flb-warm.json'

            def known():
                try:
                    return json.loads(kept.read_text())
                except (OSError, ValueError):
                    return {}

            if self.warming is not turn or not m.replaceable or known().get(m.name) == m.args:
                return
            start = time.time()
            text = '@_private(sourceFile: "%s") import %s\nimport SwiftUI\nimport UIKit\n' % (Path(next(iter(m.base), 'x.swift')).name, m.name)
            text += ''.join('#if canImport(%s)\nimport %s\n#endif\n' % (n, n) for n in sorted({i for one in m.base.values() for i in IMPORTS.findall(one)}))
            made = m.compile(text + 'private struct Warm: View { var body: some View { Text("") } }\n', 'FLBWarm_' + m.name, nice=10)
            say(dict(warmed=m.name, seconds=round(time.time() - start, 1), **({'error': made['errors'][0]['message'][:300]} if 'errors' in made else {})))
            if 'errors' in made:
                return
            made['object'].unlink(missing_ok=True)
            with noting:
                new = kept.with_suffix('.new')
                new.write_text(json.dumps(dict(known(), **{m.name: m.args})))
                new.replace(kept)

        with ThreadPoolExecutor(self.HANDS) as several:
            list(several.map(ready, sorted(self.modules.values(), key=lambda m: (-m.saved(), -len(m.files)))))
