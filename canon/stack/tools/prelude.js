
const DECLARATIONS = Object.freeze({{DECLARATIONS}});
const NAMESPACES = {{NAMESPACES}};
// What runs on the machine the agent runs on (site caller): each path the catalog marks `tool`, and the MCP tool that does it.
const MACHINE = Object.freeze({{MACHINE}});
// The paths a group runs on every member at once (the catalog marks them fanout): d.all(devices).look(), d.all().frame.step().
const FANOUT = Object.freeze({{FANOUT}});
// d.rn.* is no method of the catalog: the whole namespace is the tool of that name (a script gets the TypeError, never a call).
const MACHINE_NAMESPACES = Object.freeze({rn: "rn"});
// Old names (removed_verbs.json code_mode): each throws a TypeError naming the path that does its job now, or that it is gone.
const RENAMED = Object.freeze({{RENAMED}});
// Old fl names (removed_verbs.json fl): each throws a TypeError naming what does its job now.
const FLRENAMED = Object.freeze({{FLRENAMED}});
const plainObject = value => value !== null && typeof value === "object" && !Array.isArray(value);

// The sandbox has no host clock (its Date.now reads one fixed instant), so the script's clock is the broker's: every reply carries
// run_elapsed_ms (app time, host time divided by the device's --time-scale), and a bare Date.now() asks the broker (the `clock` op: not a
// call, not charged) so a loop that never calls the device still sees time pass. The origin is the run's start (its boot sets it, below);
// zero is the run time of the script's first reading, so the worker's own start-up is not the script's time.
const clock = {origin: 0, zero: null, elapsed: 0};
function observe(reply) {
    if (plainObject(reply) && Number.isFinite(reply.run_elapsed_ms)) {
        if (clock.zero === null) clock.zero = reply.run_elapsed_ms - (Number.isFinite(reply.call_ms) ? reply.call_ms : 0);
        clock.elapsed = Math.max(clock.elapsed, reply.run_elapsed_ms - clock.zero);
    }
}
function rpc(op, args) {
    const reply = call(op, args);
    observe(reply);
    return reply;
}
const clockNow = () => {
    try {
        observe(call("clock", {}));
    } catch (_) { /* the bridge is gone (the run is ending): the last reading stands */ }
    return clock.origin + Math.round(clock.elapsed);
};
Object.defineProperty(Date, "now", {value: clockNow, writable: true, configurable: true});
globalThis.Date = new Proxy(Date, {
    construct: (target, args, newTarget) => Reflect.construct(target, args.length ? args : [clockNow()], newTarget),
    apply: target => new target(clockNow()).toString(),
});

const usages = new WeakSet();   // the TypeErrors this prelude raised for a refused call (a script cannot add one by hand)

function usage(path, problem, accepted = DECLARATIONS[path]) {
    const error = new TypeError("d." + path + " " + problem + (accepted ? ". Accepted: " + accepted : ""));
    usages.add(error);
    error.kind = "usage";
    error.code = "usage";
    error.accepted = accepted;
    return error;
}

function options(path, value) {
    if (value === undefined) return {};
    if (!plainObject(value)) throw usage(path, "takes a named options object");
    return {...value};
}

function withLeading(path, key, value, extra) {
    const args = options(path, extra);
    if (Object.hasOwn(args, key)) throw usage(path, "received " + key + " twice");
    return {...args, [key]: value};
}

function alias(path, args, from, to) {
    if (!Object.hasOwn(args, from)) return;
    if (Object.hasOwn(args, to)) throw usage(path, "received " + to + " twice");
    args[to] = args[from];
    delete args[from];
}

// One argument rule: a method takes one options object, and where exactly one option is required and it is a string, that string
// can come first instead: d.key("return"), d.device.openUrl("app://x"), d.net.probe(url, {timeout: 5}). (d.tap takes its target
// first, d.wait a label or a predicate, and d.swipe also takes x1, y1, x2, y2, ms, or the way the finger goes: d.swipe("up").)
const LEADING = Object.freeze({
    up: "app", type: "text", key: "name", wait: "label",
    "net.probe": "url", "net.fake": "url", "net.record": "out", "net.replay": "file", "test.save": "out", "state.restore": "name", "state.rm": "name",
    "state.clear": "app", "device.rotate": "orientation", "device.posture": "state", "device.appearance": "style", "device.openUrl": "url",
    "device.location": "change", "device.keyboard": "change", "device.motion": "change", "device.camera": "change", "device.bluetooth": "change", "device.faceId": "change", "device.profile": "change", "device.memory": "change", "device.backgroundTask": "task", "device.web": "script",
    "device.conditions": "preset",
    "test.xctest": "project", "test.flow": "file", "artifacts.read": "id", "app.remove": "name", "device.ask": "why",
});

// d.net.*: a RegExp goes to the app as re:SOURCE, an id is a word, and json is a body whose text is JSON.stringify's own
function netShaped(path, args) {
    if (args.url instanceof RegExp) args.url = "re:" + args.url.source;
    if (typeof args.id === "number") args.id = String(args.id);
    if (path === "net.fake" && Object.hasOwn(args, "json")) {
        if (Object.hasOwn(args, "body")) throw usage(path, "takes json or body, not both");
        const named = Object.keys(args.headers ?? {}).some(name => name.toLowerCase() === "content-type");
        args.body = JSON.stringify(args.json) ?? "null";
        if (!named) args.headers = {...args.headers, "Content-Type": "application/json"};
        delete args.json;
    }
    return args;
}

