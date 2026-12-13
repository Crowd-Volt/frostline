// What a person reads about their box with the CLI, from a script: the builds d.up takes, the device types, the kit, its health,
// earlier runs and the device's frame timing. Each call throws a FrostlineError (code and a message that names the fix) on failure.
const apps = d.app.list();
const types = d.device.types();
const kit = d.version();
const health = d.doctor();
const failing = (health.checks ?? []).filter(c => c.status === "fail").map(c => `${c.name}: ${c.fix}`);
const runs = d.run.list({limit: 3});
const last = runs.runs.length ? d.run.show() : null;   // this session's own last run
const frames = d.frame.stats({seconds: 1});
let unknown = null;
try {
    d.doctor({requires: "no-such-capability"});
} catch (error) {
    unknown = error.code;   // usage: the message lists the names doctor knows
}
return {
    apps: apps.apps.map(a => a.up),
    default_type: types.default,
    types: types.types.length,
    release: kit.release,
    health: health.status,
    failing,
    runs: runs.count,
    last_state: last && last.state,
    fps: frames.app_fps.fps,
    unknown_capability: unknown,
};
