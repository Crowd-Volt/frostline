"""lab 4 L4-0109: visible text on the current frame, for `frostline tap --text` / `frostline ocr` (and MCP tap_text).

A fallback for what the ui-tree cannot name: unlabelled script-driven pressables, canvas and game UIs, anything the view
tree and the web-content splice miss. Agents go label first (`tap-label`, the ui-tree), then text (this), then coordinates.

Engine: Tesseract (LSTM, eng), on the box. Found as FROSTLINE_OCR_HOME (an unpacked package root holding
usr/bin/tesseract, usr/lib/<triplet>/ and usr/share/tesseract-ocr/*/tessdata), else `tesseract` on PATH, else the state's own
copy (canon4.16: fetched on the first OCR call, never at install: `apt-get download` of the engine, its English and script
data and the library packages it needs that the host lacks, unpacked with `dpkg -x`; no root, about 30 MB, once).
FROSTLINE_OCR_FETCH=0 turns the fetch off; without an engine, OCR answers `unsupported` and label taps still work.
Frame: the session's display.rgba (402x874 points, 1 px per point) is upscaled 3x (PIL Lanczos, else numpy nearest) into two
images: grayscale, and (PIL only) a polarity-free local-contrast image (each pixel's largest colour difference from a 30 px box
blur, inverted, autocontrast), on which light text on a coloured button reads as dark text on white. Each image is read with two
page segmentations, 3 (automatic layout) and 11 (sparse text), so four tesseract passes run in parallel. MEASURED (lab 4 turn
26, 16 button texts on 8 first screens): gray 8/16, local contrast 12/16, both 15/16; psm 11 alone misses T3 Code's
white-on-blue "Add environment", psm 3 alone misses "BETA"; plain inversion changed nothing. Words from all passes are merged
(boxes overlapping by 60% of the smaller: the higher confidence wins) and grouped into lines geometrically (same row, gaps
under one text height).
Matching: exact word sequence (case-, accent- and edge-punctuation-insensitive) in a line; else, with contains, a substring
of a line; else a fuzzy match (the same number of words, each word ratio >= 0.75, the whole >= 0.8; targets of 3+
characters). Exact matches win over fuzzy ones. Every
match reports its text, confidence, box and centre in screen points. Pure functions, no session state."""
import difflib
import os
import re
import shutil
import subprocess
import tempfile
import time
import unicodedata
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

SCALE = 3
MIN_CONF = 30.0
FUZZY = 0.8


