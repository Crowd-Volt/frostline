"""NOTE: the Python functions this records were deleted when the Go core took `logs`; run it from a checkout of 974104aa0 (the parent) to record again.
Records Python's js_log_line, RUNTIME_LINE and the --grep matcher over generated input for logs_oracle.json.
Run from canon/stack/tools: OUT=.../logs_oracle.json python3 .../logs_oracle_gen.py"""
import json, os, random, re, sys
sys.path.insert(0, '.')
os.environ.setdefault('FROSTLINE_HOME', os.path.abspath('..'))
os.environ.setdefault('FROSTLINE_STATE', '/tmp/gen-logs-state')
sys.argv = ['frostline']
import frostline_core as F

random.seed(31)
URLS = ['https://api.example.com/v1/items?token=abc#frag', 'http://user:pw@host:8080/a/b?x=1', 'HTTPS://Host.Example/Path', 'ftp://x/y', 'http:foo', '//host/a',
        'https://[::1]:8080/x', 'https://[::1/x', 'https://a@b@c/d', ' https://lead.space/x', 'https://h/p\x01q', 'https://h', 'https://h?q', 'https://h#f',
        'https://10.1.2.3/p', 'https://x.test/sk-' + 'a' * 24, 'http://', 'https:///nohost', 'notaurl', '', 'https://h/' + 'z' * 60 + '?a?b', 42, None]
MSGS = ['plain', 'Bearer abcdefgh1234', 'token=abcdef', 'x' * 2500, 'é' * 2100, 'eyJhbGciOi.eyJzdWIiOiIx.SflKxwRJSM', 'A' * 45, '', None, 'multi\nline', "password: 'hunter2x'"]
NAMES = [None, '', 'TypeError', 'Invariant Violation', 0, 'é']
FRAMES = [{'methodName': 'render', 'file': 'http://x/app.bundle?platform=ios', 'lineNumber': 12, 'column': 3}, {'file': 'https://h/a?b?c', 'lineNumber': None},
          {'methodName': '', 'file': '', 'lineNumber': 1.5, 'column': 2}, {'methodName': 'f', 'file': 'q' * 200 + '?z'}, 'notdict', {'methodName': 3, 'file': 7, 'lineNumber': 'x', 'column': True},
          {'methodName': 'g', 'file': 'x/' + 'Bearer abcdefgh12345' + '?q'}]
rows, want = [], []
for i in range(600):
    r = {}
    if random.random() < .9: r['t'] = random.choice([1732800000.123, 1732800000, 12.0, 1e3, 0])
    r['kind'] = random.choice(['js-error', 'js-exception', 'soft-exception', 'http-failure', 'log', 'rctlog', 'http-origin', None, 5])
    if random.random() < .6: r['level'] = random.choice([0, 1, 2, 3, 4, 7, -1, True, False, None, 'x', 2.0])
    if random.random() < .3: r['fatal'] = random.choice([True, False, 1, 0, None])
    if random.random() < .95: r['message'] = random.choice(MSGS) if random.random() < .9 else random.choice(MSGS)
    if r.get('message') is not None and not isinstance(r.get('message'), str): r['message'] = 'x'
    if random.random() < .6: r['url'] = random.choice(URLS)
    if random.random() < .5: r['method'] = random.choice(['GET', 'post', 'POST', 'DELETEEEEEEEEEEEEEE', 7, None, ''])
    if random.random() < .4: r['name'] = random.choice(NAMES)
    if random.random() < .5: r['stack'] = random.choice([[random.choice(FRAMES) for _ in range(random.randint(0, 15))], [], 'str', None])
    if random.random() < .3: r['component_stack'] = random.choice(['at Foo\nat Bar', 'x' * 700, '', 'Bearer abcdefgh1234 ' + 'y' * 50])
    if r.get('kind') is None and random.random() < .5: r.pop('kind')
    secrets = random.choice([(), (), ('hunter2',), ('abc',)])
    try:
        got = F.js_log_line(r, secrets)
    except Exception as e:
        got = {'__error__': type(e).__name__}
    rows.append({'row': r, 'secrets': list(secrets)}); want.append(got)
LINES = ['linux-display tick', 'linux-display', 'linux-displayx', 'frostline-tick: 3', 'frostline-tick:', 'frostline-', 'darling: x', 'MEASURED 3', 'MEASURED', '\t"key": 1',
         '  }', '{', '  {  ', '<dictionary: 0x1234>', '{"source_write_guard": 1}', 'Unimplemented syscall (12)', 'Unimplemented syscall (٣)', '[FLIndiumMetal] x', 'FLIndiumMetal',
         'FLIndiumMetalé', 'FLIndiumMetal_x', ') fence=3 suppression=4', 'objc[123]: Class Foo is implemented in both /a/RuntimeRoot/b (0x1f) and /c/runtime-resources/d (0x2a)',
         'objc[123]: Class Foo is implemented in both /a/b (0x1f) and /c/d (0x2a)', 'my app line', '', ' ', 'linux-display x', 'linux-display\x0bx', 'frostline-ui-observer: x',
         'Frostline-tick x', 'the linux-display tick']
rt = [{'line': l, 'want': bool(F.RUNTIME_LINE.match(l))} for l in LINES]
json.dump({'rows': rows, 'want': want, 'runtime': rt}, open(os.environ['OUT'], 'w'))
