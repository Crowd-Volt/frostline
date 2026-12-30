"""flb dev PATH: build the app, show it on a phone, and from then on bring each saved edit to that phone, until Ctrl-C.

A saved Swift file goes into the running app, which takes about a second, and the real build follows beside it (live/). When that has finished, the finished app takes the place
of the live one, and flb looks whether both show the same. An edit that cannot go into a running app is built, and the app starts again. The JavaScript of React Native and Expo
goes through Metro (live/refresh.py), and a Flutter app has Flutter's own tool, as with `flb run --hot`."""
import fcntl
import json
import os
import plistlib
import re
import select
import shlex
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

import flb
import listen
from listen import Fail, say
from live import edits, inspector, metro, refresh, screen, tools, watch, words

POLL = 0.2
# What a live edit needs of a build: functions that can be replaced, and private names that a patch can reach. Xcode's previews need the same, and the engine has settings for
# that. The other two keep the app's code in its own program.
SETTINGS = ('ENABLE_PREVIEWS=YES', 'ENABLE_XOJIT_PREVIEWS=NO', 'ENABLE_DEBUG_DYLIB=NO')
REPLACEABLE = ('-enable-testing', '-Xfrontend', '-enable-implicit-dynamic', '-Xfrontend', '-enable-private-imports')


class Project(flb.Project):
    """A project as it is built for live edits. It lies in folders of its own beside those of `flb run`: all of its objects are others."""
    own_work, own_log, own_settings = 'xcode-live', 'live.log', SETTINGS

    begins = staticmethod(lambda: None)                         # told when `pod install` and the like are done: what was saved until then is in the build

    def xcode(self, path=None):
        self.begins()
        return super().xcode(path)

    def folder(self):
        name, usual = re.sub(r'\W', '', self.root.name) or 'App', self.work
        self.work = usual / 'folder-live'
        self.work.mkdir(exist_ok=True)
        module = self.work / 'objects' / (name + '.swiftmodule')
        self.swift_words = (*REPLACEABLE, '-emit-executable', '-emit-module', '-emit-module-path', module)
        try:
            app = super().folder()
            self.record(name, usual / self.own_log)
            return app
        finally:
            self.work = usual

    def record(self, name, log):
        """How the one module of a folder of Swift files was compiled, as the engine's log says it of a project's modules (live/tools.py reads it there)."""
        kit = subprocess.run(['bash', '-c', '. "$KIT/lib/flags.sh"; printf "%s\\0" "${SWIFT_COMPILE_FLAGS[@]}"'], env=dict(self.environment(self.info(name)), KIT=str(flb.KIT)), capture_output=True, check=True)
        listed = self.work / 'objects' / (name + '.SwiftFileList')
        listed.write_text(''.join(re.sub(r'([\\\s\'"])', r'\\\1', str(one)) + '\n' for one in self.sources()))
        given = [str(flb.KIT / 'swift/usr/bin/swiftc'), *(one.decode() for one in kit.stdout.split(b'\0')[:-1]), '-parse-as-library', '-module-name', name, '-Onone' if self.config == 'Debug' else '-O', *map(str, self.swift_words),
                 '-output-file-map', str(self.work / 'objects/map.json'), '@' + str(listed)]
        log.write_text(json.dumps(dict(ruleInfo='SwiftDriver ' + name, commandLineDisplayString='SwiftDriver %s\n    cd %s\n    %s%s' % (name, shlex.quote(str(self.root)), tools.CALL, shlex.join(given)))) + '\n')


class Listener(listen.Listener):
    """Says each warning in one build only, also when its line has moved since: the same ten after every save would push away what is said about the save. A mistake that the live
    edit has just told (MISTAKES) is not told once more."""
    warnings, mistakes = set(), frozenset()

    def __init__(self):
        super().__init__()
        self.before, self.same = frozenset(self.warnings), None

    def hear(self, line):
        said = super().hear(line)
        if said and said[1] in self.mistakes:
            self.same, first = True, not self.same
            return (True, 'flb: the build says the same') if first else None
        if not said or said[0] or listen.OTHERS.match(said[1]):
            return said
        warning = re.sub(r':\d+(:\d+)?: ', ': ', said[1], count=1)
        self.warnings.add(warning)
        return None if warning in self.before else said


