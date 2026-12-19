// Headless Chrome for the viewer's tests and the diff tool: a static file server plus a minimal DevTools-protocol client,
// node built-ins only. The viewer runs on SwiftShader (CPU), so WebGPU and WebGL2 work on a runner with no GPU.
import { spawn } from 'node:child_process';
import { createServer } from 'node:http';
import { lstatSync, mkdirSync, readFileSync, readdirSync, rmSync } from 'node:fs';
import { readFile, mkdtemp } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join, normalize, extname, resolve, sep } from 'node:path';

const TYPES = { '.html': 'text/html', '.js': 'text/javascript', '.mjs': 'text/javascript', '.json': 'application/json',
  '.png': 'image/png', '.wasm': 'application/wasm', '.fls1': 'application/octet-stream', '.rgba': 'application/octet-stream' };

// mounts: {'/': dir, '/fx/': dir}; serves files under each, nothing else
export function serve(mounts) {
  const roots = Object.entries(mounts).sort((a, b) => b[0].length - a[0].length).map(([p, d]) => [p, resolve(d)]);
  const server = createServer(async (req, res) => {
    const path = decodeURIComponent(new URL(req.url, 'http://x').pathname);
    for (const [prefix, dir] of roots) {
      if (!path.startsWith(prefix)) continue;
      const file = normalize(join(dir, path.slice(prefix.length) || 'index.html'));
      if (file !== dir && !file.startsWith(dir + sep)) break;
      try {
        const body = await readFile(file);
        res.writeHead(200, { 'Content-Type': TYPES[extname(file)] || 'application/octet-stream', 'Cache-Control': 'no-store' });
        res.end(body);
        return;
      } catch { break; }
    }
    res.writeHead(404); res.end();
  });
  return new Promise(r => server.listen(0, '127.0.0.1', () => r({ server, url: `http://127.0.0.1:${server.address().port}` })));
}

export function chromeBinary() {
  return process.env.FROSTLINE_CHROME || 'google-chrome';
}

