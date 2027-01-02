"""What the output of a compiler says to a person: run() starts one, keeps all it says in a file, and shows each warning and error once."""
import json
import os
import re
import select
import signal
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import kept as keeping  # noqa: E402

ELSEWHERE = 'For now, build this app for the arm64 simulator on a Mac or a macOS CI runner; `frostline up APP` starts that build here.'


# A command can send the words of a build elsewhere, and the name of each step too (swb/commands/xcodebuild.py).
told, steps = None, False


class Fail(Exception):
    said, log, memory = '', None, False         # of a build that stopped: its errors as a person read them, the file with all it said, whether memory ran out

    def more(self, text):
        """The same failure with TEXT below it"""
        new = Fail('%s\n%s' % (self, text))
        new.said, new.log, new.memory = self.said, self.log, self.memory
        return new


class Expected(Fail):
    """A failure that the caller knows and goes on from"""
    def __init__(self, found):
        super().__init__(found[0])
        self.found = found


def say(text):
    print('flb: ' + text, file=sys.stderr, flush=True)


def piped(main):
    """MAIN's status, or 141 without a word when nobody reads the output any more (`| head`), as with a program that the closed pipe ends"""
    try:
        status = main()
        sys.stdout.flush()
        return status
    except BrokenPipeError:
        out = select.poll()
        out.register(sys.stdout, 0)
        if not out.poll(0):                                     # another pipe or socket: a fault
            raise
        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())          # Python writes the rest at its end, and would say so again
        return 141


def read_json(path):
    try:
        return json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return None


MARK = re.compile(r'\b(error|warning): ')
NOT_YET = re.compile(r'^(?:error: )?(.* cannot be built on Linux with this version of flb)$', re.M)  # swb/bin/not-yet
# What the engine adds to a compiler's words: the command once more, and that no file with diagnostics was left.
ECHO = re.compile(r'^Failed frontend command:\n.*\n?|^(?:warning: )?Could not read serialized diagnostics file: .*\n?', re.M)
LINKER = re.compile(r'^Linker command failed with exit code \d+')     # the event has no reason; it stands in what the step printed
NO_SUCH_PROGRAM = re.compile(r"^The command `.*` failed to launch\. (?:.*/)?([^/\n]+) is not an executable file\.?\s*$", re.S)
LINK_ERROR = re.compile(r'^(?:\S.*: )?(ld64\.lld: error: .*(?:\n>>>.*)*)', re.M)
# plutil's answer when a script asks whether a list has a key, as Flutter's did up to 3.32. A step that fails because of it says so with all its words.
NO_KEY = re.compile(r'Could not extract value, error: No value at that key path')
COLOURS = re.compile(r'\x1b\[[0-9;]*m')
TRACE = re.compile(r'''\s+at [\w.$/<>@-]+\(.*\)$|/\S+:\d+:in [`'].*'$''')  # a hundred of these stand below what a program in Java or Ruby says
# What Gradle says about a failure: the file, when it is one of the build's own, and what is wrong. Other paragraphs follow.
WENT_WRONG = re.compile(r'(?:^\* Where:\n(.+)\n\n)?^\* What went wrong:\n(.+(?:\n+(?!\* ).+)*)', re.M)
# a file of a pod, an npm package, a Dart package or a Swift package; the JavaScript of an app and its packages in one file, of which Hermes says a hundred things; a phase that React Native's or Expo's template has
OTHERS = re.compile(r"(/[^:]*)?/(Pods|node_modules|\.pub-cache|\.symlinks|XCFrameworkIntermediates|checkouts)/[^:]*:|/[^:]*/Build/Products/[^:]*\.(swiftmodule|jsbundle)[/:]|warning: Compile .*: argument unused during compilation: "
                    r"|warning: Run (script build phase|custom shell script) '(Bundle React Native code and images|\[(Expo|CP|CP-User)\] .*)'")
# one for each name that the linker took out as nobody uses it, and one for each second object file of a name
NOT_IN_DSYM = re.compile(r"warning: Generate .+\.dSYM for .*  ?(?:could not find symbol '|skipping debug map object )")
# the first is said by cargokit and the last but one by native_toolchain_rust, with which Flutter plugins build Rust; the last by Podfiles that look for it
NO_RUST = re.compile(r'\b(?:cargo|rustup|rustc)(?: not found in PATH|: (?:command )?not found|: No such file or directory)|Failed to invoke rustup; is it installed\?|\bRust (?:toolchain )?(?:is )?not (?:found|installed)')
RUST = ("a part of this app is written in Rust, and there is no Rust on this machine. It comes from its own home, with the part for the simulator:\n"
        "  curl --proto '=https' --tlsv1.2 -sSf https://sh.rustup.rs | sh && ~/.cargo/bin/rustup target add aarch64-apple-ios-sim\n"
        'Then open a new shell, which has it on its PATH, and build again.')
