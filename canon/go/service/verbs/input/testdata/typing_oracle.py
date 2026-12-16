"""The Python typed-field check's own answers (flow's inputText still runs it), for the Go differential test (oracle_test.go)."""

import json
import os
import sys
import tempfile
from pathlib import Path

TOOLS = Path(sys.argv[1]).resolve()
sys.path.insert(0, str(TOOLS))
os.environ['FROSTLINE_HOME'] = str(TOOLS.parents[1])
os.environ['FROSTLINE_STATE'] = tempfile.mkdtemp(prefix='fl-typing-oracle-')
sys.argv = ['frostline']
sys.dont_write_bytecode = True
import frostline_core as core  # noqa: E402
import frostline_type_ack as ACK  # noqa: E402


def values(rows):
    out = {}
    for row in rows or []:
        key = ('h', row['pid'], row['index']) if row.get('pid') else ('a', row['index'])
        v = row['text']
        if row.get('hash') or row.get('web'):
            v = core.Masked(v)
            v.vh, v.web = row.get('hash') or None, bool(row.get('web'))
        out[key] = v
    return out


def field(key):
    if key is None:
        return None
    return {'pid': key[1], 'index': key[2]} if key[0] == 'h' else {'pid': 0, 'index': key[1]}


def judge(case):
    before, after, text = values(case['before']), values(case['after']), case['text']
    i, st, how = core._arrived_how(before, after, text, case.get('key') or None)
    if isinstance(st, tuple):
        state, count = st
    else:
        state, count = st or '', 0
    b = before.get(i) if i is not None else None
    v = after.get(i) if i is not None else None
    earlier, value = case['earlier'], case['value']
    return {
        'field': field(i), 'state': state, 'count': count, 'how': how or '',
        'own': core._own_chars(earlier if case['seen'] else None, value),
        'loss': core._key_loss(earlier, value, text),
        'inserted': core._inserted(earlier, value, text),
        'formatted': core.TS.formatted(earlier, value, text, 0, None, core._format_verdict) is not None,
        'split': ACK.split(earlier, value, text),
        'compare': ACK.compare_kind(earlier, value, text),
        'mismatch': ACK.mismatch(earlier, value, text, secret=case['secret'], shown=1),
    }


class Fake:
    """a controlled text input in virtual time: each key lands after a delay, or is lost, doubled or lands mid-text, and the
    app may write a formatted value back later (the same machine as fakeField in oracle_test.go)"""

    def __init__(self, case):
        self.case, self.t, self.value, self.queue, self.sends, self.reads, self.log = case, 0, case['earlier'], [], 0, 0, []

    def now(self):
        return self.t / 1000.0

    def sleep(self, seconds):
        self.t += round(seconds * 1000)

    def push(self, kind, char):
        events = self.case['events']
        e = events[self.sends % len(events)]
        self.sends += 1
        self.queue.append((self.t + e['delay'], self.sends, e['mode'], kind, char))
        if e['reformat']:
            self.queue.append((self.t + e['delay'] + e['reformat'], self.sends, 'format', '', ''))

    def key(self, index):
        self.log.append('key %d' % index)
        self.push('key', self.case['text'][index])
        return True

    def backspace(self):
        self.log.append('backspace')
        self.push('backspace', '')
        return True

    def caret_end(self):
        self.log.append('caret')
        return self.case['caret']

    def starved(self):
        return self.case['starved']

    def apply(self):
        for item in sorted(q for q in self.queue if q[0] <= self.t):
            self.queue.remove(item)
            _, _, mode, kind, char = item
            if mode == 'format':
                digits = ''.join(c for c in self.value if c.isalnum())
                if digits:
                    self.value = '(' + digits[:3] + ')' + (' ' + digits[3:] if digits[3:] else '')
            elif mode == 'lost':
                pass
            elif kind == 'backspace':
                self.value = self.value[:-1]
            elif mode == 'double':
                self.value += char + char
            elif mode == 'mid':
                self.value = char + self.value
            else:
                self.value += char

    def read(self):
        self.reads += 1
        self.t += self.case['read_ms']
        self.apply()
        gone = self.case['unreadable_from']
        return None if gone and self.reads >= gone else self.value


def paced(case):
    fake = Fake(case)
    res = ACK.run(fake, case['earlier'], case['text'])
    st = res.state
    return {'ok': res.ok, 'reason': st.reason, 'value': res.value, 'typed': st.k, 'repairs': st.total_repairs, 'log': fake.log,
            'first_waited': st.first_wait_extended, 'left': st.left}


data = json.load(sys.stdin)
json.dump({'judge': [judge(c) for c in data['judge']], 'paced': [paced(c) for c in data['paced']]}, sys.stdout)
