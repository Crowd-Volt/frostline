#!/usr/bin/env python3
"""Mac simulator vs Linux gallery for one scoreboard run (lab 4 L4-0126).

  mac_vs_linux.py --run RESULTS/<ts>.json --mac-root MIRROR [--refs mac-refs.json] [--out G.html] [--png G.png]

One card per scored app (probes are left out): name, framework, the run's usable/core result, a plain-English status,
and the Mac reference beside the run's Linux screenshot of the same screen, with a similarity score where the two
frames show the same screen state. Apps with no Mac screen say so; nothing is substituted. The HTML embeds every
image (one self-contained file); the PNG is a contact sheet of the same pairs.
Needs Pillow and numpy.
"""
import argparse
import base64
import html
import io
import json
import sys
import tarfile
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFont

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(Path(__file__).resolve().parent))
import device_size  # noqa: E402

W1, H1 = device_size.DEFAULT   # 1x points; build() sets them from the run's own screenshots (detect_size) or --points
_tars = {}


def detect_size(run_dir):
    """points (W, H) of a scoreboard run, lab 4 t117: the run's own screenshots' pixel size (the kit renders 3x) mapped
    onto the supported sizes; 402x874 when nothing in the run says otherwise (every run before the sizes work)"""
    for p in sorted(Path(run_dir).glob('*/*.png')):
        try:
            with Image.open(p) as im:
                pw, ph = im.size
        except OSError:
            continue
        for cand in ((round(pw / 3), round(ph / 3)), (pw, ph)):
            if cand in device_size.KNOWN:
                return cand
    return device_size.DEFAULT


# ---- images ------------------------------------------------------------------------------------------------------
def load_mac(root, ref, w1tar):
    ref = ref.replace('{w1tar}', w1tar)
    if ref.startswith('tar:'):
        arc, member = ref[4:].rsplit(':', 1)
        if arc not in _tars:
            _tars[arc] = tarfile.open(root / arc)
        f = _tars[arc].extractfile(member)
        return Image.open(io.BytesIO(f.read())).convert('RGB'), ref
    return Image.open(root / ref).convert('RGB'), ref


def norm(im):
    return im if im.size == (W1, H1) else im.resize((W1, H1), Image.LANCZOS)


def similarity(a, b):
    """SSIM (7x7 box windows, grey) and mean absolute error, both on the 1x frame below the status bar (its own height
    per device size, device_size.status_bar_pt)."""
    rows = device_size.status_bar_pt((W1, H1))
    A = np.asarray(norm(a), dtype=np.float64)[rows:]
    B = np.asarray(norm(b), dtype=np.float64)[rows:]
    mae = float(np.abs(A - B).mean())
    ga = A @ np.array([0.299, 0.587, 0.114])
    gb = B @ np.array([0.299, 0.587, 0.114])
    k = 7

    def box(x):
        c = np.cumsum(np.cumsum(np.pad(x, ((1, 0), (1, 0))), axis=0), axis=1)
        return (c[k:, k:] - c[:-k, k:] - c[k:, :-k] + c[:-k, :-k]) / (k * k)

    ma, mb = box(ga), box(gb)
    va, vb, cov = box(ga * ga) - ma * ma, box(gb * gb) - mb * mb, box(ga * gb) - ma * mb
    c1, c2 = (0.01 * 255) ** 2, (0.03 * 255) ** 2
    ssim = ((2 * ma * mb + c1) * (2 * cov + c2)) / ((ma * ma + mb * mb + c1) * (va + vb + c2))
    return round(float(ssim.mean()), 3), round(mae, 1)


def band(s):
    if s is None:
        return ''
    return 'close match' if s >= 0.85 else 'same screen, visible differences' if s >= 0.65 else 'large differences'


def uri(im, width=360, q=80):
    im = norm(im)
    im = im.resize((width, round(H1 * width / W1)), Image.LANCZOS)
    buf = io.BytesIO()
    im.save(buf, 'JPEG', quality=q, optimize=True, progressive=True)
    return 'data:image/jpeg;base64,' + base64.b64encode(buf.getvalue()).decode()


