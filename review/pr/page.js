'use strict';
const DATA = JSON.parse(document.getElementById('data').textContent);
const $ = (id) => document.getElementById(id);
const flows = DATA.flows;
const calm = matchMedia('(prefers-reduced-motion: reduce)').matches;
const at = { flow: 0, screen: 0, frame: null, pick: null, timer: 0 };
const pictures = new Map();

function picture(src) {
  if (!pictures.has(src)) {
    const img = new Image();
    img.src = src;
    pictures.set(src, img.decode ? img.decode().catch(() => {}) : Promise.resolve());
  }
  return pictures.get(src);
}
const flow = () => flows[at.flow];
const screen = () => flow().screens[at.screen];
const differs = (s) => s.differs.length > 0 || !s.before || !s.after;
const move = () => flow().moves[at.screen] || null;
/** the moments at which either side draws something new, each with the picture both sides have then */
function film(m) {
  const last = (frames, ms) => frames.reduce((have, f) => (f[0] <= ms ? f[1] : have), frames.length ? frames[0][1] : null);
  const times = [...new Set([...m.before, ...m.after].map((f) => f[0]))].sort((a, b) => a - b);
  return times.map((ms) => ({ ms, before: last(m.before, ms), after: last(m.after, ms) }));
}

function show(side, src) {
  const img = $(side).querySelector('img');
  $(side).querySelector('.lost').hidden = !!src;
  img.hidden = !src;
  if (src && img.getAttribute('src') !== src) img.src = src;
}
function mark(side) {
  const box = $(side), s = screen();
  box.querySelectorAll('i').forEach((x) => x.remove());
  if (at.frame !== null) return;
  for (const id of s.differs) {
    const d = DATA.differences[id], b = d[side];
    if (!b || (at.pick ? d.group === 'moved' && at.pick !== id : d.group === 'moved')) continue;
    const i = document.createElement('i');
    i.style.cssText = `left:${b[0]}%;top:${b[1]}%;width:${b[2]}%;height:${b[3]}%`;
    i.style.setProperty('--mark', `var(--${d.group === 'asked' ? 'green' : d.group === 'moved' ? 'grey' : 'orange'})`);
    if (at.pick && at.pick !== id) i.className = 'faint';
    box.append(i);
  }
}

function draw() {
  const f = flow(), s = screen(), m = move(), frames = m ? film(m) : [];
  const moving = at.frame !== null && frames[at.frame];
  const flash = !moving && at.pick && s.differs.includes(at.pick) ? DATA.differences[at.pick].shown : null;   // what stood there for a moment before the page did
  const split = moving ? !m.same || differs(s) || differs(f.screens[at.screen - 1]) : differs(s);
  $('phones').classList.toggle('split', split);
  show('before', moving ? moving.before || s.before : s.before);
  show('after', flash || (moving ? moving.after || s.after || s.before : s.after || (split ? null : s.before)));
  mark('before');
  mark('after');
  $('before').setAttribute('aria-hidden', String(!split));
  for (const side of ['before', 'after']) {
    const said = !split && side === 'after' ? 'The same in both' : side === 'after' ? 'After' : 'Before';
    $(side).querySelector('figcaption').textContent = flash && side === 'after' ? 'After, for a moment on the way here'
      : split && s.last === side ? said + ', the last picture before it stopped' : said;
  }
  $('name').textContent = s.title;
  $('way').textContent = `${at.screen + 1} of ${f.screens.length}${s.into ? `, after: ${s.into}` : ''}`;
  $('film').hidden = frames.length < 3;
  if (frames.length >= 3) {
    const k = at.frame === null ? frames.length - 1 : at.frame;
    $('slide').max = String(frames.length - 1);
    $('slide').value = String(k);
    $('slide').setAttribute('aria-valuetext', `${frames[k].ms} milliseconds`);
    $('less').disabled = k === 0;
    $('plus').disabled = k === frames.length - 1;
    $('when').textContent = `The movement to this screen: picture ${k + 1} of ${frames.length}, ${Math.round(frames[k].ms)} ms${m.same ? '' : '. It differs'}`;
  }
  $('back').disabled = at.screen === 0;
  $('next').textContent = at.screen === f.screens.length - 1 ? (at.flow === flows.length - 1 ? 'Start again' : 'Next flow') : 'Next';
  document.querySelectorAll('[data-flow]').forEach((b) => b.setAttribute('aria-pressed', String(Number(b.dataset.flow) === at.flow)));
  document.querySelectorAll('.item').forEach((b) => b.setAttribute('aria-pressed', String(b.dataset.pick === at.pick)));
  document.querySelectorAll('#strip button').forEach((b, i) => {
    b.setAttribute('aria-current', String(i === at.screen));
    if (i === at.screen) $('strip').scrollTo({ left: b.offsetLeft - $('strip').clientWidth / 2 + 22, behavior: calm ? 'auto' : 'smooth' });
  });
}

