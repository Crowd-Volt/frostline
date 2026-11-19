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
