"""The part of refresh.py that hears: what Metro and the app say, and which save it is about."""
import json
import os
import re
import time
from pathlib import Path

from live import inspector


class Save:
    # LOST: it was started again because a change went to somebody else. CODES: what Metro sent for it, [[number, key, code, url]]; for a save with FULL, a
    # restart, only what came since that was asked for. TAKEN: its files whose new text went to another request. BROUGHT: how many of CODES the app was handed
    def __init__(self, number, files, at):
        self.number = number
        self.files = dict(files)
        self.at = at
        self.keys = {}
        self.names = []
        self.began = None
        self.sent = None
        self.full = None
        self.noticed = None
        self.empty = None
        self.up = None
        self.codes = []
        self.back = None
        self.restarted = None
        self.brought = 0
        self.away = False
        self.tries = 0
        self.checked = None
        self.taken = set()
        self.lost = False


class Heard:
    ASK_AGAIN_S = 6                                             # an app that begins again and has no JavaScript after this time asks Metro once more, then after twice that time, and so on
    HANGS_S = 20                                                # a JavaScript that has begun and neither answers nor puts up a page hangs after this time, or after twice what this app needed before
    SILENT_S = 5                                                # Metro says nothing of a file that the app does not use

    @staticmethod
    def _key(code):
        """What the hook calls a piece of code: its length and an FNV sum over it."""
        units = code.encode('utf-16-le', 'surrogatepass')
        units = memoryview(units).cast('H')
        h = 2166136261
        for u in units:
            h = (h ^ u) * 16777619 & 0xFFFFFFFF
        return '%d:%x' % (len(units), h)

    def _metro(self, what, when, hot=None):
        kind, body, save = what.get('type'), what.get('body') or {}, self.open
        first, modules = body.get('isInitialUpdate'), [m for part in ('added', 'modified') for m in body.get(part) or []] if kind == 'update' else []
        known = False
        if kind == 'update' and body.get('revisionId'):
            stood, name = self.stands.get(hot), body['revisionId']
            known = name in self.names
            self.names.add(name)
            self.stands[hot] = name
            if modules and stood not in (None, name):
                self.past.add(stood)
            # Somebody came while Metro was at work, mostly the app itself 0.4 s after it began, and all who stand there are put back
            if first and not modules and name in self.past:
                self.mute = True
            # A new place can be heard before the word to the former one: that one tells what brought the bundle there
            if modules and name == self.leap:
                self.gap, self.leap = False, None
        # The place that flb is about to take, or the one that it had: only what is new in the bundle counts there
        if hot is not None and hot is not self.hot:
            if kind == 'bundle-registered' and hot is self.next:
                self.old = self.hot
                self.hot = hot
                self.next = None
                self.registered = when
                self.stands = {place: self.stands.get(place) for place in (self.old, hot)}
                return
            if kind == 'error' and hot is self.next and body.get('type') == 'GraphNotFoundError' or kind == 'gone' and hot is self.next:
                raise inspector.Gone('Metro has begun anew')
            if kind == 'update-start' and hot is self.next and first:
                self.first_start = when
            # A mistake that stands in the bundle now. The former place can have told it already
            if kind == 'error' and hot is self.next:
                errors = inspector.compile_errors(body, self._file)
                if errors[0]['message'] != self.told:
                    self._uncompiled(errors, when)
            if kind != 'update':
                return
        if kind == 'gone':
            raise inspector.Gone('Metro has closed the connection')
        if kind == 'update' and hot in (None, self.hot, self.next):
            before, self.revision = self.revision, body.get('revisionId')
            if hot is not None and hot is self.next and not modules and before and self.revision != before and not known:
                self.leap = None if self.gap else self.revision
                self.gap = True
        if modules and body.get('revisionId'):  # flb stands in two places for a moment, and Metro tells it twice
            if body['revisionId'] in self.heard:
                return
            self.heard.add(body['revisionId'])
        if first and not modules:
            if kind == 'update-start':
                self.first_start = when
            return
        if kind == 'update-start':
            self.start = self.busy = when
            return
        if kind == 'error' and body.get('type') == 'RevisionNotFoundError' and (self.app and not self.deaf):
            self.busy = 0
            self.rested = when
            self.gap = True
            self.leap = None
            self.taken = when
            if self.next:
                return
            if not (save and save.full or self.unhooked):
                self.moved = when
            # This place hears nothing more, also not of a mistake that keeps the new JavaScript from beginning
            self._listen_anew()
            return
        if not first:
            self.busy, self.rested = 0, when
        if kind == 'error':
            if body.get('type') in ('GraphNotFoundError', 'RevisionNotFoundError'):
                raise inspector.Gone('Metro has begun anew')
            return self._uncompiled(inspector.compile_errors(body, self._file), when)
        if kind != 'update':
            return
        self.bad = False
        start = self.first_start if first else self.start
        files, codes, names = {}, [], []
        for m in modules:
            number, code = (m.get('module') or [None, ''])[:2]
            codes.append([number, self._key(code), code, m.get('sourceURL') or ''])
            name = self._name(code)
            file = name and self._file(name)
            names.append(name or str(number))
            if file:
                files[file] = self._stamp(file)
        self.last.update(self._read(files, start))
        self.bundled.update(files)
        if not modules:
            self.nothing = (start, when)
            # Metro looked at them again and found what it had. While the app begins again that can also mean that the app's own request took it
            if save and not save.full:
                self.last.update(self._read(save.files, start))
            if save and not save.keys and save.at <= start + 0.02:
                save.empty = when
            return
        save = self._begin(files, self._time(files, when))
        save.names += [n for n in names if n not in save.names]
        save.began, save.sent, save.empty = start, when, None
        save.codes += codes
        # Nobody knows whether the app stood among the listeners: it is asked, and gets what it has not run
        if first or save.full or save.away or self.unhooked or self.mute or when - self.back < 3:
            save.away = True
            return
        for _, key, _, _ in codes:
            self.sent[key] = save.keys[key] = self.sent.get(key, 0) + 1

    def _uncompiled(self, errors, when):
        self.bad = True
        # Told already, and nobody has saved since
        if not self.open and errors == self.failed and self.last == {**self.last, **{f: self._stamp(f) for f in (e['file'] for e in errors) if f}}:
            self.stuck = bool(self.unhooked)
            return
        files = {f: self._stamp(f) for f in (e['file'] for e in errors) if f}
        save = self.open or self._begin(files, self._time(files, when))
        self.last.update({f: self._stamp(f) for f in save.files})
        self.broken = True
        self.unseen = None
        self.waiting = []
        self.failed = errors
        self.untold = save.full[0] if save.full else save.restarted
        self.owed = save.codes if save.full or save.away else []
        self.stuck = bool(self.unhooked)
        self.open = None
        self.told = errors[0]['message']
        self.tell('error', save, errors=errors, when='compile', seconds=round(time.time() - save.at, 2))

    def _read(self, files, start):
        """The stamps of FILES that Metro had when it began this update, at START. One that was saved after that may be in it or not: another update follows,
        and only that one tells. (A stamp from the future says nothing.)"""
        now = {f: self._stamp(f) for f in files}
        return {f: s for f, s in now.items() if s is None or s / 1e9 <= start - 0.01 or s / 1e9 > time.time() + 1}

    def _time(self, files, when):
        return min(max([s / 1e9 for s in files.values() if s] or [when]), when)

    @staticmethod
    def _name(code):
        """The name that Metro gives a module of a development bundle, the last words of its `__d(...)`: a path below the server's root."""
        found = re.search(r',\s*("(?:[^"\\]|\\.)*")\s*(?:,\s*\{[^{}]*\}\s*)?\);?\s*(?://[^\n]*\s*)*$', code[-60000:])
        try:
            return json.loads(found[1]) if found else None
        except ValueError:
            return None

    def _file(self, name):
        return next((str(p) for p in (Path(os.path.normpath(os.path.join(str(root), name))) for root in self.folders) if p.is_file()), None)

    def _app(self, what, when):
        kind, save = what.get('k'), self.open
        if kind == 'fell':
            raise what['error']
        if kind == 'gone':
            if 'DEBUGGER' not in str(what.get('why')).upper():
                raise inspector.Gone('the app has ended (%s)' % what.get('why'))
            self.deaf = True
            return
        if kind == 'thrown':
            text, _, above = what['message'].partition('\n\nThis error is located at')
            text = text.strip()
            text = text if text.startswith(what['name']) else '%s: %s' % (what['name'], text)
            # no place for the ones that end in a restart: the question itself can take a save away from the app
            error = (
                dict(file=None, line=None, column=None, message=text)
                if inspector.OTHER_HOOKS.search(text)
                else inspector.with_place(text, *inspector.place(self.port, self.folders, what.get('stack'), what.get('components') or above))
            )
            if error not in [t[2] for t in self.throws]:
                self.throws.append((time.time(), what.get('evals') or 0, error))
        elif kind == 'uncompiled':  # of a part of the app that was loaded later: Metro tells only the app about it
            errors = inspector.compile_errors(dict(message=what.get('message')), self._file)
            if errors[0]['message'] != self.told and self.open:
                self._uncompiled(errors, when)
        elif kind == 'full':
            if save:
                self._again(save, what.get('reason') or 'Fast Refresh could not take it', when)
            else:
                self.why = (what.get('reason'), when)
        elif kind == 'printed':
            self.printed = self.printed[-20:] + [what['stack']]
        elif kind == 'cleared':
            if when < self.back:
                self.app.hooked = True
                return
            # The second word about a restart that is followed already: what was kept since the first one stays
            if self.unhooked and when - self.unhooked < 0.5 or self.app.has_hook():
                return
            save = self._opened(when)
            self._again(save, save.full[0] if save.full else self.why[0] if self.why and when - self.why[1] < 10 else 'the app was reloaded', when)
            self._anew()
            self.unhooked, self.owed, self.stuck, self.patience = when, [], self.bad, self.patience if self.unhooked else self.ASK_AGAIN_S
        elif kind == 'took':
            for key, evals, name in what.get('all') or []:
                self.ran.setdefault(key, []).append((evals, when, name))
        elif kind == 'refreshed':
            self.refreshes = self.refreshes[-20:] + [(what.get('evals') or 0, when)]
        elif kind == 'drawn':
            self.draws = self.draws[-20:] + [(what.get('evals') or 0, when, what.get('roots') or [], what.get('empty'))]
