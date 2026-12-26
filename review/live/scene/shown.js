// When the drawing shows and when the device's pictures do: the drawer's Tile, with this page's own rule.
// The drawer keeps its last sharp drawing while a movement has more than SOFT of the screen it cannot draw, and plays the movement afterwards.
// Here the device's pictures of that movement are on the page by then, so they show instead, at once, and the drawing comes back when it
// can: one or the other, never a page that stands still while the phone moves.
// At rest the two are the same: the picture is sharp by then, and fills the holes of a drawing that stays.
// The same when the drawing is late: a picture that has waited LATE_MS for the drawing to come to its moment is the newer truth.
// Under a finger the drawing stays though the feed starts over and over (kit 4.38.48, a list that moves: each 130 ms) and the drawer no longer knows
// where the phone's list is (Scene.missed), or how fast the phone's clock runs: where the finger has it is known, and the pictures, which follow no finger, threw the list back by up
// to 420 points. Once the finger's lead is used up the pictures have it, as the drawer says. A finger that comes down on the pictures takes the drawing back, when it is whole enough.
// And at each such start the feed numbers its layers anew: ParityLab's list is 417 at rest and 418 once it moves (its scroll bar is a layer more), in a real phone's recording. By its number
// the drawer moved another layer, and heard no more of where the list was. So the list is looked for again where the finger came down, and the page is told its new number.
// Until it is found nothing is said of its place: its old number was the list's own parent in the new feed (as large, and always at 0), and the page threw the list 8000 points away.
import { ends } from './ends.js';
import { bare } from './lead.js';