PORTS = 'http://ports.ubuntu.com/ubuntu-ports/'
# canon4.16: Ubuntu 24.04 (noble) arm64: the engine, its English and script data and the libraries a minimal cloud image lacks
# (pool path, sha256, bytes); used when apt cannot resolve the packages. About 9.4 MB.
PINNED = (
    ('pool/universe/t/tesseract/tesseract-ocr_5.3.4-1build5_arm64.deb', 'd6e51e837f5eb9038628e84d8539a4f1fe6643e26f8db4946a397a710601e536', 313888),
    ('pool/universe/t/tesseract-lang/tesseract-ocr-eng_4.1.0-2_all.deb', 'b1996b3113c78663f4dd16cf18aa1f288b07e9624f8d4a0ddbd7d9b52a234ba7', 1818236),
    ('pool/universe/t/tesseract-lang/tesseract-ocr-osd_4.1.0-2_all.deb', 'a266496b3268134493808c1595c9d16ac92c7e1c28e3e0bf46fdb322df95ca68', 3840642),
    ('pool/main/libd/libdeflate/libdeflate0_1.19-1build1.1_arm64.deb', 'd44e59929098dd04ad94bbc8d581696847a2b4e0e5fae90c025c49ca8ed03cae', 43542),
    ('pool/main/g/giflib/libgif7_5.2.2-1ubuntu1.2_arm64.deb', 'ef7849d9887be357725efc55c71456e1b6d4911e88314121471f715f0f0bc0c4', 36150),
    ('pool/main/g/gcc-14/libgomp1_14.2.0-4ubuntu2~24.04.1_arm64.deb', 'cd49d2e8834d41a6618f097b678980defeebc47271bc7c5aa8ea2c2f1a53b7a6', 144962),
    ('pool/main/j/jbigkit/libjbig0_2.1-6.1ubuntu2_arm64.deb', 'cf9e3ba2e2b6baae84f84a080c30e2eb97248bcc0212350f793d19a73e844e97', 29324),
    ('pool/main/libj/libjpeg-turbo/libjpeg-turbo8_2.1.5-2ubuntu2_arm64.deb', '119ddd97c19d970c5e21b97cff353afef138b05f1a3bd9e2c01b814dd193adce', 162812),
    ('pool/main/libj/libjpeg8-empty/libjpeg8_8c-2ubuntu11_arm64.deb', '6b4bc8f09e565284f72c99bb8f37365b6a49843f80b64bd2b0755ea0622523a4', 2148),
    ('pool/universe/l/leptonlib/liblept5_1.82.0-3build4_arm64.deb', 'ade7e6886511ab34b36ce5207ce4f00f1b030a6939fcdac4a9c1d6eaf3d83284', 1111546),
    ('pool/main/l/lerc/liblerc4_4.0.0+ds-4ubuntu2_arm64.deb', '465b42ee07a203d3f2c009535fbe464233460d1b99f5059da33400cbe03ca896', 153630),
    ('pool/main/o/openjpeg2/libopenjp2-7_2.5.0-2ubuntu0.5_arm64.deb', '6953f6da9dcdb5b2a0905d55bf42c32e4fbfdb52f822d03dac67896f7f34e065', 171336),
    ('pool/main/libw/libwebp/libsharpyuv0_1.3.2-0.4build3_arm64.deb', '6c43a11b85602d88ab1886c9e703a9f1667e159f686ffd7ec510914771bce03f', 14536),
    ('pool/universe/t/tesseract/libtesseract5_5.3.4-1build5_arm64.deb', 'e0c53e9b7f5b42f0250b288d5a4d3590ea5bf09ab5e937a8b05a0fbc56d63eea', 1230006),
    ('pool/main/t/tiff/libtiff6_4.5.1+git230720-4ubuntu2.5_arm64.deb', 'ad5d903a4523806cb24e5c0895272b56940d4239618149c7ca6bc58f25c4f2aa', 192300),
    ('pool/main/libw/libwebp/libwebp7_1.3.2-0.4build3_arm64.deb', '528e8ceaeb592c368288a78255bb6eb257d94a4b0dec4187b594537cdfee96aa', 191236),
    ('pool/main/libw/libwebp/libwebpmux3_1.3.2-0.4build3_arm64.deb', '9bbb0b872fc59f84609b1a0cba524b13b401689c1ceaa93fb3edb47eb1d0439e', 24982),
)

CORE = ('tesseract-ocr', 'libtesseract5', 'liblept5', 'libgif7', 'tesseract-ocr-eng', 'tesseract-ocr-osd')


def _home_engine(root, source):
    root = Path(root)
    exe = root / 'usr/bin/tesseract'
    if not exe.is_file():
        return None
    env = dict(os.environ)
    libs = [str(p) for p in sorted((root / 'usr/lib').glob('*-linux-gnu*')) if p.is_dir()] + [str(root / 'usr/lib')]
    env['LD_LIBRARY_PATH'] = ':'.join(libs + ([env['LD_LIBRARY_PATH']] if env.get('LD_LIBRARY_PATH') else []))
    data = sorted(root.glob('usr/share/tesseract-ocr/*/tessdata'))
    if data:
        env['TESSDATA_PREFIX'] = str(data[-1])
    return {'bin': str(exe), 'env': env, 'from': source}


def engine(own_home=None):
    """{'bin', 'env', 'from'} or None: FROSTLINE_OCR_HOME, else PATH, else own_home (the state's fetched copy)."""
    home = os.environ.get('FROSTLINE_OCR_HOME')
    if home:
        e = _home_engine(home, 'FROSTLINE_OCR_HOME')
        if e:
            return e
    exe = shutil.which('tesseract')
    if exe:
        return {'bin': exe, 'env': dict(os.environ), 'from': 'PATH'}
    return _home_engine(own_home, 'fetched') if own_home else None