STORE = re.compile(r'build: (?!warning)(.* store of compiled files.*)')       # what came from it (store.py)
OURS = re.compile(r"\s*(error: build failed\s*$|warning: '--build-system native' has been deprecated|warning: --multiroot-data-file is an \*unsupported\* option|ld64\.lld: warning: \S*/libclang_rt\.iossim\.a\()")  # about how we call SwiftPM, not about the project


def only_stopped(said):
    """After the first failure the engine interrupts the steps that still run. A program in Python says a lot about that, and it is no failure of its own."""
    return 'KeyboardInterrupt' in said and not MARK.search(re.sub(r'(?m)^Fatal Python error.*', '', said))


def why(said):
    """The lines of what a failed step SAID that a person needs: the last ones, with the errors that stand further above. Of the linker, its errors."""
    links = LINK_ERROR.findall(said)
    if links:
        return [*(line[:600] for one in links[:5] for line in one.splitlines()), *['... and %d more' % (len(links) - 5)] * (len(links) > 5)]
    gradle = WENT_WRONG.findall(said)
    lines = [line for line in '\n'.join(gradle[-1] if gradle else [said]).splitlines() if line.strip() and not TRACE.match(line)]
    above = [line for line in lines[:-15] if re.search(r'\b[Ee]rror: ', line)][:3]      # Dart and Node write it with a capital
    return [line if len(line) <= 600 else line[:600] + ' ...' for line in [*above, *['...'] * bool(above), *lines[-15:]]]


class Listener:
    """What a build's output says to a person. swift-build writes JSON events, the other compilers plain lines."""
    def __init__(self):
        self.names, self.above, self.outputs, self.told, self.silent, self.missing = {}, {}, {}, set(), [], False

    def telling(self, step):
        """An error of STEP was told. A step can be a part of another one, which fails with it and says the same."""
        while step is not None and step not in self.told:
            self.told.add(step)
            step = self.above.get(step)

    def name(self, step):
        """What STEP does. One that compiles many files names them all."""
        name = self.names.get(step, 'a step')
        return name if len(name) <= 160 else name[:160].rpartition(', ')[0] + ' and others'

    def hear(self, line):
        """(whether it is an error, text), or None"""
        self.begun = None
        if not line.startswith('{'):
            if NOT_YET.search(line):
                return self.not_yet(line, None)
            if STORE.match(line):
                return False, 'flb: ' + STORE.match(line)[1]
            found = MARK.search(line)
            return (found[1] == 'error', line.rstrip()) if found and not OURS.match(line) else None
        try:
            event = json.loads(line)
        except ValueError:
            return None
        kind, task = event.get('kind'), event.get('taskID', event.get('id'))
        if kind == 'taskStarted':
            self.begun = event.get('executionDescription')
            self.names[task], self.above[task] = self.begun or event.get('ruleInfo') or 'a step', event.get('parentID')
            if str(event.get('ruleInfo')).endswith('/ld.lld -version_details'):  # asked of every linker, and lld refuses
                self.telling(task)
        elif kind == 'taskOutput':
            self.outputs.setdefault(task, []).append(event.get('data', ''))
        elif kind in ('error', 'warning'):
            place = event.get('location') or {}
            where = ':'.join(str(place[key]) for key in ('path', 'line', 'column') if place.get(key))
            step, message = (event.get('locationContext') or {}).get('taskID'), event.get('message', '')
            if ECHO.match(message) or LINKER.match(message) or NO_KEY.search(message) or message.rstrip().endswith('error:'):       # the last: "Script compilation error:", and what it is stands below
                return None
            if NOT_YET.search(message):
                return self.not_yet(message, step)
            message = NO_SUCH_PROGRAM.sub(r"there is no program '\1' on this machine", message)
            if kind == 'error':                 # a warning about a step does not say why it failed
                self.telling(step)
            # "The file doesn't exist." is all that some steps say; what they were about to do names the file.
            name = '' if where or step not in self.names else self.name(step) + ': '
            # The engine takes the place in a string catalog out of the words, "en:KEY|==|device.other", and the key is what one looks for there.
            key = str(place.get('identifier') or '')
            message = (message.strip() + (' (%s)' % key.replace(':', ': ', 1) if key and key not in message else '')).replace('|==|', ', ')
            return kind == 'error', '%s%s: %s%s' % (where and where + ': ', kind, name, message)
        elif kind == 'taskComplete':
            said = COLOURS.sub('', ECHO.sub('', ''.join(self.outputs.pop(task, []))))
            if event.get('result') != 'failed' or task in self.told:
                return None
            if NOT_YET.search(said):
                return self.not_yet(said, task)
            if only_stopped(said) or not why(said):
                self.silent.append(self.name(task))
                return None
            return True, 'error: %s failed:\n%s' % (self.name(task), '\n'.join('  ' + one for one in why(said)))
        return None

    def not_yet(self, said, step):
        """The sentence of a tool that is missing here, and which step wanted it"""
        self.telling(step)
        self.missing = True
        return True, 'error: ' + NOT_YET.search(said)[1] + (' (%s)' % self.name(step) if step in self.names else '')


