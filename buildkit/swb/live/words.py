"""What `flb dev` says to a person about a save, from the records of edits.py (Swift) and refresh.py (JavaScript). None: nothing to say."""
import os
import re


def plain(text):
    """TEXT without what a terminal would take for an order: a file's name or a compiler's words can hold anything."""
    return re.sub(r'[\x00-\x08\x0b-\x1f\x7f-\x9f]', '?', str(text))


def names(files, most=3):
    return ', '.join(os.path.basename(one) for one in files[:most]) + (' and %d more' % (len(files) - most) if len(files) > most else '')


def place(error):
    return ''.join('%s:' % error[key] for key in ('file', 'line', 'column') if error.get(key)) + ' ' if error.get('file') else ''


def waits(waiting):
    """What stands in the app and has not run. What only a person sets off (`acts`) takes nothing from the picture."""
    at, acts = lambda one: '%s:%s' % (os.path.basename(one['file']), one['line']), {}
    missing = ['not in the picture yet: %s %s: it runs when %s' % (at(one), one['text'], one['when']) for one in waiting if not one.get('acts')]
    for one in waiting:
        if one.get('acts'):
            acts.setdefault(one['when'], []).append(at(one))
    new = []
    for when, places in acts.items():
        said = 'something new happens when ' + when
        if when == 'the button is pressed':
            said = 'one button does something new when you press it' if len(places) == 1 else '%d buttons do something new when you press them' % len(places)
        new.append('%s (%s)' % (said, ', '.join(places)))
    if missing:
        return ''.join('\n  ' + line for line in missing + new)
    return '. ' + '; '.join(['What you see is right', *new])


def javascript(what, following=True):
    """FOLLOWING false: flb cannot hear this app at all, and that is what WHAT says."""
    state, after = what['state'], ' after %.1f s: ' % what['seconds'] if 'seconds' in what else ': '
    changed, lost = names(what.get('changed') or []), 'The JavaScript began again and THE APP LOST ITS STATE: %s'
    if state == 'on':
        return 'JavaScript goes to the running app: a save of it needs no build'
    if state == 'same':
        return 'this save brings nothing new to the app: %s (the same content as before, or a file that the app does not use)' % names(what['files'])
    if state == 'later':
        return 'in the app%s%s. It runs when its page is opened for the first time%s' % (after, changed, '. ' + lost % what['restarted'] if what.get('restarted') else '')
    if state == 'sent':
        return 'Metro sent it%s%s. Another debugger has the app, so flb cannot see whether the app shows it, shows an error or lost its state' % (after, changed)
    if state == 'refused':
        return 'the app did not take the save: %(reason)s. Next: %(next)s' % what
    if state == 'shown':
        text = 'on the phone%s%s. ' % (after, changed or 'the page')
        if 'started after' in (what.get('restarted') or ''):
            return text + 'The app has started with it'
        if what.get('restarted'):
            return text + lost % what['restarted']
        text += 'Nothing on this page uses it. ' if what['on_page'] is False else 'The screen shows the same picture as before. ' if what['new_picture'] is False else ''
        text += 'flb could not look at the screen. ' if what['new_picture'] is None else ''
        if what.get('again'):
            return text + 'React put %s on the page anew, because its hooks changed: what is inside has lost its state, the rest kept it' % ', '.join(what['again'])
        return text + ('State that began again: %s' % ', '.join(what['anew']) if what['anew'] else 'The app kept its state')
    if state == 'error':
        text = {'start': 'the JavaScript does not compile. The app starts when this is mended', 'compile': "does not compile. The phone shows React Native's own error page until it is mended", 'run': 'THE APP RAN INTO AN ERROR'}[what['when']]
        return text + (' (%.1f s after the save)' % what['seconds'] if 'seconds' in what else '') + ''.join('\n  %serror: %s' % (place(error), error['message']) for error in what['errors'])
    if state == 'off' and not following:
        return 'flb cannot follow this app: %s. Metro brings a save of JavaScript to the phone all the same, but flb cannot say when it is there' % what['reason']
    if state == 'off' and what.get('next'):
        return '%s%s. Next: %s' % (what['reason'], ', so nobody can say whether %s is on the phone' % names(what['files']) if what.get('files') else '', what['next'])
    if state == 'off':
        return 'no JavaScript goes to the app: %s. The next save starts it again' % what['reason']
    return None


def swift(what):
    state, but = what['state'], ''.join(' (%s)' % one for one in what.get('but') or [])
    if state in ('shown', 'waiting'):
        text = 'on the phone after %.1f s: %s' % (what['seconds'], ', '.join(what['changed']) or 'nothing that runs differs from the last build') if 'changed' in what else 'more of it has run'
        if what.get('anew'):
            text += ' (%s with the first value again)' % ', '.join(what['anew'])
        if what.get('inside'):
            text += '; the views inside %s begin again, with their own first values' % ' and '.join(what['inside'])
        return text + waits(what.get('waiting') or [])
    if state == 'error':
        return 'does not compile' + ''.join('\n  %serror: %s' % (place(error), error['message']) for error in what['errors'])
    if state == 'differs':
        return 'THE LIVE PICTURE WAS WRONG: the finished app shows something else: %s%s' % ('; '.join(what['what']), but)
    text = {'on': 'live edits are on (%(modules)s of %(of)s modules): a saved Swift file goes into the running app', 'off': 'no live edits: %(reason)s. The next save is built',
            'same': 'nothing of this save is in the app', 'refused': 'not without a build: %(reason)s. The build shows it',
            'confirmed': 'the finished app has taken the place of the live one, and shows the same', 'replaced': 'the finished app has taken the place of the live one; not compared: %(why)s'}.get(state)
    return text and text % what + but