def _missing(packages):
    out = []
    for p in packages:
        r = subprocess.run(['dpkg-query', '-W', '-f=${Status}', p], capture_output=True, text=True)
        if 'install ok installed' not in r.stdout:
            out.append(p)
    return out


def _fetch_pinned(dest):
    import hashlib, urllib.request
    for path, digest, size in PINNED:
        with urllib.request.urlopen(PORTS + path, timeout=60) as r:
            data = r.read(size + 1)
        if len(data) != size or hashlib.sha256(data).hexdigest() != digest:
            raise ValueError('%s does not match its pin' % path.rsplit('/', 1)[-1])
        (Path(dest) / path.rsplit('/', 1)[-1]).write_bytes(data)


def fetch(home, note=None):
    """canon4.16: unpack Tesseract into HOME without root. Returns the engine or raises LookupError (with the reason)."""
    import fcntl
    home = Path(home)
    home.parent.mkdir(parents=True, exist_ok=True)
    with open(str(home) + '.lock', 'w') as lk:
        fcntl.flock(lk, fcntl.LOCK_EX)
        e = _home_engine(home, 'fetched')
        if e:
            return e
        if not shutil.which('apt-get') or not shutil.which('dpkg'):
            raise LookupError('no OCR engine and no apt-get/dpkg to fetch one: set FROSTLINE_OCR_HOME to an unpacked tesseract '
                              'package root, or put tesseract on PATH')
        if note:
            note('Fetching the OCR engine (Tesseract, about 30 MB, once)')
        t0 = time.time()
        r = subprocess.run(['apt-cache', 'depends', '--recurse', '--no-recommends', '--no-suggests', '--no-conflicts', '--no-breaks',
                            '--no-replaces', '--no-enhances', '--no-pre-depends', 'libtesseract5', 'liblept5', 'tesseract-ocr-eng',
                            'tesseract-ocr-osd'], capture_output=True, text=True, timeout=60)
        closure = sorted({ln.strip() for ln in r.stdout.splitlines() if ln and not ln.startswith(' ') and '<' not in ln})
        want = sorted(set(CORE) | set(_missing([p for p in closure if p.startswith('lib')])))
        stage = Path(tempfile.mkdtemp(prefix='ocr.', dir=str(home.parent)))
        try:
            debs = stage / 'debs'
            debs.mkdir()
            for attempt in range(3):   # canon4.16: a fresh machine's apt state can be briefly unusable
                d = subprocess.run(['apt-get', 'download', '-q'] + want, cwd=str(debs), capture_output=True, text=True, timeout=600)
                if not d.returncode:
                    break
                time.sleep(10)
            if d.returncode:   # canon4.16: apt has no lists for these (fresh image): the pinned set, sha256-checked
                errs = [ln for ln in d.stderr.splitlines() if ln.startswith('E:')] or d.stderr.strip().splitlines()[-1:] or ['failed']
                for f in debs.glob('*.deb'):
                    f.unlink()
                try:
                    _fetch_pinned(debs)
                except (OSError, ValueError) as e:
                    raise LookupError('could not fetch the OCR engine (apt-get download: %s; %s: %s); set FROSTLINE_OCR_HOME instead'
                                      % ('; '.join(errs[:2])[:200], PORTS, e))
            root = stage / 'root'
            for deb in sorted(debs.glob('*.deb')):
                subprocess.run(['dpkg', '-x', str(deb), str(root)], check=True, capture_output=True, timeout=300)
            e = _home_engine(root, 'fetched')
            if not e:
                raise LookupError('the fetched packages hold no usr/bin/tesseract')
            v = subprocess.run([e['bin'], '--version'], env=e['env'], capture_output=True, text=True, timeout=30)
            if v.returncode:
                raise LookupError('the fetched tesseract does not run: %s' % (v.stderr or v.stdout).strip()[-200:])
            (root / 'frostline-ocr.json').write_text('{"packages": %d, "seconds": %.1f}\n' % (len(want), time.time() - t0))
            os.rename(root, home)
        finally:
            shutil.rmtree(stage, ignore_errors=True)
        return _home_engine(home, 'fetched')


