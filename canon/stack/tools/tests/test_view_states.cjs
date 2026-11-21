'use strict';

const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const html = fs.readFileSync(path.join(__dirname, '../frostline_watch.html'), 'utf8');
const script = html.split('<script>\n')[1].split('</script>')[0].replace(/\nstart\(\);\s*$/, '');

function classify(setup = '') {
  const browser = vm.createContext({
    document: {addEventListener() {}, getElementById: () => ({getContext() {}, addEventListener() {}})},
    location: {search: '', pathname: '/', hash: ''},
    URLSearchParams, TextEncoder, TextDecoder,
    window: {addEventListener() {}},
    performance: {now: () => 100000},
    Date: class extends Date { static now() { return 1700000000000; } }
  });
  return vm.runInContext(script + '\n' + setup + '\nstatus();', browser);
}

test('connection and access states', () => {
  assert.equal(classify()[0], 'connecting');
  assert.equal(classify('missing = true')[0], 'no-device');
  assert.equal(classify('foreign = true; missing = true')[0], 'permission');
  for (const access of ['sign-in', 'permission', 'expired', 'in-use', 'invalid']) {
    assert.equal(classify('access = ' + JSON.stringify(access))[0], access);
  }
  assert.equal(classify("device = {}; session = {state:'starting', boot:{}}")[0], 'starting');
});

test('still live pictures, transport loss, and time left', () => {
  const ready = "device = {}; session = {state:'ready'}; hasFrame = true; frame = {presentedAt:1699999970}; ";
  const live = classify(ready + 'lastFrame = 99000; rtt = 27');
  assert.deepEqual(Array.from(live.slice(0, 3)), ['live', 'live', 'Live · 27 ms RTT']);
  const stale = classify(ready + 'lastFrame = 97499');
  assert.equal(stale[0], 'reconnecting');
  assert.equal(stale[3], 'Last frame 30 s ago');
  const offline = classify(ready + 'lastFrame = 69999; lastContact = 69999');
  assert.equal(offline[0], 'offline');
  assert.equal(offline[3], 'Last frame 30 s ago');
  const ending = classify(ready + 'lastFrame = 99000; session.boundEnd = 1700000064');
  assert.equal(ending[0], 'ending-soon');
  assert.equal(ending[2], 'Ends in 1:04');
});

test('ended reasons and app restarts', () => {
  const ready = "device = {}; session = {state:'ready'}; hasFrame = true; lastFrame = 99000; ";
  assert.equal(classify(ready + 'app = {alive:false}')[0], 'app-exited');
  assert.match(classify(ready + 'app = {alive:true, restarted:true}')[3], /quit and restarted/);
  assert.equal(classify(ready + "session.state = 'stopping'")[0], 'stopping');
  const reasons = {
    down:/frostline down/,
    bound:/ran out of time/,
    'app-exited':/app exited/,
    'server-died':/server exited/,
    'simulator-stopped':/unexpectedly/
  };
  for (const [reason, message] of Object.entries(reasons)) {
    const ended = classify(ready + "session.endedAt = 1699999990; session.reason = '" + reason + "'");
    assert.equal(ended[0], 'ended');
    assert.match(ended[5], message);
  }
});