function shaped(path, given) {
    if (path === "net.fake" || path === "net.calls" || path === "net.clear") {
        const [address, more] = given;
        const leads = address instanceof RegExp || (path === "net.fake" && typeof address === "string");
        const names = typeof address === "number" || (path !== "net.fake" && typeof address === "string");
        if (given.length > (leads || names ? 2 : 1)) throw usage(path, "takes one named options object or a documented short form");
        return netShaped(path, leads ? withLeading(path, "url", address, more) : names ? withLeading(path, "id", address, more) : options(path, address));
    }
    const [first, second, third, fourth, fifth] = given;
    if (path === "tap") {
        if (given.length > 2) throw usage(path, "takes a target and optional options");
        if (typeof first === "number" && typeof second === "number") return {target: {x: first, y: second}};
        if (plainObject(first)) {
            const target = {...first};
            const legacy = {};
            for (const key of ["hold_ms", "contains", "index", "wait", "scroll", "set", "frames"]) {
                if (Object.hasOwn(target, key)) {
                    legacy[key === "hold_ms" ? "holdMs" : key] = target[key];
                    delete target[key];
                }
            }
            const args = withLeading(path, "target", target, second);
            for (const key of Object.keys(legacy)) {
                if (Object.hasOwn(args, key)) throw usage(path, "received " + key + " twice");
                args[key] = legacy[key];
            }
            return args;
        }
        return withLeading(path, "target", first, second);
    }
    if (path === "swipe" && typeof first === "string") {
        if (!["up", "down", "left", "right"].includes(first)) throw usage(path, 'takes "up", "down", "left" or "right" as its first word, the way the finger goes');
        if (given.length > 2) throw usage(path, "takes a direction and optional options");
        return withLeading(path, "toward", first, second);
    }
    if (path === "swipe" && given.length >= 4 && given.length <= 5) {
        return {x1: first, y1: second, x2: third, y2: fourth, ...(fifth === undefined ? {} : {ms: fifth})};
    }
    if (path === "swipe" && given.length === 2 && plainObject(first) && plainObject(second)) {   // its options behind it, as of d.tap
        for (const key of Object.keys(second)) if (Object.hasOwn(first, key)) throw usage(path, "received " + key + " twice");
        return options(path, {...first, ...second});
    }
    const leading = LEADING[path];
    const shortForm = leading && typeof first === "string";
    // options given in two objects are one: d.wait({label: "Spinner", gone: true}, {timeout: 15})
    const halves = given.length === 2 && plainObject(first) && plainObject(second);
    if (given.length > (shortForm || halves ? 2 : 1)) throw usage(path, "takes one named options object or a documented short form");
    if (halves) for (const key of Object.keys(second)) if (Object.hasOwn(first, key)) throw usage(path, "received " + key + " twice");
    const args = shortForm ? withLeading(path, leading, first, second) : options(path, halves ? {...first, ...second} : first);
    if (path === "wait") {
        alias(path, args, "or_after", "orAfter");
        alias(path, args, "text", "label");
    }
    if (path === "type") {
        alias(path, args, "field", "into");
        alias(path, args, "value", "text");
    }
    if (path === "logs") alias(path, args, "since_last", "sinceLast");
    return args;
}

// Replies are synchronous, with a thenable shim for saved checks that await them.
function settled(reply) {
    if (plainObject(reply) && !Object.isFrozen(reply) && !("then" in reply)) {
        const copy = () => ({...reply});
        Object.defineProperties(reply, {
            then: {value: (done, failed) => Promise.resolve(copy()).then(done, failed)},
            catch: {value: failed => Promise.resolve(copy()).catch(failed)},
            finally: {value: after => Promise.resolve(copy()).finally(after)},
        });
    }
    return reply;
}

// One rule: a call that does not succeed throws a FrostlineError (code, message, reply and the verb's evidence); a call that
// returns always has ok: true. Bad arguments throw a TypeError that prints the accepted shape.
class FrostlineError extends Error {
    constructor(path, reply) {
        super(failureText(reply));
        this.name = "FrostlineError";
        this.code = typeof reply.error === "string" ? reply.error : "device-error";
        this.call = path;
        this.reply = reply;
        for (const key of ["first_unmet", "screen", "rows", "teardown", "remaining_resources", "artifact", "image_reason", "url_schemes", "next", "hint", "or"]) {
            if (Object.hasOwn(reply, key)) this[key] = reply[key];
        }
    }
}

// then is text and one more sentence: a message that ends its own sentence gets no second period (onboarding audit 12-16: a busy
// up read "...and try again.. Next: frostline down").
const then = (text, more) => text.replace(/\.?\s*$/, "") + ". " + more;

function failureText(reply) {
    let text = typeof reply.message === "string" && reply.message ? reply.message : String(reply.error || "call failed");
    if (typeof reply.first_unmet === "string" && !text.includes(reply.first_unmet) && !/\bexpected /.test(text)) text = then(text, "Unmet: " + reply.first_unmet);
    const labels = plainObject(reply.screen) && Array.isArray(reply.screen.labels) ? reply.screen.labels : null;
    if (labels && labels.length && !text.includes("Screen shows: ")) text = then(text, "Screen shows: " + labels.slice(0, 8).map(String).join(" | "));
    if (typeof reply.hint === "string" && reply.hint) text = then(text, "Hint: " + reply.hint);
    if (typeof reply.next !== "string" || !reply.next) return text.slice(0, 1500);
    const next = "Next: " + reply.next;   // last, and whole, whatever stands before it: half a command is worse than none
    return then(text.slice(0, 1498 - next.length), next);
}

function usageFailure(path, reply) {
    if (reply.argument) return usage(path, "refused " + reply.argument + (reply.why ? " (" + reply.why + ")" : ""));
    const said = typeof reply.message === "string" ? reply.message.replace(/\s+/g, " ").slice(0, 400) : "";
    if (!said) return usage(path, "refused its options");
    const accepted = DECLARATIONS[path];
    const error = new TypeError(said.includes("Accepted: ") || !accepted ? said : said + ". Accepted: " + accepted);
    usages.add(error);
    error.kind = error.code = "usage";
    error.accepted = accepted;
    return error;
}

