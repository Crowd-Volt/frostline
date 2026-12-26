// A list follows the finger at once, though the phone is told only when the finger is up: the drawn layer goes ahead of the phone by how far
// the finger went, and by the fling after it, less what the phone has scrolled so far. The page's own lib/localscroll.ts does it for the pictures.
const SLOP = 10, RATE = 0.998, REST = 280, SETTLE = 160, ALONE = 900, STILL = 60, LOG = -Math.log(RATE), SOFT = 90, LONGEST = 4500, GAP = 2500;
// How fast the phone lets a list go, from the finger's way: its speed in each sixtieth of a second before the lift, the latest first. Fitted to 40 flicks on a real phone
// (measured): the place where the list stops is off by 10 points in the middle, and by 40 when one speed over the last 80 ms was taken.
const PACE = [0.03, 0.27, 0.5, 0.1, 0.1], TICK = 1000 / 60;
// A share of the glass: a list goes no further past the rows that the phone has made than this. Those that are not there yet are nothing to look at: with 0.6 of a glass and no rows Settings was empty for up to
// 5 s on a slow phone, and Ice Cubes for 0.9 s in fast flicks (measured in films). Not less than half: with a third fast flicks stood 1.4 s longer in four of a real phone's feed, with half 0.3 s
export const BARE = 1 / 2;
// How far a list may be led past the rows that are there, below them (way 1) or above (-1), from where the phone has it. Not at all when the phone itself sees past the last one by more than the space between two rows (35
// points between Wikipedia's cards): it makes every row that it can see, so there is none. Settings' end showed half a glass of nothing for 1.5 s in 8 flicks without this, for its end was not known (MEASURED, 12-25)
const SPACE = 60;
export const bare = (rows, y, h, way) => ((way > 0 ? rows[1] < y + h - SPACE : rows[0] > y + SPACE) ? 0 : BARE * h);
const speed = (way, up) => {
  const at = (t) => { let i = way.length - 1; while (i > 0 && way[i - 1].t >= t) i--; const b = way[i], a = way[i - 1]; return !a || t >= b.t ? b.y : a.y + (b.y - a.y) * (t - a.t) / (b.t - a.t); };
  return PACE.reduce((v, w, i) => v + w * (at(up - (i + 1) * TICK) - at(up - i * TICK)) / TICK, 0);
};

export class Lead {
  constructor(send) { this.send = send; this.d = null; this.k = null; this.way = 0; }   // send(message to the drawer); way: 1 the finger pushed the list on, -1 back, until another one says more

  /** the list it led is no more */
  drop() { this.d = this.k = null; }

  /** A finger on a list that is still led (flick after flick) finds it where it stands: what it had is carried on, and the drawer keeps it too */
  down(x, y, now) {
    const had = this.k && this.k.sent ? { id: this.k.id, y: this.k.at + this.k.sent } : null;
    this.k = null;
    this.d = { x, y, t: now, lead: 0, side: null, way: [{ t: now, y }], up: null, rest: now + REST, ease: null, wait: 0, from: 0, had, carry: 0, on: 0, then: now, seen: [] };
    this.send({ t: 'pick', x, y });
  }

  heard(m, now) {
    const d = this.d;
    if (m.t === 'renamed') {   // the feed started over and the list has another number (shown.js)
      if (d?.had?.id === m.id) d.had.id = m.to;
      if (this.k?.id === m.id) { this.k.id = m.to; this.k.again = true; }   // said again: what was on its way had the old one
    } else if (m.t === 'reach') { if (this.k?.id === m.id) { this.k.top = m.top; this.k.last = m.last ?? undefined; }
    } else if (m.t === 'rows') { if (this.k?.id === m.id) this.k.rows = [m.from, m.to];
    } else if (m.t === 'scroller') {
      this.k = d && m.id ? { id: m.id, y: m.y, h: m.rect[3], sent: 0 } : null;
      if (d && this.k) { d.from = m.y; if (d.had?.id === m.id) { d.carry = d.had.y - m.y; this.step(now); } }
    } else if (this.k && d && m.id === this.k.id) { this.k.y = m.y; d.rest = now + REST; if (d.up) d.seen.push({ t: now, y: m.y }); }
  }

  move(x, y, now) {
    const d = this.d;
    if (!d || d.up) return;
    const dy = d.y - y;
    if (d.side === null && Math.hypot(x - d.x, dy) > SLOP) d.side = Math.abs(x - d.x) > Math.abs(dy);
    if (d.side !== false) return;
    d.lead = Math.sign(dy) * Math.max(0, Math.abs(dy) - SLOP);
    this.way = Math.sign(d.way.at(-1).y - y) || this.way;
    d.way.push({ t: now, y });
    while (d.way.length > 2 && now - d.way[1].t > PACE.length * TICK + STILL) d.way.shift();
  }

