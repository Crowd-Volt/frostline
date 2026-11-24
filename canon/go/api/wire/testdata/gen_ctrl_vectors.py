#!/usr/bin/env python3
"""Write ctrl_sock_vectors.json: frames encoded and judged by the Python control-socket codec (frostline_ctrl_sock), which
the Go wire codec must agree with. Run from anywhere: python3 -B gen_ctrl_vectors.py"""
import json
from pathlib import Path
import struct
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[3] / 'stack' / 'tools'))
import frostline_ctrl_sock as CTRL  # noqa: E402


def python_accepts(payload):
    try:
        CTRL._decode(payload)
        return True
    except CTRL.ProtocolError:
        return False


VALID = [
    {'id': 1, 'jsonrpc': '2.0', 'method': 'ping', 'params': {}},
    {'id': 2, 'jsonrpc': '2.0', 'method': 'tap', 'params': {'hold_ms': 0, 'x': 10, 'y': 20.5}},
    {'id': 3, 'jsonrpc': '2.0', 'method': 'look', 'params': {'all_nodes': False, 'hit': True}},
    {'id': 4, 'jsonrpc': '2.0', 'result': {'nodes': [{'label': 'café   \U0001f600'}], 'status': 'ok'}},
    {'error': {'code': 'busy', 'data': {}, 'message': 'the device is serving other control calls; nothing was sent'},
     'id': 5, 'jsonrpc': '2.0'},
    {'id': 9007199254740991, 'jsonrpc': '2.0', 'result': {'count': None}},
    {'a': [1, -2, 0.25, True, False, None, '', 'tab\tnl\nquote"back\\ctl\u0001del\u007f']},
]
RAW = [
    ('duplicate key', b'{"a":1,"a":2}'),
    ('duplicate key via escape', b'{"a":1,"\\u0061":2}'),
    ('nested duplicate key', b'{"p":{"x":1,"x":1}}'),
    ('NaN', b'{"a":NaN}'),
    ('Infinity', b'{"a":Infinity}'),
    ('-Infinity', b'{"a":-Infinity}'),
    ('float overflow', b'{"a":1e400}'),
    ('float underflow is zero', b'{"a":1e-400}'),
    ('big integer', b'{"a":123456789012345678901234567890}'),
    ('trailing data', b'{"a":1} x'),
    ('two values', b'{"a":1}{"b":2}'),
    ('trailing whitespace', b'{"a":1} \n'),
    ('leading whitespace', b' \t{"a":1}'),
    ('invalid utf-8', b'{"a":"\xff"}'),
    ('overlong utf-8', b'{"a":"\xc0\xaf"}'),
    ('single quotes', b"{'a':1}"),
    ('trailing comma', b'{"a":1,}'),
    ('leading zero', b'{"a":01}'),
    ('bare minus', b'{"a":-}'),
    ('control char in string', b'{"a":"\x01"}'),
    ('bad escape', b'{"a":"\\x41"}'),
    ('surrogate pair', b'{"a":"\\ud83d\\ude00"}'),
    ('scalar top level', b'1'),
    ('array top level', b'[1,2]'),
    ('empty object', b'{}'),
]
# Python accepts lone surrogates (json.loads keeps them); the Go codec refuses them, because Go would silently rewrite them.
STRICTER = [
    ('lone high surrogate', b'{"a":"\\ud800"}'),
    ('lone low surrogate', b'{"a":"\\udc00"}'),
]

vectors = []
for value in VALID:
    frame = CTRL._encode(value, CTRL.MAX_RESPONSE)
    vectors.append({'name': 'encoded %s' % (value.get('method') or sorted(value)[0]), 'frame': frame.hex(),
                    'python': True, 'go': True, 'roundtrip': True})
for name, payload in RAW:
    ok = python_accepts(payload)
    vectors.append({'name': name, 'frame': (struct.pack('!I', len(payload)) + payload).hex(), 'python': ok, 'go': ok,
                    'roundtrip': False})
for name, payload in STRICTER:
    assert python_accepts(payload)
    vectors.append({'name': name, 'frame': (struct.pack('!I', len(payload)) + payload).hex(), 'python': True,
                    'go': False, 'roundtrip': False})
for name, header in [('zero length', struct.pack('!I', 0)),
                     ('length over cap', struct.pack('!I', CTRL.MAX_REQUEST + 1))]:
    vectors.append({'name': name, 'frame': header.hex(), 'python': False, 'go': False, 'roundtrip': False,
                    'cap': CTRL.MAX_REQUEST})
(HERE / 'ctrl_sock_vectors.json').write_text(json.dumps({'_doc': __doc__.split('\n')[0], 'vectors': vectors}, indent=1) + '\n')
