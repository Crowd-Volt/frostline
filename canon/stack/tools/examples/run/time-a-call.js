// Date.now() moves when a device call returns (the sandbox has no host clock), and every reply carries run_elapsed_ms
// (since the run started) and call_ms (this call). Time anything between calls.
const t0 = Date.now();
const screen = d.look();
return {ms: Date.now() - t0, call_ms: screen.call_ms, run_elapsed_ms: screen.run_elapsed_ms};
