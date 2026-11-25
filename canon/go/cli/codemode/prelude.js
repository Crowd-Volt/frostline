
const DECLARATIONS = Object.freeze({{DECLARATIONS}});
const NAMESPACES = {{NAMESPACES}};
const plainObject = value => value !== null && typeof value === "object" && !Array.isArray(value);

// The sandbox has no host clock (its Date.now reads one fixed instant), so the script's clock is the broker's: every reply carries
// run_elapsed_ms (app time, host time divided by the device's --time-scale), and a bare Date.now() asks the broker (the `clock` op: not a
// call, not charged) so a loop that never calls the device still sees time pass. The origin is the run's start; zero is the run time of
// the script's first reading, so the worker's own start-up is not the script's time.
const clock = {origin: {{ORIGIN_MS}}, zero: null, elapsed: 0};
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

function usage(path, problem, accepted = DECLARATIONS[path]) {
    const error = new TypeError("d." + path + " " + problem + (accepted ? ". Accepted: " + accepted : ""));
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

function shaped(path, given) {
    const [first, second, third, fourth, fifth] = given;
    if (path === "tap") {
        if (given.length > 2) throw usage(path, "takes a target and optional options");
        if (typeof first === "number" && typeof second === "number") return {target: {x: first, y: second}};
        if (plainObject(first)) {
            const target = {...first};
            const legacy = {};
            for (const key of ["hold_ms", "contains", "index", "wait"]) {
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
    if (path === "swipe" && given.length >= 4 && given.length <= 5) {
        return {x1: first, y1: second, x2: third, y2: fourth, ...(fifth === undefined ? {} : {ms: fifth})};
    }
    const leading = {up: "app", wait: "label", type: "text", key: "name"}[path];
    const shortForm = leading && typeof first === "string";
    if (given.length > (shortForm ? 2 : 1)) throw usage(path, "takes one named options object or a documented short form");
    const args = shortForm ? withLeading(path, leading, first, second) : options(path, first);
    if (path === "wait") {
        alias(path, args, "or_after", "orAfter");
        alias(path, args, "for", "label");
        alias(path, args, "text", "label");
    }
    if (path === "type") {
        alias(path, args, "target", "into");
        alias(path, args, "field", "into");
        alias(path, args, "value", "text");
        alias(path, args, "replace", "clear");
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
        for (const key of ["first_unmet", "screen", "rows", "teardown", "remaining_resources", "artifact", "image_reason", "url_schemes", "next"]) {
            if (Object.hasOwn(reply, key)) this[key] = reply[key];
        }
    }
}

function failureText(reply) {
    let text = typeof reply.message === "string" && reply.message ? reply.message : String(reply.error || "call failed");
    if (typeof reply.first_unmet === "string" && !text.includes(reply.first_unmet)) text += ". Unmet: " + reply.first_unmet;
    const labels = plainObject(reply.screen) && Array.isArray(reply.screen.labels) ? reply.screen.labels : null;
    if (labels && labels.length) text += ". Screen shows: " + labels.slice(0, 8).map(String).join(" | ");
    if (typeof reply.next === "string" && reply.next) text += ". Next: " + reply.next;
    return text.slice(0, 1500);
}

function usageFailure(path, reply) {
    if (reply.argument) return usage(path, "refused " + reply.argument);
    const said = typeof reply.message === "string" ? reply.message.replace(/\s+/g, " ").slice(0, 400) : "";
    if (!said) return usage(path, "refused its options");
    const accepted = DECLARATIONS[path];
    const error = new TypeError(said.includes("Accepted: ") || !accepted ? said : said + ". Accepted: " + accepted);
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

// The end of the script, reported to the broker over the bridge (the one structured channel: stdout is the script's own).
// __flUncaught is the rejection handler guest_body chains on the script; __flValue prints a returned value.
Object.defineProperties(globalThis, {
    __flUncaught: {value: error => {
        const id = failures.idOf(error);
        try {
            bridge("uncaught", {failure_id: id === undefined ? null : id, kind: id === undefined ? "other" : "frostline"});
        } catch (_) { /* the run already ended: its own failure is the result */ }
        throw error;
    }},
    __flValue: {value: value => {
        if (value !== undefined) console.log(typeof value === "string" ? value : JSON.stringify(value));
    }},
});

function invoke(path, args) {
    return settled(checked(path, rpc("device", {path, options: args})));
}

function watch(...given) {
    if (given.length !== 1) throw usage("watch", "takes one named options object");
    const {during, ...args} = options("watch", given[0]);
    if (typeof during !== "function") throw usage("watch", "needs a synchronous during callback");
    if (Object.hasOwn(args, "action")) throw usage("watch", "does not take action");
    // the contact strip holds 2-12 frames: a larger count is clamped and reported, not refused
    const requested = args.frames;
    if (Number.isInteger(requested) && requested > 12) args.frames = 12;
    checked("watch", rpc("watch", {...args, action: "start"}));
    let action, result;
    try {
        action = during();
        if (action instanceof Promise) throw usage("watch", "runs its callback synchronously");
    } finally {
        result = rpc("watch", {action: "stop"});
    }
    checked("watch", result);
    return settled(Number.isInteger(requested) && requested > 12 ? {...result, frames_requested: requested} : result);
}

const INSTEAD = Object.freeze({
    tapLabel: "tap", tap_label: "tap", "tap-label": "tap", tapText: "tap", doubleTap: "tap",
    double_tap: "tap", "double-tap": "tap", hold: "tap", tapOn: "tap", click: "tap",
    typeText: "type", fill: "type", input: "type", enterText: "type", press: "key", pressKey: "key",
    waitFor: "wait", wait_for: "wait", waitStable: "wait", wait_stable: "wait", sleep: "wait",
    screenshot: "look", screen: "look", labels: "look", tree: "look", rows: "look", find: "look",
    inspect: "status", devices: "device.list", rotate: "device.rotate", appearance: "device.appearance",
    openUrl: "device.openUrl", open_url: "device.openUrl", net_probe: "net.probe", artifacts: "test.artifacts",
    scroll: "swipe", drag: "gesture", launch: "up", start: "up", assert: "expect", log: "logs",
});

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

const PROBES = new Set(["then", "toJSON", "constructor", "toString", "valueOf", "length", "name", "prototype",
    "nodeType", "asymmetricMatch", "$$typeof", "@@__IMMUTABLE_ITERABLE__@@"]);
function deviceObject(fields, namespace = "") {
    return new Proxy(Object.freeze(Object.assign(Object.create(null), fields)), {
        get(target, prop) {
            if (typeof prop !== "string" || Object.hasOwn(target, prop) || PROBES.has(prop)) return target[prop];
            const name = /^[A-Za-z][A-Za-z0-9_-]{0,39}$/.test(prop) ? prop : "<unknown>";
            const prefix = namespace ? namespace + "." : "";
            if (!namespace && name === "verb") {
                throw usage(name, 'is retired. Use search("query") to find a typed method');
            }
            const nearest = Object.keys(DECLARATIONS).filter(path => path.startsWith(prefix) &&
                (namespace || !path.includes("."))).reduce((best, path) => {
                const score = distance(name.toLowerCase(), path.slice(prefix.length).toLowerCase());
                return score < best.score ? {path, score} : best;
            }, {path: "", score: Infinity}).path;
            const replacement = !namespace && Object.hasOwn(INSTEAD, name) ? INSTEAD[name] : nearest;
            throw usage(prefix + name, "is not a device method", DECLARATIONS[replacement]);
        },
    });
}

const d = (() => {
    const core = {};
    const groups = Object.fromEntries(NAMESPACES.map(namespace => [namespace, {}]));
    for (const path of Object.keys(DECLARATIONS)) {
        const [first, second] = path.split(".");
        const method = path === "watch" ? watch : (...given) => invoke(path, shaped(path, given));
        if (second) groups[first][second] = method;
        else core[first] = method;
    }
    for (const [name, group] of Object.entries(groups)) core[name] = deviceObject(group, name);
    return deviceObject(core);
})();

const search = (query = {}) => {
    const reply = rpc("search", typeof query === "string" ? {query} : query);
    if (!reply.ok) throw new TypeError(reply.message || "invalid search options");
    const {items, remaining, next} = reply;
    return {items, remaining, next};
};

const artifactAccess = Object.freeze({
    list: (options = {}) => settled(checked("artifacts.list", rpc("artifacts", {...options, action: "list"}))),
    read: (id, options = {}) => settled(checked("artifacts.read", rpc("artifacts", {...options, id, action: "read"}))),
});
for (const timer of ["setTimeout", "setInterval"])
    globalThis[timer] = () => { throw new TypeError(timer + " is unavailable. Wait with d.wait."); };

Object.defineProperty(globalThis, "fl", {
    configurable: true,
    get() {
        // inline, not eval: the worker removes eval and the code-from-string constructors (goru review finding 7)
        // Reducers use the same checked device API: a failed call throws the same FrostlineError.
        const internal = {...d, tree: args => checked("tree", rpc("tree", args)), rows: args => checked("rows", rpc("rows", args))};
        const device = Object.freeze(Object.fromEntries(Object.entries(internal).filter(([, method]) => typeof method === "function")));
        const helpers = (device => { return {{REDUCERS}} })(device);
        const reducers = Object.freeze({...helpers, artifacts: artifactAccess});
        Object.defineProperty(globalThis, "fl", {value: reducers, configurable: false});
        return reducers;
    }
});