def _images(raw, w, h):
    """[(tag, grayscale bytes, w, h, scale)]: gray (+ local contrast with PIL) at SCALE (PIL, else numpy, else 1x)"""
    try:
        from PIL import Image, ImageChops, ImageFilter, ImageOps
        up = Image.frombytes('RGBA', (w, h), raw).convert('RGB').resize((w * SCALE, h * SCALE), Image.LANCZOS)
        d = ImageChops.difference(up, up.filter(ImageFilter.BoxBlur(30)))
        r, g, b = d.split()
        lc = ImageOps.autocontrast(ImageOps.invert(ImageChops.lighter(ImageChops.lighter(r, g), b)), cutoff=1)
        return [('g', up.convert('L').tobytes(), w * SCALE, h * SCALE, SCALE), ('c', lc.tobytes(), w * SCALE, h * SCALE, SCALE)]
    except ImportError:
        return [('g',) + _gray(raw, w, h, False)]


def _gray(raw, w, h, invert):
    """grayscale bytes without PIL (numpy at SCALE, else 1x pure Python) -> (bytes, w, h, scale)"""
    try:
        import numpy as np
        a = np.frombuffer(raw, dtype=np.uint8).reshape(h, w, 4)[:, :, :3].astype(np.float32)
        g = (a[:, :, 0] * 0.299 + a[:, :, 1] * 0.587 + a[:, :, 2] * 0.114).clip(0, 255).astype(np.uint8)
        if invert:
            g = 255 - g
        g = np.repeat(np.repeat(g, SCALE, axis=0), SCALE, axis=1)
        return g.tobytes(), w * SCALE, h * SCALE, SCALE
    except ImportError:
        pass
    out = bytearray(w * h)
    for i in range(w * h):
        r, g, b = raw[4 * i], raw[4 * i + 1], raw[4 * i + 2]
        v = (r * 299 + g * 587 + b * 114) // 1000
        out[i] = 255 - v if invert else v
    return bytes(out), w, h, 1


def _tsv(eng, path, psm, timeout):
    env = dict(eng['env'], OMP_THREAD_LIMIT='1')
    p = subprocess.run([eng['bin'], str(path), 'stdout', '--psm', str(psm), '--oem', '1', '-l', 'eng', '--dpi', str(72 * SCALE), 'tsv'],
                       capture_output=True, text=True, timeout=timeout, env=env)
    if p.returncode != 0:
        raise RuntimeError('tesseract exit %d: %s' % (p.returncode, p.stderr.strip()[-300:]))
    return p.stdout


def _words(tsv, scale, tag):
    out = []
    for line in tsv.splitlines()[1:]:
        f = line.split('\t')
        if len(f) < 12 or f[0] != '5':
            continue
        text = f[11].strip()
        try:
            conf = float(f[10])
        except ValueError:
            continue
        if not text or conf < 0:
            continue
        x, y, w, h = (int(v) / scale for v in f[6:10])
        out.append({'text': text, 'conf': conf, 'box': [x, y, w, h], 'pass': tag})
    return out


def _overlap(a, b):
    """intersection over the smaller box"""
    ax1, ay1, bx1, by1 = a[0] + a[2], a[1] + a[3], b[0] + b[2], b[1] + b[3]
    iw, ih = min(ax1, bx1) - max(a[0], b[0]), min(ay1, by1) - max(a[1], b[1])
    if iw <= 0 or ih <= 0:
        return 0.0
    return iw * ih / max(1e-6, min(a[2] * a[3], b[2] * b[3]))