test('stream URLs carry viewer tabId and stale retries back off instead of hammering', async () => {
  let now = 10000;
  const fetched = [];
  const noop = () => {};
  const fakeEl = () => ({
    getContext: () => ({drawImage: noop}),
    addEventListener: noop,
    append: noop,
    setAttribute: noop,
    removeAttribute: noop,
    classList: {toggle: noop},
    style: {setProperty: noop},
    dataset: {},
    replaceChildren: noop,
    querySelectorAll: () => [],
  });
  const elements = new Map();
  const getEl = name => {
    if (!elements.has(name)) elements.set(name, fakeEl());
    return elements.get(name);
  };
  let nextStatus = null;
  const browser = vm.createContext({
    document: {addEventListener: noop, getElementById: getEl, querySelector: fakeEl, createElement: fakeEl},
    location: {search: '', pathname: '/', hash: '', href: 'http://127.0.0.1:7447/'},
    URL, URLSearchParams, TextEncoder, TextDecoder, AbortController, AbortSignal,
    crypto: {getRandomValues: arr => { arr.fill(0xab); return arr; }},
    devicePixelRatio: 2,
    window: {addEventListener: noop, VideoDecoder: function() {}},
    performance: {now: () => now, getEntriesByType: () => []},
    Date: class extends Date { static now() { return 1700000000000; } },
    fetch: (url, opts) => {
      fetched.push({url, at: now, signal: opts?.signal});
      if (nextStatus !== null) {
        const status = nextStatus;
        nextStatus = null;
        return Promise.resolve({ok: false, status});
      }
      return new Promise((_, reject) => {
        opts?.signal?.addEventListener('abort', () => reject(Object.assign(new Error('Aborted'), {name: 'AbortError'})));
      });
    },
  });
  vm.runInContext(script, browser);
  vm.runInContext(`
    host = {hostname: 'box', stream: {avcc: true}, visitor: true, visitorControl: false};
    device = {id: 'd1', name: 'd1'};
    session = {session: 's1', state: 'ready'};
    nextCheck = 1e12;
  `, browser);

  const avccUrl = vm.runInContext('streamPath(true)', browser);
  const mjpegUrl = vm.runInContext('streamPath(false)', browser);
  assert.match(avccUrl, /stream\.avcc\?.*viewer=a{0}(ab){16}/);
  assert.match(mjpegUrl, /stream\.mjpeg\?.*viewer=(ab){16}/);

  // First connect at t=10000: must NOT abort at 2.5s (STALE_MS) when no first frame has arrived yet.
  vm.runInContext('tick()', browser);
  assert.equal(fetched.length, 1);
  now = 13000;
  vm.runInContext('tick()', browser);
  assert.equal(fetched.length, 1);
  assert.equal(fetched[0].signal.aborted, false);

  // At t=15000 (FIRST_FRAME_MS = 5000), stale connect aborts and schedules backoff (1000 ms), NOT immediate reconnect.
  now = 15000;
  vm.runInContext('tick()', browser);
  assert.equal(fetched[0].signal.aborted, true);
  assert.equal(fetched.length, 1);

  // Still backing off at +900 ms; retries at +1000 ms (t=16000).
  now = 15900;
  vm.runInContext('tick()', browser);
  assert.equal(fetched.length, 1);
  now = 16000;
  vm.runInContext('tick()', browser);
  assert.equal(fetched.length, 2);

  // Second stall at t=21000 backs off 2000 ms (next retry at t=23000, not t=21000).
  now = 21000;
  vm.runInContext('tick()', browser);
  assert.equal(fetched[1].signal.aborted, true);
  assert.equal(fetched.length, 2);
  now = 22500;
  vm.runInContext('tick()', browser);
  assert.equal(fetched.length, 2);
  now = 23000;
  vm.runInContext('tick()', browser);
  assert.equal(fetched.length, 3);

  // Once a frame paints, retryDelay resets to 250 ms and mid-stream stall aborts at STALE_MS (2500 ms).
  now = 23100;
  vm.runInContext('painted({width: 402, height: 874}, {seq: 1, presentedAt: 1700000000})', browser);
  assert.equal(vm.runInContext('retryDelay', browser), 250);
  now = 25600;
  vm.runInContext('tick()', browser);
  assert.equal(fetched[2].signal.aborted, true);
  assert.equal(fetched.length, 3);
  now = 25850;
  vm.runInContext('tick()', browser);
  assert.equal(fetched.length, 4);

  // HTTP 429 backs off by at least 2000 ms without forcing MJPEG fallback.
  vm.runInContext('cancelMedia(); retryAfter = 0; retryDelay = 250; preferJpeg = false;', browser);
  nextStatus = 429;
  now = 30000;
  await vm.runInContext('receive(true)', browser);
  assert.equal(vm.runInContext('preferJpeg', browser), false);
  assert.equal(vm.runInContext('retryAfter', browser), 32000);
  assert.equal(vm.runInContext('retryDelay', browser), 4000);
});