# ---- run results -------------------------------------------------------------------------------------------------
def state(r):
    if not r or not r.get('usable'):
        return 'down'
    c = r.get('core')
    if c == 'pass':
        return 'works'
    if c == 'gated':
        return 'gated'
    return 'core-fail'


def auto_plain(r):
    st = state(r)
    if r is None:
        return 'Not in this run.'
    if st == 'works':
        return 'Works: opens, and the core flow passes (%s/%s steps).' % (r.get('steps_ok'), r.get('steps_total'))
    if st == 'gated':
        return 'Opens. The core flow needs %s this lab does not have (the steps before it pass).' % {
            'hardware': 'hardware', 'backend': 'a server', 'login': 'an account'}.get(r.get('gate'), 'something')
    if st == 'core-fail':
        return 'Opens, but the core flow stops: %s.' % (r.get('core_why') or '?')[:140]
    return 'Not usable on Linux: %s.' % ((r.get('usable_detail') or {}).get('why') or r.get('launch_error') or '?')[:140]


STATE_TXT = {'works': ('Usable', 'Core flow passes'), 'gated': ('Usable', 'Core flow gated'),
             'core-fail': ('Usable', 'Core flow fails'), 'down': ('Not usable', 'Core flow not run')}


# ---- build -------------------------------------------------------------------------------------------------------
def build(a):
    global W1, H1
    if a.points:
        W1, H1 = a.points
    run = json.loads(Path(a.run).read_text())
    run_dir = Path(a.run).with_suffix('')
    if not a.points:
        W1, H1 = detect_size(run_dir)
    refs = json.loads(Path(a.refs).read_text())
    reg = {x['name']: x for x in json.loads(Path(a.apps).read_text())['apps']}
    rows = {r['app']: r for r in run.get('final') or []}
    alt = {}   # --frames-run: settled usable frames from a run with L4-0126, for a results run that predates it
    if a.frames_run:
        frun = json.loads(Path(a.frames_run).read_text())
        fdir = Path(a.frames_run).with_suffix('')
        for r in frun.get('final') or []:
            if r.get('usable') and (r.get('usable_detail') or {}).get('frame') == 'settled' and (fdir / r['app'] / 'usable.png').exists():
                alt[r['app']] = (fdir / r['app'] / 'usable.png', frun['ts'])
    root = Path(a.mac_root).expanduser()
    w1tar = refs.get('w1tar', '')
    sources = refs.get('sources') or []

    def source_label(ref):
        ref = (ref or '').replace('{w1tar}', w1tar)
        return next((lab for pre, lab in sources if ref.startswith(pre.replace('{w1tar}', w1tar))), 'Mac simulator')
    cards, warnings = [], []
    for e in refs['apps']:
        app = e['app']
        if reg.get(app, {}).get('category', 'app') != 'app':
            continue
        r = rows.get(app)
        st = state(r)
        pairs = e.get('pairs') or [{'title': None, 'mac': e.get('mac'), 'linux': e.get('linux', 'usable'),
                                    'score': e.get('score', True), 'score_why': e.get('score_why'), 'note': e.get('note')}]
        out = []
        for p in pairs:
            item = {'title': p.get('title'), 'note': p.get('note'), 'mac': None, 'linux': None, 'device': None, 'score': None}
            mac = None
            if p.get('mac'):
                try:
                    mac, src = load_mac(root, p['mac'], w1tar)
                    item['mac'] = uri(mac)
                    item['mac_src'] = src
                    item['mac_cap'] = 'Mac simulator, %s' % source_label(p['mac'])
                except (OSError, KeyError) as ex:
                    warnings.append('%s: Mac ref %s unreadable (%s)' % (app, p['mac'], ex))
            lin = None
            lp = run_dir / app / ('%s.png' % p.get('linux', 'usable'))
            settled_now = ((r or {}).get('usable_detail') or {}).get('frame') == 'settled'
            if r and r.get('usable') and p.get('linux', 'usable') == 'usable' and not settled_now and app in alt:
                lp = alt[app][0]
                lin = Image.open(lp).convert('RGB')
                item['linux_cap'] = 'Linux (ours), settled frame, run %s' % alt[app][1].split('Z-', 1)[-1]
            elif r and r.get('usable') and lp.exists():
                lin = Image.open(lp).convert('RGB')
            elif r and p.get('linux', 'usable') == 'usable' and (run_dir / app / 'last.png').exists() and r.get('launch') == 'ui':
                lin = Image.open(run_dir / app / 'last.png').convert('RGB')   # alive, but not usable: show what it shows
            elif lp.exists() and p.get('linux') not in (None, 'usable'):
                lin = Image.open(lp).convert('RGB')
            if lin is not None:
                item['linux'] = uri(lin)
                item['linux_src'] = str(lp)
            if p.get('device'):
                try:
                    dv, _ = load_mac(root, p['device'], w1tar)
                    item['device'] = uri(dv)
                except OSError as ex:
                    warnings.append('%s: device ref unreadable (%s)' % (app, ex))
            if mac is not None and lin is not None:
                if p.get('score', True) is not False:
                    item['score'], item['mae'] = similarity(mac, lin)
                else:
                    item['score_why'] = p.get('score_why')
            item['_mac_im'], item['_lin_im'] = mac, lin
            out.append(item)
        plain = (e.get('plain') or {}).get(st) or auto_plain(r)
        cards.append({'app': app, 'title': e.get('title', app), 'framework': reg.get(app, {}).get('framework', ''),
                      'state': st, 'row': r, 'plain': plain, 'pairs': out, 'mac_why': e.get('mac_why'),
                      'mac_valid': reg.get(app, {}).get('mac_valid', True) is not False, 'mac_valid_why': reg.get(app, {}).get('mac_valid_why'),
                      'steps': '%s/%s' % (r.get('steps_ok'), r.get('steps_total')) if r and r.get('steps_total') else None})
    missing = sorted(set(a_ for a_, x in reg.items() if x.get('category', 'app') == 'app') - {c['app'] for c in cards})
    for m in missing:
        warnings.append('%s: in apps.json but not in mac-refs.json (no card)' % m)
    return run, cards, warnings


