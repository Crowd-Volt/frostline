"""NOTE: the Python functions this records were deleted when the Go core took `logs`; run it from a checkout of 974104aa0 (the parent) to record again.
Records Python's frostline_report.scrub_bytes, js_redact and collapse_pem over generated lines for scrub_oracle.json.
Run from canon/stack/tools: OUT=.../scrub_oracle.json python3 .../scrub_oracle_gen.py
After recording, replace the launcher folder name in the base64 inputs with {internal} (and its capitalised seed with {Internal}):
the Go test fills in scrub.go's internalName, so a tree that renames the folder keeps the cases."""
import base64, json, os, random, sys
sys.path.insert(0, '.')
import frostline_scrub as FR
import frostline_runs as FRU

random.seed(23)
SEEDS = [
    'ghp_' + 'a1B2c3D4e5F6g7H8i9J0k1', 'AKIA' + 'ABCDEFGHIJKLMNOP', 'ASIAABCDEFGHIJKLMNOP', 'AIza' + 'A' * 35, 'sk-' + 'x' * 24 + '_-1',
    'xoxb-1234567890-abcdef', 'eyJhbGciOi.eyJzdWIiOiIx.SflKxwRJSMeKKF2QT4', 'eyJhbGciOi.eyJzdWIiOiIx',
    'Authorization: Bearer abcdefgh12345678', 'authorization:abcdefgh', 'AUTHORIZATION :\tBearer\tzzzzzzzzzz', 'Bearer abcdefgh.ijk', 'bearer\x0bABCDEFGHIJ',
    '-----BEGIN RSA PRIVATE KEY-----\nMIIBOgIBAAJBAK\n-----END RSA PRIVATE KEY-----', '-----BEGIN PRIVATE KEY-----', '-----END PRIVATE KEY-----',
    'Cookie: a=b; c=d', 'Set-Cookie: sid=1234; Path=/', 'cookie2 :  x', 'Cookie:\n\nfoo', 'Cookie: ', 'Cookie:\r\n', 'cookie:' + 'z' * 5000,
    'https://user:pass@example.com/x', 'http://a:b@host', 'ftp://' + 'u' * 130 + ':p@h', 'x://u:' + 'p' * 300 + '@h', 'scheme://us er:pw@h', '://a:b@c',
    'password=hunter2', 'PASSWORD: "hunter 2"', "token='abc def'", 'api_key=AKIAxyz', 'MY_API_KEY=abc', 'FROSTLINE_NET_TOKEN=zzz', 'xtoken=abc', '9secret=abc',
    'secret = abc,def', 'pwd:abc&x=1', 'client-secret=abc', 'access_token = "a"', 'refresh-token:abc;', 'auth_token=}', 'passwd=' + 'q' * 200,
    'frostline-text-cmd n=3 verb=type status=ok responder=UITextField after=hunter2 queued_ms=4', 'frostline-text-cmd n=3 after=<5 chars> queued_ms=4',
    'frostline-text-cmd after=<nil>', 'frostline-text-cmd after=<redacted> x', 'frostline-text-cmd after=secret', 'frostline-text-cmd n=1 xafter=a after=b',
    'frostline-text-cmd after=<5 chars>x after=oops queued_ms=1', 'frostline-text-cmd after=<nil>x',
    'user@example.com', 'bob@corp.io', 'a@b.test', 'who@x.invalid', 'Me@Example.ORG', 'a@b.c',
    '8.8.8.8', '10.1.2.3', '127.0.0.1', '169.254.1.1', '169.1.1.1', '0.0.0.0', '0.1.2.3', '172.16.0.1', '172.32.0.1', '192.168.1.1', '192.0.2.1', '192.1.2.3',
    '1.2.3.4.5', '1.2.3.456', 'v1.2.3.4', '1.2.3.4.', '.1.2.3.4', '255.255.255.255', '01.2.3.4', '1.2.3.4a', 'a1.2.3.4',
    'Fl-abcdefghijkl', 'Fl-short', 'frosty0a1b2c.test', 'labadmin00ff00@lab.invalid', 'frosty0a1b2c@frostline.test', 'frosty123456',
    '/var/lib/frostline/demoapp-launch/r/x', 'DemoApp-Launch',
    'plain text with nothing', 'Bearer', 'token', 'secret=', 'key=value', 'sk-short', 'ghp_short',
]
FILL = ['', ' ', '\t', ' x ', ': ', '"', "'", '[', '(', 'é', '日本', '\x0b', '\x00', '=', '/', '.', '-', '_', ',', 'A', '9', '@']
SECRETS = ['hunter2', 'Fl-supersecretvalue1', 'p@ss', 'ab', 'é-secret']


def mutate():
    parts = [random.choice(SEEDS) for _ in range(random.choice([1, 1, 2, 3]))]
    out = ''
    for p in parts:
        out += random.choice(FILL) + p + random.choice(FILL) + random.choice(['', '\n', ' ', ' queued_ms=9'])
    return out


cases = []
for i in range(1500):
    text = mutate()
    secrets = random.sample(SECRETS, random.choice([0, 0, 1, 2])) if random.random() < 0.3 else []
    ip = random.random() < 0.6
    raw = text.encode('utf-8')
    if random.random() < 0.05:
        raw += bytes(random.choice([0xff, 0xfe, 0xc3]) for _ in range(2))
    cases.append({'in': base64.b64encode(raw).decode(), 'secrets': secrets, 'ip_email': ip,
                  'want': base64.b64encode(FR.scrub_bytes(raw, secrets, redact_ip_email=ip)).decode()})
js = []
for i in range(400):
    text = mutate() + random.choice(['', ' Bearer abcdefgh12', ' token: abcdefg', ' ' + 'A' * 45, " password='x1234'", ' eyJabcdef.ghijklmn.opq', ' Basic dXNlcjpwYXNz1234',
                                       ' id_token=abcd', ' x-sig:abcde', ' key="zzzz"', ' \u00a0token=abcdef', ' Bearer\u00a0abcdefghij', ' secret\u2003=\u3000abcdef'])
    js.append({'in': text, 'want': FR.js_redact(text)})
pem = []
BLOCK = ['-----BEGIN RSA PRIVATE KEY-----', 'MIIBOgIBAAJBAKj34GkxFhD90vcNLYLInFEX6Ppy1tPf9Cnzj4p4WGeKLs1Pt8Qu', 'Proc-Type: 4,ENCRYPTED', 'DEK-Info: AES-128-CBC,AB', '', '   ',
         '-----END RSA PRIVATE KEY-----', 'normal line', 'another line', 'MIIB', 'abc=']
for i in range(300):
    lines = [random.choice(BLOCK) for _ in range(random.randint(1, 10))]
    loose = random.random() < 0.3
    pem.append({'lines': lines, 'loose': loose, 'want': FRU.collapse_pem(lines, loose=loose)})
json.dump({'scrub': cases, 'js': js, 'pem': pem}, open(os.environ['OUT'], 'w'))