// GPU: 'swiftshader' (CPU, the default for tests) or 'gpu' (the machine's own)
export async function launch({ gpu = 'swiftshader', width = 1280, height = 900, extraArgs = [] } = {}) {
  // one folder of this run's holds the profile (p) and is Chrome's TMPDIR: its singleton socket folder and its own temp files
  // (com.google.Chrome.*, .com.google.Chrome.*) land in it, and teardown removes it whole once no Chrome process is left. A short
  // name: the socket's path (TMPDIR/scv-XXXXXX/com.google.Chrome.XXXXXX/SingletonSocket) must stay under 108 bytes
  const home = await mkdtemp(join(process.env.TMPDIR || tmpdir(), 'scv-'));
  const dir = join(home, 'p');
  try { mkdirSync(dir, { mode: 0o700 }); } catch (e) { rmSync(home, { recursive: true, force: true }); throw e; }
  const args = ['--headless=new', '--no-first-run', '--no-default-browser-check', '--disable-extensions', '--mute-audio',
    `--user-data-dir=${dir}`, '--remote-debugging-port=0', `--window-size=${width},${height}`, '--enable-unsafe-webgpu',
    '--force-color-profile=srgb', '--hide-scrollbars'];
  if (process.getuid && process.getuid() === 0) args.push('--no-sandbox');
  if (gpu === 'swiftshader') args.push('--use-angle=swiftshader', '--enable-unsafe-swiftshader', '--use-webgpu-adapter=swiftshader',
    '--enable-features=Vulkan', '--disable-vulkan-surface');
  args.push(...extraArgs, 'about:blank');
  // Chrome stays in node's process group, so a caller that kills the group (pr_check on a timeout or a stop) ends it too
  const proc = spawn(chromeBinary(), args, { stdio: ['ignore', 'ignore', 'pipe'], env: { ...process.env, TMPDIR: home } });
  const profile = `--user-data-dir=${dir}`;
  let ended = false;
  const stops = ['SIGINT', 'SIGTERM'].map(sig => [sig, () => { try { teardown(); } finally { process.kill(process.pid, sig); } }]);
  const unhook = () => {
    process.removeListener('exit', teardown);
    for (const [sig, stop] of stops) process.removeListener(sig, stop);
  };
  // every process of this Chrome ended (a killed one's helpers go on writing in the profile: ENOTEMPTY), then its folder removed
  // (rm follows no link in it). Synchronous: it also runs as node exits, or dies of SIGINT or SIGTERM. The folder goes whatever
  // the kill did; the first error is thrown once both have run
  const teardown = () => {
    if (ended) return;
    ended = true;
    unhook();
    let first = null;
    for (const step of [() => endChrome(proc, profile), () => rmSync(home, { recursive: true, force: true, maxRetries: 3 })]) {
      try { step(); } catch (e) { first ??= e; }
    }
    if (first) throw first;
  };
  process.once('exit', teardown);
  for (const [sig, stop] of stops) process.once(sig, stop);
  let browser;
  try {
    const wsUrl = await new Promise((ok, fail) => {
      let buf = '';
      const timer = setTimeout(() => fail(new Error('chrome did not start: ' + buf.slice(-400))), 30000);
      proc.stderr.on('data', d => {
        buf += d;
        const m = buf.match(/DevTools listening on (ws:\/\/\S+)/);
        if (m) { clearTimeout(timer); ok(m[1]); }
      });
      proc.once('error', e => { clearTimeout(timer); fail(e); });
      proc.on('exit', c => { clearTimeout(timer); fail(new Error(`chrome exited ${c}: ${buf.slice(-400)}`)); });
    });
    browser = await connect(wsUrl);
  } catch (e) {
    teardown();   // a launch that failed leaves no Chrome, no folder and no listener behind
    throw e;
  }
  const close = async () => {
    try { await browser.call('Browser.close'); } catch { /* gone */ }
    await new Promise(r => {
      if (proc.exitCode !== null || proc.signalCode !== null) { r(); return; }
      const timer = setTimeout(r, 5000);   // then teardown kills it
      proc.once('exit', () => { clearTimeout(timer); r(); });
    });
    teardown();
  };
  return { browser, proc, close };
}

// A pid node has not reaped yet is still this Chrome's (alive or a zombie): the number cannot have gone to another process
function unreaped(proc) {
  return proc.pid !== undefined && proc.exitCode === null && proc.signalCode === null ? proc.pid : null;
}

// The processes of one Chrome: the one node started, every process of this user whose command line has this run's exact
// --user-data-dir argument (the profile is a fresh mkdtemp; helpers whose parent exited have another parent), and every
// process below any of those. Zombies are left out: they hold no files
function chromeProcesses(proc, profile) {
  const uid = process.getuid?.();
  const children = new Map(), found = new Set();
  const main = unreaped(proc);
  if (main !== null) found.add(main);
  for (const name of readdirSync('/proc')) {
    if (!/^\d+$/.test(name)) continue;
    const pid = Number(name);
    try {
      const stat = readFileSync(`/proc/${pid}/stat`, 'latin1');
      const [state, ppid] = stat.slice(stat.lastIndexOf(')') + 2).split(' ');
      if (state === 'Z') { found.delete(pid); continue; }
      if (!children.has(Number(ppid))) children.set(Number(ppid), []);
      children.get(Number(ppid)).push(pid);
      if (uid !== undefined && lstatSync(`/proc/${pid}`).uid !== uid) continue;
      // Chrome rewrites its processes' command lines into one string, arguments joined by spaces
      if ((' ' + readFileSync(`/proc/${pid}/cmdline`, 'latin1').replaceAll('\0', ' ') + ' ').includes(` ${profile} `)) found.add(pid);
    } catch { /* it ended */ }
  }
  for (const pid of found) for (const child of children.get(pid) ?? []) found.add(child);   // a Set's loop visits what it adds
  return found;
}

