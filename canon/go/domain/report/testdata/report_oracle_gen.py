"""Writes report_oracle.json: what frostline_report (the Python bundle, deleted when the Go core took `report` over) made of the same
inputs. Run with the kit's tools folder of an older tree (git archive <rev before the port> canon/stack/tools):

    python3 -I report_oracle_gen.py OLD/canon/stack/tools > report_oracle.json
"""
import json
import sys

tools = sys.argv[1]
sys.path.insert(0, tools)
import frostline_report as FR  # noqa: E402

tails = [
    ('', 5, 100), ('one\n', 5, 100), ('a\nb\nc\nd\n', 2, 100), ('a\r\nb\rc\x0bd\x0ce\x1cf\x1dg\x1eh\x85i\u2028j\u2029k', 20, 1000), ('no newline at the end', 3, 100),
    ('\n\n\nlast\n', 2, 100), ('h\xe9llo\nw\xf6rld\n', 5, 100), ('x\n' * 50, 7, 1000), ('tab\tsep\n\nblank above\n', 10, 100),
    ('long line here\nsecond\nthird\n', 10, 12), ('h\xe9llo w\xf6rld\nzz\n', 10, 9), ('\u2713 check\nmark\n', 10, 8),
]
raw_tails = [(b'bad \xff bytes\nnext \xc3(\n', 3, 100), (b'\xe2\x9c\nok\n', 5, 5)]


def tail_of(data, lines, limit):
    import tempfile
    from pathlib import Path
    with tempfile.NamedTemporaryFile() as f:
        f.write(data)
        f.flush()
        return FR._read_limited(Path(f.name), lines, limit)


rows = [
    '{"t":1,"argv":["up","Hello","--app-arg","pin-4711","--app-arg=other-9","--minutes","10"],"result":{"ok":true}}',
    '{"t":2,"argv":["type","my password text"],"result":{"ok":true}}',
    '{"t":3,"argv":["type","--via","hid","second text"],"result":{"ok":true}}',
    '{"t":4,"argv":["tap-label","Sign in"],"result":{"ok":true}}',
    '{"t":5.5,"argv":["type","héllo wörld ✓"],"result":{"ok":false,"error":"x"}}',
    '{"argv":["type","--device","d1","x"],"t":6}',
    '{"argv":"not a list","t":7}',
    'not json',
    '',
    '[1,2]',
    '{"argv":["flow","a.yaml"],"result":{"cmd":"flow"}}',
    '{"argv":["up","App","--app-arg"],"t":8}',
    '{"argv":[1,"two"],"t":9}',
]
trees = [
    {"nodes": [{"cls": "UITextField", "secure": True, "value": "hunter2"}, {"cls": "UILabel", "value": "visible"}]},
    {"nodes": [{"isSecure": True, "value": "••••"}, {"secureTextEntry": True, "value": "0123456789abcdef"}, {"secure": "True", "value": "plain"}]},
    {"a": [{"secure": False, "value": "kept"}, {"b": {"secure": True, "value": "deep", "x": 1.0, "y": [1, 2, {"secure": True, "value": ""}]}}]},
    {"nothing": "secure here"},
]
out = {
    'tail': [{'text': list(data), 'lines': n, 'max': m, 'want': tail_of(data, n, m)}
             for data, n, m in [(t.encode('utf-8'), n, m) for t, n, m in tails] + raw_tails],
    'calls': {'in': '\n'.join(rows) + '\n', 'want': FR.calls_for_report('\n'.join(rows) + '\n')},
    'trees': [{'in': json.dumps(t, ensure_ascii=False), 'want': FR.redact_secure_json_fields(json.dumps(t, ensure_ascii=False).encode()).decode()} for t in trees],
}
print(json.dumps(out, ensure_ascii=False))