function strip() {
  const f = flow();
  $('phones').style.setProperty('--tall', String(f.tall));
  $('strip').style.setProperty('--tall', String(f.tall));
  $('strip').hidden = f.screens.length < 2;
  $('strip').replaceChildren(...f.screens.map((s, i) => {
    const b = document.createElement('button'), src = s.after || s.before, dot = document.createElement('u');
    const groups = s.differs.map((id) => DATA.differences[id].group);
    dot.className = !s.before || !s.after || groups.includes('surprise') ? 'surprise' : groups.includes('asked') ? 'asked' : groups.includes('moved') ? 'moved' : '';
    b.setAttribute('aria-label', `${s.title}${dot.className ? ', it differs' : ''}`);
    const img = document.createElement(src ? 'img' : 'div');
    if (src) Object.assign(img, { src, alt: '', loading: 'lazy' });
    else img.className = 'no';
    b.append(img, dot);
    b.onclick = () => go(at.flow, i);
    return b;
  }));
}

function stop() {
  clearTimeout(at.timer);
  at.timer = 0;
}
function go(f, s, pick = null) {
  stop();
  const other = f !== at.flow;
  Object.assign(at, { flow: f, screen: s, frame: null, pick });
  if (other) strip();
  draw();
  for (const near of [flow().screens[s + 1], flow().screens[s]]) if (near) [near.before, near.after].forEach((p) => p && picture(p));
}
/** plays the movement that leads to this screen at its own speed, once all its pictures are here */
async function play() {
  stop();
  const m = move(), frames = m ? film(m) : [];
  if (calm || frames.length < 3) return;
  const mine = (at.timer = setTimeout(() => {}, 0));
  at.frame = 0;
  draw();
  await Promise.all(frames.flatMap((x) => [x.before, x.after]).filter(Boolean).map(picture));
  if (at.timer !== mine) return;
  const began = performance.now();
  const tick = () => {
    const ms = performance.now() - began, k = frames.findLastIndex((x) => x.ms <= ms);
    if (k !== at.frame) {
      at.frame = Math.max(0, k);
      draw();
    }
    if (k < frames.length - 1) at.timer = setTimeout(tick, 8);
    else at.timer = setTimeout(() => { at.frame = null; draw(); }, 60);
  };
  tick();
}
function next() {
  const f = flow();
  if (at.screen === f.screens.length - 1) return go((at.flow + 1) % flows.length, 0);
  go(at.flow, at.screen + 1);
  play();
}
function frame(k) {
  stop();
  const n = film(move()).length;
  at.frame = Math.min(n - 1, Math.max(0, k));
  draw();
}
function pick(id, bring) {
  const d = DATA.differences[id];
  if (!d) return;
  go(d.flow, d.screen, id);
  if (d.kind === 'timing') play();
  if (bring && innerWidth <= 860) $('stage').scrollIntoView({ behavior: calm ? 'auto' : 'smooth', block: 'start' });
}

document.querySelectorAll('.item').forEach((b) => (b.onclick = () => {
  pick(b.dataset.pick, true);
  history.replaceState(null, '', `#${b.dataset.pick}`);
}));
document.querySelectorAll('[data-flow]').forEach((b) => (b.onclick = () => go(Number(b.dataset.flow), 0)));
$('next').onclick = next;
$('back').onclick = () => go(at.flow, Math.max(0, at.screen - 1));
$('less').onclick = () => frame((at.frame === null ? film(move()).length - 1 : at.frame) - 1);
$('plus').onclick = () => frame((at.frame === null ? film(move()).length - 1 : at.frame) + 1);
$('slide').oninput = (e) => frame(Number(e.target.value));
$('again').onclick = play;
addEventListener('keydown', (e) => {
  if (e.target instanceof HTMLInputElement || e.metaKey || e.ctrlKey || e.altKey) return;
  if (e.key === 'ArrowRight') next();
  if (e.key === 'ArrowLeft') go(at.flow, Math.max(0, at.screen - 1));
});
addEventListener('hashchange', () => pick(location.hash.slice(1), true));
document.body.classList.add('still');
strip();
if (DATA.differences[location.hash.slice(1)]) pick(location.hash.slice(1), true);
else if (DATA.first) pick(DATA.first, false);
else go(0, 0);
requestAnimationFrame(() => requestAnimationFrame(() => document.body.classList.remove('still')));
