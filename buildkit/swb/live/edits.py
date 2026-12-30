"""The live edits of `flb dev`: what a person saves goes into the running app, and the real build follows beside it.

    live = Live(tools, state, tell)
    live.on(app, sdk)         a copy of APP that carries the helper (carry.py): that is what goes to the phone. The build itself never has it
    live.started(...)         the copy runs: from now on every save of a Swift file of the project is tried, in a thread of its own
    live.keeps(files)         a real build with FILES has finished: may the live app stay on the phone?
    live.lacks()              can only a real build show the last save?
    live.compare(...)         the finished app took its place: does it show the same?

What stands on the phone after a live edit is not the finished app, and every line says so. TELL gets a dict with 'state':
  working   files                              the save is on its way
  shown     changed, seconds, ms, anew, inside, waiting: [{id, file, line, text, when, acts}]
                                               what is on the screen is right. Every changed block has run since its patch came, but for those in WAITING: they are what only
                                               a person sets off (acts: true), a button's action for example. ANEW: values of a page drawn by a stand-in (livediff) that
                                               begin again. INSIDE: pages drawn by a new stand-in. For SwiftUI the views in them are new ones: their own @State begins
                                               again, and onAppear and task run once more
  waiting   the same                           some that are not `acts` have not run either: the picture does not have them. Both are sent again whenever the list gets
                                               shorter; ID is the save a block came with
  same      nothing of the save is in the app
  refused   reason                             only the real build shows it
  error     errors: [{file, line, column, message}]
  confirmed / differs / replaced               the finished app has taken the place of the live one: the same picture, another one (what), or nobody can tell (why). BUT: what
                                               stands at another place in it for a reason that is not the edit, in words: its page is scrolled further, for example
  off       reason                             no live edits for this app: flb goes on as with --no-live
Each has 'id', the number of the save. A later save takes the files of an earlier one with it, unless that one is in the picture."""
import os
import threading
import time
from pathlib import Path

from live import carry, compare
from live import door as door_
from live import engine as engine_