# ---- HTML --------------------------------------------------------------------------------------------------------
CSS = """
:root{--bg:#f4f3ee;--surface:#fbfaf6;--surface-2:#ebeae3;--ink:#171816;--ink-2:#4b4d48;--good:#157a4b;--good-soft:rgba(21,122,75,.12);
--warn:#8a5a12;--warn-soft:rgba(138,90,18,.12);--bad:#b3261e;--bad-soft:rgba(179,38,30,.10);--info:#1d5fa8;--info-soft:rgba(29,95,168,.12);
--font:"Inter",ui-sans-serif,system-ui,-apple-system,"Segoe UI",Roboto,sans-serif;color-scheme:light}
@media (prefers-color-scheme:dark){:root:not([data-theme="light"]){--bg:#131412;--surface:#1b1c1a;--surface-2:#242622;--ink:#ecebe4;--ink-2:#b4b3ab;
--good:#4dbb85;--good-soft:rgba(77,187,133,.16);--warn:#e0a24a;--warn-soft:rgba(224,162,74,.16);--bad:#ef8a83;--bad-soft:rgba(239,138,131,.14);
--info:#74a9ee;--info-soft:rgba(116,169,238,.16);color-scheme:dark}}
:root[data-theme="dark"]{--bg:#131412;--surface:#1b1c1a;--surface-2:#242622;--ink:#ecebe4;--ink-2:#b4b3ab;--good:#4dbb85;--good-soft:rgba(77,187,133,.16);
--warn:#e0a24a;--warn-soft:rgba(224,162,74,.16);--bad:#ef8a83;--bad-soft:rgba(239,138,131,.14);--info:#74a9ee;--info-soft:rgba(116,169,238,.16);color-scheme:dark}
html,body{overflow-x:clip}
body{margin:0;background:var(--bg);color:var(--ink);font:460 14px/20px var(--font);letter-spacing:-.09px;font-synthesis:none;-webkit-font-smoothing:antialiased;
padding:24px max(16px,env(safe-area-inset-right)) 48px max(16px,env(safe-area-inset-left))}
h1,h2,h3{font-size:100%;font-weight:400;margin:0;text-wrap:balance}
.wrap{max-width:1180px;margin:0 auto}
h1{font:500 19px/28px var(--font);letter-spacing:-.3px}
.meta{color:var(--ink-2);font:500 12px/16px var(--font);margin-top:4px}
.lede{max-width:720px;margin:12px 0 0}
.totals{display:flex;flex-wrap:wrap;gap:8px;margin:16px 0 8px}
.tot{background:var(--surface);border-radius:12px;padding:10px 14px}
.tot b{font:600 19px/28px var(--font);display:block}
.tot span{color:var(--ink-2);font:520 12px/16px var(--font)}
.filters{display:flex;flex-wrap:wrap;gap:6px;margin:16px 0}
.filters button{font:520 13px/20px var(--font);border:0;border-radius:999px;padding:6px 12px;background:var(--surface-2);color:var(--ink);cursor:pointer}
.filters button[aria-pressed="true"]{background:var(--ink);color:var(--bg)}
.filters button:focus-visible{outline:2px solid rgba(0,122,255,.5);outline-offset:2px}
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(340px,1fr));gap:12px;align-items:start}
.card.wide{grid-column:1/-1}
.wide .pairs{display:grid;grid-template-columns:repeat(auto-fill,minmax(340px,1fr));gap:4px 16px;align-items:start}
.card{background:var(--surface);border-radius:16px;padding:14px;min-width:0}
.card h2{font:600 15px/24px var(--font);letter-spacing:-.13px}
.fw{color:var(--ink-2);font:500 12px/16px var(--font)}
.pills{display:flex;flex-wrap:wrap;gap:6px;margin:8px 0}
.pill{font:520 12px/16px var(--font);border-radius:999px;padding:3px 9px}
.p-good{background:var(--good-soft);color:var(--good)}.p-warn{background:var(--warn-soft);color:var(--warn)}
.p-bad{background:var(--bad-soft);color:var(--bad)}.p-info{background:var(--info-soft);color:var(--info)}
.plain{margin:4px 0 10px}
.pair{margin-top:10px}
.pair h3{font:560 13px/20px var(--font);margin-bottom:6px}
.shots{display:grid;grid-template-columns:1fr 1fr;gap:8px}
.shots.three{grid-template-columns:1fr 1fr 1fr}
figure{margin:0;min-width:0}
figure img{display:block;width:100%;height:auto;border-radius:12px;background:var(--surface-2);aspect-ratio:402/874}
figcaption{font:520 12px/16px var(--font);color:var(--ink-2);margin-top:4px}
.none{aspect-ratio:402/874;border-radius:12px;background:var(--surface-2);display:flex;align-items:center;justify-content:center;
padding:12px;text-align:center;color:var(--ink-2);font:500 12px/16px var(--font)}
.score{margin-top:8px;font:520 13px/20px var(--font)}
.score span{color:var(--ink-2);font-weight:500}
.note{color:var(--ink-2);font:500 12px/16px var(--font);margin-top:6px}
.foot{color:var(--ink-2);font:500 12px/16px var(--font);margin-top:24px;max-width:760px}
.foot p{margin:6px 0}
@media (max-width:420px){.grid{grid-template-columns:1fr}.shots.three{grid-template-columns:1fr 1fr}}
"""

