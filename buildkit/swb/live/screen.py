"""What the phone shows, for compare.py: the finished app takes the place of the live one, and flb looks whether both show the same."""
import time

from live import compare

LOOKS, BETWEEN = 4, 0.15                                        # so many in a row: what moves by itself is then known


class Screen:
    """ASK(words...) is what `frostline --device D WORDS --json` answers. PLACES() says where the app's page stands (door.places()). PICTURE: the file for the live app's"""

    def __init__(self, ask, places, picture):
        self.ask, self.places, self.picture = ask, places, picture

    def differs(self, boxes=()):
        """The parts of the screen, [x, y, width, height] in points, in which it differs now from the picture, without BOXES and the status bar. None when nobody can tell."""
        masks = [word for box in ['status-bar', *(','.join(map(str, box)) for box in boxes)] for word in ('--mask', box)]
        try:
            found = self.ask('look', '--now', '--compare', self.picture, '--tolerance', 8, *masks)['compare']['regions']
            # a few points of one icon are another icon; fewer are the edge of a letter
            return [[one['x'], one['y'], one['w'], one['h']] for one in found if one['pct'] / 100 * one['w'] * one['h'] >= 12 or one['w'] * one['h'] > 4096]
        except (KeyError, TypeError):
            return None

    def shown(self, before=None):
        """{'looks': LOOKS lists of [label, x, y, width, height], 'places': where its page stands}, or None when nothing can be read. Of the live app the picture is kept, and
        'moves' are the boxes in it that change by themselves. BEFORE is all this, asked of the finished app: then 'other' are the boxes in which it differs from that picture.
        Every look is one that does not wait: the other kind draws a button of glass in another brightness for a moment."""
        looks, places, boxes, leave = [], self.places(), [], []
        if before:
            leave = compare.left_out(before, places)
        elif not self.ask('look', '--now', '--out', self.picture).get('ok'):
            self.picture.unlink(missing_ok=True)
        for _ in range(LOOKS):
            said = self.ask('look', '--now', '--all-labels')
            if not said.get('ok'):
                return None
            # without the status bar, which has a clock
            looks.append([[row.get('label')] + [round(value) for value in row.get('frame', [])] for row in said.get('labels', []) if (row.get('frame') or [0, 99])[1] >= 50])
            time.sleep(BETWEEN)
            boxes.append(self.differs(leave))
        if not all(looks):
            return None
        if before:
            return dict(looks=looks, places=places, other=compare.always(boxes))
        return dict(looks=looks, places=places, moves=[box for look in boxes for box in look or []])

    def changed(self):
        """When the screen last showed a new picture, in Unix time, or None"""
        ago = (self.ask('look', '--now', '--labels', 0).get('frame') or {}).get('presented_ms_ago')
        return time.time() - ago / 1000 if isinstance(ago, (int, float)) else None