function checked(path, reply) {
    if (reply.ok) return reply;
    throw reply.error === "usage" ? usageFailure(path, reply) : failures.register(new FrostlineError(path, reply), reply.failure_id);
}

// Which uncaught value is a FrostlineError this prelude raised for a call? Kept in a WeakMap nothing else can reach, not as a
// property: a script can set any property, subclass FrostlineError or build one by hand, and none of that is registered here.
const failures = (() => {
    const ids = new WeakMap();
    return {
        register: (error, id) => { if (Number.isInteger(id)) ids.set(error, id); return error; },
        idOf: value => (value !== null && typeof value === "object" ? ids.get(value) : undefined),
    };
})();
const bridge = call;

// What a script prints: an object, and a list that holds one, as JSON, as it is returned (the worker's own console says [object Object]);
// what has words of its own, a string, an Error, a Date, a list of plain values ("1,2"), in these: a check may read them.
const print = console.log.bind(console);
function printed(value) {
    if (value === null || typeof value !== "object") return String(value);
    const members = value instanceof Map || value instanceof Set;
    const words = Array.isArray(value) ? value.every(item => item === null || typeof item !== "object") : value.toString !== Object.prototype.toString;
    if (words && !members) return String(value);
    try { return JSON.stringify(members ? [...value] : value) ?? String(value); } catch (_) { return String(value); }   // a loop, a BigInt
}
for (const name of ["log", "info", "debug", "warn", "error"]) {
    Object.defineProperty(console, name, {writable: true, configurable: true, value: (...values) => print(values.map(printed).join(" "))});
}

// The end of the script, reported to the broker over the bridge (the one structured channel: stdout is the script's own).
// __flUncaught is the rejection handler guest_body chains on the script; __flValue prints a returned value.
Object.defineProperties(globalThis, {
    __flUncaught: {value: error => {
        const id = failures.idOf(error);
        try {
            bridge("uncaught", {failure_id: id === undefined ? null : id, kind: id !== undefined ? "frostline" : usages.has(error) ? "usage" : "other"});
        } catch (_) { /* the run already ended: its own failure is the result */ }
        throw error;
    }},
    __flValue: {value: value => {
        if (value !== undefined) console.log(typeof value === "string" ? value : JSON.stringify(value));
    }},
});

function invoke(path, args, device = null) {
    const send = () => {
        const done = settled(checked(path, rpc("device", device === null ? {path, options: args} : {path, options: args, device})));
        if (device === null && (path === "up" || path === "relaunch")) events.crashed = false;   // a new launch can crash again
        return done;
    };
    events.calls++;
    if (device !== null || !events.subs.length || events.busy) return send();
    let reply;
    try {
        reply = send();
    } catch (error) {
        if (!(error instanceof FrostlineError)) throw error;
        const seen = dispatch(path, null, error);
        if (!(seen.alertActed && retried(path, args))) {
            if (seen.fired.length) error.events = seen.fired;
            if (seen.failed.length) error.event_failures = seen.failed;
            throw error;
        }
        // an alert handler acted after a read-only call failed: once more, after the alert's dismissal has settled (measured on
        // lab 9: a wait retried at once still found the alert on screen, mid-animation)
        quietly(settle);
        reply = send();
    }
    const seen = dispatch(path, reply, null);
    if (seen.failed.length && !Object.isFrozen(reply)) reply.event_failures = seen.failed;   // the call itself succeeded: it returns
    return reply;
}

// a wait, or an expect whose answer the handler's own dismissal cannot fake (not change or navigated)
function retried(path, args) {
    return path === "wait" || (path === "expect" && !(plainObject(args) && (args.change || args.navigated)));
}

// run fn with events off (a handler's or an event read's calls raise none), restoring the state it found
function quietly(fn) {
    const was = events.busy;
    events.busy = true;
    try { return fn(); } finally { events.busy = was; }
}

// d.when(event, handler): a script has no event loop (every d.* call blocks), so events are checked after each call on the run's own
// device returns and their handlers run there, before the script's next line, never during a call. A handler's own calls raise no
// events. Nothing is read for an event nobody subscribed to; an alert read and a status read follow only a screen change or a
// failure, a log read follows every call while a log handler is on. Each read is an ordinary call, in the budget and the journal.
const EVENTS = Object.freeze(["alert", "screen", "log", "crash"]);
const RETRIED = new Set(["wait", "expect"]);   // read-only: safe to ask again after an alert handler dismissed what hid the answer
const SCREEN_PATHS = new Set(["up", "relaunch", "device.openUrl"]);   // a lifecycle call that succeeded shows a new screen
const events = {subs: [], busy: false, calls: 0, alerts: new Set(), crashed: false, cursors: 0};

const ACTIONS = new Set(["tap", "type", "swipe", "key", "gesture"]);   // an action whose settle went on in the background has no effect
// an action's effect is in its own reply when it settled, else in the next call's previous_input
const saysChanged = carrier => plainObject(carrier) && plainObject(carrier.effect) && carrier.effect.screen_changed === true;
function screenChanged(path, reply) {
    return reply !== null && (SCREEN_PATHS.has(path) || saysChanged(reply) || saysChanged(reply.previous_input));
}
function screenMayHaveChanged(path, reply) {
    return reply !== null && ACTIONS.has(path) && !(plainObject(reply.effect) && reply.effect.screen_changed === false);
}