JS = """
const buttons=[...document.querySelectorAll('.filters button')];
buttons.forEach(b=>b.addEventListener('click',()=>{
 buttons.forEach(x=>x.setAttribute('aria-pressed',x===b?'true':'false'));
 const f=b.dataset.f;
 document.querySelectorAll('.card').forEach(c=>{c.hidden=!(f==='all'||c.dataset.state===f||(f==='nomac'&&c.dataset.nomac==='1'))});
}));
"""


def pill_html(st, r):
    if r is None:   # L4-0128: an app in the registry but not in this run is not "not usable"
        return '<span class="pill p-info">Not in this run</span>'
    u, c = STATE_TXT[st]
    ucls = 'p-good' if st != 'down' else 'p-bad'
    ccls = {'works': 'p-good', 'gated': 'p-info', 'core-fail': 'p-warn', 'down': 'p-bad'}[st]
    return '<span class="pill %s">%s</span><span class="pill %s">%s</span>' % (ucls, u, ccls, c)


def fig(src, cap, alt):
    if src:
        return '<figure><img loading="lazy" src="%s" alt="%s"><figcaption>%s</figcaption></figure>' % (src, html.escape(alt), cap)
    return None


def mac_valid_summary(run, cards):
    """lab 4 L4-0136: the run's Mac-valid counts (the headline); a run JSON written before L4-0136 gets them from the cards"""
    s = run.get('summary') or {}
    if s.get('mac_valid'):
        return s['mac_valid']
    keep = [c['row'] for c in cards if c['mac_valid'] and c['row']]
    u, k = sum(1 for r in keep if r.get('usable')), sum(1 for r in keep if r.get('core') == 'pass')
    n = len(keep)
    return {'apps': n, 'usable': u, 'usable_pct': round(100.0 * u / n, 1) if n else None, 'core_pass': k,
            'core_pct': round(100.0 * k / n, 1) if n else None, 'excluded': sorted(c['app'] for c in cards if not c['mac_valid'])}


