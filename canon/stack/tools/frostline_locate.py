"""frostline_locate.py (agent-loop lane): deterministic element locator over `look --only` rows.

Design: a private note section 7.
  - Deterministic scoring ONLY (no model fallback):
    label similarity (exact 1.0, case/accent/punctuation folded, contains, token overlap),
    role words (button, tab, field, switch, link, icon, back, text),
    position words (top, bottom, left, right, centre/center, quadrants by tap centre),
    relative anchor ("next to X", "near X", "below X", "above X", "left of X", "right of X"),
    and ordinals ("the first", "the second", ..., "the last").
  - Ambiguity rule (exact): resolves ONLY when best score >= 0.8 AND (best - runner_up) >= 0.2.
    Otherwise returns up to 5 candidates with `resolved: False, ambiguous: True` and acts on nothing.
"""
import math
import re
import unicodedata

RESOLVE_MIN = 0.8
RESOLVE_LEAD = 0.2
MAX_CANDIDATES = 5

ROLE_WORDS = {
    'button': 'button', 'buttons': 'button', 'btn': 'button',
    'tab': 'tab', 'tabs': 'tab',
    'field': 'field', 'fields': 'field', 'input': 'field', 'textbox': 'field', 'box': 'field',
    'switch': 'switch', 'toggle': 'switch',
    'link': 'link',
    'icon': 'icon', 'back': 'back',
    'text': 'text', 'label': 'text', 'heading': 'heading',
}
POS_WORDS = {
    'top': 'top', 'upper': 'top',
    'bottom': 'bottom', 'lower': 'bottom',
    'left': 'left',
    'right': 'right',
    'center': 'center', 'centre': 'center', 'middle': 'center',
}
ORDINAL_WORDS = {
    'first': 0, '1st': 0,
    'second': 1, '2nd': 1,
    'third': 2, '3rd': 2,
    'fourth': 3, '4th': 3,
    'fifth': 4, '5th': 4,
    'last': -1,
}
STOP_WORDS = {'the', 'a', 'an', 'of', 'at', 'in', 'on', 'to', 'by', 'for', 'row', 'item', 'control', 'element'}
REL_RE = re.compile(r'\b(next\s+to|near|beside|below|under|above|left\s+of|right\s+of)\s+(.+)$', re.I)


def fold(text):
    """case, accent and punctuation folded lowercase string"""
    if not text:
        return ''
    s = unicodedata.normalize('NFKD', str(text))
    s = ''.join(ch for ch in s if not unicodedata.combining(ch))
    s = re.sub(r'[^a-z0-9]+', ' ', s.lower()).strip()
    return s


def parse_query(query):
    """Extract deterministic hints (role, positions, ordinal, relative anchor, label text/tokens)."""
    raw = str(query or '').strip()
    rel, anchor = None, None
    head = raw
    m = REL_RE.search(raw)
    if m:
        rel = re.sub(r'\s+', ' ', m.group(1).lower()).strip()
        anchor = fold(m.group(2).strip(' "\''))
        head = raw[:m.start()].strip()

    full_folded = fold(head)
    toks = full_folded.split() if full_folded else []
    role = None
    positions = []
    ordinal = None
    label_toks = []
    for tok in toks:
        if tok in ORDINAL_WORDS and ordinal is None:
            ordinal = ORDINAL_WORDS[tok]
            continue
        if tok in POS_WORDS:
            pos = POS_WORDS[tok]
            if pos not in positions:
                positions.append(pos)
            continue
        if tok in ROLE_WORDS and role is None:
            role = ROLE_WORDS[tok]
            continue
        if tok in STOP_WORDS:
            continue
        label_toks.append(tok)

    # If stripping role/position left no label tokens and the query was a single word like "Back",
    # keep it as a fallback label candidate too (so a button literally labelled "Back" gets exact 1.0).
    if not label_toks and role == 'back':
        label_toks = ['back']
    return {
        'raw': raw,
        'full': fold(raw),
        'head': full_folded,
        'label': ' '.join(label_toks),
        'label_toks': label_toks,
        'role': role,
        'positions': positions,
        'ordinal': ordinal,
        'rel': rel,
        'anchor': anchor,
    }