// ONLY: the one new subscription a priming read is for (d.when), so what is already on screen does not fire the others again
function dispatch(path, reply, error, only = null) {
    const seen = {fired: [], alertActed: false, failed: []};
    const wanted = event => events.subs.some(sub => sub.active && sub.event === event && (only === null || sub === only));
    // an event read that fails is reported on the call (event_failures), never instead of the call's own result
    const read = (event, fn) => {
        try { return fn(); } catch (failure) {
            if (!(failure instanceof FrostlineError)) throw failure;
            seen.failed.push({event, code: failure.code, message: failure.message});
            return null;
        }
    };
    // TO: which subscriptions hear it (default: the priming one alone, or all)
    const fire = (event, payload, to = sub => only === null || sub === only) => {
        for (const sub of events.subs.slice()) {
            if (!sub.active || sub.event !== event || !to(sub)) continue;
            if (sub.once) off(sub);
            sub.fired++;
            const before = events.calls;
            sub.handler(Object.freeze({event, call: path, ...payload}));
            if (event === "alert" && events.calls > before) seen.alertActed = true;
        }
        seen.fired.push(event);
    };
    const changed = screenChanged(path, reply);
    const look = changed || screenMayHaveChanged(path, reply) || error !== null || path === "when";   // when alert and crash read
    quietly(() => {
        if (changed && wanted("screen")) fire("screen", {});
        if (wanted("alert") && look) {
            if (error !== null) read("alert", settle);   // an alert that failed this call may still be animating in; a tap then is ignored
            // a priming read gives the new handler every alert on screen, and the others only those they have not seen
            const {all, fresh} = read("alert", newAlerts) || {all: [], fresh: []};
            for (const alert of only === null ? fresh : all) {
                const payload = {alert, tap: label => d.tap({ref: alert.action(label).ref()})};
                fire("alert", payload, sub => only === null || sub === only || fresh.includes(alert));
            }
        }
        if (wanted("crash") && !events.crashed && look) {
            // only a status that says the app is gone is a crash; one that cannot say (before the first frame) is none
            if (read("crash", appAlive) === false) {
                events.crashed = true;
                fire("crash", {app_alive: false, ...(error === null ? {} : {code: error.code, message: error.message})}, () => true);   // every crash handler
            }
        }
        for (const sub of events.subs.slice()) {
            if (!sub.active || sub.event !== "log" || (only !== null && sub !== only)) continue;
            for (const line of read("log", () => logLines(sub)) || []) {
                if (!sub.active) break;
                fire("log", {source: sub.source, line});
            }
        }
    });
    return seen;
}

// wait for a still screen (an alert's entrance or dismissal), at most 5 s; a screen that never stills is the next call's to report
function settle() {
    try { invoke("wait", {still: true, timeout: 5}); } catch (error) { if (!(error instanceof FrostlineError)) throw error; }
}

// every alert on screen, and the fresh ones not there at the last read: an alert fires once per appearance (same kind, title, buttons)
function newAlerts() {
    const all = fl.snapshot().alerts(10);
    const keys = all.map(alert => JSON.stringify([alert.kind, alert.title, alert.actions.map(action => action.label)]));
    const fresh = all.filter((_, i) => !events.alerts.has(keys[i]));
    events.alerts = new Set(keys);
    return {all, fresh};
}

// true, false, or null when the status cannot say (before the app's first frame)
function appAlive() {
    const alive = invoke("status", {}).app_alive;
    return typeof alive === "boolean" ? alive : null;
}

// a log handler reads with a cursor of its own (the broker keeps it apart from d.logs({sinceLast: true})), so it sees each line once
function logLines(sub) {
    const options = {source: sub.source, sinceLast: true, ...(sub.grep === undefined ? {} : {grep: sub.grep})};
    const reply = checked("logs", rpc("device", {path: "logs", options, cursor: sub.cursor}));
    return reply.lines;
}

function off(sub) {
    sub.active = false;
    events.subs = events.subs.filter(one => one !== sub);
}

function when(...given) {
    const named = given.length === 1 && plainObject(given[0]);
    const [event, handler, extra] = named ? [given[0].event, given[0].handler, (({event, handler, ...rest}) => rest)(given[0])] : given;
    if (!named && typeof event === "string" && typeof handler !== "function" && !EVENTS.includes(event)) {
        throw usage("when", "takes an event and a handler; another device is d.on(" + JSON.stringify(event) + ")");
    }
    if (!EVENTS.includes(event)) {
        const near = typeof event === "string" ? EVENTS.filter(name => distance(event.toLowerCase(), name) <= 2) : [];
        throw usage("when", "takes an event: " + EVENTS.map(name => JSON.stringify(name)).join(", ") +
            (near.length ? "; did you mean " + JSON.stringify(near[0]) + "?" : ""));
    }
    if (typeof handler !== "function") throw usage("when", "takes a handler function second: d.when(" + JSON.stringify(event) + ", e => { ... })");
    if (handler.constructor && handler.constructor.name === "AsyncFunction") throw usage("when", "runs its handler synchronously: pass a plain function");
    const opts = extra === undefined ? {} : extra;
    if (!plainObject(opts)) throw usage("when", "takes options {once} (and source, grep for log) third");
    const allowed = event === "log" ? ["once", "source", "grep"] : ["once"];
    const unknown = Object.keys(opts).find(key => !allowed.includes(key));
    if (unknown !== undefined) throw usage("when", "refused " + unknown + " for " + JSON.stringify(event));
    if (opts.once !== undefined && typeof opts.once !== "boolean") throw usage("when", "takes once: true or false");
    const source = opts.source === undefined ? "js" : opts.source;
    if (event === "log" && !["js", "native", "app-stdout"].includes(source)) throw usage("when", "takes source js, native or app-stdout");
    if (opts.grep !== undefined && (typeof opts.grep !== "string" || !opts.grep || opts.grep.length > 256)) {
        throw usage("when", "takes grep as text of 1 to 256 characters");
    }
    const sub = {event, handler, once: opts.once === true, active: true, fired: 0, source, grep: opts.grep};
    if (event === "log") {
        sub.cursor = "events-" + ++events.cursors;
        quietly(() => logLines(sub));   // from now on: the lines already written are not events
    }
    events.subs.push(sub);
    if (event === "alert" || event === "crash") dispatch("when", null, null, sub);   // an alert already up, or an app gone, fires at once
    return Object.freeze({event, get fired() { return sub.fired; }, off: () => off(sub)});
}

