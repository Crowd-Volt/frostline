// Where a list begins and ends, in its own points, by the layers that lie in it. Only the rows near the glass are there, so what says it is what lies behind them: the backgrounds of the list's
// sections. But iOS lets the first one hang over the list's beginning, and the last one over its end, by two heights of the list, so that a list pulled past its end shows the same colour there.
// Taken as they are they made the page lead Ice Cubes' home two screens past its last row: the glass was empty for up to 1 s (MEASURED in films of a real phone, 12-23).
// The forms, MEASURED: Ice Cubes, one section, -1748 to 9697 in a list 874 high: it is 7949 long, and its scroll bar says the same to a point. Settings, several sections: the first from -1748 to
// 108, the last from 1011 to 2849: it ends at 1101. ParityLab's search, 761 high, from -1523. Behind a sheet's list lies one from a height above to two below, however long the list is: it says nothing.
const NEAR = 1.5;
const PAST = 120;   // points: a row further than this past what is taken for the end says that it is none (what follows the last section, a footer, was 35 past it)

/** kids: what lies in the list, hidden layers left out, each {top, end, bare: nothing in it and no picture of its own}. y, h: the list's place and height. was: how far backgrounds hang over in this list
 *  as an earlier look found it (the first section's is not there far down the list). {top, end, hang, rows: from where to where there are rows,
 *  sure: whether that is the end of the list. A list makes its rows as they are needed: the last one that is there is not the end (Wikipedia: a finger was held at 268 points of 403, and the flick stood 0.7 s;
 *  Settings when it opens). Known when one layer goes from the list's beginning to its end, or when the last section's background hangs over.
 *  first: where the list begins; the first row that is there does not say it either: 0, where every list begins, or above} or null when nothing lies in it */
export function ends(kids, y, h, was = 0) {
  if (!kids.length || !(h > 0)) return null;
  const rows = [Infinity, -Infinity], held = (k) => !k.bare && Math.abs(k.top - y) < NEAR && Math.abs(k.end - k.top - h) < NEAR;   // the bars' edge, as large as the glass and on it, is no row
  let hang = was;
  for (const k of kids) {
    if (k.bare) { if (Math.abs(k.top + 2 * h) < NEAR && k.end - k.top > 2 * h) hang = 2 * h; }
    else if (!held(k)) { rows[0] = Math.min(rows[0], k.top); rows[1] = Math.max(rows[1], k.end); }
  }
  const some = kids.filter((k) => !(k.bare && Math.abs(k.top + h) < NEAR && Math.abs(k.end - 2 * h) < NEAR)), of = some.length ? some : kids;
  const say = (o) => {
    let top = Infinity, end = -Infinity, walls = -Infinity;
    for (const k of of) {
      const long = o && k.bare && k.end - k.top > o, to = long ? k.end - o : k.end;
      top = Math.min(top, long && k.top < 0 ? k.top + o : k.top); end = Math.max(end, to); if (k.bare) walls = Math.max(walls, to);
    }
    return { top, end, walls };
  };
  // a section longer than that which is not the last one, while the next is not there yet: its background ends where it ends, and rows lie past the place that would be the end
  let e = say(hang), o = hang; if (hang && (rows[1] > e.walls + PAST || !(e.end > e.top))) e = say(o = 0);
  const long = (k) => o > 0 && k.bare && k.end - k.top > o, whole = (k) => (long(k) && k.top < 0 ? k.top + o : k.top) < e.top + NEAR && (k.bare ? (long(k) ? k.end - o : k.end) > e.end - PAST : k.end > e.end - NEAR && k.end - k.top > h);
  const all = of.some(whole);
  return { top: e.top, end: e.end, hang, rows, sure: all || of.some((k) => long(k) && k.top >= 0 && k.end - o > e.walls - NEAR), first: all ? e.top : Math.min(e.top, 0) };
}