def render_html(run, cards, a):
    s = run.get('summary') or {}
    mv = mac_valid_summary(run, cards)
    E = html.escape
    n_scored = sum(1 for c in cards for p in c['pairs'] if p['score'] is not None)
    n_nomac = sum(1 for c in cards if not any(p['mac'] for p in c['pairs']))
    counts = {k: sum(1 for c in cards if c['state'] == k) for k in STATE_TXT}
    ts = run['ts']
    out = ['<!doctype html><html lang="en"><head><meta charset="utf-8">',
           '<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">',
           '<title>Mac vs Linux</title>',
           '<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Inter:wght@100..900&display=swap">',
           '<style>%s</style></head><body><div class="wrap">' % CSS.replace('402/874', '%d/%d' % (W1, H1)),
           '<h1>Mac simulator vs Linux, %d apps</h1>' % len(cards),
           '<div class="meta">Linux: scoreboard run %s on %s, %s devices, kit recipe %s. Mac: iOS 26.5 (23F77) simulator captures from waves 1 to 3 and the React Native app glass parity.%s</div>'
           % (E(ts), E(str(run.get('host'))), run.get('devices'), E(str(run.get('recipe'))),
              (' Cards captioned "settled frame" show the same screen from run %s, which waits for the screen to stop moving before its screenshot.'
               % E(json.loads(Path(a.frames_run).read_text())['ts'])) if a.frames_run else ''),
           '<p class="lede">Each card puts the Mac simulator screenshot of an app next to our Linux screenshot of the same screen, '
           'taken at the scoreboard\'s usable step unless the card says otherwise. Where no Mac screenshot of the app exists, the card says why. '
           'The similarity score (1.00 means identical) is shown only when both frames show the same screen state.</p>',
           '<div class="totals">',
           '<div class="tot"><b>%s/%s</b><span>usable on Linux, Mac-valid builds (%s%%, bar 90%%)</span></div>' % (mv.get('usable'), mv.get('apps'), mv.get('usable_pct')),
           '<div class="tot"><b>%s/%s</b><span>core flow passes, Mac-valid builds (%s%%, bar 80%%)</span></div>' % (mv.get('core_pass'), mv.get('apps'), mv.get('core_pct')),
           '<div class="tot"><b>%s/%s</b><span>all builds: usable (%s%%); core %s/%s (%s%%)</span></div>' % (
               s.get('usable'), s.get('apps'), s.get('usable_pct'), s.get('core_pass'), s.get('apps'), s.get('core_pct_all')),
           '<div class="tot"><b>%d</b><span>screen pairs scored</span></div>' % n_scored,
           '<div class="tot"><b>%d</b><span>apps with no Mac screen</span></div>' % n_nomac,
           '</div><div class="filters" role="group" aria-label="Filter apps">',
           '<button data-f="all" aria-pressed="true">All %d</button>' % len(cards),
           '<button data-f="works" aria-pressed="false">Works %d</button>' % counts['works'],
           '<button data-f="core-fail" aria-pressed="false">Core flow fails %d</button>' % counts['core-fail'],
           '<button data-f="gated" aria-pressed="false">Gated %d</button>' % counts['gated'],
           '<button data-f="down" aria-pressed="false">Not usable %d</button>' % counts['down'],
           '<button data-f="nomac" aria-pressed="false">No Mac screen %d</button>' % n_nomac,
           '</div><div class="grid">']
    for c in cards:
        nomac = not any(p['mac'] for p in c['pairs'])
        wide = len(c['pairs']) > 1
        out.append('<article class="card%s" id="app-%s" data-state="%s" data-nomac="%d">' % (' wide' if wide else '', E(c['app']), c['state'], nomac))
        out.append('<h2>%s</h2><div class="fw">%s</div>' % (E(c['title']), E(c['framework'])))
        out.append('<div class="pills">%s%s</div>' % (pill_html(c['state'], c['row']),
                                                      ('<span class="pill p-info">%s steps</span>' % c['steps']) if c['steps'] else ''))
        out.append('<p class="plain">%s</p>' % E(c['plain']))
        if not c['mac_valid']:   # lab 4 L4-0136
            out.append('<div class="note">Not a Mac-valid build, so not in the headline: %s.</div>' % E(c.get('mac_valid_why') or ''))
        out.append('<div class="pairs">')
        for p in c['pairs']:
            out.append('<div class="pair">')
            if p['title']:
                out.append('<h3>%s</h3>' % E(p['title']))
            three = bool(p.get('device'))
            cells = []
            cells.append(fig(p['mac'], E(p.get('mac_cap') or 'Mac simulator'), c['title'] + ' on the Mac simulator')
                         or '<div class="none">No Mac screen. %s</div>' % E(c.get('mac_why') or 'No Mac capture of this screen.'))
            cells.append(fig(p['linux'], E(p.get('linux_cap') or 'Linux (ours)'), c['title'] + ' on Linux')
                         or ('<div class="none">No Linux screen: the app exits before its first frame.</div>' if c['row'] is not None
                             else '<div class="none">Not in this run.</div>'))
            if three:
                cells.append(fig(p['device'], "Founder's iPhone", c['title'] + " on the founder's iPhone"))
            out.append('<div class="shots%s">%s</div>' % (' three' if three else '', ''.join(cells)))
            if p['score'] is not None:
                out.append('<div class="score">Similarity %.2f <span>%s, mean pixel difference %.1f of 255</span></div>'
                           % (p['score'], band(p['score']), p['mae']))
            elif p.get('score_why'):
                out.append('<div class="note">No score: %s</div>' % E(p['score_why']))
            if p.get('note'):
                out.append('<div class="note">%s</div>' % E(p['note']))
            out.append('</div>')
        out.append('</div></article>')
    out.append('</div><div class="foot">')
    out.append('<p>How the score works: both frames are scaled to %d by %d points, the status bar is cut off, and a structural similarity index '
               '(SSIM, 7 by 7 windows, grey) is averaged over the rest. 0.85 and up is a close match. Live content, alerts and keyboards lower it.</p>'
               % (W1, H1))
    out.append('<p>Generated by scoreboard/tools/mac_vs_linux.py from %s and scoreboard/mac-refs.json.</p>' % E(Path(a.run).name))
    out.append('</div></div><script>%s</script></body></html>' % JS)
    return '\n'.join(out)