function record(...given) {
    if (given.length !== 1) throw usage("record", "takes one named options object");
    const {during, ...args} = options("record", given[0]);
    if (typeof during !== "function") throw usage("record", "needs a synchronous during callback");
    if (Object.hasOwn(args, "action")) throw usage("record", "does not take action");
    // the contact strip holds 2-12 frames: a larger count is clamped and reported, not refused
    const requested = args.frames;
    if (Number.isInteger(requested) && requested > 12) args.frames = 12;
    checked("record", rpc("record", {...args, action: "start"}));
    let action, result;
    try {
        action = during();
        if (action instanceof Promise) throw usage("record", "runs its callback synchronously");
    } finally {
        result = rpc("record", {action: "stop"});
    }
    checked("record", result);
    return settled(Number.isInteger(requested) && requested > 12 ? {...result, frames_requested: requested} : result);
}

// d.wait(() => cond, {timeout, every}) waits for a condition the script computes: it calls the synchronous predicate and, while the
// value is falsy, pauses `every` app seconds (d.wait({ms}), a broker pause) and asks again, for at most `timeout` app seconds. The reply's
// value is the first truthy result; the error at the timeout carries the value it gave up on as `last`.
function waitFor(predicate, second) {
    if (predicate.constructor && predicate.constructor.name === "AsyncFunction") {
        throw usage("wait", "runs its predicate synchronously: pass a plain function, not an async one");
    }
    const {timeout = 15, every = 0.5, ...rest} = options("wait", second);
    const extra = Object.keys(rest);
    if (extra.length) throw usage("wait", "refused " + extra[0] + " with a predicate");
    if (typeof timeout !== "number" || !Number.isFinite(timeout) || timeout < 0 || timeout > 600) {
        throw usage("wait", "takes timeout from 0 to 600 app seconds with a predicate");
    }
    if (typeof every !== "number" || !Number.isFinite(every) || every < 0.25 || every > 60) {
        throw usage("wait", "takes every from 0.25 to 60 app seconds with a predicate");
    }
    // Every poll costs at least one call (the pause), so a wait that could spend half of what the run has left is refused here,
    // where the script can still fix it, instead of ending the run at the call limit.
    const polls_max = Math.floor(timeout / every) + 1;
    const budget = rpc("clock", {});
    if (plainObject(budget) && Number.isFinite(budget.calls_left) && polls_max > budget.calls_left / 2) {
        throw usage("wait", "could poll " + polls_max + " times (timeout " + timeout + " s / every " + every + " s), more than half of the " +
            budget.calls_left + " calls left in this run; raise every or lower timeout");
    }
    const started = Date.now();
    let polls = 0;
    let last;
    let cut = false;
    const ask = () => {
        polls++;
        last = predicate();
        if (last instanceof Promise) {
            last.catch(() => {});
            throw usage("wait", "runs its predicate synchronously: it returned a Promise");
        }
        return last;
    };
    const met = () => settled({ok: true, value: last, polls, waited_ms: Date.now() - started, run_elapsed_ms: Math.round(clock.elapsed)});
    while (true) {
        if (ask()) return met();
        const remaining = timeout * 1000 - (Date.now() - started);
        if (remaining <= 0) break;
        // Near the run deadline the pause is cut to the time left; when there is none, the predicate gets one last look.
        const left = rpc("clock", {});
        let pause = Math.min(every * 1000, remaining);
        if (plainObject(left) && Number.isFinite(left.run_left_ms)) pause = Math.min(pause, left.run_left_ms - 100);
        if (pause < 1) {
            cut = true;
            break;
        }
        try {
            invoke("wait", {ms: pause});
        } catch (error) {
            if (!(error instanceof FrostlineError) || error.code !== "timeout") throw error;
            cut = true;
            break;
        }
    }
    if (cut && ask()) return met();
    let shown;
    try { shown = JSON.stringify(last); } catch (_) { shown = undefined; }
    const text = String(shown === undefined ? last : shown).slice(0, 200);
    const error = new FrostlineError("wait", {ok: false, error: "timeout",
        message: "d.wait gave up after " + (cut ? Math.round(Date.now() - started) / 1000 : timeout) + " app s and " + polls + " poll(s)" +
            (cut ? ", cut short by the run deadline" : "") + "; the predicate last returned " + text});
    error.last = last;
    throw error;
}

function wait(device, given) {
    if (typeof given[0] === "function") {
        if (given.length > 2) throw usage("wait", "takes a predicate and optional options");
        return waitFor(given[0], given[1]);
    }
    return invoke("wait", shaped("wait", given), device);
}

// What a guessed name means, mostly a CLI verb whose script call has another name. A guess is compared in lower case without "-"
// and "_", so waitStable, wait_stable and wait-stable are one guess: [guesses, the call to write, the method it names]. The list
// is generated from the operations' `guesses` in verbs.json.
const MEANT = new Map();
for (const [guesses, call, path] of {{MEANT}}) {
    for (const guess of guesses.split(" ")) MEANT.set(guess, {call, path});
}

function distance(a, b) {
    const row = Array.from({length: b.length + 1}, (_, i) => i);
    for (let i = 1; i <= a.length; i++) {
        let previous = row[0]++;
        for (let j = 1; j <= b.length; j++) {
            const current = row[j];
            row[j] = Math.min(row[j] + 1, row[j - 1] + 1, previous + (a[i - 1] === b[j - 1] ? 0 : 1));
            previous = current;
        }
    }
    return row[b.length];
}