class Live:
    def __init__(self, tools, state, tell, poll=0.1, sock=None, port=None):
        self.tools = tools
        self.state = Path(state)
        self.tell = tell
        self.poll = poll
        self.state.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.engine = engine_.Engine(tools, self.state, self._shorter)
        sock = sock or door_.listening()
        self.port = port or sock.getsockname()[1]
        self.door = door_.Door(sock, self.engine.heard)
        self.lock = threading.RLock()
        self.settled = threading.Condition(self.lock)
        self.finished = None                                    # the command's own: a finished app that waits
        self.app = None
        self.why = 'no app was started yet'
        self.number = 0
        self.saves = {}
        self.good = False
        self.stamps = {}
        self.count = dict(confirmed=0, differs=0, replaced=0)

    # --- the app that runs --------------------------------------------------------------------------------------------------

    def on(self, app, sdk):
        """The app to start in the place of APP: the copy with the helper, or APP itself when it cannot carry one."""
        self.off(None)
        app = Path(app)
        card = door_.card(self.port)
        try:
            made = carry.copy(app, self.state / 'app' / app.name, self.tools.library(sdk), card)
        except (carry.CannotCarry, OSError, KeyError) as error:
            return self.off('%s cannot take live edits: %s' % (app.name, error)) or app
        self.door.expect(card)
        self.why = 'the app has not answered yet'
        return made

    def started(self, log, root, began):
        """The copy runs. It was built from the sources as they were at BEGAN; a file that changed since is only in the next build."""
        if not self.door.wait(20):
            return self.off('the app did not answer in 20 s')
        since = time.time_ns() - 20_000_000  # the clock of the files goes in steps of some milliseconds
        try:
            known = self.engine.base(log, root, began)
        except (OSError, ValueError, KeyError) as error:
            return self.off('the build does not say how it compiled the app: %s' % error)
        if not known['live']:
            return self.off('no module of the project was built for live edits, which need a build without optimisation, as Debug is')
        no = self.engine.try_redraw(self.door)
        if no:
            return self.off(no)
        with self.lock:
            # what was saved while the app was being built or while the engine read the files: nobody knows which text it has, so it counts as a save
            late = set(known.get('unknown', ()))
            self.why = None
            self.saves = {}
            self.good = True
            self.stamps = {f: s if s and s < since and f not in late else None for f, s in self._stamps().items()}
            self.app = token = object()
        for work in (lambda: self._watch(token), self.engine.warm):
            threading.Thread(target=work, daemon=True).start()
        self.tell(dict(state='on', id=self.number, modules=known['live'], of=known['modules']))

    def off(self, reason):
        """No more edits go into the app that runs now. REASON is None when flb itself is about to start another one."""
        with self.lock:
            self.app = None
            self.why = reason or 'another app is being started'
            self.settled.notify_all()
        self.engine.stop()
        if reason:
            self.tell(dict(state='off', id=self.number, reason=reason))

    def close(self):
        self.off(None)
        self.door.close()

    # --- saves ---------------------------------------------------------------------------------------------------------------

    def _stamps(self):
        found = {}
        for file in self.engine.files():
            try:
                found[file] = os.stat(file).st_mtime_ns
            except OSError:
                found[file] = None
        return found

    def _watch(self, token):
        while self.app is token:
            time.sleep(self.poll)
            now = self._stamps()
            # An editor may still be writing, and the second file of one save comes a moment after the first
            if any(now[f] != self.stamps.get(f) for f in now):
                time.sleep(0.03)
                now = self._stamps()
            changed = [f for f in now if now[f] != self.stamps.get(f)]
            again = self.engine.holds(changed) if changed and self.good else []
            if again:  # the script of a scheme writes its file in every build, mostly the same one: that is no save, and nothing is said
                with self.lock:
                    if self.app is not token:
                        return
                    self.stamps.update((f, now[f]) for f in again)
                    for file in again:
                        self.saves.setdefault(file, 0)
                    self.settled.notify_all()
                changed = [f for f in changed if f not in again]
            if not changed and self.good is not None:
                continue
            with self.lock:
                if self.app is not token:
                    return  # another app was started meanwhile: what was saved is its thread's to find
                if changed:
                    self.stamps = now
                    self.number += 1
                    self.good = None
                number = self.number
                for file in changed:
                    self.saves[file] = number
            self._save(token, number, changed)

    def _save(self, token, number, changed):
        """One save. Everything that is not in the app yet goes with it: also what was saved before and refused, or did not compile."""
        files = sorted(f for f, n in self.saves.items() if n)
        saved = max([s / 1e9 for s in (self.stamps.get(f) for f in changed or files) if s] or [time.time()])
        self.tell(dict(state='working', id=number, files=files))
        made = self.engine.show(files, self.door, number)
        if made['verdict'] == 'lost':
            return self.off(made['reason'])
        now = self._stamps()
        with self.lock:
            # Saved while the engine was at work: what it says is about files that are old now, and "what you see is right" would be wrong. All of them go with
            # the next save, in a moment.
            if self.app is not token or any(now[f] != self.stamps.get(f) for f in now):
                return
            word = made['verdict']
            self.good = word in ('shown', 'waiting', 'same')
            if self.good:
                self.saves = {f: 0 for f in self.saves}
            self.settled.notify_all()
        said = dict(state=word, id=number, files=files)
        if word in ('shown', 'waiting'):
            said.update(
                changed=made['changed'],
                seconds=round(max(0, time.time() - saved), 2),
                waiting=made['waiting'],
                anew=made.get('anew', []),
                inside=made.get('inside', []),
                ms={k[:-3]: made[k] for k in ('compare_ms', 'compile_ms', 'link_ms', 'load_ms', 'draw_ms', 'frame_ms') if k in made},
                unfinished=True,
            )
        if word == 'refused':
            said.update(reason=made['reason'])
        if word == 'error':
            said.update(errors=made['errors'])
        self.tell(said)

    def _shorter(self, waiting):  # while a save is on its way, or was refused, its own answer has the list
        if self.app and self.good:
            self.tell(dict(state=engine_.right(waiting), id=self.number, waiting=waiting, unfinished=True))

    # --- the real build --------------------------------------------------------------------------------------------------------

    def keeps(self, files, seconds=30):
        """A real build that took in FILES has finished. True: the live app may stay, for all of them are in it. False: only the finished app shows them."""
        files = set(map(str, files))
        with self.lock:
            token = self.app
            # A picture, a table of words: only the build knows it, and there is nothing to wait for
            if not token or not files <= self.stamps.keys():
                return False
            # the engine may still be at work on the last save, and a file that was saved a moment ago may not have been seen yet
            self.settled.wait_for(lambda: self.app is not token or self.good is not None and self._seen(files), seconds)
            return self.app is token and self.good is True and files <= self.saves.keys()

    def lacks(self, files=()):
        """Whether only a real build can show the last save, or FILES: the live app refused it, cannot take such a file, or there is none. No, while nobody
        knows yet."""
        with self.lock:
            return not self.app or self.good is False or not set(map(str, files)) <= self.stamps.keys()

    def _seen(self, files):
        """Whether the watching thread knows FILES as they are now: flb's own look at them can come first."""

        def now(file):
            try:
                return os.stat(file).st_mtime_ns
            except OSError:
                return None

        return all(self.stamps.get(str(f)) == now(f) for f in files)

    def rest(self, files, quiet=1.0, seconds=60):
        """Before a real build of FILES: the live edit comes first, it needs the same processors. Returns when the last save is in the app and nobody has saved
        for QUIET seconds (who types on does not start a build with every save), or when only the build can show it: then almost at once, an editor that saves
        several files is still at it."""
        files, end = set(map(str, files)), time.monotonic() + seconds
        if not files <= self.stamps.keys() and not files <= set(self.engine.files()):
            return  # only the build knows such a file
        with self.lock:
            token = self.app
            while token and self.app is token and time.monotonic() < end:
                still = quiet if self.good is not False else min(quiet, 0.3)
                left = still - (time.time() - max([s / 1e9 for s in self.stamps.values() if s] or [0]))
                if self.good is not None and not 0 < left <= still and self._seen(files):
                    return
                self.settled.wait(min(max(left, 0.02), 0.2))

    def touched(self):
        """Whether a person did something in the app since it started. When nobody can tell: yes."""
        try:
            return bool(self.door.load(None).get('touches', 1))
        except door_.Gone:
            return True

    def missing(self):
        """The changed parts that have not run in the live app: it was said of each that it is not in the picture. What only a person sets off takes nothing from it."""
        return [part['part'] for part in self.engine.waiting() if not part.get('acts')]

    def compare(self, before, after, why=None, missing=()):
        """BEFORE and AFTER are what the live app and the finished one showed (see verdict()); WHY not to compare them. MISSING: what the live one lacked, as it was
        said at the save. Then another picture is no surprise. The answer is counted."""
        said = dict(state='replaced', why=why) if why else compare.verdict(before, after)
        if missing and said['state'] == 'differs':
            said = dict(state='replaced', why='%s had not run in the live one. Now it has: %s' % (', '.join(dict.fromkeys(missing)), '; '.join(said['what'])))
        self.count[said['state']] += 1
        self.tell(dict(said, id=self.number, counted=dict(self.count)))