const PICKED_MS = 300;  // a finger that came down leads soon after
const BACK_MS = 160;   // the drawing is whole and in time again for this long: it shows
const LATE_MS = 50;
const MOVES_MS = 100;  // something large that was moved by a commit, to the eye, still moves for this long, as far as is known: while it slides there is one each frame
const DOUBT_MS = 1000; // a new feed comes in parts: what holds the list, as large as it and always at 0, was there before it
const LOST_MS = 1500;  // a list that is not found again for this long is gone
const STAND_MS = 250;  // for a picture that is on its way: half a round trip and more
const UNSEEN_MS = 90;  // while the pictures show, the drawing only looks this often whether it can come back: the processor is theirs
const CLIPS = 2;        // and FLAG
const PORTAL = 7;       // drawer/fls1.js KIND
const NAMES_MS = 60;
const THIN = 12;        // points: what is narrower in a list is its scroll bar (3 wide, 8 under a finger). It keeps to the glass and was taken for a row: at the end of Settings the page knew of no end (MEASURED, 12-25)
export const shown = (Tile, SOFT, scrollerAt, HIDDEN) => class extends Tile {
  told = 'frames'; pickedAt = -Infinity; finger = null;   // finger: where it came down and the list there {x, y, w, h, nodes: of the feed it was found in}
  pick(x, y) {
    const was = this.shift;
    this.pickedAt = this.host.now(); super.pick(x, y);
    const { nodes } = this.session.scene, n = this.track && this.listOf(this.track.id);
    if (n && n.id !== this.track.id) { this.track = { id: n.id, y: n.bounds[1] }; this.host.say({ t: 'scroller', id: n.id, y: n.bounds[1], rect: [0, 0, n.bounds[2], n.bounds[3]] }); }
    const k = this.track;
    this.finger = n ? { x, y, w: n.bounds[2], h: n.bounds[3], nodes, kids: new Set(n.kids), lostAt: null } : null; this.reach();
    if (was && k && was.id === k.id) this.shift = was;   // still led from the flick before: it stands where it is until the page says more
  }
  // The list that a layer under the finger lies in. The drawer takes the innermost layer that clips and holds more than it shows: a cropped photo in Ice Cubes, a card in Wikipedia at two places of three
  // (MEASURED, 12-23), and that was led inside its frame while the list stood. So: the nearest one around it that is not at 0; when all are, the nearest that the phone has scrolled and that holds more than it
  // shows; else the one that holds the most beyond its edges. That the phone has scrolled it says little alone: the mark goes with the number, and the number to what holds the list
  listOf(id) {
    const { nodes, scrolled } = this.session.scene, up = new Map(); let mark = null, best = null, most = -1;
    for (const n of nodes.values()) for (const k of n.kids) up.set(k, n);
    for (let n = nodes.get(id), i = 0; n && i < 128; n = up.get(n.id), i++) {
      if (n.bounds[3] < 100 || n.id !== id && !(n.flags & CLIPS) && !scrolled.has(n.id)) continue;
      if (n.bounds[1] !== 0) return n;
      let more = 0;
      for (const kid of n.kids) { const v = nodes.get(kid); if (v && !(v.flags & HIDDEN)) { const top = v.position[1] - v.anchor[1] * v.bounds[3]; more = Math.max(more, -top, top + v.bounds[3] - n.bounds[3]); } }
      if (more > 1 && scrolled.has(n.id)) mark ??= n;
      if (more > most) { most = more; best = n; }
    }
    return mark ?? best;
  }
  // Whether that is the list the finger found. In the middle of one feed, too, a list gets another number, and its old one goes to what holds it, always at 0 (Ice Cubes when it loads more, Wikipedia; MEASURED
  // in recordings): the page led that one on, up to 15000 points past the list's end. All numbers are given anew then, the rows' too, so one row's number in what holds the list says nothing: at once at its
  // beginning it is the list only with half of the rows it had (12-24: the glass was empty for up to 0.5 s in 8 starts of 18, led 6101 to 16521 points on a layer with two or three in it)
  isList(n) { const f = this.finger; return !!n && n.bounds[2] === f.w && n.bounds[3] === f.h && (n.bounds[1] !== 0 || Math.abs(this.track.y) < 60 || 2 * this.kept(n) >= Math.max(1, f.kids.size)); }
  kept(n) { let k = 0; for (const id of n.kids) if (this.finger.kids.has(id)) k++; return k; }
  lead() {
    const { finger: f, track: k, session: { scene, clock } } = this;
    if (f && k?.id && (scene.nodes !== f.nodes || !this.isList(scene.nodes.get(k.id)))) {   // each start has its own nodes: whether the drawer's session went on or is a new one
      let n = null, sure = false, most = 0;
      if (scene.nodes === f.nodes) for (const c of scene.nodes.values()) {   // the same feed: the rows still have their numbers, most of them. The one with the most of them
        const kept = c.bounds[2] === f.w && c.bounds[3] === f.h && this.isList(c) ? this.kept(c) : 0;
        if (kept > most && 3 * kept >= Math.min(c.kids.length, f.kids.size)) { most = kept; n = c; sure = true; }
      }
      f.lostAt ??= this.host.now();
      if (!n) {
        const s = scrollerAt(scene, clock.now() ?? 0, f.x, f.y); n = s && this.listOf(s.id);
        sure = n && (n.bounds[1] !== 0 || Math.abs(k.y) < 60 || this.host.now() - f.lostAt > DOUBT_MS);   // while it is in doubt it stands where the phone has it
      }
      if (sure && n.bounds[2] === f.w && n.bounds[3] === f.h) {
        f.nodes = scene.nodes; f.lostAt = f.seen = null;
        if (n.id !== k.id) {
          this.host.say({ t: 'renamed', id: k.id, to: n.id });
          if (this.hung?.id === k.id) this.hung.id = n.id;
          k.id = n.id; if (this.shift) this.shift = { ...this.shift, id: n.id };
        }
      } else {
        if (this.host.now() - f.lostAt < LOST_MS) return null;
        f.nodes = scene.nodes; k.id = 0;   // the drawer says so: nothing scrolls there
      }
    }
    if (f && k?.id) f.kids = new Set(scene.nodes.get(k.id).kids);
    this.reach();
    const l = this.within(super.lead()), n = l && scene.nodes.get(l.id);
    // for the rig: where the led list is drawn, by how much that is ahead of the phone, how far it is past the list's end or before its beginning, the phone's own place too, and how much of the glass has no row
    const c = this.counter, at = n ? n.bounds[1] + l.dy : null, e = f?.right ?? f, past = (y) => Math.round(Math.max(y + f.h - e.end, e.top - y));
    c.at = n ? Math.round(at) : null; c.led = n ? Math.round(l.dy) : null;
    [c.past, c.own, c.bare] = n && f?.rows ? [past(at), past(n.bounds[1]), Math.round(Math.max(0, Math.min(f.h, Math.max(at + f.h - f.rows[1], f.rows[0] - at))))] : [null, null, null];
    return l;
  }
  // Where the list is drawn, held to the rows that are there now. The page counts its lead from where it last heard the phone, and a browser without a graphics card draws each 80 to 370 ms: by then the phone has
  // flown on by 500 to 1800 points and cleared away the rows where the page still is. That was half of all empty time in Ice Cubes (11.4 of 21.9 s in six starts of 20 flicks, 12-24). Here both are known.
  // A page that is behind the phone goes on to the first row that is left; one that is ahead of it, as the finger wants it, goes past the last row by BARE of the glass, as in lead.js
  within(l) {
    const f = this.finger, n = l && this.session.scene.nodes.get(l.id);
    if (!n || !f?.rows || l.id !== this.track?.id || !(f.rows[1] > f.rows[0])) return l;
    const y = n.bounds[1], room = (way) => (f.way === -way ? 0 : bare(f.rows, y, f.h, way));   // on the side the finger does not push it to, it is behind the phone
    // never further from the phone's own place than the page wanted, nor on its other side
    const at = y + l.dy, low = Math.min(y, f.rows[0] - room(-1)), high = Math.max(y, f.rows[1] - f.h + room(1)), to = Math.max(low, Math.min(high, at));
    return to === at ? l : { ...l, dy: to - y };
  }
  shiftBy(id, dx, dy, from, way = 0) { if (this.finger) this.finger.way = way; super.shiftBy(id, dx, dy, from); }   // way: where the finger pushes it, lead.js
  scrolled() { const { finger: f, track: k } = this; if (!f || !k?.id || f.nodes === this.session.scene.nodes && f.lostAt === null) super.scrolled(); }
  // What keeps to the glass while the list moves is no row: two layers of Wikipedia's bars lie in its list, 402 by 791 under a glass of 874, and the page took the empty glass behind them for full (read in a feed).
  // How far the list can go. A flick at the end of ParityLab's list was led 524 points past it, a white screen for 1.1 s, on a real phone
  reach() {
    const { finger: f, track: k, session: { scene } } = this, n = f && k && scene.nodes.get(k.id);
    if (!n || f.seen === scene.version) return;
    f.seen = scene.version;
    const y = n.bounds[1], had = this.keeps; this.keeps = new Map();
    const kids = n.kids.map((id) => scene.nodes.get(id)).filter((v) => v && !(v.flags & HIDDEN) && v.bounds[2] >= THIN).map((v) => { const top = v.position[1] - v.anchor[1] * v.bounds[3]; return { id: v.id, top, end: top + v.bounds[3], bare: !v.kids.length && !v.contents }; })
      .filter((v) => { const is = v.top - y, p = had?.get(v.id), k = !p ? [y, is, false] : Math.abs(y - p[0]) > 2 ? [y, is, Math.abs(is - p[1]) < 1.5] : p; this.keeps.set(v.id, k); return !k[2]; });
    // what was seen of this list, or of one as high whose number is no longer a list's: a new number between two fingers is not followed
    const u = this.hung, old = u && u.id !== k.id && u.h === f.h && scene.nodes.get(u.id), e = ends(kids, y, f.h, u && (u.id === k.id || u.h === f.h && !(old && old.bounds[1])) ? u.hang : 0);
    f.rows = e?.rows; f.right = e?.right;
    if (e?.hang) this.hung = { id: k.id, h: f.h, hang: e.hang };
    if (e && e.rows[1] > e.rows[0] && (e.rows[0] !== f.said?.[0] || e.rows[1] !== f.said[1])) { f.said = e.rows; this.host.say({ t: 'rows', id: k.id, from: e.rows[0], to: e.rows[1] }); }
    const end = e?.sure === false ? Infinity : e?.end;   // the last row that is there is not the end of the list
    if (!e || !(e.end > e.top) || e.first === f.top && end === f.end) return;
    f.top = e.first; f.end = end; this.host.say({ t: 'reach', id: k.id, top: e.first, last: end === Infinity ? null : Math.max(e.first, end - f.h) });
  }
  wait4 = [];   // pictures the drawing has not come to: {media, at}
  // What stands on the glass gives way to nothing older. A movement of which too much cannot be drawn is the pictures', but they come later than the feed: the one that is here may be from
  // before the movement, and Settings' new screen gave way to the old one again for 167 ms (measured). So the last whole drawing stands until a picture as new is here, STAND_MS at most
  holds(_, t, at, soft) {
    this.gives = !this.older();   // than what stood there until this drawing
    const seeks = this.finger && this.track?.id && this.finger.lostAt !== null && at - this.finger.lostAt < STAND_MS;   // the list is looked for: rather still for a moment than back to where the phone has it
    if (this.standsIn = this.told === 'scene' && (seeks || this.nameless(at) && soft)) return true;
    if (!(soft && this.told === 'scene' && !this.shift && !this.track && this.stirs() && !this.gives)) { this.stoodAt = null; return false; }
    this.stoodAt ??= at;
    return at - this.stoodAt < STAND_MS;
  }
  // While a list moves the feed names what a portal shows one word late, each time it numbers that layer anew: 120 times in 12.5 s of Ice Cubes, for 2 ms in the middle and 44 at most (MEASURED, two apps, 12-23).
  // The portal is the soft edge under a bar, a fifth of the screen: a drawing that fell into such a moment gave the screen to the pictures for BACK_MS and more. What stands on the glass waits it out
  nameless(at) {
    const was = this.unnamed ?? new Map(), now = this.unnamed = new Map();
    for (const n of this.session.scene.nodes.values()) if (n.kind === PORTAL && !(n.flags & HIDDEN) && !n.portal?.source) now.set(n.id, was.get(n.id) ?? at);
    return [...now.values()].some((since) => at - since < NAMES_MS);
  }
  older() { return this.frameMedia !== null && this.frameMedia < (this.knownMedia ?? 0) - 0.001; }   // the newest picture, than the drawing on the glass
  // Not each word of the feed is a movement: Settings' new screen stands 560 ms after the tap, a spring goes on by hundredths of a point until 943 and the scroll
  // bar fades until 1743, and all that while the pictures stayed (measured)
  stirs() { return this.session.scene.strides(this.drawnAt ?? this.session.clock.now() ?? 0, MOVES_MS / 1000); }
  next() {
    if (!this.counter.soft || this.began !== null || this.track) { super.next(); return; }
    if (this.scheduled || this.off) return;
    this.scheduled = true;
    this.host.later(() => { this.scheduled = false; this.draw(); }, UNSEEN_MS);
  }
  stamp(media) {
    if (media > (this.drawnMedia ?? 0) && media > (this.wait4.at(-1)?.media ?? 0)) { this.wait4.push({ media, at: this.host.now() }); if (this.wait4.length === 1) this.watch(LATE_MS); }
    super.stamp(media);
    if (this.stoodAt != null && this.told === 'scene' && !this.older()) { this.gives = true; this.tell('scene'); }   // what stands has waited for this one: not for one more drawing, 100 ms without a graphics card
  }
  watch(ms) { this.host.later(() => { if (this.wait4.length) { this.tell(this.shown ? 'scene' : 'frames'); if (this.wait4.length) this.watch(40); } }, ms + 1); }
  settle() {   // known: a drawing's own time says too much, for what the phone did by then may not have come. While nothing in it moves it is as old as the last word
    this.knownMedia = this.moves ? this.drawnAt ?? 0 : Math.min(this.drawnAt ?? 0, this.session.scene.media);
    this.drawnMedia = this.drawnAt ?? 0; this.wait4 = this.wait4.filter((w) => w.media > this.drawnMedia + 0.001); super.settle(); }
  // the drawer gives the screen away because it is not sure of the phone's clock, or of where things are: the finger is
  led() {
    const now = this.host.now(), c = this.counter;
    return (!!this.shift || !!this.track && now - this.pickedAt < PICKED_MS) && (this.live || now < this.grace) && !this.backoff.resting(now) &&
      (this.told === 'scene' || !!this.shift && !!c.ahead && c.cut + c.missing <= SOFT);
  }
  tell(mode = 'frames') {
    if (mode === 'frames' && this.led()) { this.shown = true; mode = 'scene'; }
    const c = this.counter, now = this.host.now(), softs = (this.softAt ?? -Infinity) + BACK_MS;
    // unseen it draws only each UNSEEN_MS: that much later is its pace, not lateness, until it has been back as long. Else it trips over it the moment it may come back
    // and the same when the drawing has heard of nothing it has not shown: the picture is most likely of the same screen, and only softer (a real phone: a sharp screen went soft for 150 ms after a tap)
    const late = this.wait4.length > 0 && now - this.wait4[0].at > LATE_MS + (now < softs + UNSEEN_MS || !this.moves && !this.session.pending.length ? UNSEEN_MS : 0);
    // under a finger the drawing is ahead of the phone on purpose, and a picture would throw the list back: only a drawing that is mostly holes gives way
    if (mode === 'scene' && (this.shift ? c.cut + c.missing > 0.5 && !this.standsIn : late || c.cut + c.missing > SOFT && !this.standsIn && this.stirs() && (this.told !== 'scene' || this.gives || !this.older()))) this.softAt = now;
    if (late) c.late = (c.late || 0) + 1;
    const left = (this.softAt ?? -Infinity) + BACK_MS - now;
    // nor does the drawing come back while it is behind the pictures, for as long at most
    const behind = mode === 'scene' && this.told === 'frames' && left <= 0 && !this.shift && this.frameMedia !== null && this.frameMedia > (this.drawnMedia ?? 0) + 0.001;
    if (!behind) this.behindAt = null; else this.behindAt ??= now;
    const waits = behind && now - this.behindAt < STAND_MS;
    c.soft = left > 0 || waits ? 1 : 0;
    if (waits) { this.host.cancel(this.backAt); this.backAt = this.host.later(() => { this.schedule(); this.tell(this.shown ? 'scene' : 'frames'); }, 30); }
    if (left > 0) { this.host.cancel(this.backAt); this.backAt = this.host.later(() => this.tell(this.shown ? 'scene' : 'frames'), left + 1); }
    super.tell(this.told = c.soft ? 'frames' : mode);
  }
};