// The call a wrong name most likely meant: a known guess, else the nearest spelling(s), the same name in a namespace first.
function meant(namespace, name) {
    const wanted = name.toLowerCase().replace(/[-_]/g, "");
    if (!namespace && MEANT.has(wanted)) return MEANT.get(wanted);
    const scope = Object.keys(DECLARATIONS).filter(path => !namespace || path.startsWith(namespace + "."));
    const scored = scope.map(path => ({path, score: distance(wanted, path.split(".").pop().toLowerCase())}));
    const best = Math.min(...scored.map(entry => entry.score));
    if (best > (wanted.length < 4 ? 1 : Math.max(2, Math.floor(wanted.length / 3)))) return null;
    const near = scored.filter(entry => entry.score === best).slice(0, 3).map(entry => entry.path);
    return {call: near.map(path => "d." + path).join(" or "), path: near[0]};
}

const PROBES = new Set(["then", "toJSON", "constructor", "toString", "valueOf", "length", "name", "prototype",
    "nodeType", "asymmetricMatch", "$$typeof", "@@__IMMUTABLE_ITERABLE__@@"]);
// A caller-site operation cannot run in a script on the box: the TypeError names the MCP tool that does it.
function machineRefusal(path, tool) {
    const action = path.split(".").pop();
    return usage(path, "runs on your machine, not in a script: call the MCP tool " + tool + '({action: "' + action + '", ...}) (search("' + tool +
        '") shows its options)', null);
}

function machineNamespace(namespace, tool) {
    return new Proxy(Object.freeze(Object.create(null)), {
        get: (_, prop) => {
            if (typeof prop !== "string" || PROBES.has(prop)) return undefined;
            throw machineRefusal(namespace + "." + prop, tool);
        },
    });
}

function deviceObject(fields, namespace = "") {
    return new Proxy(Object.freeze(Object.assign(Object.create(null), fields)), {
        get(target, prop) {
            if (typeof prop !== "string" || Object.hasOwn(target, prop) || PROBES.has(prop)) return target[prop];
            const name = /^[A-Za-z][A-Za-z0-9_-]{0,39}$/.test(prop) ? prop : "<unknown>";
            const prefix = namespace ? namespace + "." : "";
            if (!namespace && name === "verb") {
                throw usage(name, 'is retired. Use search("query") to find a typed method');
            }
            if (Object.hasOwn(MACHINE, prefix + name)) {
                throw machineRefusal(prefix + name, MACHINE[prefix + name]);
            }
            if (Object.hasOwn(RENAMED, prefix + name)) {
                const now = RENAMED[prefix + name];
                if (now === null) throw usage(prefix + name, "was removed", null);
                if (now.startsWith("frostline ")) throw usage(prefix + name, "was removed; from a shell: " + now, null);
                throw usage(prefix + name, "is now d." + now, DECLARATIONS[now]);
            }
            const found = meant(namespace, name);
            if (!found) {
                const known = namespace ? "; d." + namespace + " has " + Object.keys(target).join(", ") : "";
                throw usage(prefix + name, "is not a device method" + known + '; search("' + name + '") finds typed methods', null);
            }
            throw usage(prefix + name, "is not a device method; did you mean " + found.call + "?", DECLARATIONS[found.path]);
        },
    });
}

// d is the run's device; d.on(NAME) is the same API on another device of the caller's (on a shared box, NAME is in the
// caller's own namespace, and the service checks every call against its owner).
function makeDevice(device, extra = {}) {
    const core = {...extra};
    const groups = Object.fromEntries(NAMESPACES.map(namespace => [namespace, {}]));
    for (const path of Object.keys(DECLARATIONS)) {
        const [first, second] = path.split(".");
        let method;
        if (path === "record") {
            method = device === null ? record : () => {
                throw usage("record", "runs on the run's own device: use d.record, or run execute with device " + JSON.stringify(device));
            };
        } else if (path === "wait") {
            method = (...given) => wait(device, given);
        } else if (path === "on") {
            method = on;
        } else if (path === "when") {
            method = device === null ? when : () => {
                throw usage("when", "runs on the run's own device: use d.when, or run execute with device " + JSON.stringify(device));
            };
        } else if (path === "fork") {   // a handle on the new device, its reply as forked (DESIGN-multidev 2a)
            method = (...given) => {
                const reply = invoke(path, shaped(path, given), device);
                return makeDevice(reply.device, {forked: reply});
            };
        } else if (path === "all") {
            method = all;
        } else if (Object.hasOwn(MACHINE, path)) {
            method = () => { throw machineRefusal(path, MACHINE[path]); };
        } else {
            method = (...given) => invoke(path, shaped(path, given), device);
        }
        if (second) groups[first][second] = method;
        else core[first] = method;
    }
    for (const [name, group] of Object.entries(groups)) core[name] = deviceObject(group, name);
    for (const [name, tool] of Object.entries(MACHINE_NAMESPACES)) core[name] = machineNamespace(name, tool);
    const handle = deviceObject(core);
    handles.set(handle, device);
    return handle;
}
const handles = new WeakMap();   // each device handle this prelude made -> its name (null: the run's device)

