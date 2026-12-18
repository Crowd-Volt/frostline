// Loads a page in headless Chrome and prints what the page's window.__probe promise resolves to, as one JSON line.
// test_live.py serves a probe page through live.py's own handler (its CSP, its /canvaskit/ route) and reads the line.
//   node csp-probe.mjs URL
import { launch, openPage } from './browser.mjs';

const url = process.argv[2];
if (!url) { console.error('usage: node csp-probe.mjs URL'); process.exit(2); }
const { browser, close } = await launch();
let out;
try {
  const page = await openPage(browser, url);
  for (let i = 0; i < 100 && !(await page.evaluate('typeof window.__probe')).startsWith('object'); i++) {
    await new Promise(r => setTimeout(r, 100));
  }
  out = await page.evaluate('window.__probe', 120000);
  out.logs = page.logs;
} catch (e) {
  out = { ok: false, error: String(e) };
} finally {
  await close();
}
console.log(JSON.stringify(out));