def _same_word(a, b):
    """lab 4 L4-0112: two passes' readings of one word, not two words whose boxes overlap. Tesseract can box a word over
    its neighbour (MEASURED: Mastodon's white-on-green "Log In": local contrast psm 3 boxed "Log" across "In", both at
    confidence 80, and the overlap rule dropped "In", so `tap --text "Log In"` found only "Log"). Overlapping words of
    different text both stay only at comparable confidence (within 80%): a weak reading over a strong word is still noise
    (MEASURED: "ih" at 40 over CompatProbe's "2/119" at 97 split its title line)."""
    a, b = norm(a).replace(' ', ''), norm(b).replace(' ', '')
    if not a or not b:
        return True
    return a in b or b in a or difflib.SequenceMatcher(None, a, b).ratio() >= 0.5


def _lines(words):
    """rows of words (vertical centres within half a text height), split where the gap exceeds one text height"""
    rows = []
    for wd in sorted(words, key=lambda x: x['box'][1] + x['box'][3] / 2):
        yc, h = wd['box'][1] + wd['box'][3] / 2, wd['box'][3]
        row = next((r for r in rows if abs(r['yc'] - yc) <= 0.5 * max(h, r['h'])), None)
        if row is None:
            rows.append({'yc': yc, 'h': h, 'w': [wd]})
        else:
            row['w'].append(wd)
            row['h'] = sorted(x['box'][3] for x in row['w'])[len(row['w']) // 2]
    out = []
    for r in rows:
        ws = sorted(r['w'], key=lambda x: x['box'][0])
        seg = [ws[0]]
        for wd in ws[1:]:
            prev = seg[-1]
            if wd['box'][0] - (prev['box'][0] + prev['box'][2]) > 1.0 * r['h']:
                out.append(seg)
                seg = []
            seg.append(wd)
        out.append(seg)
    return out


def read(raw, w, h, timeout=20.0, own_home=None, note=None):
    """OCR one RGBA frame -> {'lines': [{'text', 'conf', 'box', 'words': [...]}, ...], 'ms', 'engine'} (points).
    own_home: the state's engine copy, fetched here on first use unless FROSTLINE_OCR_FETCH=0."""
    eng = engine(own_home)
    if not eng and own_home and os.environ.get('FROSTLINE_OCR_FETCH', '1') != '0':
        eng = fetch(own_home, note)
    if not eng:
        raise LookupError('no OCR engine: set FROSTLINE_OCR_HOME to an unpacked tesseract package root, or put tesseract on PATH')
    t0 = time.time()
    with tempfile.TemporaryDirectory(prefix='frostline-ocr-') as tmp:
        jobs = []
        for tag, g, gw, gh, sc in _images(raw, w, h):
            p = Path(tmp) / ('%s.pgm' % tag)
            p.write_bytes(b'P5\n%d %d\n255\n' % (gw, gh) + g)
            jobs += [(p, psm, sc, '%s%d' % (tag, psm)) for psm in (3, 11)]
        with ThreadPoolExecutor(len(jobs)) as ex:
            tsvs = list(ex.map(lambda j: (_tsv(eng, j[0], j[1], timeout), j[2], j[3]), jobs))
    words = []
    for tsv, sc, tag in tsvs:
        for wd in _words(tsv, sc, tag):
            if not re.search(r'\w', wd['text']) or (wd['conf'] < MIN_CONF and not re.search(r'[A-Za-z0-9]{3}', wd['text'])):
                continue   # punctuation-only noise (textures, icons) would split lines
            dup = next((o for o in words if _overlap(o['box'], wd['box']) > 0.6 and (_same_word(o['text'], wd['text'])
                        or min(o['conf'], wd['conf']) < 0.8 * max(o['conf'], wd['conf']))), None)
            if dup is None:
                words.append(wd)
            elif wd['conf'] > dup['conf']:
                words[words.index(dup)] = wd
    out = []
    for ws in _lines(words):
        x0 = min(x['box'][0] for x in ws); y0 = min(x['box'][1] for x in ws)
        x1 = max(x['box'][0] + x['box'][2] for x in ws); y1 = max(x['box'][1] + x['box'][3] for x in ws)
        out.append({'text': ' '.join(x['text'] for x in ws), 'conf': round(min(x['conf'] for x in ws), 1),
                    'box': [round(x0, 1), round(y0, 1), round(x1 - x0, 1), round(y1 - y0, 1)], 'words': ws})
    out.sort(key=lambda ln: (round(ln['box'][1] / 6), ln['box'][0]))
    return {'lines': out, 'ms': round((time.time() - t0) * 1000), 'engine': eng['from']}


def norm(s):
    s = unicodedata.normalize('NFKC', s or '').casefold()
    s = s.replace('’', "'").replace('‘', "'").replace('“', '"').replace('”', '"')
    s = ''.join(ch for ch in unicodedata.normalize('NFKD', s) if not unicodedata.combining(ch))
    return s


def tokens(s):
    return [t for t in (re.sub(r"^[^\w]+|[^\w]+$", '', x) for x in norm(s).split()) if t]


def _span(ws, i, j):
    b = [w['box'] for w in ws[i:j]]
    x0 = min(x[0] for x in b); y0 = min(x[1] for x in b)
    x1 = max(x[0] + x[2] for x in b); y1 = max(x[1] + x[3] for x in b)
    return {'text': ' '.join(w['text'] for w in ws[i:j]), 'conf': round(min(w['conf'] for w in ws[i:j]), 1),
            'box': [round(x0, 1), round(y0, 1), round(x1 - x0, 1), round(y1 - y0, 1)],
            'c': [round((x0 + x1) / 2, 1), round((y0 + y1) / 2, 1)]}


def find(lines, target, contains=False):
    """matches of target in OCR lines: exact first; else contains (substring of a line); else fuzzy. Each: text, conf, box,
    c, how. Deduplicated by centre (10 pt)."""
    want = tokens(target)
    if not want:
        return []
    exact, sub, fuzzy = [], [], []
    joined = ' '.join(want)
    for ln in lines:
        ws = ln['words']
        # one-character tokens that are not part of the target are OCR noise ("Add e environment", MEASURED T3 Code)
        tk = [[t for t in tokens(w['text']) if len(t) > 1 or t in want] for w in ws]
        flat = [' '.join(t) for t in tk]
        n = len(want)
        for i in range(len(ws)):
            # exact: the words i.. spell the target (a word may hold several tokens, e.g. "Sign-in")
            acc, j = [], i
            while j < len(ws) and len(acc) < n:
                acc += tk[j]
                j += 1
            if acc == want:
                exact.append(dict(_span(ws, i, j), how='exact'))
            else:   # a word split by OCR ("Cre ate account", MEASURED Bluesky): the same letters without spaces
                glued, k = '', i
                while k < len(ws) and k < i + n + 2 and len(glued) < len(''.join(want)):
                    glued += ''.join(tk[k])
                    k += 1
                if glued == ''.join(want) and k - i > n:
                    exact.append(dict(_span(ws, i, k), how='exact-joined'))
            if contains:   # the shortest run of words starting at i whose text holds the target
                for k in range(i + 1, len(ws) + 1):
                    if joined in ' '.join(flat[i:k]):
                        if joined not in ' '.join(flat[i + 1:k]):
                            sub.append(dict(_span(ws, i, k), how='contains'))
                        break
            if len(joined) >= 3:   # same word count, every word close (MEASURED: a looser window matched T3 Code's
                # "Add an environment" paragraph for the garbled "Add environment" button: a wrong-place tap)
                j, got = i, []
                while j < len(ws) and len(got) < n:
                    got += tk[j]
                    j += 1
                if len(got) == n and got != want:
                    per = [difflib.SequenceMatcher(None, a, b).ratio() for a, b in zip(got, want)]
                    r = difflib.SequenceMatcher(None, ' '.join(got), joined).ratio()
                    if r >= FUZZY and min(per) >= 0.75:
                        fuzzy.append(dict(_span(ws, i, j), how='fuzzy', ratio=round(r, 2)))
    pool = exact or sub or sorted(fuzzy, key=lambda m: -m['ratio'])
    out = []
    for m in pool:
        if not any(abs(m['c'][0] - o['c'][0]) < 10 and abs(m['c'][1] - o['c'][1]) < 10 for o in out):
            out.append(m)
    return out