// d.all(devices) is a group: each fanout method runs on every member at once on the broker and answers one slot per member, in
// the group's order. It never throws for one member's failure (reply.ok is false and reply.failed names them); a refused
// call shape throws before anything is sent. d.all() is every device of this session that is up; an unclaimed warm-pool standby
// (standby: true from its first state, booting) is none of them, though a down of a device boots one under that device's name.
function all(...given) {
    const named = given.length === 1 && plainObject(given[0]) && Object.keys(given[0]).join() === "devices";
    let list = named ? given[0].devices : given[0];
    if (given.length > 1 || (list !== undefined && !Array.isArray(list))) throw usage("all", "takes one list of devices or device names");
    if (list === undefined) {
        list = invoke("device.list", {}).devices
            .filter(row => typeof row.device === "string" && !["ended", "failed", "orphaned", "standby"].includes(row.state) && row.standby !== true)
            .map(row => row.device);
        if (!list.length) throw usage("all", 'found no device of this session up: name them, d.all(["a", "b"])');
    }
    const names = list.map(item => {
        if (handles.has(item)) return handles.get(item);
        if (typeof item === "string" && /^[0-9A-Za-z][0-9A-Za-z-]{0,15}$/.test(item)) return item;
        throw usage("all", "takes devices (d, d.on(\"b\")) or device names");
    });
    if (new Set(names).size !== names.length) throw usage("all", "names one device twice");
    const fields = {members: Object.freeze(names.map(name => (name === null ? d : on(name))))};
    for (const path of FANOUT) {
        const [first, second] = path.split(".");
        const method = (...args) => {
            if (path === "wait" && typeof args[0] === "function") throw usage("wait", "with a predicate runs on one device: g.members[i].wait(...)");
            const reply = rpc("group", {path, options: shaped(path, args), devices: names});
            return settled(Array.isArray(reply.devices) ? reply : checked(path, reply));
        };
        if (second) (fields[first] ??= {})[second] = method;
        else fields[first] = method;
    }
    for (const name of NAMESPACES) if (fields[name]) fields[name] = groupObject(fields[name], name + ".");
    return groupObject(fields, "");
}

// fl.each(devices, fn, {args, timeout}) runs fn on each device at once, each in a run of its own (its own worker, budget and
// teardown) where d is that device. fn is sent as its source text: it sees (d, args) and the globals, never this script's
// variables. args and each value fn returns are JSON (64 KiB each). One row per device, in order; one device's failure is its row.
function each(...given) {
    const fail = problem => {
        const error = new TypeError("fl.each " + problem + ". Accepted: fl.each(devices, (d, args) => value, {args?, timeout?})");
        usages.add(error);
        error.kind = error.code = "usage";
        return error;
    };
    const [devices, fn, opts = {}] = given;
    const group = devices !== null && typeof devices === "object" && !handles.has(devices) && !Array.isArray(devices);
    const list = Array.isArray(devices) ? devices : group && Array.isArray(devices.members) ? devices.members : null;
    if (given.length < 2 || given.length > 3 || !list) throw fail("takes a list of devices (or a group) and a function");
    if (typeof fn !== "function") throw fail("takes the function to run on each device second");
    if (!plainObject(opts) || Object.keys(opts).some(key => key !== "args" && key !== "timeout")) throw fail("takes options {args, timeout}");
    const names = list.map(item => {
        if (handles.has(item)) return handles.get(item);
        if (typeof item === "string" && /^[0-9A-Za-z][0-9A-Za-z-]{0,15}$/.test(item)) return item;
        throw fail("takes devices (d, d.on(\"b\")) or device names");
    });
    const source = String(fn);   // the worker locks Function.prototype.toString down; String(fn) is the source text
    const args = JSON.stringify(opts.args === undefined ? null : opts.args);
    if (source.includes("[native code]")) throw fail("runs a function written in the script, not a built-in one");
    if (args === undefined || args.length > 65536) throw fail("takes args as one JSON value of at most 64 KiB");
    const reply = rpc("each", {devices: names, source, args, timeout: opts.timeout === undefined ? null : opts.timeout});
    if (!Array.isArray(reply.devices)) checked("each", reply);
    return reply;
}

// review.compare(before, after, {meant}) sorts what differs between recordings this script kept. review.flow(name, {before, after},
// steps) plays the same steps on two builds, on a phone of its own, and does the same with what it saw. Both are done outside this
// script; a flow goes on when the script ends, and the same call in the next script picks it up.
const review = (() => {
    const shapes = {
        compare: "review.compare(before, after, {meant?, name?, image?}), each a kept recording, its artifact, or a list of them",
        flow: "review.flow(name, {before, after, meant?, dark?, largeText?, motion?, times?, wait?, image?}, (d) => { ... })",
    };
    const fail = (method, problem) => {
        const error = new TypeError("review." + method + " " + problem + ". Accepted: " + shapes[method]);
        usages.add(error);
        error.kind = error.code = "usage";
        return error;
    };
    const named = (method, options, allowed) => {
        const wrong = plainObject(options) ? Object.keys(options).find(key => !allowed.includes(key)) : "options";
        if (wrong !== undefined) throw fail(method, "does not take " + wrong);
        const {meant = []} = options;
        if (!Array.isArray(meant) || meant.some(name => typeof name !== "string")) throw fail(method, "takes meant as a list of names, as they are on the screen");
        return meant;
    };
    const flag = (method, options, key) => {
        if (options[key] !== undefined && typeof options[key] !== "boolean") throw fail(method, "takes " + key + " as true or false");
        return options[key] === true;
    };
    const ask = (method, args) => {
        const reply = rpc("review", {action: method, ...args});
        if (!reply.ok && reply.error === "usage") throw fail(method, "refused: " + String(reply.message).replace(/\.$/, ""));
        return checked("review." + method, reply);
    };
    const kept = (method, given) => (Array.isArray(given) ? given : [given]).map(item => {
        const id = typeof item === "string" ? item : item?.artifact?.id ?? item?.id;
        if (typeof id !== "string") throw fail(method, "takes recordings made with d.record({layers: true, keep: true, ...})");
        return id;
    });
    return Object.freeze({
        compare(before, after, options = {}) {
            const meant = named("compare", options, ["meant", "name", "image"]);
            return ask("compare", {before: kept("compare", before), after: kept("compare", after), meant, name: options.name ?? null, image: flag("compare", options, "image")});
        },
        flow(name, options, steps) {
            if (typeof name !== "string" || !name.trim()) throw fail("flow", "takes a name first: what the steps do");
            const meant = named("flow", options, ["before", "after", "meant", "dark", "largeText", "motion", "times", "wait", "image"]);
            if (typeof options.before !== "string" || typeof options.after !== "string") throw fail("flow", "takes two builds, before and after, by the names d.app.list() gives them");
            if (typeof steps !== "function") throw fail("flow", "takes the steps as a function of d last");
            const source = String(steps);
            if (source.includes("[native code]")) throw fail("flow", "runs a function written in the script, not a built-in one");
            if (source.length > 65536) throw fail("flow", "takes steps of at most 64 KiB");
            return ask("flow", {name, source, before_app: options.before, after_app: options.after, meant, dark: flag("flow", options, "dark"),
                large_text: flag("flow", options, "largeText"), image: flag("flow", options, "image"), still: options.motion !== undefined && !flag("flow", options, "motion"), times: options.times ?? null, wait: options.wait ?? null});
        },
    });
})();

