"""`frostline look`: the screen in one call (tooling lane, TOOLING-GAP-AUDIT row 9).

Why: looking at the screen was a four-step loop (screenshot 871 calls, copy the image back 417, open it 926, script a pixel
check 475). `look` saves the screenshot and answers the questions those scripts asked: how big, which scale, did it change
since the last look, how much of it is blank, and what is on it (the top labels with their centres).

Pure helpers: they take the raw 402x874 RGBA frame the CLI already reads."""
import hashlib

BYTES_PER_PX = 4
DEFAULT_LABEL_LIMIT = 50
BAR_CLASSES = ('NavigationBar', 'TabBar', 'Toolbar', 'ToolBar', 'AlertController')
BAR_BUTTON_CLASSES = ('TabButton', 'ToolbarButton', 'BarButton', 'AlertAction')


def blank_pct(raw, w, h, skip_rows=0, step=3):
    """the share of the screen (in percent) that is the single most common colour, sampled every `step` pixels below the
    status bar. ~100 = a blank or one-colour screen; a normal screen of text on a background is 60 to 95."""
    if not raw or len(raw) < w * h * BYTES_PER_PX:
        return None, None
    counts = {}
    n = 0
    for y in range(skip_rows, h, step):
        row = y * w * BYTES_PER_PX
        for x in range(0, w, step):
            px = raw[row + x * BYTES_PER_PX: row + x * BYTES_PER_PX + 3]
            counts[px] = counts.get(px, 0) + 1
            n += 1
    if not n:
        return None, None
    px, top = max(counts.items(), key=lambda kv: kv[1])
    return round(100.0 * top / n, 1), '#%02x%02x%02x' % (px[0], px[1], px[2])


def changed_share(raw, last, w, h, skip_rows=0, step=2):
    """the share (0..1) of sampled pixels that differ from the last look's frame; None without a comparable last frame"""
    if not raw or not last or len(raw) != len(last):
        return None
    if raw == last:
        return 0.0
    diff = n = 0
    for y in range(skip_rows, h, step):
        a = y * w * BYTES_PER_PX
        ra, rb = raw[a:a + w * BYTES_PER_PX], last[a:a + w * BYTES_PER_PX]
        if ra == rb:
            n += len(range(0, w, step))
            continue
        for x in range(0, w, step):
            n += 1
            if ra[x * BYTES_PER_PX:x * BYTES_PER_PX + 3] != rb[x * BYTES_PER_PX:x * BYTES_PER_PX + 3]:
                diff += 1
    return round(diff / n, 4) if n else None


def content_hash(raw, w, skip_rows=0):
    """sha256 of the frame below the status bar (a clock tick does not count as a change)"""
    return hashlib.sha256(raw[skip_rows * w * BYTES_PER_PX:]).hexdigest() if raw else None


def hosted_owner(node):
    """Expose the view service's name without its routing identifiers."""
    process = node.get('process')
    return {'process': process} if node.get('synthetic') == 'hosted' and isinstance(process, str) and process else {}


def screen_nodes(nodes, limit=DEFAULT_LABEL_LIMIT, w=402, h=874, *, verbose=False):
    """Summarize the tree without making unlabelled or hidden nodes actionable."""
    rows, seen, hidden, sample = [], set(), {}, []
    control_rows, in_bar = set(), set()
    sample_limit = DEFAULT_LABEL_LIMIT if limit is None else limit
    for n in nodes:
        cls = n.get('cls') or ''
        bar = n.get('p') in in_bar or any(part in cls for part in BAR_CLASSES)
        if bar and n.get('i') is not None:
            in_bar.add(n['i'])
        control = any(part in cls for part in BAR_BUTTON_CLASSES) or bool(
            n.get('button') and (bar or n.get('synthetic') == 'system-alert'))
        name = n.get('label') or n.get('text') or n.get('id')
        center = n.get('c')
        reason = None
        if n.get('vis') is False:
            reason = 'occluded' if n.get('occluded') else 'not_visible'
        elif not name:
            reason = 'unlabelled'
        elif not center:
            reason = 'no_center'
        else:
            x, y = map(float, center[:2])
            if not (0 <= x <= w and 0 <= y <= h):
                reason = 'offscreen'
            else:
                key = (name, int(x), int(y))
                if control:
                    control_rows.add(key)
                if key in seen:
                    reason = 'duplicate'
        if reason:
            hidden[reason] = hidden.get(reason, 0) + 1
            if len(sample) < sample_limit:
                sample.append((n, reason))
            continue
        seen.add(key)
        f = n.get('f') or [None, None, None, None]
        label = '<secure field>' if n.get('secure') or n.get('isSecure') else str(name)[:120]
        row = {'label': label, 'x': round(x, 1), 'y': round(y, 1), 'button': bool(n.get('button'))}
        if f[2] is not None:
            row['w'], row['h'] = round(float(f[2]), 1), round(float(f[3]), 1)
        if verbose:
            row.update(hosted_owner(n))
        rows.append((key, row))
    rows.sort(key=lambda pair: (round(pair[1]['y'] / 8.0), pair[1]['x']))
    selected = rows
    if limit is not None and len(rows) > limit:
        # Reserve space for controls in bars and alerts, then display the chosen rows in screen order.
        first = sorted(range(len(rows)), key=lambda index: rows[index][0] not in control_rows)[:limit]
        selected = [rows[index] for index in sorted(first)]
        hidden['over_limit'] = len(rows) - limit
    result = {'labels': [row for _, row in selected], 'labels_total': len(rows), 'nodes_total': len(nodes)}
    if hidden:
        result['nodes_hidden'] = hidden
    if not rows and sample:
        result['nodes'] = [dict({k: node[k] for k in ('i', 'p', 'cls', 'c', 'f', 'vis') if k in node}, reason=reason)
                           for node, reason in sample]
    return result


def verdict(blank, changed, n_labels):
    """one word for an agent that only wants to know whether to look closer"""
    if blank is not None and blank >= 99.5 and not n_labels:
        return 'blank'
    if changed is False:
        return 'unchanged'
    return 'ok'
