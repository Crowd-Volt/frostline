// The trace player: replays a recorded FLS1 stream with no lab. A fixture is a folder:
//   fixture.json  {"stream": "stream.fls1", "image_path": "img/{hash}.png", "box": [{"file": "box/0001.png", "media": 1177.37}], ...}
//   stream.fls1   framed FLS1 messages (HELLO, SNAPSHOT, COMMITs...), each stamped with its host media time
//   img/          images by hash
//   box/          box frames (lossless, 1x) at known media times, for the diff
// seek(t) rebuilds the scene at media time t exactly (offline: the diff and the tests); play() feeds the messages in real
// time through the live jitter-buffered clock (what a viewer of a live device sees).

import { decodeTrace, TAG } from '../fls1.js';
import { Session, Clock } from '../scene.js';

export class ManualClock {
  constructor(t = 0) { this.t = t; this.rate = 1; this.jitter = 0; }
  observe() {}
  setRate(media, rate) { this.rate = rate; }
  now() { return this.t; }
}

const mediaOf = m => (m.media !== undefined ? m.media : -Infinity);

export class Trace {
  constructor(base, meta, messages) {
    this.base = base; this.meta = meta; this.messages = messages;
    const timed = messages.filter(m => m.media !== undefined);
    this.start = timed.length ? timed[0].media : 0;
    this.end = timed.length ? timed[timed.length - 1].media : 0;
  }
  static async load(base, opts = {}) {
    base = base.endsWith('/') ? base : base + '/';
    // fixture.json (ours: box frames for the diff) or the scene-stream fixtures' meta.json
    let meta = {};
    for (const name of ['fixture.json', 'meta.json']) {
      const m = await fetch(base + name);
      if (m.ok) { meta = { ...(await m.json()), ...meta }; }
    }
    const r = await fetch(base + (meta.stream || 'stream.fls1'));
    if (!r.ok) throw new Error(`trace ${base}: HTTP ${r.status}`);
    return new Trace(base, meta, decodeTrace(new Uint8Array(await r.arrayBuffer()), opts));
  }
  imageUrl(hash) { return this.base + (typeof this.meta.image_path === 'string' ? this.meta.image_path : 'img/{hash}.png').replace('{hash}', hash); }
  get size() { const h = this.messages.find(m => m.tag === TAG.HELLO); return h ? h.size : this.meta.size || [402, 874]; }
  boxFrames() { return (this.meta.box || []).map(b => ({ url: this.base + b.file, media: b.media, label: b.label || b.file })); }

  // A session whose scene is exactly the stream's state at media time t.
  sessionAt(t, session = null) {
    const s = session || new Session({ clock: new ManualClock(t) });
    s.clock.t = t;
    for (const m of this.messages) {
      if (mediaOf(m) > t && m.tag !== TAG.HELLO) break;
      s.receive(m);
    }
    s.drain(t);
    return s;
  }

  // Real-time replay into a live session; returns a stop function. rate scales time (time-scale), loop repeats.
  play(session, { rate = 1, loop = false, onEnd = null } = {}) {
    let stopped = false, timer = 0, i = 0, t0 = 0, m0 = this.start;
    const msgs = this.messages;
    const startRun = () => { i = 0; t0 = performance.now() / 1000; step(); };
    const step = () => {
      if (stopped) return;
      const now = performance.now() / 1000;
      while (i < msgs.length && (mediaOf(msgs[i]) - m0) / rate <= now - t0) {
        // re-stamp so a looped replay keeps moving forward in media time
        const m = msgs[i++];
        session.receive(m.media !== undefined ? { ...m, media: m.media + this.loops * (this.end - this.start + 0.5) } : m);
        if (session.onMessage) session.onMessage(m);
      }
      if (i >= msgs.length) {
        if (loop) { this.loops++; m0 = this.start; startRun(); return; }
        if (onEnd) onEnd();
        return;
      }
      timer = setTimeout(step, Math.max(0, ((mediaOf(msgs[i]) - m0) / rate - (performance.now() / 1000 - t0)) * 1000));
    };
    this.loops = 0;
    session.clock.rate = rate;
    startRun();
    return () => { stopped = true; clearTimeout(timer); };
  }
}

export function liveSession(jitter = 0.15) { return new Session({ clock: new Clock({ jitter }) }); }