function groupObject(fields, prefix) {
    return new Proxy(Object.freeze(Object.assign(Object.create(null), fields)), {
        get(target, prop) {
            if (typeof prop !== "string" || Object.hasOwn(target, prop) || PROBES.has(prop)) return target[prop];
            const path = prefix + prop;
            if (Object.hasOwn(DECLARATIONS, path) || NAMESPACES.includes(path)) throw usage(path, "does not run on a group: call it on one member, g.members[i]." + path);
            throw usage(path, "is not a group method; a group has members and the methods that run on every device at once");
        },
    });
}

// {create: true} says the script means a new name; the type check reads it, the device is the same either way.
function on(...given) {
    const creates = value => plainObject(value) && value.create === true && Object.keys(value).join() === "create";
    const named = given.length === 1 && plainObject(given[0]) && ["name", "name,create"].includes(Object.keys(given[0]).join()) &&
        (given[0].create === undefined || given[0].create === true);
    const name = named ? given[0].name : given[0];
    const shaped = named || given.length === 1 || given.length === 2 && creates(given[1]);
    if (!shaped || typeof name !== "string" || !/^[0-9A-Za-z][0-9A-Za-z-]{0,15}$/.test(name)) {
        throw usage("on", "takes one device name: letters, digits and hyphens, at most 16 characters, and {create: true} for a new one");
    }
    return makeDevice(name);
}

const d = makeDevice(null);

const search = (query = {}) => {
    const reply = rpc("search", typeof query === "string" ? {query} : query);
    if (!reply.ok) throw new TypeError(reply.message || "invalid search options");
    const {items, remaining, next, note} = reply;
    return {items, remaining, next, ...(note ? {note} : {})};
};

const artifactAccess = Object.freeze({
    list: (options = {}) => settled(checked("artifacts.list", rpc("artifacts", {...options, action: "list"}))),
    read: (id, options = {}) => settled(checked("artifacts.read", rpc("artifacts", {...options, id, action: "read"}))),
});
// There are no timers: each d.* call blocks until the device answers, so a script runs top to bottom. setTimeout and setInterval
// throw with the d.wait call to write instead (an awaited `new Promise(r => setTimeout(r, ms))` rejects with the same message).
const pauseCode = ms => "d.wait({ms: " + (typeof ms === "number" && Number.isFinite(ms) && ms >= 0 ? ms : "N") + "})";
Object.defineProperty(globalThis, "setTimeout", {writable: true, configurable: true, value: (_, ms) => {
    throw new TypeError("setTimeout is unavailable in Frostline scripts. Use " + pauseCode(ms) +
        " to pause, or d.wait(() => cond) to wait for a condition.");
}});
Object.defineProperty(globalThis, "setInterval", {writable: true, configurable: true, value: (_, ms) => {
    throw new TypeError("setInterval is unavailable in Frostline scripts. Loop instead: for (let i = 0; i < n; i++) { " + pauseCode(ms) +
        "; ... }, or use d.wait(() => cond) to wait for a condition.");
}});

Object.defineProperty(globalThis, "fl", {
    configurable: true,
    get() {
        // inline, not eval: the worker removes eval and the code-from-string constructors (goru review finding 7)
        // Reducers use the same checked device API: a failed call throws the same FrostlineError.
        const internal = {...d, tree: args => checked("tree", rpc("tree", args)), rows: args => checked("rows", rpc("rows", args))};
        const device = Object.freeze(Object.fromEntries(Object.entries(internal).filter(([, method]) => typeof method === "function")));
        const helpers = (device => { return {{REDUCERS}} })(device);
        const reducers = new Proxy(Object.freeze({...helpers, each}), {
            get(target, prop) {
                if (typeof prop === "string" && !Object.hasOwn(target, prop) && Object.hasOwn(FLRENAMED, prop)) {
                    const error = new TypeError("fl." + prop + " is now " + FLRENAMED[prop]);
                    usages.add(error);
                    error.kind = error.code = "usage";
                    throw error;
                }
                return target[prop];
            },
        });
        Object.defineProperty(globalThis, "fl", {value: reducers, configurable: false});
        return reducers;
    }
});

// The run. A warm worker evaluates this prelude before its run is known; here it asks for the run (__flBoot, the worker's lockdown):
// its start, the origin of the script's clock, and its script, evaluated in this prelude's scope by the one eval the lockdown hands out.
// A worker older than this prelude has no __flBoot: the run says so.
((run) => { clock.origin = run.origin_ms; return eval(run.script); })((typeof __flBoot === "function" ? __flBoot : () => { throw new Error("this kit's Code Mode worker is older than the CLI: install the kit and the CLI of one release"); })());