def _label_score(row, parsed):
    """(score, reason) from label/desc matching, or (None, None) if query had no label text"""
    q_lab = parsed['label']
    q_toks = parsed['label_toks']
    if not q_lab:
        return None, None
    r_raw = row.get('label') or ''
    r_fold = fold(r_raw)
    d_fold = fold(row.get('desc') or '')
    if r_fold:
        if r_fold == q_lab or (parsed['full'] and r_fold == parsed['full']):
            return 1.0, 'exact label'
        r_toks = r_fold.split()
        if r_toks == q_toks:
            return 0.96, 'exact tokens'
        if q_lab in r_fold:
            ratio = min(1.0, len(q_lab) / max(1.0, float(len(r_fold))))
            return round(0.80 + 0.14 * ratio, 3), 'label contains'
        if len(r_fold) >= 3 and r_fold in q_lab:
            ratio = min(1.0, len(r_fold) / max(1.0, float(len(q_lab))))
            return round(0.76 + 0.14 * ratio, 3), 'query contains label'
        r_set, q_set = set(r_toks), set(q_toks)
        inter = r_set & q_set
        if inter:
            recall = len(inter) / float(len(q_set))
            jacc = len(inter) / float(len(r_set | q_set))
            return round(0.35 + 0.35 * recall + 0.20 * jacc, 3), 'token overlap'
    if d_fold:
        if q_lab in d_fold:
            return 0.72, 'desc contains'
        inter = set(d_fold.split()) & set(q_toks)
        if inter:
            return round(0.30 + 0.30 * (len(inter) / float(len(q_toks))), 3), 'desc overlap'
    return 0.0, None


def _role_match(row, want_role):
    """True/False/None for whether ROW matches requested role word."""
    if not want_role:
        return None
    r = row.get('role') or ''
    if want_role == 'heading':
        return bool(row.get('heading'))
    if want_role == 'icon':
        f = row.get('f')
        small = bool(f and f[2] <= 64 and f[3] <= 64)
        return r in ('button', 'tab') and (row.get('label') is None or small)
    if want_role == 'back':
        lab = fold(row.get('label') or '')
        c = row.get('c') or [200, 400]
        return r in ('button', 'tab') and ('back' in lab or (c[0] < 90 and c[1] < 130))
    if want_role == 'button':
        return r in ('button', 'tab', 'switch', 'link')
    return r == want_role


def _pos_fit(row, positions, w, h):
    """(matched_count, total_count, distance_bonus) for requested position words."""
    if not positions:
        return 0, 0, 0.0
    x, y = row['c'][0] / max(1.0, float(w)), row['c'][1] / max(1.0, float(h))
    hits = 0
    for p in positions:
        if p == 'top' and y < 0.38:
            hits += 1
        elif p == 'bottom' and y > 0.62:
            hits += 1
        elif p == 'left' and x < 0.42:
            hits += 1
        elif p == 'right' and x > 0.58:
            hits += 1
        elif p == 'center' and 0.22 <= x <= 0.78 and 0.22 <= y <= 0.78:
            hits += 1
    # Slight closeness preference toward the requested edge/corner
    tx = 0.0 if 'left' in positions else 1.0 if 'right' in positions else 0.5
    ty = 0.0 if 'top' in positions else 1.0 if 'bottom' in positions else 0.5
    dist = math.hypot(x - tx, y - ty)
    bonus = max(0.0, 0.06 * (1.0 - min(1.0, dist)))
    return hits, len(positions), bonus