class Loop:
    """What all kinds of projects have in common: which files are watched, and one build after the other"""
    stands = {'nothing': 'nothing of it is on the phone', 'between': 'the app was being started: what is on the phone may be an older one', 'finished': 'the phone still shows the app from before this save'}

    def __init__(self, options, project):
        self.options, self.project = options, project
        self.number, self.seen, self.owed, self.phone, self.by_scripts = 0, {}, set(), 'nothing', set()
        self.name = re.sub(r'[^\w.-]', '-', '-'.join(filter(None, (project.work.name, options.target or project.scheme))), flags=re.ASCII).lstrip('.-_')
        project.work.mkdir(parents=True, exist_ok=True, mode=0o755)
        self.mine = open(project.work / 'dev.lock', 'w')
        try:
            fcntl.flock(self.mine, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            self.mine.close()
            raise Fail('another flb dev of this project is running')
        folder = project.root if project.root.is_dir() and project.root.suffix not in ('.xcodeproj', '.xcworkspace') else project.root.parent
        self.watched = watch.Watched(folder, (flb.cache(), flb.KIT.resolve(), sdk()))
        self.written, self.by_itself = watch.Written(), watch.ByItself()
        self.screen = screen.Screen(lambda *given: flb.frostline(options.device, *given, minutes=0.5), lambda: None, project.work / 'live.png')

    # ---------------------------------------------------- to a person, and to a program that asked for it
    def tell(self, what, text=None):
        if self.options.json:
            print(json.dumps(dict(at=round(time.time(), 3), **what)), flush=True)
        if text:
            say(words.plain(text))

    # ---------------------------------------------------- the loop
    def run(self):
        began = time.time()
        self.seen = self.watched.look()                         # before the first build: what is saved while it runs is an edit too
        self.first(began)
        self.tell(dict(state='watching', files=len(self.seen)), 'watching %s%s (%d files); Ctrl-C ends this' % (self.watched.root, self.watched.words(), len(self.seen)))
        while True:
            time.sleep(POLL)
            self.turn()

    def turn(self):
        now = self.watched.look()
        changed = watch.changes(self.seen, now)
        if not changed and not self.owes():
            return self.idle()
        saved = max([now[one][0] for one in changed if one in now] + [0]) / 1e9 or time.time()
        self.rest(changed)
        if changed:
            self.by_itself.check(changed, saved)
        time.sleep(0.03)                                        # an editor may still be writing
        before, self.seen = self.seen, self.watched.look()
        changed = watch.changes(before, self.seen)
        if not self.takes(changed, saved):
            return
        self.number += 1
        self.owed |= set(changed)                               # of a build that failed too, until one succeeds
        self.written.begins(changed)
        began = time.time()
        try:
            self.cycle(began, saved)
        except Fail as error:
            self.failed(error)
        finally:
            self.after(began)
            self.by_itself.ended = time.time()

    def after(self, began):
        """A build that began at BEGAN has ended. What it read is watched from now on, and what it wrote itself is no edit."""
        more = self.watched.takes(*self.reads())
        now = self.watched.look()
        self.seen = watch.late(self.seen, now, began)
        written = [one for one in watch.changes(self.seen, now) if one in now and one in self.seen]
        # A script of the scheme can write a file in each build, with the time in it for example. The build has that file. Once a person may have saved it while the scripts ran,
        # and that starts one more build; twice in a row it is the script.
        read, before = self.read_from(began), self.by_scripts
        self.by_scripts = {one for one in written if watch.last_written(one) < read} if read > began else set()
        news = self.written.news([one for one in written if one not in before & self.by_scripts])
        self.seen.update((one, now[one]) for one in written if one not in news)
        if more and self.number:
            say(words.plain('from now on watching %s%s' % (self.watched.root, self.watched.words())))

    def read_from(self, began):
        """Since when the last build, which began at BEGAN, has read the sources: the scripts of a scheme run before that"""
        try:
            return max(began, os.stat(self.project.work / self.project.own_work / 'actions/ended').st_mtime)
        except OSError:
            return began

    def reads(self):
        """(folders of packages, other files and folders) that the last build took"""
        project = self.project
        if project.kind == 'package':
            return watch.beside(project.work / 'package'), ()
        packages, places = watch.named(project.work / project.own_work / 'project.pif.json')
        kotlin = flb.ours('kotlin.phases').folder(project.root, self.options.target)        # the kit's, whose place says where its compilers are
        return packages | ({str(kotlin)} if kotlin else set()), places

    def failed(self, error):
        late = sorted(watch.changes(self.seen, self.watched.look()))
        self.tell(dict(state='failed', save=self.number, message=str(error), phone=self.phone), 'save %d: %s\n%s' % (self.number, error, self.what_stands()))
        if late:
            say(words.plain('%s was saved while flb built, so an error above can be about a file that was only written in part. It is built again now' % words.names(late)))

    def what_stands(self):
        return self.stands[self.phone]

    def built(self):
        """The finished app. The project is free for another flb until the next build."""
        try:
            return flb.build(self.options, project=self.project)[1]
        finally:
            if hasattr(self.project, 'held'):
                self.project.held.close()

    # ---------------------------------------------------- what the kinds do in their own way
    def first(self, began):
        begun = [began]

        def begins():                                           # else the files that a first `pod install` wrote start a second build
            self.seen, begun[0] = self.watched.look(), time.time()
        self.project.begins = begins
        app = self.built()
        self.project.begins = lambda: None
        self.show(app, began)
        self.after(begun[0])

    def owes(self):
        """Whether a build is needed although nobody saved anything now"""
        return False

    def idle(self):
        pass

    def rest(self, changed):
        pass

    def takes(self, changed, saved):
        """Whether CHANGED needs a build"""
        return bool(changed)

    def cycle(self, began, saved):
        app = self.built()
        self.owed.clear()
        if self.show(app, began) is not False:
            self.is_shown(saved)

    def is_shown(self, saved):
        self.tell(dict(state='finished', save=self.number, seconds=round(time.time() - saved, 2)), 'on the phone after %.1f s: the finished app' % (time.time() - saved))

    def show(self, app, began):
        self.phone = 'between'
        flb.show(app, self.name, self.options.device)
        self.phone = 'finished'

    def close(self):
        pass


class Swift(Loop):
    """Live edits, and the real build beside them"""

    def __init__(self, options, live=True):
        super().__init__(options, (Project if live else flb.Project)(options.path, options))
        self.live, self.finished, self.able = None, None, None
        if live:
            made = tools.Tools(flb.KIT, flb.cache() / 'live-tools')
            try:
                self.live = edits.Live(made, self.project.work / 'live', self.hears)
            except OSError as error:                            # no room, no port: each save is built then
                self.hears(dict(state='off', id=0, reason=str(error)))
                return
            threading.Thread(target=made.ahead, args=(sdk(),), daemon=True).start()
            self.screen.places = self.live.door.places

    def hears(self, what):
        """A word of the live edits (edits.py)"""
        if what['state'] in ('shown', 'waiting'):
            self.phone = 'live'
        text = words.swift(what)
        Listener.mistakes = frozenset('%serror: %s' % (words.place(error), error['message']) for error in what.get('errors', ()))
        if what['state'] in ('on', 'off'):                      # the app starts again after each build, and what it said the last time is no news
            text, self.able = text if text != self.able or what['state'] == 'off' else None, text
        self.tell(what, text)

    def what_stands(self):
        if self.phone == 'live':
            return 'the phone shows the app with the edits that went into it while it ran. No build has them'
        return super().what_stands()

    def built(self):
        if self.live:
            self.live.engine.begins(self.project.work / self.project.own_log, self.project.work / ('folder-live' if self.project.kind == 'swift' else self.project.own_work + '/dd'))
        return super().built()

    def show(self, app, began):
        shown = self.live.on(app, sdk()) if self.live else app
        super().show(shown, began)
        if shown != app:                                        # the app itself when it cannot carry the helper: that was said, and no answer comes
            packages, places = self.reads()
            folders = [self.watched.root, *packages, *(os.path.dirname(one) for one in places if one.endswith('.swift'))]
            self.live.started(self.project.work / self.project.own_log, folders, self.read_from(began))

    def saved_since(self, began):
        """Whether anything was saved that the last build, which began at BEGAN, does not have"""
        read = max(began - 0.02, self.read_from(began - 0.02))         # the clock of the files goes in steps
        return any(watch.last_written(one) >= read for one in watch.changes(self.seen, self.watched.look()))

    def rest(self, changed):
        if self.live:                                           # the live edit comes first, it needs the same processors
            self.live.rest(changed)

    def cycle(self, began, saved):
        self.finished = None                                    # one that waits was built before this save, and the build changes its files now
        number = self.live.number if self.live else 0
        app = self.built()
        if not self.live or not self.live.keeps(self.owed):
            self.owed.clear()
            self.show(app, began)
            return self.is_shown(saved)
        # The live app has all of it. Somebody who used it is in the middle of something, so the finished one waits. Nothing is lost where nobody touched it: there the finished
        # one takes its place, and flb sees whether the live picture was right.
        self.live.engine.note(self.project.work / self.project.own_log)
        self.owed.clear()
        newer, used = self.live.number != number and self.saved_since(began), self.live.touched()
        self.tell(dict(state='built', save=self.number, seconds=round(time.time() - saved, 2), waits=used and not newer),
                  (newer or used) and 'the finished app is built (%.1f s after the save)%s' % (time.time() - saved, '; a newer save is built next' if newer else
                                                                                               ' and waits, because somebody used the live one. Enter starts the finished one'))
        if not newer:
            self.finished = app, began
            if not used:
                self.finish()

    def idle(self):
        if self.finished and (not self.live.app or entered()):
            try:
                self.finish(None if self.live.app else 'the live app had ended')
            except Fail as error:
                self.failed(error)

    def finish(self, why=None):
        """The finished app takes the place of the live one, because a person asked for it or nobody used that one."""
        (app, began), self.finished, live, number = self.finished, None, self.live, self.live.number
        was, before, after, missing = live.app, None, None, live.missing()
        if was and not why:
            if live.touched():
                why = 'somebody used the app, so the two may stand on different pages'
            else:
                before = self.screen.shown()
        self.show(app, began)
        if not was:
            return
        for pause in (0, 1, 2) if before and not why else ():   # rows that load and a picture that fades in come a moment later: only what stays another one is one
            time.sleep(pause)
            after = self.screen.shown(before)
            if live.number != number:
                why = 'a newer save went in meanwhile'
                break
            if after and edits.compare.verdict(before, after)['state'] == 'confirmed':
                break
        live.compare(before, after, why or (None if before and after else 'the screen could not be read'), missing)

    def close(self):
        if self.live:
            self.live.close()
        if self.phone == 'live':
            say('the phone keeps the live app, which no build has made. `flb run` puts the finished one there')


class JavaScript(Loop):
    """React Native and Expo: Metro brings a saved script to the running app (live/refresh.py), and what the native build reads is built"""

    def __init__(self, options):
        super().__init__(options, flb.Project(options.path, options))
        self.metro, self.refresh, self.port, self.blind, self.content, self.places = None, None, options.metro, None, None, set()
        self.after_all, self.fresh = set(), False
        self.expo = 'expo' in flb.native_packages(self.project.root)

    def folders(self):
        """The project's folder, and the one above it where its packages lie in a repository with several"""
        found = subprocess.run(['node', '-p', 'require.resolve("react-native/package.json")'], cwd=self.project.root, capture_output=True, text=True).stdout.strip()
        return [self.project.root, Path(found).parents[2] if found else self.project.root]

    def reads(self):
        packages, places = super().reads()
        self.places = {one for one in places if '/node_modules/' not in one and '/Pods/' not in one}
        return {one for one in packages if '/node_modules/' not in one}, self.places

    # ---------------------------------------------------- Metro
    def first(self, began):
        if self.port:                                           # the person's own: whether it answers is asked before a build of minutes, as `flb run` does
            flb.metro(self.port)
        super().first(began)

    def ready(self, app):
        """Before an app starts: the project's Metro runs, flb's own when nobody has started one, and somebody listens to it."""
        folders = self.folders()
        if self.port and not self.metro and metro.gone(folders, self.port):
            if self.options.metro and not self.refresh:         # the word of the person, at the start
                flb.metro(self.port)
                raise Fail('the Metro on port %d serves another project, or another account runs it' % self.port)
            was, self.port = self.port, None                    # somebody else's, and it has ended: its port may be another project's by now
            say("this project's Metro on port %d has ended" % was)
            self.leave()
        if self.metro and not self.metro.runs():
            self.leave()
            self.metro.end()                                    # what is left of it: its workers
            self.metro = self.port = None
        self.port = self.port or metro.running(folders)
        if not self.port:
            try:
                self.metro = metro.Metro(*folders, self.expo, os.environ, self.project.work / 'metro.log', fresh=self.fresh)
            except OSError as error:
                raise Fail(str(error))
            self.port, self.fresh = self.metro.port, False
            say("this project's Metro runs on port %d (%.1f s); it ends with flb. Its words: %s" % (self.port, self.metro.took, self.metro.log))
        if not self.refresh:
            try:
                identifier = plistlib.loads((Path(app) / 'Info.plist').read_bytes()).get('CFBundleIdentifier')
            except (OSError, ValueError):
                identifier = None
            self.refresh = refresh.Refresh(self.port, self.screen.changed, self.hears, folders, identifier)

    def leave(self):
        if self.refresh:
            self.refresh.close()
            self.refresh = None

    def mended(self):
        """Metro makes the bundle before the app asks for it. A mistake in it is named, and the app starts when it is mended: one that starts without its JavaScript takes no update."""
        said = None
        while errors := inspector.first_bundle(self.port, dict(app_dir=self.project.root, js_root=self.folders()[1], expo=self.expo), self.refresh.bundle_id):
            if errors != said:
                said = errors
                self.hears(dict(state='error', id=self.refresh.number, errors=errors, when='start'))
            time.sleep(0.3)
        if said:
            say('that is mended; the app starts')

    def hears(self, what):
        """A word of refresh.py"""
        if what['state'] == 'same':                             # Metro was asked first. What it did not take only the native build can have
            self.after_all |= {one for one in what['files'] if self.native(one) and not metro.only_tools_read(one)}
        if what['state'] == 'off' and self.metro and not self.metro.runs():
            what = dict(what, reason=self.metro.trouble())
        self.tell(what, words.javascript(what, following=not self.blind))

    # ---------------------------------------------------- the loop
    def native(self, file):
        return metro.native(self.project.root, file, self.places)

    def owes(self):
        return bool(self.after_all)

    def takes(self, changed, saved):
        changed = [one for one in changed if not metro.written_by_tools(one, self.metro)]
        native = sorted({one for one in changed if self.native(one) and not metro.may_be_bundled(self.project.root, one)} | self.after_all)
        self.after_all.clear()
        self.owed |= set(native)
        configs = [one for one in changed if metro.CONFIGS.fullmatch(os.path.basename(one))]
        if not changed and not native:
            return False
        if configs:
            if not self.metro:
                say('%s is read when Metro starts, and this Metro is not flb\'s: start it anew with --reset-cache, then flb dev' % words.names(configs))
            else:
                say('%s is read when Metro starts, so Metro and the app start again' % words.names(configs))
                self.leave()
                self.metro.end()
                self.metro, self.port, self.fresh = None, None, True
        elif self.refresh and not native and not self.owed:
            if self.blind or self.refresh.token and self.refresh.saved(changed, saved):
                return False                                    # else nobody follows the app any more, and that was said
        say(words.plain('%s %s native: Metro cannot bring that, so the app is built again' % (words.names([os.path.relpath(one, self.project.root) for one in native]), 'is' if len(native) == 1 else 'are') if native else
                        'the last build failed, so it is tried again' if self.owed else 'the app is started again'))
        return True

    def show(self, app, began):
        self.ready(app)
        self.mended()
        content = flb.content(app)
        if self.refresh.token and content == self.content:      # who works in it keeps the page and its state
            say('the build gave the same app: it stays as it is')
            return False
        self.phone = 'between'
        self.refresh.before()
        flb.show_with_metro(app, self.name, self.options.device, self.port, anew=True)
        self.phone, self.content, self.blind = 'finished', content, None
        try:
            self.refresh.started()
        except Exception as error:                              # whatever it is: the app is on the phone, and the next save is no secret
            self.refresh.close()
            self.blind = str(error) if isinstance(error, inspector.Gone) else inspector.fell(error)
            self.hears(dict(state='off', id=self.refresh.number, reason=self.blind))

    def close(self):
        self.leave()
        if self.metro:
            self.metro.end()
            say("this project's Metro has ended with flb; the app on the phone takes no more edits")


def sdk():
    return Path(os.environ.get('BKIT_SDK') or flb.KIT / 'sdk/default/SDK').resolve()


def entered():
    """Whether a person at a terminal pressed Enter"""
    try:
        return sys.stdin is not None and sys.stdin.isatty() and bool(select.select([sys.stdin], [], [], 0)[0]) and bool(sys.stdin.readline())
    except (OSError, ValueError):
        return False


def loop_of(kind, options):
    if kind == 'javascript':
        return JavaScript(options)
    if kind == 'package' and not options.no_live:
        say('an app that is a Swift package has no live edits: each save is built, and the app starts again')
    return Swift(options, live=not options.no_live and kind != 'package')


def run(options):
    path = Path(options.path)
    if not path.exists():
        raise Fail('no such file or folder: %s' % path)
    kind = flb.kind_of(path.resolve())[0]
    if kind == 'flutter':
        options.hot = True
        return flb.command_run(options)

    def ended(number, _):
        sys.exit(128 + number)
    for one in (signal.SIGTERM, signal.SIGHUP):
        signal.signal(one, ended)
    listen.Listener = Listener
    loop = loop_of(kind, options)
    try:
        loop.run()
    finally:
        loop.close()


def add(commands):
    one = flb.project_words(commands.add_parser('dev', help='stay, and bring each saved edit to the phone in about a second'), phone=True)
    one.add_argument('--no-live', action='store_true', help='build every save and start the app again; nothing goes into a running app')
    one.add_argument('--metro', type=int, metavar='PORT', help='a Metro of this React Native or Expo project that runs already (flb starts one, or finds it)')
    one.add_argument('--json', action='store_true', help='all that happens as lines of JSON on standard output')
    one.set_defaults(call=run)