function alive(pid) {
  try {
    const stat = readFileSync(`/proc/${pid}/stat`, 'latin1');
    return stat.slice(stat.lastIndexOf(')') + 2, stat.lastIndexOf(')') + 3) !== 'Z';
  } catch { return false; }
}

const pause = ms => Atomics.wait(new Int32Array(new SharedArrayBuffer(4)), 0, 0, ms);

// End every process of a Chrome: each is stopped as it is found, so none can start a helper behind the walk, until a walk finds
// no new one; then all are killed, and the call waits (5 s at most) until none is left
function endChrome(proc, profile) {
  const stopped = new Set();
  for (let walk = 0; walk < 50; walk++) {
    const fresh = [...chromeProcesses(proc, profile)].filter(pid => !stopped.has(pid));
    if (!fresh.length) break;
    for (const pid of fresh) {
      try { process.kill(pid, 'SIGSTOP'); } catch { /* it ended */ }
      stopped.add(pid);
    }
  }
  for (const pid of stopped) try { process.kill(pid, 'SIGKILL'); } catch { /* it ended */ }
  for (const until = Date.now() + 5000; Date.now() < until && [...stopped].some(alive);) pause(20);
}

function connect(url) {
  const ws = new WebSocket(url);
  let id = 0, closed = null;
  const pend = new Map(), listeners = [];
  ws.onmessage = ev => {
    const m = JSON.parse(ev.data);
    if (m.id && pend.has(m.id)) { const [ok, fail] = pend.get(m.id); pend.delete(m.id); if (m.error) fail(new Error(m.error.message)); else ok(m.result); }
    else for (const l of listeners) l(m);
  };
  // a socket that closes fails every call still waiting, and every later one. Chrome often closes it on Browser.close before
  // the reply comes: a call left waiting never settled, and node ended with nothing printed (a top-level await unsettled)
  ws.onclose = () => {
    closed = new Error('the browser closed its DevTools socket');
    for (const [, fail] of pend.values()) fail(closed);
    pend.clear();
  };
  const call = (method, params = {}, sessionId) => new Promise((ok, fail) => {
    if (closed) { fail(closed); return; }
    const i = ++id; pend.set(i, [ok, fail]);
    ws.send(JSON.stringify({ id: i, method, params, ...(sessionId ? { sessionId } : {}) }));
  });
  return new Promise((ok, fail) => { ws.onopen = () => ok({ call, on: f => listeners.push(f), ws }); ws.onerror = fail; });
}

// A page: navigate, evaluate (awaiting promises, values returned by value), console lines collected.
export async function openPage(browser, url) {
  const { targetId } = await browser.call('Target.createTarget', { url: 'about:blank' });
  const { sessionId } = await browser.call('Target.attachToTarget', { targetId, flatten: true });
  const call = (m, p) => browser.call(m, p, sessionId);
  const logs = [];
  browser.on(m => {
    if (m.sessionId !== sessionId) return;
    if (m.method === 'Runtime.consoleAPICalled') logs.push(m.params.args.map(a => a.value ?? a.description).join(' '));
    if (m.method === 'Runtime.exceptionThrown') logs.push('EXCEPTION ' + (m.params.exceptionDetails.exception?.description || m.params.exceptionDetails.text));
  });
  await call('Runtime.enable'); await call('Page.enable');
  await call('Page.navigate', { url });
  const evaluate = async (expression, timeout = 120000) => {
    const r = await call('Runtime.evaluate', { expression, awaitPromise: true, returnByValue: true, timeout });
    if (r.exceptionDetails) throw new Error(r.exceptionDetails.exception?.description || r.exceptionDetails.text);
    return r.result.value;
  };
  for (let i = 0; i < 200; i++) {
    try { if (await evaluate('document.readyState') === 'complete') break; } catch { /* navigating */ }
    await new Promise(r => setTimeout(r, 50));
  }
  return { call, evaluate, logs, targetId, close: () => browser.call('Target.closeTarget', { targetId }) };
}
