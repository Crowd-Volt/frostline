"""`flb dev` of a React Native or Expo app: a save of JavaScript goes to the phone through the project's own Metro and React's own Fast Refresh.

    watch = Refresh(port, look, tell, folders)   listens to that Metro and to the app on the phone
    watch.before(); ...start the app...; watch.started()
    watch.saved(files, when)                     flb saw a save that needs no native build

A save is over when the app has drawn it and the screen has shown a new picture since, never when Metro says that it is bundled. Three voices:
  Metro    its /hot socket, where the app gets its updates: which files went out, or what does not compile, with file and line
  the app  the inspector socket (inspector.py): which update it ran, what React refreshed, whose state began again, what was thrown
  phone    LOOK() -> the time at which the screen last changed

TELL gets a dict with 'state':
  on        since                       the app listens. What was saved before SINCE is in it
  working   files                       the save is on its way
  shown     changed, seconds, ms, anew, on_page, restarted, again, new_picture
                                        the phone shows it. ANEW: components whose state began again. ON_PAGE false: nothing on the screen's page uses it. RESTARTED: why the
                                        JavaScript began again as a whole, or that the app was started after the save. AGAIN: components that React put on the page anew, because
                                        their hooks changed. NEW_PICTURE: False when the screen shows the same as before, None when nobody could look
  sent      changed, seconds            another debugger has the app: Metro sent it and the screen may have changed, and nobody here knows whether the app shows it or an error
  later     changed, seconds            it is in the app, and that file runs when its page is opened for the first time
  same      files                       the save brings nothing new to the app: the same content, or a file that it does not use
  error     errors, when                [{file, line, column, message}]; WHEN: compile (the app keeps running what it had), run (the app ran into it)
  refused   reason, next                the app did not take it (it is not in front, or it hangs). One that hung as it began and has its page after all is told with a number of its own
  off       reason, files, next         nobody listens any more. FILES: the saves that have no word yet. NEXT is there when it was flb itself that fell over
Each has 'id', the number of the save."""
import os
import queue
import re
import threading
import time

from live import inspector
from live.heard import Heard, Save


