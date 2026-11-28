"""Records Python's OCR (tools/frostline_ocr.py, as find --drawn's ocr_shows runs it) for ocr_oracle.json: the images it
hands tesseract (sha256 of each PGM), the tesseract argv and environment of each pass, the engine lookup, the merge of the
passes' TSV into lines, find() over those lines, tokens(), and one real tesseract read when an engine is given.
Run from canon/stack/tools: OUT=.../ocr_oracle.json [OCR_HOME=<fetched tesseract root>] python3 .../ocr_oracle_gen.py"""
import base64, hashlib, json, os, random, re, stat, sys, tempfile
from pathlib import Path
sys.path.insert(0, '.')
import frostline_ocr as O
from PIL import Image, ImageDraw, ImageFont

random.seed(11)
out = {}


def rgba_of(im):
    return im.convert('RGBA').tobytes()


def label_image(w, h, bg, fg, text, size=12, noise=0):
    im = Image.new('RGB', (w, h), bg)
    d = ImageDraw.Draw(im)
    try:
        font = ImageFont.load_default(size=size)
    except TypeError:
        font = ImageFont.load_default()
    d.text((3, max(0, (h - size) // 2 - 1)), text, fill=fg, font=font)
    if noise:
        px = im.load()
        for _ in range(noise):
            x, y = random.randrange(w), random.randrange(h)
            px[x, y] = tuple(random.randrange(256) for _ in range(3))
    return im


# 1. the images: gray and local contrast at 3x, byte for byte
frames = [
    ('dark-on-white', label_image(96, 24, (255, 255, 255), (20, 20, 20), 'Sign in')),
    ('white-on-blue', label_image(110, 28, (10, 132, 255), (255, 255, 255), 'Add environment')),
    ('grey-on-black', label_image(70, 22, (0, 0, 0), (142, 142, 147), 'BETA 2/119')),
    ('noise', label_image(64, 20, (240, 240, 245), (60, 60, 200), 'Log In', noise=300)),
    ('flat', Image.new('RGB', (40, 12), (28, 28, 30))),
    ('narrow', label_image(8, 30, (200, 30, 30), (255, 255, 255), 'I')),
    ('short', label_image(50, 6, (255, 255, 255), (0, 0, 0), '-')),
    ('random', Image.frombytes('RGB', (33, 17), bytes(random.randrange(256) for _ in range(33 * 17 * 3)))),
]
images = []
for name, im in frames:
    raw = rgba_of(im)
    w, h = im.size
    got = []
    for tag, g, gw, gh, sc in O._images(raw, w, h):
        pgm = b'P5\n%d %d\n255\n' % (gw, gh) + g
        got.append({'tag': tag, 'w': gw, 'h': gh, 'scale': sc, 'pgm_sha256': hashlib.sha256(pgm).hexdigest()})
    images.append({'name': name, 'w': w, 'h': h, 'rgba': base64.b64encode(raw).decode(), 'images': got})
out['images'] = images

# 2. the passes: argv and environment of each tesseract run, through read() with a stand-in engine that records them
work = Path(tempfile.mkdtemp(prefix='ocr-oracle-'))
log = work / 'argv.jsonl'
fake = work / 'tesseract'
fake.write_text('#!/usr/bin/env python3\nimport hashlib, json, os, sys\n'
                'pgm = open(sys.argv[1], "rb").read()\n'
                'with open(%r, "a") as f:\n'
                '    f.write(json.dumps({"argv": sys.argv[1:], "omp": os.environ.get("OMP_THREAD_LIMIT"), '
                '"name": os.path.basename(sys.argv[1]), "sha": hashlib.sha256(pgm).hexdigest()}) + "\\n")\n'
                'print("level\\tpage_num\\tblock_num\\tpar_num\\tline_num\\tword_num\\tleft\\ttop\\twidth\\theight\\tconf\\ttext")\n' % str(log))
fake.chmod(0o755)
real_engine = O.engine
O.engine = lambda own_home=None: {'bin': str(fake), 'env': dict(os.environ), 'from': 'PATH'}
raw = rgba_of(frames[0][1])
O.read(raw, 96, 24)
runs = [json.loads(ln) for ln in log.read_text().splitlines()]
for r in runs:
    r['argv'][0] = os.path.basename(r['argv'][0])
out['passes'] = {'frame': 'dark-on-white', 'runs': sorted(runs, key=lambda r: (r['name'], r['argv'][3]))}

# 3. the engine: PATH, else the state's fetched copy (FROSTLINE_OCR_HOME never reaches the core-served CLI: env_keep refuses it)
O.engine = real_engine
engines = []
os.environ.pop('FROSTLINE_OCR_HOME', None)
os.environ.pop('LD_LIBRARY_PATH', None)
layouts = {
    'empty': [],
    'bin-only': ['usr/bin/tesseract'],
    'arm64': ['usr/bin/tesseract', 'usr/lib/aarch64-linux-gnu/', 'usr/share/tesseract-ocr/5/tessdata/'],
    'two-libs-two-data': ['usr/bin/tesseract', 'usr/lib/x86_64-linux-gnu/', 'usr/lib/aarch64-linux-gnu/', 'usr/lib/x86_64-linux-gnux32/',
                          'usr/lib/not-a-dir-linux-gnu', 'usr/share/tesseract-ocr/4.00/tessdata/', 'usr/share/tesseract-ocr/5/tessdata/'],
    'bin-is-dir': ['usr/bin/tesseract/'],
}
for name, entries in layouts.items():
    root = work / 'homes' / name
    root.mkdir(parents=True)
    for e in entries:
        p = root / e
        if e.endswith('/'):
            p.mkdir(parents=True, exist_ok=True)
        else:
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text('#!/bin/sh\n')
            p.chmod(0o755)
    for path_has in (False, True):
        bindir = work / 'pathbin'
        bindir.mkdir(exist_ok=True)
        if path_has:
            (bindir / 'tesseract').write_text('#!/bin/sh\n')
            (bindir / 'tesseract').chmod(0o755)
        elif (bindir / 'tesseract').exists():
            (bindir / 'tesseract').unlink()
        os.environ['PATH'] = str(bindir)
        e = O.engine(own_home=root)
        rec = None
        if e:
            rel = lambda s: s.replace(str(root), '<home>').replace(str(bindir), '<path>')
            rec = {'bin': rel(e['bin']), 'from': e['from'], 'ld': rel(e['env'].get('LD_LIBRARY_PATH', '')),
                   'tessdata': rel(e['env'].get('TESSDATA_PREFIX', ''))}
        engines.append({'layout': name, 'entries': entries, 'on_path': path_has, 'engine': rec})
out['engines'] = engines


# 4. the merge: canned TSV for each pass -> read()'s lines
def tsv_of(words):
    rows = ['level\tpage_num\tblock_num\tpar_num\tline_num\tword_num\tleft\ttop\twidth\theight\tconf\ttext',
            '1\t1\t0\t0\t0\t0\t0\t0\t1206\t2622\t-1\t', '4\t1\t1\t1\t1\t0\t30\t40\t200\t36\t-1\t']
    for i, (x, y, w, h, conf, text) in enumerate(words):
        rows.append('5\t1\t1\t1\t1\t%d\t%d\t%d\t%d\t%d\t%s\t%s' % (i + 1, x, y, w, h, conf, text))
    return '\n'.join(rows) + '\n'


VOCAB = ['Sign', 'in', 'Sign-in', 'Create', 'Cre', 'ate', 'account', 'Add', 'e', 'environment', 'envirnment', 'Log', 'In',
         'BETA', '2/119', 'ih', 'Settings', 'General', '—', '|', '...', 'Café', 'naïve', 'Wi-Fi', '“Done”', 'don’t', 'OK',
         'Continue', 'Cancel', '•', '©', 'x', '12:30', 'ﬁle', 'Ⅳ', 'ÉCOLE', 'Straße', 'İstanbul']


def rand_words(n):
    words, y = [], random.randrange(20, 200)
    x = random.randrange(10, 300)
    for _ in range(n):
        if random.random() < 0.25:   # a new row
            y += random.choice([30, 45, 60, 8])
            x = random.randrange(10, 300)
        text = random.choice(VOCAB)
        w = max(6, len(text) * random.randrange(15, 30))
        h = random.choice([30, 33, 36, 42, 60])
        conf = random.choice([96.5, 91.25, 80, 62.123456, 45, 29.9, 12, 0, -1, 95.000001, 88.8888])
        words.append((x, y + random.randrange(-6, 7), w, h, conf, text))
        x += w + random.choice([12, 20, 30, 50, 200])
    return words


def jitter(words):
    outw = []
    for x, y, w, h, conf, text in words:
        if random.random() < 0.15:
            continue
        if random.random() < 0.2:
            text = random.choice(VOCAB)
        outw.append((x + random.randrange(-4, 5), y + random.randrange(-4, 5), max(1, w + random.randrange(-6, 7)), h,
                     random.choice([conf, max(0, conf - 20), min(99, conf + 5)]), text))
    return outw


merges = []
real_tsv = O._tsv
real_images = O._images
O._images = lambda raw, w, h: [('g', b'\0', 1, 1, 3), ('c', b'\0', 1, 1, 3)]
O.engine = lambda own_home=None: {'bin': 'tesseract', 'env': {}, 'from': 'PATH'}
for case in range(60):
    base = rand_words(random.randrange(1, 14))
    passes = {tag: tsv_of(jitter(base)) for tag in ('g3', 'g11', 'c3', 'c11')}
    if case % 17 == 0:
        passes['c11'] = 'level\tpage_num\n5\t1\n5\t1\t1\t1\t1\t1\t10\t10\t10\t10\tnan?\tword\n4\t1\t1\t1\t1\t1\t10\t10\t10\t10\t90\tlevel4\n5\t1\t1\t1\t1\t1\t60\t10\t30\t10\t90\t  \n'
    O._tsv = lambda eng, path, psm, timeout: passes['%s%d' % (Path(path).stem, psm)]
    lines = O.read(b'', 1, 1)['lines']
    merges.append({'passes': passes, 'lines': lines})
O._tsv, O._images, O.engine = real_tsv, real_images, real_engine
out['merges'] = merges

# 5. find(): over the merged lines and over lines made for the rule's own cases
TARGETS = ['Sign in', 'sign-in', 'Create account', 'Add environment', 'Log In', 'In', 'BETA', 'Settings', 'Café', 'cafe', 'naive',
           'Wi-Fi', 'Done', "don't", 'OK', 'ok', 'Continue', 'x', '12:30', 'file', 'iv', 'ecole', 'strasse', 'istanbul', '', '  ',
           '...', 'General Settings', 'Contnue', 'Setings', 'Add an environment', 'Sign', 'e']


def line(words):
    ws = []
    for x, y, w, h, conf, text in words:
        ws.append({'text': text, 'conf': conf, 'box': [x, y, w, h], 'pass': 'g3'})
    return {'words': ws}


made = [
    [line([(10, 10, 30, 12, 90, 'Sign-in')])],
    [line([(10, 10, 20, 12, 90, 'Cre'), (32, 10, 20, 12, 85, 'ate'), (60, 10, 50, 12, 80, 'account')])],
    [line([(10, 10, 20, 12, 90, 'Add'), (32, 10, 4, 12, 40, 'e'), (40, 10, 70, 12, 70, 'environment')])],
    [line([(10, 10, 20, 12, 90, 'Add'), (32, 10, 14, 12, 90, 'an'), (50, 10, 70, 12, 70, 'environment')])],
    [line([(10, 10, 20, 12, 90, 'Contnue')]), line([(10, 50, 20, 12, 90, 'Continue')])],
    [line([(10, 10, 20, 12, 90, 'Setings'), (40, 10, 20, 12, 90, 'General')])],
    [line([(10, 10, 20, 12, 90, 'OK')]), line([(15, 14, 20, 12, 60, 'OK')]), line([(200, 300, 20, 12, 60, 'ok.')])],
    [line([(10.4, 10.66, 20.33, 12, 90.25, '“Done”'), (40, 10, 30, 12, 91, 'don’t')])],
    [line([(1, 2, 3, 4, 50, 'General'), (5, 2, 30, 4, 60, 'Settings'), (40, 2, 30, 4, 70, 'General'), (75, 2, 30, 4, 80, 'Settings')])],
]
finds, find_lines = [], []
for lines in [m['lines'] for m in merges[:30]] + made:
    find_lines.append([{'words': ln['words']} for ln in lines])
    for t in random.sample(TARGETS, 8) if len(lines) > 1 else TARGETS:
        for contains in (False, True):
            finds.append({'lines': len(find_lines) - 1, 'target': t, 'contains': contains, 'matches': O.find(lines, t, contains)})
out['find_lines'] = find_lines
out['finds'] = finds

# 6. tokens(): the normalization (NFKC, casefold, quotes, NFKD, no combining marks) and the edge punctuation
POOL = (list(range(0x20, 0x250)) + list(range(0x300, 0x370)) + list(range(0x370, 0x400)) + list(range(0x1100, 0x1176)) +
        list(range(0xAC00, 0xAC40)) + list(range(0x1E00, 0x1F00)) + list(range(0x1F00, 0x2000)) + list(range(0x2000, 0x2070)) +
        list(range(0x2150, 0x2190)) + list(range(0xFB00, 0xFB07)) + list(range(0xFF01, 0xFF60)) + [0x345, 0x130, 0x307, 0xdf, 0x13F8, 0x1E9E, 0x10400])
toks = []
for _ in range(1200):
    s = ''.join(chr(random.choice(POOL)) for _ in range(random.randint(1, 12)))
    toks.append({'s': s, 'tokens': O.tokens(s)})
for s in ['Sign-in', '  Café  au lait ', '“Done”', '...', 'Straße', 'İstanbul', 'ﬁle', 'Ⅻ', '한국어', 'x\u0301y', '_a_', '(1)']:
    toks.append({'s': s, 'tokens': O.tokens(s)})
out['tokens'] = toks
assert all((re.match(r'\w', chr(c)) is not None) == (chr(c) == '_' or __import__('unicodedata').category(chr(c))[0] in 'LN')
           for c in range(0x110000) if not 0xD800 <= c < 0xE000), r'\w is not letters, numbers and _'

# 8. the fetch: the tool runs of a first OCR call on a host with no engine, through stand-in apt and dpkg tools that log them
FETCH_TOOLS = {
    'apt-cache': 'cat <<"X"\nlibtesseract5\n  Depends: liblept5\nliblept5\n  Depends: <libfoo>\n<libfoo>\nlibgif7\nlibarchive13t64\nzlib1g\n'
                 'libtesseract5\nX\n',
    'dpkg-query': 'case "$3" in libarchive13t64) printf "install ok installed";; *) printf "unknown ok not-installed";; esac\n',
    'apt-get': 'shift 2\nfor p in "$@"; do : > "${p}_1.0_arm64.deb"; done\n',
    'dpkg': 'mkdir -p "$3/usr/bin" "$3/usr/lib/aarch64-linux-gnu" "$3/usr/share/tesseract-ocr/5/tessdata"\n'
            'printf \'#!/bin/sh\\necho "tesseract|$(pwd -P)|$*|$LD_LIBRARY_PATH|$TESSDATA_PREFIX" >> "$FETCH_LOG"\\necho tesseract 5.3.4\\n\''
            ' > "$3/usr/bin/tesseract"\nchmod +x "$3/usr/bin/tesseract"\n',
}


def fetch_tools(bindir):
    bindir.mkdir(parents=True)
    for name, body in FETCH_TOOLS.items():
        (bindir / name).write_text('#!/bin/sh\necho "%s|$(pwd -P)|$*" >> "$FETCH_LOG"\n%s' % (name, body))
        (bindir / name).chmod(0o755)


fw = Path(tempfile.mkdtemp(prefix='ocr-fetch-'))
fetch_tools(fw / 'bin')
os.environ['PATH'] = '%s:/usr/bin:/bin' % (fw / 'bin')
os.environ['FETCH_LOG'] = str(fw / 'log')
(fw / 'state').mkdir()
notes = []
e = O.fetch(fw / 'state' / 'ocr', notes.append)
norm_log = [re.sub(r'ocr\.[A-Za-z0-9_]+', 'ocr.X', ln.replace(str(fw), '<w>').replace(os.getcwd(), '<cwd>')) for ln in (fw / 'log').read_text().splitlines()]
out['fetch'] = {'tools': FETCH_TOOLS, 'log': norm_log, 'notes': notes, 'from': e['from'],
                'record': json.loads((fw / 'state' / 'ocr' / 'frostline-ocr.json').read_text())['packages']}
os.environ['PATH'] = '/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin'

# 7. one real read: tesseract itself on a rendered label (OCR_HOME = a fetched engine root)
home = os.environ.get('OCR_HOME')
if home:
    os.environ['FROSTLINE_OCR_HOME'] = home
    real = []
    for name, im in [('settings', label_image(220, 64, (255, 255, 255), (0, 0, 0), 'General Settings', size=18)),
                     ('button', label_image(200, 56, (10, 132, 255), (255, 255, 255), 'Continue', size=20))]:
        raw = rgba_of(im)
        r = O.read(raw, im.size[0], im.size[1])
        real.append({'name': name, 'w': im.size[0], 'h': im.size[1], 'rgba': base64.b64encode(raw).decode(), 'lines': r['lines'],
                     'version': __import__('subprocess').run([O.engine()['bin'], '--version'], env=O.engine()['env'], capture_output=True,
                                                                text=True).stdout.splitlines()[0]})
    out['real'] = real
json.dump(out, open(os.environ['OUT'], 'w'), ensure_ascii=False, separators=(',', ':'))