  /** wait: ms until the phone can have begun, as far as is known */
  up(now, wait) {
    const d = this.d;
    if (!d) return;
    if (d.side !== false) {
      if (!d.carry) { this.d = null; return; }   // a tap on a list still led: it goes to where the phone is
      d.lead = 0;
    }
    const a = d.way[0], b = d.way.at(-1);
    d.up = { t: now, v: d.side === false && b.t - a.t > 8 && now - b.t <= STILL ? speed(d.way, now) : 0 };
    d.wait = wait; d.rest = now + REST;
  }

  /** How far the list goes in all, counted from where it was. First the page's guess; then the phone's own places say it, each with less room for the guess: what they say of
   *  the end is off by 40 points when it has flown for 0.3 s, and by 10 after a second. So the list is put right while it still moves, and nothing is left over at the end. */
  end(now) {
    this.d.flies = this.d.side === false && this.k.y !== this.d.from;             // as far as its places say. Then silence is no rest: nothing stops a list that flies but its end and a finger; the machine had no time for it
    const d = this.d, pulled = d.carry + d.lead, guess = pulled + d.up.v / LOG, way = Math.sign(d.up.v || pulled);
    const flown = d.seen.filter((s) => s.t > d.up.t + (d.up.t - d.t) && (s.y - d.from - pulled) * way > 2), b = flown.at(-1);
    if (!b) return guess;
    const a = flown.findLast((s) => b.t - s.t >= 300);
    if (!a) return guess;
    d.flies = Math.abs(b.y - a.y) > 8;
    const end = b.y - d.from + (b.y - a.y) / (Math.exp(LOG * (b.t - a.t)) - 1), room = Math.max(0, 60 * (1 - (now - flown[0].t) / 1000));
    return Math.max(end - room, Math.min(end + room, guess));
  }

  /** each frame; false once the phone is where the page is */
  step(now) {
    const { d, k } = this;
    if (!d) return false;
    if (!k || d.side !== false && !d.carry) return !(d.up && now > d.rest + d.wait) || (this.d = null, false);
    const gone = k.y - d.from, since = d.up ? now - d.up.t : 0, waiting = d.up && !gone && since < d.wait, ms = Math.max(0, now - d.then);
    // as far as this ahead of the phone at most: what lies further it has not drawn. Not past where the list ends either, if that is known
    // What it has drawn already may be shown at once: a phone that makes rows ahead of the glass has a whole glass more on each side, and the list runs on where it would have stood until the phone's next word
    const far = 0.6 * k.h, back = k.rows ? Math.max(far, k.y - k.rows[0]) : far, forth = k.rows ? Math.max(far, k.rows[1] - k.h - k.y) : far, top = k.top ?? -Infinity, last = k.last ?? Infinity;
    const low = Math.max(gone - back, Math.min(top, k.y) - d.from, k.rows ? Math.min(k.rows[0] - bare(k.rows, k.y, k.h, -1), k.y) - d.from : -Infinity);
    const high = Math.min(gone + forth, Math.max(last, k.y) - d.from, k.rows ? Math.max(k.rows[1] - k.h + bare(k.rows, k.y, k.h, 1), k.y) - d.from : Infinity);
    d.then = now;
    if (!d.up) d.on = d.carry + d.lead;
    else if (!d.ease) {
      const left = this.end(now) - d.on, room = left > 0 ? high - d.on : d.on - low;      // it runs down as the phone's does, and softly up to what is drawn
      d.on += Math.sign(left) * Math.min(Math.abs(left) * (1 - RATE ** ms), Math.max(0, room) * ((left > 0 ? high === Math.max(last, k.y) - d.from : low === Math.min(top, k.y) - d.from) ? 1 : 1 - Math.exp(-ms / SOFT)));
      if ((left > 0 ? k.y > last : k.y < top) && gone) d.on = gone;           // the phone's own bounce is shown as it comes
    }
    d.on = Math.max(low, Math.min(high, d.on));
    let r = d.on - gone;
    // the phone does the drag again once the finger is up, and takes as long over it: only after that can it be where the page is
    const again = d.up ? d.wait + d.up.t - d.t : 0, none = d.up && !gone && !d.carry && since > ALONE + d.wait;   // none: it was no scroll after all. Sooner nobody knows: a phone with little time began 0.7 s after the finger was up
    if (d.up && !waiting && (d.ease || none || since > again && (gone || d.side !== false || d.carry) && (now > d.rest && (!d.flies || now > d.rest - REST + GAP) || since > again + LONGEST))) {
      d.ease ||= { t: now, r, ms: Math.min(3 * SETTLE, SETTLE + Math.abs(r)) };
      const e = Math.min(1, (now - d.ease.t) / d.ease.ms);
      r = d.ease.r * (1 - e * (2 - e));
      if (e >= 1) { this.d = this.k = null; r = 0; }
    }
    r = Math.round(r * 3) / 3;
    // with the place it was counted from: the phone may have moved on since, and the drawer knows that a frame before this page does
    if (r !== k.sent || k.y !== k.at || k.again) { k.sent = r; k.at = k.y; k.again = false; this.send({ t: 'shift', id: k.id, dx: 0, dy: r, from: k.y, way: this.way }); }
    return !!this.d;
  }
}