def ended_for_memory(proc='/proc', groups='/sys/fs/cgroup'):
    """How many programs Linux has ended because there was no memory left: of the control group that this build runs in, or of the nearest one above it where Linux counts them.
    The number of the whole machine has those of other people and containers in it, so it is taken only where there is no other."""
    try:
        own = Path(re.search(r'^0::(/.*)$', Path(proc, 'self/cgroup').read_text(), re.M)[1])
        counts = [Path(groups + str(one), 'memory.events') for one in (own, *own.parents)]
    except (OSError, TypeError):
        counts = []
    for one in [*counts, Path(proc, 'vmstat')]:
        try:
            return int(re.search(r'^oom_kill (\d+)$', one.read_text(), re.M)[1])
        except (OSError, TypeError):
            pass
    return 0


def run(command, log, env=None, cwd=None, expected=None):
    """Run COMMAND, keep all it says in LOG, show its warnings and errors once each; warnings about other people's code and about a .dSYM are only counted. Raises when it fails: Expected when
    the pattern of that name is in the log, and then nothing more is shown."""
    listener, shown, errors, last, ended = Listener(), {}, 0, [], ended_for_memory()
    counted = {'about code of pods and packages': [OTHERS, 0], 'about what a .dSYM leaves out': [NOT_IN_DSYM, 0]}
    child = subprocess.Popen([str(word) for word in command], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=env, cwd=cwd,
                             text=True, errors='replace', start_new_session=True)
    try:
        with keeping.private(log, buffering=1) as kept, child.stdout:   # each line at once: what a build did counts also when flb is killed
            for line in keeping.lines(child.stdout):
                kept.write(line)
                last = last if line.startswith('{') or line.strip().isdigit() or TRACE.match(line.rstrip()) else [*last[-15:], line.rstrip()]  # not the engine's own records
                said = listener.hear(line)
                if steps and '"taskStarted"' in line and (step := listener.begun):
                    print(step, file=told, flush=True)
                if said and said[1] not in shown:
                    shown[said[1]] = said[0]
                    kind = next((one for one in counted.values() if not said[0] and one[0].match(said[1])), None)
                    if kind:
                        kind[1] += 1
                        continue
                    errors += said[0]
                    if errors <= 30:
                        print(said[1], file=told or sys.stderr, flush=True)
        code = child.wait()
    except BaseException:
        try:
            os.killpg(child.pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
        raise
    for what, (_, number) in counted.items():
        if number:
            say('%s %s: %s' % ('1 warning is' if number == 1 else '%d warnings are' % number, what, log))
    if code:
        said = Path(log).read_text(errors='replace')
        known = expected and re.search(expected, said)
        if known:
            raise Expected(known)
        if not errors:
            print('\n'.join([*last, *('error: %s failed and did not say why' % one for one in listener.silent[:5])]), file=sys.stderr)
        if NO_RUST.search(said):
            say(RUST)
        failure = Fail('the build failed. %sAll it said: %s' % (ELSEWHERE + ' ' if listener.missing else '', log))
        failure.said, failure.log, failure.memory = '\n'.join([text for text, error in shown.items() if error] or last), Path(log), ended_for_memory() > ended
        raise failure