# ---- contact sheet -------------------------------------------------------------------------------------------------
def font(px, bold=False):
    names = ['DejaVuSans-Bold.ttf' if bold else 'DejaVuSans.ttf']
    for d in ('/usr/share/fonts/truetype/dejavu/', '/usr/share/fonts/dejavu/'):
        for n in names:
            try:
                return ImageFont.truetype(d + n, px)
            except OSError:
                pass
    return ImageFont.load_default()


def render_png(run, cards, path):
    tw, th = 138, 300
    cw, chh = 2 * tw + 30, th + 92
    cols = 6
    rows_n = (len(cards) + cols - 1) // cols
    head = 70
    im = Image.new('RGB', (cols * cw + 20, head + rows_n * chh + 20), '#f4f3ee')
    d = ImageDraw.Draw(im)
    s = run.get('summary') or {}
    d.text((20, 16), 'Mac simulator vs Linux: %d apps' % len(cards), font=font(22, True), fill='#171816')
    mv = mac_valid_summary(run, cards)
    d.text((20, 44), 'Linux run %s. Mac-valid builds: usable %s/%s, core flow %s/%s (all builds %s/%s, %s/%s). Left: Mac, right: Linux. Score = SSIM (1 = identical).'
           % (run['ts'], mv.get('usable'), mv.get('apps'), mv.get('core_pass'), mv.get('apps'), s.get('usable'), s.get('apps'),
              s.get('core_pass'), s.get('apps')), font=font(14), fill='#4b4d48')
    col = {'works': '#157a4b', 'gated': '#1d5fa8', 'core-fail': '#8a5a12', 'down': '#b3261e'}
    f13b, f12 = font(14, True), font(12)
    for i, c in enumerate(cards):
        x = 10 + (i % cols) * cw
        y = head + (i // cols) * chh
        d.rounded_rectangle([x, y, x + cw - 10, y + chh - 10], 12, fill='#fbfaf6')
        d.text((x + 10, y + 8), c['title'][:28], font=f13b, fill='#171816')
        d.text((x + 10, y + 28), '%s, %s' % STATE_TXT[c['state']] if c['row'] is not None else 'Not in this run', font=f12,
               fill=col[c['state']] if c['row'] is not None else '#1d5fa8')
        p = c['pairs'][0]
        for j, (img, alt) in enumerate(((p['_mac_im'], 'no Mac screen'), (p['_lin_im'], 'no Linux screen'))):
            bx = x + 10 + j * (tw + 8)
            by = y + 48
            if img is not None:
                im.paste(norm(img).resize((tw, th), Image.LANCZOS), (bx, by))
            else:
                d.rounded_rectangle([bx, by, bx + tw, by + th], 8, fill='#ebeae3')
                d.text((bx + tw / 2, by + th / 2), alt, font=f12, fill='#4b4d48', anchor='mm')
        sc = ('similarity %.2f' % p['score']) if p['score'] is not None else ('no score' if p['_mac_im'] is not None and p['_lin_im'] is not None else '')
        d.text((x + 10, y + 48 + th + 6), sc, font=f12, fill='#4b4d48')
    im.save(path, optimize=True)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--run', required=True, help='a scoreboard run JSON (its screenshots are in the same-named dir)')
    ap.add_argument('--mac-root', required=True, help='the main-lab mirror root (root-orchestration)')
    ap.add_argument('--refs', default=str(HERE / 'mac-refs.json'))
    ap.add_argument('--frames-run', help='a later run JSON whose settled usable frames replace an older run\'s unsettled ones')
    ap.add_argument('--apps', default=str(HERE / 'apps.json'))
    ap.add_argument('--out', default=str(HERE / 'gallery-mac-vs-linux.html'))
    ap.add_argument('--png', default=str(HERE / 'gallery-mac-vs-linux.png'))
    ap.add_argument('--points', help='screen points WxH (t117); default: from the run\'s own screenshots, else 402x874')
    a = ap.parse_args()
    if a.points:
        w, h = a.points.lower().split('x')
        a.points = (int(w), int(h))
        if a.points not in device_size.KNOWN:
            raise SystemExit('--points %s: %dx%d is not one of the supported sizes %s' % (a.points, *a.points, sorted(device_size.KNOWN)))
    run, cards, warnings = build(a)
    Path(a.out).write_text(render_html(run, cards, a))
    render_png(run, cards, a.png)
    scores = {c['app']: [p['score'] for p in c['pairs']] for c in cards}
    print(json.dumps({'ok': True, 'html': a.out, 'png': a.png, 'cards': len(cards), 'scores': scores, 'warnings': warnings}))
    return 0


if __name__ == '__main__':
    sys.exit(main())