def _find_anchor(rows, anchor_folded):
    if not anchor_folded:
        return None
    best, best_sc = None, 0.0
    a_toks = set(anchor_folded.split())
    for r in rows:
        lf = fold(r.get('label') or '')
        if not lf:
            continue
        if lf == anchor_folded:
            sc = 1.0
        elif anchor_folded in lf:
            sc = 0.85
        else:
            inter = set(lf.split()) & a_toks
            sc = 0.6 * (len(inter) / float(len(a_toks))) if inter else 0.0
        if sc > best_sc:
            best, best_sc = r, sc
    return best if best_sc >= 0.5 else None


def _box_dist(a, b):
    """Edge-to-edge distance between frames when both have `f`, else centre-to-centre distance."""
    fa, fb = a.get('f'), b.get('f')
    if fa and fb and len(fa) == 4 and len(fb) == 4:
        dx = max(0.0, fa[0] - (fb[0] + fb[2]), fb[0] - (fa[0] + fa[2]))
        dy = max(0.0, fa[1] - (fb[1] + fb[3]), fb[1] - (fa[1] + fa[3]))
        return math.hypot(dx, dy)
    return math.hypot(a['c'][0] - b['c'][0], a['c'][1] - b['c'][1])


def _rel_score(row, anchor, rel, w, h):
    """Proximity + directional fit relative to ANCHOR (box edge distance when frames exist)."""
    if anchor is None or row is anchor:
        return None, None
    dx = row['c'][0] - anchor['c'][0]
    dy = row['c'][1] - anchor['c'][1]
    cdist = math.hypot(dx, dy)
    if cdist < 2.0 and row.get('label') == anchor.get('label'):
        return 0.0, None
    if rel in ('below', 'under') and dy <= 4.0:
        return 0.0, None
    if rel == 'above' and dy >= -4.0:
        return 0.0, None
    if rel == 'left of' and dx >= -4.0:
        return 0.0, None
    if rel == 'right of' and dx <= 4.0:
        return 0.0, None
    dist = _box_dist(row, anchor)
    diag = math.hypot(w, h)
    # 0 pt -> 0.94, 40 pt -> ~0.88, 200 pt -> ~0.64
    sc = max(0.0, 0.94 - (dist / max(1.0, diag)) * 1.4)
    if rel in ('next to', 'beside') and abs(dy) > 28.0:
        sc = max(0.0, sc - 0.25)   # "next to" strongly prefers the same horizontal row
    return round(sc, 3), "%s '%s' (%dpt)" % (rel, (anchor.get('label') or '')[:24], round(dist))