class Refresh(Heard):
    """What becomes of each save. Everything that is heard goes through one queue and one thread, so that a save has one end."""

    def __init__(self, port, look, tell, folders, bundle_id=None, poll=0.05):
        self.port = port
        self.look = look
        self._tell = tell
        self.folders = [f for f in folders if f]
        self.bundle_id = bundle_id
        self.poll = poll
        self.queue = queue.Queue()
        self.number = 0
        self.open = None
        self.app = None
        self.hot = None
        self.known = set()
        self.last = {}
        self.broken = False
        self.token = None
        # RESTED: when Metro ended its last piece of work
        self.start = self.busy = self.rested = 0
        self.why = None
        self._anew()
        # FAILED: the errors that the page shows. BUNDLED: files that Metro has named. NOTHING: start and end of its last update without a module. UNSEEN: since
        # when the app runs and nobody has seen a page of it. WAITING: saves from before that
        self.bundled = set()
        self.nothing = (0, 0)
        self.unseen = None
        self.waiting = []
        self.failed = None
        # TAKEN: when flb heard last that a change went to another request. BAD: the bundle does not compile as it stands
        self.next = None
        self.old = None
        self.registered = 0
        self.revision = None
        self.gap = False
        self.heard = set()
        self.unhooked = 0
        self.stuck = False
        self.untold = None
        self.first_start = 0
        self.owed = []
        self.back = 0
        self.taken = self.sure = 0
        self.bad, self.patience = False, self.ASK_AGAIN_S
        # NEXT, OLD: flb's coming and its former place among Metro's listeners. REVISION: Metro's name for the state of the bundle that flb heard last; HEARD:
        # all of them that brought something. GAP: the bundle went on, and flb did not hear with what:
        # the app's own request took it. UNHOOKED: since when a new JavaScript is on its way in the app. STUCK: that one does not compile. UNTOLD: a restart
        # that has no word yet. OWED: what a save that ended in a mistake had not brought to the app. BACK: since when the JavaScript runs that began again
        # STANDS: the state of the bundle at which each of flb's places stands. PAST: states that a newer one has taken the place of. NAMES: all that flb has
        # heard of.
        self.stands = {}
        self.past = set()
        self.names = set()
        self.leap = None
        self.moved = 0
        # LEAP: the state that flb found at a new place without having heard what brought it. MOVED: since when Metro says that flb's place is at a state that
        # is gone, and nobody knows of which file
        # BEAT: when flb's own thread began its last pass. NEEDED: the longest time that this app has needed to its first page. ASKED: when an app that was told
        # as hanging was looked at last
        self.beat, self.needed, self.asked = 0, 0, 0
        # MUTE: the app's own place at Metro is gone, too, and React Native does not take another one. WISH: flb wants a new place as soon as Metro is not at
        # work
        # DEAF: another debugger took the app's inspector, only Metro and the screen are left. BLIND: why flb cannot follow this app at all
        self.since, self.deaf, self.blind = 0, False, None

    # --- the app that runs

    def before(self):
        """Another app is about to be started: whatever listens to Metro now is not it."""
        self.close()
        self.known = inspector.App.known(self.port)
        self.deaf = False
        self.blind = None
        self.broken = False
        self.open = None
        self._anew()

    def started(self):
        """The app is up. Raises Gone when nobody there answers."""
        self.token = token = object()
        said = self.queue = queue.Queue()
        self.app = inspector.App(self.port, self.bundle_id, self.known, lambda what: said.put(('app', what, time.time())))
        self.app.hook()
        url = self.app.bundle()
        if not url:
            raise inspector.Gone('the app does not say where its JavaScript came from')
        self.entry = re.sub(r'^(https?)://[^/]+', 'http://127.0.0.1:%d' % self.port, url)
        self.hot = self._place()
        self.next = self.old = self.revision = None
        self.unhooked = 0
        self.stuck = False
        self.untold = None
        self.owed = []
        self.back = 0
        self.stands = {}
        self.past = set()
        self.names = set()
        self.leap = None
        self.moved = 0
        self.beat = time.monotonic()
        first = threading.Event()
        threading.Thread(target=self._hear_metro, args=(self.hot, said, first), daemon=True).start()
        if not first.wait(60):
            raise inspector.Gone('Metro did not take flb as a listener')
        self.registered = time.time()
        self.since = self.unseen = time.time()
        self.waiting, self.failed = [], None
        self.tell('on', since=round(self.since, 3))
        threading.Thread(target=self._work, args=(token, said), daemon=True).start()

    def close(self):
        self.token = None
        for one in (self.app, self.hot, self.next, self.old):
            if one:
                one.close()
        self.app = self.hot = self.next = self.old = None

    def _place(self):
        """A place among the listeners that Metro has for this app's bundle."""
        hot = inspector.Socket(self.port, '/hot')
        hot.send(dict(type='register-entrypoints', entryPoints=[self.entry]))
        return hot

    def _listen_anew(self):
        """Metro sends each change once, to the listeners that stand at the bundle's present state. A JavaScript that begins again has asked for the bundle, and
        that request can have moved it on: who stood at the state before hears nothing more. So flb takes a new place as soon as the new JavaScript runs, and
        the app comes to the same one."""
        self.registered = 0
        self.wish = bool(self.busy and time.time() - self.busy < 2)
        # Metro is at work on a change. Who comes now puts everybody back to the state before it, the app too (HmrServer, 0.87): _judge asks again
        if self.wish:
            return
        said, token = self.queue, self.token

        def go():
            try:
                hot = self._place()
            except inspector.Gone as error:
                said.put(('metro', dict(type='gone', why=str(error)), time.time(), None))
                return
            except Exception as error:
                said.put(('fell', error, time.time()))
                return
            if self.token is not token:
                hot.close()
                return
            before, self.next = self.next, hot
            if before:
                before.close()
            self._hear_metro(hot, said, threading.Event())

        threading.Thread(target=go, daemon=True).start()

    def tell(self, state, save=None, **more):
        self._tell(dict(state=state, id=(save.number if save else self.number), **more))

    def saved(self, files, at):
        """flb's own look at the files. False when nobody follows the app any more: this save has to go the slow way."""
        self.queue.put(('saved', {str(f): self._stamp(f) for f in files}, min(at, time.time())))
        if self.token and time.monotonic() - self.beat > inspector.STILL_S:
            self._off('flb itself has stood still for %d s while it followed the app' % (time.monotonic() - self.beat), next='nothing: flb starts the app again with what is saved')
        return self.token is not None

    @staticmethod
    def _stamp(file):
        try:
            return os.stat(file).st_mtime_ns
        except OSError:
            return None

    def _hear_metro(self, hot, said, first):
        try:
            while True:
                what = hot.receive() or {}
                said.put(('metro', what, time.time(), hot))
                if what.get('type') in ('bundle-registered', 'error'):
                    first.set()
        except inspector.Gone as error:
            first.set()
            said.put(('metro', dict(type='gone', why=str(error)), time.time(), hot))
        except Exception as error:
            first.set()
            said.put(('fell', error, time.time()))

    # --- the thread

    def _work(self, token, said):
        """One pass for each thing that is heard. A thread that ends without a word leaves a flb that looks as if it followed the app: so whatever goes wrong
        here, also what nobody has thought of, is said, and the next save goes the slow way."""
        while self.token is token:
            self.beat = time.monotonic()
            try:
                who, what, when, *hot = said.get(timeout=self.poll)
            except queue.Empty:
                who = None
            try:
                if who == 'fell':
                    raise what
                if who == 'saved':
                    self._saved(what, when)
                elif who == 'metro':
                    self._metro(what, when, *hot)
                elif who == 'app':
                    self._app(what, when)
                if self.token is token:
                    self._judge()
            except Exception as error:
                if self.token is not token:
                    return  # closed from outside in the middle of a question: there is no app any more
                if isinstance(error, inspector.Gone):
                    self._off(str(error))
                else:
                    self._off(inspector.fell(error), next='save once more, and flb starts the app again with what is saved')

    def _off(self, why, **more):
        """Nobody follows the app from here on. flb sees that by the token, and the next save starts the app again."""
        said, files = self.queue, set(self.open.files if self.open else ())
        self.close()
        self.open = None
        while True:
            try:
                who, what, *_ = said.get_nowait()
            except queue.Empty:
                break
            if who == 'saved':
                files |= set(what)
        try:
            self.tell('off', reason=why, **(dict(files=sorted(files)) if files else {}), **more)
        except Exception:
            pass  # not even that can be said (the terminal is gone): the token says it

    def _begin(self, files, at):
        """A save: the one that is on its way takes in what comes before it is over."""
        self.waiting = [w for w in self.waiting if not set(w[0]) <= set(files)]
        if self.open:
            save = self.open
            more = [f for f in files if f not in save.files]
            save.files.update(files)
            save.at = max(save.at, at)
        else:
            self.number += 1
            self.hung = None
            save = self.open = Save(self.number, files, at)
            save.restarted = self.untold
            self.untold = None
            save.codes = self.owed
            self.owed = []
            more = files
            save.away = bool(save.codes)
        if more:
            self.tell('working', save, files=sorted(save.files))
        return save

    def _saved(self, files, at):
        # Metro can be faster than flb's own look at the files
        new = {f: s for f, s in files.items() if s is None or self.last.get(f) != s}
        if new and at <= self.since - 0.02:  # saved while the app was on its way: it has started with it, and no update will come
            self.last.update(new)
            self.waiting.append((new, at))
            return
        if new:
            save = self._begin(new, at)
            save.noticed = time.time()
            # Metro was faster than flb's own look, and found nothing new in it
            if not save.keys and self.nothing[0] and at <= self.nothing[0] + 0.02:
                save.empty = self.nothing[1]

    def _first(self, now):
        """The app was started. That is no page yet: it may have run into an error before anybody listened."""
        if self.deaf:
            self.unseen, self.waiting = None, []
            return
        if not self.unseen and self.failed:  # flb's own look at the files comes after the app has run into it
            waiting, self.waiting = self.waiting, []
            for new, at in waiting:
                self.number += 1
                self.tell('error', Save(self.number, new, at), errors=self.failed, when='run', seconds=round(now - at, 2))
        elif not self.unseen or self.app.up():
            # Saved in the app's last second of starting: its own update may be on its way
            if any(now - at < 1 for _, at in self.waiting):
                return
            if self.unseen:
                self.needed = max(self.needed, self.app.runs_for())
            self.unseen = None
            self.printed = []
            waiting = self.waiting
            self.waiting = []
            for new, at in waiting:
                self.number += 1
                self.tell(
                    'shown',
                    Save(self.number, new, at),
                    changed=[os.path.basename(f) for f in new],
                    files=sorted(new),
                    seconds=round(self.since - at, 2),
                    anew=[],
                    again=[],
                    on_page=None,
                    components=[],
                    new_picture=True,
                    restarted='the app was started after this save',
                )
        elif self.printed and now - self.unseen > 1:
            self._no_page(self._printed())
        elif now - self.unseen > 15:
            self._no_page([dict(file=None, line=None, column=None, message=self.NO_PAGE)])

    NO_PAGE = 'the app runs and has put no page on the screen'

    def _no_page(self, errors):
        self.unseen = None
        self.broken = True
        self.told = errors[-1]
        self.failed = errors[-5:]
        self.tell('error', errors=self.failed, when='run')

    def _printed(self):
        """The errors that the app printed before the hook was in it, each once, with their places."""
        found = []
        for stack in self.printed:
            text = re.split(r'\n\s+at ', stack, maxsplit=1)[0].split('\n\nThis error is located at')[0].strip()
            error = inspector.with_place(text, *inspector.place(self.port, self.folders, stack))
            if text and error not in found:
                found.append(error)
        self.printed = []
        return found or [dict(file=None, line=None, column=None, message=self.NO_PAGE)]

    def _anew(self):
        """Another JavaScript runs: what went out to it and what came back is counted from here on."""
        self.sent = {}
        self.ran = {}
        self.refreshes = []
        self.draws = []
        self.throws = []
        self.told = None
        self.printed = []
        self.gap = False
        self.moved = 0
        self.hung = None
        self.mute = False
        self.wish = False

    # --- when is a save over?

    def _again(self, save, why, when):
        """The JavaScript begins again. The app asks Metro for its bundle after this moment, so what came until now is in that; what comes from now on is kept
        in save.codes until the app is asked whether it has run it."""
        # SURE: what was saved before this is in the bundle that the app asks for now: Metro has seen it, or has given it away already
        save.full = (why, when)
        save.back = None
        save.up = None
        save.codes = []
        save.keys = {}
        save.brought = 0
        save.away = False
        self.sure = max(self.sure, when - 0.2, self.taken - 0.05, 0 if self.busy else self.start - 0.01)

    def _opened(self, now):
        if not self.open:
            self.number += 1
            self.open = Save(self.number, {}, now)
            self.open.restarted, self.untold = self.untold, None
        return self.open

    def _out_of_step(self, now, why='Metro had given a change to another request, and the app would not have heard of it'):
        """Metro gives each change to whoever asks first. That can be a request for the bundle or for the place of an error, which the app's own error page asks
        for: then neither the app nor flb hears of a save, and the app takes no update any more. So it asks for the whole bundle once more."""
        self._opened(now)
        self.open.lost = self.open.lost or self.gap
        for f in self.open.files:
            if self.last.get(f) == self._stamp(f) and self.gap and not self.open.keys:
                self.last.pop(f, None)
                self.open.taken.add(f)
        self._again(self.open, why, now)
        self.app.call('Page.reload')

    def _hooks(self, now):
        """The hook goes into the JavaScript that began, as soon as React is there, and flb goes to where Metro has the app from now on."""
        # What is asked between two JavaScripts is never answered
        try:
            self.app.call('Runtime.addBinding', 0.5, name='__flb')
            there = self.app.try_hook(1)
        except inspector.Gone:
            if self.app.gone:
                raise
            there = False
            # The text that it begins with never comes to an end. The hook is tried on all the same
            if self.open and now - self.unhooked > self._long():
                self._silent(self.open, now - self.unhooked)
        if there:
            self.unhooked, self.stuck, self.back = 0, False, time.time()
            self._listen_anew()
            if self.open:
                self.open.full, self.open.back = self.open.full or (self.open.restarted or 'the app was reloaded', self.back), self.back
        elif self.stuck:  # its bundle did not compile, and it stands there without any JavaScript until it is told to ask again
            if not self.bad:
                self.stuck = False
                self._again(self._opened(now), 'a file did not compile when it began', now)
                self.unhooked, self.patience = now, self.ASK_AGAIN_S
                self.app.call('Page.reload')
        elif now - self.unhooked > max(60, 2 * self._long()):
            raise inspector.Gone(self.app.NO_REACT % (now - self.unhooked))
        # React Native asks once, and shows "Could not connect to development server" for good when that fails
        elif now - self.unhooked > self.patience and not self.app.begins(now - self.unhooked > max(5 * self.ASK_AGAIN_S, self._long())):
            self.patience = 2 * self.patience + self.ASK_AGAIN_S
            try:
                self.app.call('Page.reload')
            except inspector.Gone:
                if self.app.gone:
                    raise  # else it hangs so that not even this is answered, and it is asked again
        return there

    def _bring(self, save):
        """Metro sent something while nobody knew whether the app was among its listeners. The app runs now what of that it has not run, and says so in the same
        words as for every update."""
        try:
            ran = self.app.bring(save.codes, 5)
        except inspector.Gone:
            if self.app.gone:
                raise
            return False  # busy. It is asked again, and what it has run by then it does not run twice
        self.sent.update(ran)
        save.keys = {key: max(ran.get(key, 0), 1) for key in {number: key for number, key, _, _ in save.codes}.values()}
        save.brought = len(save.codes)
        save.sent = time.time()
        save.began = save.began or time.time()
        return True

    def _long(self):
        """After which time an app that begins and answers nothing hangs. While it runs through its bundle it can answer nothing, so one that needs long looks
        the same: known is how long this app has needed before."""
        return max(self.HANGS_S, 2 * self.needed)

    def _silent(self, save, begins=0):
        """The app answers nothing: it hangs, or it is not in front. What it has not been handed goes with the next save. BEGINS: for how many seconds it has
        been beginning, and then flb goes on looking whether it comes after all."""
        self._over(save)
        self.untold, self.owed = save.full[0] if save.full else save.restarted, save.codes
        self.hung = save if begins else None
        self.tell(
            'refused',
            save,
            reason='the app has not answered %s. It hangs, or it is not in front%s'
            % (
                (
                    'for %d s since its JavaScript began again' % begins + (', and it has needed %.0f s at most before' % max(self.needed, 1) if self.needed else ''),
                    '. flb says so when its page comes after all',
                )
                if begins
                else ('within 10 s', '')
            ),
            next='frostline rn reload',
        )

    def _came(self):
        """The app that was told as hanging has only needed long: what it began with gets the right word, too."""
        late, self.hung = self.hung, None
        save = self._begin(late.files, late.at)
        save.names = late.names + [n for n in save.names if n not in late.names]
        save.full, save.back = (save.restarted or 'the app was reloaded', self.back), self.back

    def _sent(self, save, now):
        """Whether Metro has said what it has for SAVE. One that took over what the save before still owes can be here before that, when flb has seen the file
        first. What is owed can be the very text that hangs: it waits for the newer one, or until Metro has nothing to say."""
        if not save.sent and (now - save.empty > 0.4 if save.empty else not self.busy and now - max(save.noticed or save.at, self.rested) > self.SILENT_S):
            save.sent = save.began = now
        return save.sent is not None

    def _follow(self, save, now):
        """The page of the new JavaScript is there, and what came since that began is followed like any other update."""
        save.restarted = save.full[0]
        save.full = None
        save.back = None
        save.away = False
        save.sent = now

    def _runs(self, save):
        """The numbers of SAVE's first and last piece of code among those that the app has run, or None while one is missing."""
        ran = [(self.ran.get(key) or [])[n - 1:n] for key, n in save.keys.items()]
        return (min(r[0][0] for r in ran), max(r[0][0] for r in ran), max(r[0][1] for r in ran)) if ran and all(ran) else None

    def _newer(self, save):
        """The files of SAVE that were saved again since Metro began its update."""
        return [f for f in save.files if (self._stamp(f) or 0) / 1e9 > (save.began or time.time()) - 0.02 and self._stamp(f) != self.last.get(f)]

    def _judge(self):
        now = time.time()
        if self.old and now - self.registered > 0.5:
            self.old.close()
            self.old = None
        if self.unhooked and not self._hooks(now):
            return
        save = self.open
        # A place that was put back hears nothing more
        if self.wish or self.registered and not self.next and self.stands.get(self.hot) in self.past:
            self._listen_anew()
        # Nobody has done anything in it yet. Later its state counts for more: flb hands it each save
        if self.mute and not self.deaf and now - self.back < 3:
            self.mute = False
            self._out_of_step(now, 'Metro had lost the app from its listeners as it began')
            return
        if self.moved and (save or now - self.moved > 0.5):  # flb's own look says which file it was, a moment later
            self.moved = 0
            if save and save.full:
                pass  # it begins again already
            # A file that is no part of the app is no change that the app has missed
            elif save and save.files and not save.keys and not save.codes and not self._used(save):
                save.empty = save.empty or now
            else:
                self._out_of_step(now)
                return
        if (self.unseen or self.waiting) and not save and not self.hung:
            self._first(now)
        if not save and self.hung and now - self.asked > 3 and self.queue.empty():
            self.asked = now
            if self.app.up():
                self._came()
                return
        if not save:
            for one in [t for t in self.throws if now - t[0] > 0.4]:  # nobody saved: the app ran into it by itself, or by a tap
                self.throws.remove(one)
                if self.unseen:
                    self._no_page([one[2]])
                elif one[2] != self.told:
                    self.told = one[2]
                    self.tell('error', errors=[one[2]], when='run')
            return
        if save.full:
            if save.back:
                self._whole(save)
            elif now - save.full[1] > 30:
                raise inspector.Gone('the app wanted to begin again and has not come back')
            return
        if save.away:
            if not self._sent(save, now):
                return
            # an app that is broken from its start puts up no page before it has the mend
            if now - save.sent > 0.1 and (not self.unseen or now - self.unseen > 1 or self.app.up()) and self._bring(save):
                save.away = False
            elif now - save.sent > 10:
                self._silent(save)
            return
        if not save.keys:
            # A part of the app that was loaded later: its updates go to the app alone. (The app's word can also overtake Metro's on the way to flb)
            late = [(key, all) for key, all in self.ran.items() if len(all) > self.sent.get(key, 0) and all[-1][1] >= save.at and now - all[-1][1] > 0.3]
            if late:
                for key, all in late:
                    self.sent[key] = save.keys[key] = len(all)
                    save.names += [n for n in [all[-1][2]] if n and n not in save.names]
                save.began = save.sent = late[-1][1][-1][1]
            elif save.empty and now - save.empty > 0.4 or not save.empty and not self.busy and now - max(save.noticed or save.at, self.rested) > self.SILENT_S:
                # Metro says at that place whether its bundle is still the one that flb knows
                if not save.checked and not self.deaf:
                    save.checked = now
                    self._listen_anew()
                    return
                if not self.deaf and not self.registered and now - save.checked < 10:
                    return
                if self.gap and not self.deaf and self._used(save):
                    self._out_of_step(now)
                    return
                self._over(save)
                self.tell('same', save, files=sorted(save.files))
            return
        newer = self._newer(save)
        known = [f for f in newer if f in self.bundled]
        # It was saved again while Metro read it: the next update has it
        if newer and (now - save.sent < (10 if known else 2) or self.busy and now - self.busy < 60):
            return
        if known:
            self._over(save)
            self.tell('refused', save, reason='%s was saved again, and Metro has not sent the newer text within 10 s' % ', '.join(map(os.path.basename, known)), next='save it once more')
            return
        if self.deaf:
            if now - save.sent > 0.15:
                self._see(save, save.sent + 0.15, None)
            return
        runs = self._runs(save)
        if not runs:
            if not save.brought and now - save.sent > 1:  # it stood at another place among Metro's listeners, or at none
                save.brought = len(save.codes)
                try:
                    self.app.bring(save.codes, 5)
                except inspector.Gone:
                    if self.app.gone:
                        raise
            if now - save.sent > 10:
                self._over(save)
                self.tell('refused', save, reason='the app has not run it within 10 s. Is it in front?', next='frostline rn reload')
            return
        first, last, when = runs
        self.throws = [t for t in self.throws if t[1] >= first]
        drawn = next((d for d in self.draws if d[0] >= last), None)
        if self.throws:
            if not drawn and now - self.throws[0][0] < 0.4 and not any(inspector.OTHER_HOOKS.search(t[2]['message']) for t in self.throws):
                return
            errors, self.throws = [t[2] for t in self.throws], []
            if any(inspector.OTHER_HOOKS.search(e['message']) for e in errors):
                # not a mistake of the person: React ran the new text with the state of the old one. The same text from the beginning is right, or fails for a
                # reason of its own
                self._again(save, 'a component has other hooks now, and React could not go on with its state', now)
                self.broken = False
                self.app.call('Page.reload')
                return
            self._fails(save, errors)
        elif drawn and drawn[3]:
            if now - drawn[1] > 0.4:
                self._fails(save, [dict(file=None, line=None, column=None, message=self.NO_PAGE + ' since this save: React took it down, and nobody said why')])
        elif drawn:
            self._see(save, max(drawn[1], save.up or 0), [dict(mounted=True)] * bool(save.restarted) + [r for d in self.draws if save.began - 0.02 <= d[1] <= drawn[1] or d is drawn for r in d[2]])
        # It came before these files had run for the first time: the page began with the new text, and nothing is refreshed
        elif save.restarted and now - when > 0.15 and not any(r[0] >= last for r in self.refreshes) and self.app.begun([self.ran[key][n - 1][2] for key, n in save.keys.items()]):
            self._see(save, max(when, save.up or 0), [dict(mounted=True)])
        elif now - when > 0.5 and not any(r[0] >= last for r in self.refreshes):
            self._over(save)
            self.tell('later', save, changed=save.names, seconds=round(now - save.at, 2), **(dict(restarted=save.restarted) if save.restarted else {}))
        elif now - when > 10:
            self._over(save)
            self.tell('refused', save, reason='the app has not drawn it within 10 s. Is it in front?', next='frostline rn reload')

    def _fails(self, save, errors):
        self._over(save)
        self.untold = save.full[0] if save.full else save.restarted
        self.broken = True
        self.told = errors[-1]
        self.unseen = None
        self.failed = errors
        self.tell('error', save, errors=errors[:5], when='run', seconds=round(time.time() - save.at, 2))

    def _see(self, save, since, roots):
        """React has drawn. The screen has to have shown a new picture since; one that shows nothing new within half a second had nothing to change."""
        at = self.look()
        now = time.time()
        if at is not None and at < since - 0.05 and now - since < 0.5:
            return
        again = list(dict.fromkeys(n for r in roots or [] for n in r.get('again') or []))
        # The error page still slides away, or a component that was put there anew comes in; a page that moves by itself is never still
        if (self.broken or again or save.restarted) and at is not None and now - at < 0.12 and now - since < 1.3:
            return
        if self.broken and roots is not None:
            # the page was in an error. React has tried it again, and a page can run into the same error a moment after it was put there (Expo's router mounts
            # it in a second step), without a word when the error has no stack
            if now - since < 0.5:
                return
            if self.app.down():
                return self._fails(save, self.failed or [dict(file=None, line=None, column=None, message=self.NO_PAGE)])
        # Saved again while flb looked at the screen: the picture is of the text before
        if any(f in self.bundled for f in self._newer(save)):
            return
        self.broken = False
        self.told = None
        self.unseen = None
        self.failed = None
        self._over(save)
        mounted = [r.get('mounted') for r in roots or []]
        self.tell(
            'sent' if roots is None else 'shown',
            save,
            changed=save.names,
            files=sorted(save.files),
            seconds=round(now - save.at, 2),
            again=again,
            anew=None if roots is None else list(dict.fromkeys(n for r in roots for n in r.get('anew') or [])),
            on_page=None if roots is None else any(m is not False for m in mounted),
            **(dict(restarted=save.restarted) if save.restarted else {}),
            components=list(dict.fromkeys(n for r in roots or [] for n in r.get('updated') or [] if n)),
            new_picture=None if at is None else at >= since - 0.05,
            ms=dict(metro=round(1000 * (save.sent - save.at)), app=max(round(1000 * (since - save.sent)), 0), screen=round(1000 * (now - since))),
        )

    def _whole(self, save):
        """The JavaScript began again: over when the app has its page, and the screen has shown it and stands still."""
        now = time.time()
        # At once: a file that has not run yet runs with the newer text for the first time
        if len(save.codes) != save.brought and self._sent(save, now) and now - save.sent > 0.03:
            self._bring(save)
        if self.throws and not save.codes:
            if now - self.throws[0][0] > 0.4:
                errors, self.throws = [t[2] for t in self.throws], []
                self._fails(save, errors)
            return
        if not save.up:
            if self.app.up():
                save.up = now
                self.needed = max(self.needed, min(now - save.full[1], inspector.STILL_S))
            # The text that it began with has a mistake, and the newer one may be the mend
            elif save.codes and now - save.back > 1:
                pass
            elif self.printed and now - save.back > 1:
                return self._fails(save, self._printed())
            elif now - save.back < self._long():
                return
            elif not self.app.speaks():
                return self._silent(save, now - save.back)
            else:
                return self._fails(save, [dict(file=None, line=None, column=None, message=self.NO_PAGE)])
        if save.codes:  # the bundle that the app began with was made before these: they are no part of it
            if len(save.codes) == save.brought:
                self._follow(save, now)
            elif now - max(save.sent or 0, save.back) > 10:
                self._silent(save)
            return
        at = self.look()
        now = time.time()
        # the phone can show the page before anybody here has seen that React has it. Then no picture comes after that, and the one that came since the restart
        # is the page's
        drawn = at is None or at >= save.up or at >= save.full[1] and now - save.up > 0.5
        # A page that moves by itself is never still
        if at is not None and (not drawn and now - save.up < 5 or now - at < 0.25 and now - save.up < 2):
            return
        # what was saved since the bundle was asked for, and Metro has said nothing of: it is on the phone when the bundle went on without flb, for then the
        # app's own request took it
        if self.busy and now - self.busy < 60 or not self.registered and now - save.back < 30:
            return
        unread = {f: s / 1e9 for f in save.files for s in [self._stamp(f)] if s and s != self.last.get(f) and s / 1e9 <= now + 1}
        if unread:
            # the app can come to its place at Metro first, and take there what flb never hears of. It says itself which file that was
            took = {f: (key, all) for f in unread for key, all in self.ran.items() if all[-1][2] and all[-1][1] > unread[f] and self._file(all[-1][2]) == f}
            if len(took) == len(unread) and self.registered and now - max(unread.values()) > 0.3:
                self.last.update({f: self._stamp(f) for f in took})
                save.names += [all[-1][2] for _, all in took.values() if all[-1][2] not in save.names]
                save.keys = {key: len(all) for key, all in took.values()}
                self.sent.update(save.keys)
                save.began, save.brought, self.gap = now, 1, False
                return self._follow(save, now)
            late = max(unread.values())
            looked = self.start > late + 0.01 and now - max(self.rested, self.registered) > 0.2
            if now - late < (0.4 if looked else 1):
                return  # Metro's word may be on its way
            inside = [f for f, s in unread.items() if s < self.sure]
            unread = {f: s for f, s in unread.items() if f not in inside}
            save.names += [
                os.path.relpath(f, self.folders[0]) for f in inside if (f in self.bundled or self.gap or save.lost or f in save.taken) and os.path.basename(f) not in map(os.path.basename, save.names)
            ]
            # Nobody can say which text of it runs: another request took it, before the app's own one or after it
            if unread and (self.gap or not looked and any(f in self.bundled for f in unread)):
                if save.tries == 3:
                    self._over(save)
                    self.tell(
                        'refused',
                        save,
                        reason='%s was saved while the JavaScript began again, and flb cannot tell whether the app has it' % ', '.join(map(os.path.basename, unread)),
                        next='save it once more',
                    )
                    return
                save.tries += 1
                save.taken |= set(unread)
                self._again(save, save.full[0], now)
                self.app.call('Page.reload')
                return
            # The app's own request took it. Left standing, it would restart the app at the next save that brings nothing new
            if inside and not unread:
                self.gap = False
            for f in unread:
                del save.files[f]
        self._over(save)
        self.broken = False
        self.told = None
        self.printed = []
        self.unseen = None
        self.failed = None
        self.tell(
            'shown', save, changed=save.names, files=sorted(save.files), seconds=round(now - save.at, 2), anew=[], again=[], on_page=True, components=[], new_picture=True, restarted=save.full[0]
        )
        # It has a word of its own
        if unread:
            rest = self._begin({f: self._stamp(f) for f in unread}, late)
            rest.noticed = now
            rest.empty = now if looked else None

    def _used(self, save):
        """Whether the app has one of SAVE's files, as far as anybody knows. Metro names a file by its real place below the project's or the workspace's root,
        and a picture without the `@2x`."""
        if any(f in self.bundled for f in save.files):
            return True
        roots = {r for d in self.folders for r in (str(d), os.path.realpath(d))}
        return self.app.has(sorted({re.sub(r'@[\d.]+x(?=\.\w+$)', '', os.path.relpath(p, r)) for f in save.files for p in (f, os.path.realpath(f)) for r in roots}))

    def _over(self, save):
        if self.open is save:
            self.open = None
