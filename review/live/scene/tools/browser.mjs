// Headless Chrome for the viewer's tests and the diff tool: a static file server plus a minimal DevTools-protocol client,
// node built-ins only. The viewer runs on SwiftShader (CPU), so WebGPU and WebGL2 work on a runner with no GPU.
import { spawn } from 'node:child_process';
import { createServer } from 'node:http';
import { readFile, mkdtemp, rm } from 'node:fs/promises';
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
  const dir = await mkdtemp(join(process.env.TMPDIR || tmpdir(), 'sceneview-chrome-'));
  const args = ['--headless=new', '--no-first-run', '--no-default-browser-check', '--disable-extensions', '--mute-audio',
    `--user-data-dir=${dir}`, '--remote-debugging-port=0', `--window-size=${width},${height}`, '--enable-unsafe-webgpu',
    '--force-color-profile=srgb', '--hide-scrollbars'];
  if (process.getuid && process.getuid() === 0) args.push('--no-sandbox');
  if (gpu === 'swiftshader') args.push('--use-angle=swiftshader', '--enable-unsafe-swiftshader', '--use-webgpu-adapter=swiftshader',
    '--enable-features=Vulkan', '--disable-vulkan-surface');
  args.push(...extraArgs, 'about:blank');
  const proc = spawn(chromeBinary(), args, { stdio: ['ignore', 'ignore', 'pipe'] });
  const wsUrl = await new Promise((ok, fail) => {
    let buf = '';
    const timer = setTimeout(() => fail(new Error('chrome did not start: ' + buf.slice(-400))), 30000);
    proc.stderr.on('data', d => {
      buf += d;
      const m = buf.match(/DevTools listening on (ws:\/\/\S+)/);
      if (m) { clearTimeout(timer); ok(m[1]); }
    });
    proc.on('exit', c => { clearTimeout(timer); fail(new Error(`chrome exited ${c}: ${buf.slice(-400)}`)); });
  });
  const browser = await connect(wsUrl);
  const close = async () => {
    try { await browser.call('Browser.close'); } catch { /* gone */ }
    await new Promise(r => { if (proc.exitCode !== null) r(); else { proc.once('exit', r); setTimeout(() => { proc.kill('SIGKILL'); r(); }, 5000); } });
    await rm(dir, { recursive: true, force: true });
  };
  return { browser, proc, close };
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
