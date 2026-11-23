"""Screen size of a Mac capture set (lab 4 t116, device sizes step 3).

A capture set made by mac-batch-1/capture.sh carries `env/device-type.json` (written by that script: the profile id, the
CoreSimulator type, points [W, H], scale 3, pixels). Once a set is imported with `store-add-set` it sits at
`<set>/_set/env/device-type.json`. The scoreboard tools (parity_board, diffsmoke) take W x H from it instead of the 402x874
constants; a set without the file is the iPhone 17 / 17 Pro size, as every set before this change was.
"""
import json
from pathlib import Path

DEFAULT = (402, 874)
# the five Dynamic Island sizes of DESIGN-device-sizes.md; any other size in a set is refused, not guessed
KNOWN = {(393, 852), (402, 874), (420, 912), (430, 932), (440, 956)}
# the status bar (clock, island, battery) is 54 pt tall at every supported size (the Dynamic Island family; INFERRED from
# the scorer's constant before the sizes work, which matched every capture set t116 imported). parity_board cuts it out of
# the image compare and out of the tree's clock label, and mac_vs_linux cuts it off the scored frame.
STATUS_BAR_PT = {s: 54 for s in KNOWN}
STATUS_BAR_PT[DEFAULT] = 54


def read(path):
    """points (W, H) from one device-type.json, validated against pixels and scale; SystemExit on anything odd"""
    d = json.loads(Path(path).read_text())
    w, h = (int(v) for v in d['points'])
    if d.get('scale', 3) != 3 or [w * 3, h * 3] != [int(v) for v in d.get('pixels', [w * 3, h * 3])]:
        raise SystemExit('device-type.json %s: points %s, scale %s and pixels %s disagree' % (path, d['points'], d.get('scale'), d.get('pixels')))
    if (w, h) not in KNOWN:
        raise SystemExit('device-type.json %s: %dx%d is not one of the supported sizes %s' % (path, w, h, sorted(KNOWN)))
    return w, h


def set_root_of(mac_path):
    """the capture set root for a set root itself or one of its app folders (<set>/<app>)"""
    p = Path(mac_path)
    for cand in (p, p.parent):
        if (cand / '_set').is_dir():
            return cand
    return p


def size_of_set(mac_path):
    """(W, H) points of the set at mac_path (set root or app folder); 402x874 when the set has no device-type.json"""
    root = set_root_of(mac_path)
    for rel in ('_set/env/device-type.json', 'env/device-type.json'):
        f = root / rel
        if f.is_file():
            return read(f)
    return DEFAULT


def status_bar_pt(size=None):
    """status-bar height in points for a (W, H) size; 54 at every supported size and for anything older"""
    return STATUS_BAR_PT.get(tuple(size) if size else DEFAULT, 54)