def locate(rows, query, w=402, h=874, *, gen=None, target=None):
    """Deterministic locator over ROWS. Returns {ok, query, resolved, ambiguous, match, candidates, gen?}."""
    parsed = parse_query(query)
    if not parsed['raw']:
        return {'ok': False, 'error': 'usage', 'message': 'locate requires a non-empty query'}
    anchor = _find_anchor(rows, parsed['anchor']) if parsed['anchor'] else None
    has_label = bool(parsed['label'])
    has_pos = bool(parsed['positions'])
    has_role = bool(parsed['role'])
    has_rel = bool(parsed['rel'])
    has_ord = parsed['ordinal'] is not None

    scored = []
    for idx, row in enumerate(rows):
        if (target == 'interactive' and row['role'] == 'text') or (target == 'field' and row['role'] != 'field'):
            continue
        why = []
        lsc, lwhy = _label_score(row, parsed)
        rm = _role_match(row, parsed['role'])
        ph, pt, pbonus = _pos_fit(row, parsed['positions'], w, h)
        rsc, rwhy = _rel_score(row, anchor, parsed['rel'], w, h) if has_rel else (None, None)

        if has_label:
            score = lsc or 0.0
            if lwhy:
                why.append(lwhy)
            if has_role:
                if rm:
                    score = min(1.0, score + (0.06 if score >= 0.7 else 0.15))
                    why.append('role %s' % parsed['role'])
                else:
                    score = max(0.0, score - 0.25)
            if has_pos:
                if ph == pt:
                    score = min(1.0, score + 0.08 + pbonus)
                    why.append('pos %s' % ' '.join(parsed['positions']))
                else:
                    score = max(0.0, score - 0.25)
            if has_rel:
                if rsc is not None and rsc > 0:
                    score = min(1.0, score * 0.6 + rsc * 0.45)
                    if rwhy:
                        why.append(rwhy)
                else:
                    score = max(0.0, score - 0.30)
        elif has_rel:
            if anchor is None or rsc is None or rsc <= 0:
                score = 0.0
            else:
                score = rsc
                if rwhy:
                    why.append(rwhy)
                if has_role:
                    if rm:
                        score = min(1.0, score + 0.06)
                        why.append('role %s' % parsed['role'])
                    else:
                        score = max(0.0, score - 0.40)
                if has_pos:
                    if ph == pt:
                        score = min(1.0, score + 0.06 + pbonus)
                        why.append('pos %s' % ' '.join(parsed['positions']))
                    else:
                        score = max(0.0, score - 0.25)
        elif has_role or has_pos:
            score = 0.0
            ok_parts = True
            if has_role:
                if rm:
                    score += 0.50
                    why.append('role %s' % parsed['role'])
                else:
                    ok_parts = False
            if has_pos:
                if ph == pt:
                    score += 0.42 + pbonus
                    why.append('pos %s' % ' '.join(parsed['positions']))
                else:
                    ok_parts = False
            if not ok_parts:
                score = 0.0
            elif has_role and not has_pos:
                # Role-only (e.g. "the button"): 0.85 if unique/ordinal, else tied -> ambiguous!
                score = 0.85
            elif has_pos and not has_role:
                score = round(0.84 + pbonus, 3)
            else:
                score = min(1.0, round(score, 3))
        else:
            score = 0.0

        if score > 0.05:
            scored.append({'idx': idx, 'row': row, 'score': round(min(1.0, score), 3), 'why': why})

    # Apply ordinal selection ("the second button", "the last tab", etc.) over matching candidates in reading order
    if has_ord and scored:
        pool = [x for x in scored if x['score'] >= 0.45]
        pool.sort(key=lambda x: x['idx'])
        ord_i = parsed['ordinal']
        chosen = None
        if ord_i == -1 and pool:
            chosen = pool[-1]
        elif 0 <= ord_i < len(pool):
            chosen = pool[ord_i]
        if chosen is not None:
            for item in scored:
                if item is chosen:
                    item['score'] = max(item['score'], 0.95)
                    item['why'].append('ordinal #%d' % (pool.index(chosen) + 1))
                else:
                    item['score'] = round(min(item['score'], 0.65), 3)
        else:
            # Requested ordinal does not exist -> do not resolve
            for item in scored:
                item['score'] = round(min(item['score'], 0.50), 3)

    scored.sort(key=lambda x: (-x['score'], x['row'].get('role') == 'text', x['idx']))

    candidates = []
    frames = set()
    for item in scored:
        r = item['row']
        # UIKit can publish an outer node and its inner duplicate with the same frame.
        frame = (r['role'], *r['f']) if r.get('f') else None
        if frame is not None:
            if frame in frames:
                continue
            frames.add(frame)
        candidate = {'ref': r['ref'], 'role': r['role'], 'c': r['c'],
                     'score': item['score'], 'why': ', '.join(item['why'])}
        for key in ('label', 'desc'):
            if r.get(key) is not None:
                candidate[key] = r[key]
        candidates.append(candidate)
        if len(candidates) == MAX_CANDIDATES:
            break

    best = candidates[0] if candidates else None
    runner_up = candidates[1]['score'] if len(candidates) > 1 else 0.0
    resolved = bool(best) and best['score'] >= RESOLVE_MIN and round(best['score'] - runner_up, 3) >= RESOLVE_LEAD
    out = {
        'ok': True,
        'cmd': 'locate',
        'query': parsed['raw'],
        'resolved': resolved,
        'ambiguous': not resolved,
        'match': best if resolved else None,
        'candidates': candidates,
    }
    if gen is not None:
        out['gen'] = gen
    return out
