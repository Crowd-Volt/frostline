// The CLI's launch, session and input flags from a script (codemode-parity A2): each option is the flag in camelCase.
// It starts and stops its own device, so it is not a saved check. Every call throws a FrostlineError (a code and a message
// that names the fix) on failure; the calls that are meant to fail are caught and their codes returned.
const app = d.app.list().apps[0];
if (!app) {
    throw new Error("add a build first: frostline app add PATH");
}
d.down({wait: true, timeout: 120});
const up = d.up(app.up, {
    deviceType: "iphone-16",
    language: "fr-FR",
    locale: "fr_FR",
    timezone: "Asia/Kathmandu",
    statusBarTime: "9:41",
    label: "parity",
    profile: "lean",
});
const relaunched = d.relaunch({until: "first-ui", timeout: 120});
const still = d.wait({still: true, ms: 500, orAfter: 5, ignore: ["0,0,402,60"]});
const dark = d.device.appearance("dark", {wait: 2});
d.device.appearance("light", {wait: 2});
d.key("shift", {down: true});
const released = d.key("shift", {up: true});
const logs = d.logs({source: "native", all: true, tail: 5});
let strict = null;
try {
    d.tap({x: 1, y: 1}, {strict: true});   // the status bar's corner: nothing changes, so a strict tap fails
} catch (error) {
    strict = error.code;
}
let pixel = null;
try {
    d.expect({pixel: ["1,1!=000000"], timeout: 1});
    pixel = "met";
} catch (error) {
    pixel = error.code;
}
let condition = null;
try {
    d.type({text: "x", expect: {gone: "Nothing"}});   // type checks visible and timeout; gone is d.expect's
} catch (error) {
    condition = error.code;
}
const down = d.down({wait: true, timeout: 120});
return {
    app: app.up,
    device_type: up.device,
    ready: up.state,
    relaunched: relaunched.generation,
    still_ms: still.waited_ms,
    dark: dark.appearance,
    released: released.ok,
    log_lines: logs.lines.length,
    strict_tap: strict,
    pixel,
    condition,
    stopped: down.state,
};
