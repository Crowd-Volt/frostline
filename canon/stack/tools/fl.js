(() => {
    const itemLimit = 50;
    const maxRows = 200;
    const traits = ["selected", "checked", "heading", "disabled", "value", "placeholder", "keyboard"];
    const fields = ["TextField", "TextView", "SearchField", "SecureText"];
    const controls = ["TabButton", "ToolbarButton", "BarButton", "AlertAction",
        "Button", "Switch", "Slider", "Stepper", "Segment", "Toggle", "Link", "Control"];
    const keyboards = ["UIKB", "UIKeyboard", "UIRemoteKeyboard", "TUIPrediction", "UIInputSetContainer", "UIInputSetHost"];
    const alertClass = /AlertController|FrostlineSystemAlert|RedBox|LogBox/;
    const errorClass = /RedBox|LogBox/;
    const errorTitle = /\b(?:error|errors|failed|failure|fatal|exception|unable to|could not|couldn['’]t|went wrong|crashed)\b/i;
    const freshRef = /^@?e[1-9][0-9]{0,3}~[sg][1-9][0-9]{0,15}$/;

    const distinct = items => [...new Set(items)];
    const containsClass = (cls, fragments) => fragments.some(fragment => cls.includes(fragment));
    const secure = node => node.secure || node.isSecure || (node.cls || "").includes("SecureText");
    const names = node => secure(node) ? ["<secure field>"] : distinct([node.label, node.text].filter(Boolean).map(String));
    const byIndex = nodes => new Map(nodes.map(node => [node.i, node]));

    function limit(max, cap = itemLimit) {
        if (!Number.isInteger(max) || max < 1) throw new RangeError("max must be a positive integer");
        return Math.min(max, cap);
    }

    function display(text) {
        let result = "";
        let bytes = 0;
        for (const char of text) {
            const point = char.codePointAt(0);
            bytes += point < 128 ? 1 : point < 2048 ? 2 : point < 65536 ? 3 : 4;
            if (bytes > 120) break;
            result += char;
        }
        return result;
    }

    function fold(text) {
        const normalized = String(text)
            .replace(/[‘’‚‛′ʼ]/g, "'")
            .replace(/[“”„‟″]/g, '"')
            .replace(/[\u00a0\u2007\u2009\u202f]/g, " ");
        // Cherokee folds to uppercase, including the small-letter block.
        return Array.from(normalized, char => /[\u13a0-\u13f5\u13f8-\u13fd\uab70-\uabbf]/u.test(char)
            ? char.toUpperCase() : caseFold[char] ?? char.toLowerCase()).join("").trim();
    }

    function round(number) {
        const lower = Math.floor(number);
        return number - lower === 0.5 ? lower + (lower % 2 !== 0) : Math.round(number);
    }

    function center(node) {
        return (node.c || []).slice(0, 2).map(value => round(Number(value) * 10) / 10);
    }

    function order(node) {
        const [x = Infinity, y = Infinity] = center(node);
        return [round(y / 8), x];
    }

    function classify(node, name) {
        const cls = node.cls || "";
        if (node.noint || node.disabled || node.hit === false) return name && !node.secure && !node.isSecure ? "text" : null;
        if (node.field || node.secure || node.isSecure || containsClass(cls, fields)) return "field";
        if (cls.endsWith("Label") && !node.button) return name ? "text" : null;
        if (cls.includes("Switch") || cls.includes("Toggle")) return "switch";
        if ((cls.includes("Tab") && containsClass(cls, ["Button", "Item"])) || node.role === "tab") return "tab";
        if (node.link) return "link";
        if (node.button || containsClass(cls, controls)) return "button";
        return name ? "text" : null;
    }

    function inKeyboard(node, index) {
        for (let depth = 0; node && depth < 32; depth++) {
            if (node.keyboard || containsClass(node.cls || "", keyboards)) return true;
            if (node.p == null || node.p < 0 || node.p === node.i) break;
            node = index.get(node.p);
        }
        return false;
    }

    function select(items, max, complete, project = item => item) {
        const selected = items.slice(0, limit(max)).map(project);
        Object.defineProperties(selected, {
            total: { value: items.length },
            omitted: { value: items.length - selected.length },
            complete: { value: complete },
            items: { get() { return selected.slice(); } },
            toJSON: { value() { return { items: this.items, total: this.total, omitted: this.omitted, complete }; } },
        });
        return Object.freeze(selected);
    }

    function first(items, required = false) {
        for (const item of items) return item;
        if (required) throw new Error(items.complete === false ? "no match observed; observation incomplete" : "no match");
        return null;
    }

    function optionalText(value) {
        return value == null || value === "" ? null : String(value);
    }

    function describe(raw, index) {
        const visibleNames = names(raw);
        const label = visibleNames[0] || "";
        const id = typeof raw.id === "string" ? raw.id : null;
        const role = classify(raw, label || id);
        const data = {
            selected: Boolean(raw.selected),
            checked: raw.checked == null ? null : Boolean(raw.checked),
            heading: Boolean(raw.header || raw.heading),
            disabled: Boolean(raw.disabled || raw.noint || raw.hit === false),
            value: secure(raw) ? null : optionalText(raw.value),
            placeholder: secure(raw) ? null : optionalText(raw.placeholder),
            keyboard: inKeyboard(raw, index),
        };
        const stableID = id ? JSON.stringify([raw.pid, id]) : null;
        const key = JSON.stringify([role, visibleNames.map(fold), data]);
        return { names: visibleNames, label, id, role, c: center(raw), stableID, key, data };
    }

    function projected(node, delta = false) {
        const row = { role: node.role, label: display(node.label) };
        if (node.id || !delta) row.id = node.id ? display(node.id) : null;
        if (!delta) row.c = node.c.slice();
        for (const key of traits) {
            const value = node.data[key];
            if (!delta || value || (key === "checked" && value !== null)) {
                row[key] = typeof value === "string" ? display(value) : value;
            }
        }
        return row;
    }

    function uniqueIDs(nodes) {
        const unique = new Map();
        const duplicates = new Set();
        for (const node of nodes) {
            if (node.stableID === null || duplicates.has(node.stableID)) continue;
            if (unique.has(node.stableID)) {
                unique.delete(node.stableID);
                duplicates.add(node.stableID);
            } else {
                unique.set(node.stableID, node);
            }
        }
        return unique;
    }

    function unmatched(nodes, other) {
        const counts = new Map();
        for (const node of other) counts.set(node.key, (counts.get(node.key) || 0) + 1);
        return nodes.filter(node => {
            const count = counts.get(node.key) || 0;
            if (count === 0) return true;
            counts.set(node.key, count - 1);
            return false;
        });
    }

    function groups(raw) {
        const index = byIndex(raw);
        const alerts = new Map();
        for (const node of raw) {
            if (!node.vis || !(node.label || node.text || node.id || errorClass.test(node.cls || ""))) continue;
            let root = null;
            let error = false;
            let current = node;
            for (let depth = 0; current && depth < 200; depth++) {
                if (alertClass.test(current.cls || "")) root = current;
                error ||= errorClass.test(current.cls || "");
                current = Number.isInteger(current.p) && current.p >= 0 ? index.get(current.p) : null;
            }
            if (root) {
                const key = node.synthetic === "system-alert" ? "system" : root.i;
                if (!alerts.has(key)) alerts.set(key, {nodes: [], error: false});
                const group = alerts.get(key);
                group.nodes.push(node);
                group.error ||= error;
            }
        }
        return alerts;
    }

    function alertAction(name, c) {
        return {
            label: display(name), c: c.slice(),
            ref() {
                if (!c.length || Array.from(name).length > 120) throw new Error("action cannot be resolved to a button row");
                const {rows} = device.rows({only: "buttons"});
                if (rows.length >= maxRows) throw new Error("button rows may be incomplete");
                const hits = rows.filter(row => row.label === name && row.c?.[0] === c[0] && row.c?.[1] === c[1]);
                if (hits.length !== 1 || !freshRef.test(hits[0].ref?.trim())) {
                    throw new Error("expected one fresh button row for the alert action");
                }
                return hits[0].ref;
            },
        };
    }

    function makeAlert(key, {nodes, error}, system, complete) {
        const synthetic = key === "system";
        const text = [];
        const actions = [];
        for (const node of nodes) {
            const label = names(node)[0];
            if (!label) continue;
            if (node.button || (node.cls || "").includes("ActionView")) actions.push([label, center(node)]);
            else text.push(label);
        }
        if (synthetic && nodes.length === 0) {
            text.push(...[system.title, system.message].filter(Boolean));
            actions.push(...(system.buttons || []).filter(Boolean).map(label => [label, []]));
        }
        const title = (synthetic && system.title) || text.find(label => !actions.some(([name]) => name === label)) || "";
        const exactActions = actions.map(([name, c]) => [name, alertAction(name, c)]);
        const covered = synthetic || complete;
        return {
            kind: synthetic ? "system" : "dialog",
            title: display(title), error: error || errorTitle.test(title),
            text: select(distinct(text.filter(label => !actions.some(([name]) => name === label))), itemLimit, covered, display),
            actions: select(exactActions, itemLimit, covered, ([, action]) => action),
            action(label) {
                const hits = exactActions.filter(([name]) => name === label);
                if (hits.length !== 1 || !covered) throw new Error("expected one exact alert action in a complete group");
                return hits[0][1];
            },
        };
    }

    class Snapshot {
        #raw;
        #system;
        #nodes;
        constructor(reply) {
            this.#raw = reply.nodes;
            this.#system = reply.system_alert || null;
            this.source_truncated = Boolean(reply.truncated);
            this.ax_skipped = reply.ax_skipped || 0;
            this.ax_budget_hit = Boolean(reply.ax_budget_hit);
            this.complete = !(this.source_truncated || this.ax_skipped || this.ax_budget_hit);
            const index = byIndex(this.#raw);
            this.#nodes = this.#raw.filter(node => node.vis).map(node => [order(node), describe(node, index)])
                .sort(([[ay, ax]], [[by, bx]]) => (ay - by || ax - bx))
                .map(([, node]) => node).filter(node => node.role);
        }

        all(max = maxRows) {
            return Object.freeze(this.#nodes.slice(0, limit(max, maxRows)).map(node => {
                const row = projected(node);
                Object.freeze(row.c);
                return Object.freeze(row);
            }));
        }

        find({role, id, text, text_re, contains, disabled, selected, checked, keyboard, max = 12} = {}) {
            if (text_re != null && (typeof text_re !== "string" || Array.from(text_re).length > 128)) {
                throw new TypeError("text_re must be a pattern of at most 128 characters");
            }
            const pattern = text_re == null ? null : new RegExp(text_re, "u");
            const wanted = text == null ? null : fold(text);
            const substring = contains == null ? null : fold(contains);
            const flags = Object.entries({disabled, selected, checked, keyboard}).filter(([, value]) => value != null);
            const hits = this.#nodes.filter(node => (role == null || node.role === role) &&
                (id == null || node.id === id) && flags.every(([key, value]) => node.data[key] === value) &&
                ((wanted === null && substring === null && pattern === null) || node.names.some(name => {
                    const folded = fold(name);
                    return (wanted === null || folded === wanted) && (substring === null || folded.includes(substring)) &&
                        (!pattern || pattern.test(name));
                })));
            return select(hits, max, this.complete, node => projected(node));
        }

        visible_text(max = 8) {
            return select(distinct(this.#nodes.flatMap(node => node.names)), max, this.complete, display);
        }

        diff(previous, max = 12) {
            let budget = limit(max);
            if (!(previous instanceof Snapshot)) throw new TypeError("diff needs a snapshot from this run");
            const oldIDs = uniqueIDs(previous.#nodes);
            const newIDs = uniqueIDs(this.#nodes);
            const matched = new Set([...oldIDs.keys()].filter(key => newIDs.has(key)));
            const oldNodes = previous.#nodes.filter(node => !matched.has(node.stableID));
            const newNodes = this.#nodes.filter(node => !matched.has(node.stableID));
            const complete = this.complete && previous.complete;
            const changed = this.#nodes.filter(node => matched.has(node.stableID) && oldIDs.get(node.stableID).key !== node.key);
            const result = {complete, omitted: {}};
            for (const [key, values, project] of [
                ["changed", changed, node => ({before: projected(oldIDs.get(node.stableID), true), after: projected(node, true)})],
                ["added", unmatched(newNodes, oldNodes), node => projected(node, true)],
                ["removed", complete ? unmatched(oldNodes, newNodes) : null, node => projected(node, true)],
            ]) {
                const shown = values?.slice(0, budget).map(project) ?? null;
                result[key] = shown;
                result.omitted[key] = shown ? values.length - shown.length : null;
                budget -= shown?.length ?? 0;
            }
            return result;
        }

        alerts(max = 3) {
            const grouped = groups(this.#raw);
            if (this.#system && !grouped.has("system")) grouped.set("system", {nodes: [], error: false});
            return select([...grouped], max, this.complete,
                ([key, nodes]) => makeAlert(key, nodes, this.#system || {}, this.complete));
        }

        static fingerprint(snap) {
            return JSON.stringify([snap.complete, observations.get(snap).screen, snap.alerts(itemLimit),
                snap.#nodes.map(node => [node.id, node.c, node.role, node.names, node.data])]);
        }
    }

    const observations = new WeakMap();
    function snapshot() {
        const reply = device.tree({compact: false});
        const result = new Snapshot(reply);
        observations.set(result, {elapsed: reply.run_elapsed_ms, screen: reply.screen});
        return result;
    }
    const visible_text = (max = 8) => snapshot().visible_text(max);

    function wait_until(pred, timeout, interval = 0.5) {
        if (!Number.isFinite(timeout) || timeout < 0 || !Number.isFinite(interval) || interval <= 0) {
            throw new RangeError("timeout must be finite and non-negative, and interval finite and positive");
        }
        interval = Math.max(0.1, interval);
        let last = snapshot();
        const deadline = observations.get(last).elapsed + timeout * 1000;
        let polls = 0;
        while (true) {
            polls++;
            const found = pred(last);
            if (found) return found;
            const remaining = deadline - observations.get(last).elapsed;
            if (remaining <= 0) break;
            const delay = Math.max(1, Math.min(remaining, interval * 1000, 60000));
            const waited = device.wait({still: true, ms: Math.max(50, Math.ceil(delay)), or_after: delay / 1000});
            if (waited.run_elapsed_ms >= deadline) break;
            last = snapshot();
        }
        throw new Error(`wait_until timed out after ${polls} poll(s); last: ${JSON.stringify(last.visible_text(4))}`);
    }

    function bounded(value, name, cap) {
        if (!Number.isInteger(value) || value < 0 || value > cap) throw new RangeError(`${name} must be 0–${cap}`);
    }

    function scroll_until(pred, {dir = "down", max_swipes = 6, settle_ms = 250} = {}) {
        if (!["down", "up", "left", "right"].includes(dir)) throw new RangeError("invalid scroll direction");
        bounded(max_swipes, "max_swipes", 20);
        bounded(settle_ms, "settle_ms", 5000);
        let snap = snapshot();
        for (let count = 0; ; count++) {
            const found = pred(snap);
            if (found) return found;
            if (count === max_swipes) return null;
            const [w, h] = observations.get(snap).screen || [];
            if (![w, h].every(side => Number.isFinite(side) && side > 0 && side <= 4000)) {
                throw new Error("scroll_until needs interface dimensions from ui-tree");
            }
            const [x, y] = [w / 2, h / 2];
            const [dx, dy] = {down: [0, h / 4], up: [0, -h / 4], left: [-w / 4, 0], right: [w / 4, 0]}[dir];
            const before = Snapshot.fingerprint(snap);
            device.swipe({x1: x + dx, y1: y + dy, x2: x - dx, y2: y - dy});
            if (settle_ms) device.wait({still: true, ms: Math.max(50, settle_ms), or_after: settle_ms / 1000});
            snap = snapshot();
            if (Snapshot.fingerprint(snap) === before) return pred(snap) || null;
        }
    }

    // The tap returns before a sheet or screen has finished arriving, so the second snapshot waits for the screen to hold
    // still for settle_ms (0, or 50 to 3000 app ms; default 300) for at most 3 app seconds, then reports whether it did.
    function tap_and_diff(target, {max = 12, settle_ms = 300} = {}) {
        limit(max);
        bounded(settle_ms, "settle_ms", 3000);
        if (settle_ms && settle_ms < 50) throw new RangeError("settle_ms must be 0 or 50 to 3000");
        const before = snapshot();
        device.tap(target);
        let settled = true;
        if (settle_ms) {
            try {
                settled = device.wait({still: true, ms: settle_ms, or_after: 3}).still !== false;
            } catch (error) {
                if (error.code !== "timeout") throw error;
                settled = false;
            }
        }
        const after = snapshot();
        const diff = after.diff(before, max);
        const changed = ["changed", "added", "removed"].some(key => diff[key]?.length || diff.omitted[key]);
        return {changed, settled, diff, alerts: after.alerts()};
    }

    const allowedActions = ["Allow", "Allow While Using App", "Allow Once", "OK", "Continue", "Not Now", "Dismiss", "Close"];
    function dismiss_alerts(allow = allowedActions, max = 3) {
        bounded(max, "max", 10);
        if (!Array.isArray(allow) || allow.length > itemLimit || allow.some(label => typeof label !== "string")) {
            throw new TypeError("allow must be an array of at most 50 strings");
        }
        const dismissed = [];
        let previous;
        for (let count = 0; count < max && allow.length; count++) {
            const alerts = snapshot().alerts(itemLimit);
            const alert = alerts.at(-1);
            if (!alert || alerts.omitted) break;
            const signature = JSON.stringify(alert);
            if (signature === previous) break;
            const action = alert.actions.find(({label}) => allow.includes(label));
            if (!action || !alert.actions.complete || alert.actions.omitted || !action.c.length) break;
            if (alert.action(action.label) !== action) break;
            device.tap({ref: action.ref()});
            dismissed.push(action.label);
            previous = signature;
        }
        return dismissed;
    }

    // Says why a check is inconclusive (`incomplete`, also in issues) and stays within `timeout` app seconds: each log
    // read is skipped, and reported as skipped, once the budget is spent. One screen read is not interruptible.
    function assert_clean({check_logs = false, timeout = 20} = {}) {
        if (!Number.isFinite(timeout) || timeout <= 0 || timeout > 120) throw new RangeError("timeout must be above 0 and at most 120 seconds");
        const started = Date.now();
        const snap = snapshot();
        const alerts = snap.alerts(itemLimit);
        const issues = alerts.filter(alert => alert.error).map(alert => alert.title || "Error dialog");
        const incomplete = [];
        if (!snap.find({text_re: "\\S", max: 1}).length) issues.push("No visible content");
        if (snap.source_truncated) incomplete.push("the ui-tree was truncated");
        if (snap.ax_skipped) incomplete.push(`${snap.ax_skipped} accessibility node(s) were skipped`);
        if (snap.ax_budget_hit) incomplete.push("the accessibility read hit its time budget");
        if (alerts.omitted) incomplete.push(`${alerts.omitted} more alert(s) than were inspected`);
        if (check_logs) {
            const reads = {};
            for (const source of ["js", "native"]) {
                // the budget is checked before each read, not once: a slow first read must not buy a second one
                if (Date.now() - started > timeout * 1000) {
                    incomplete.push(`the ${source} log check was skipped: the ${timeout} s budget was spent`);
                    continue;
                }
                reads[source] = device.logs({source, since_last: true});
            }
            const {js, native} = reads;
            if (js && js.lines.some(row => row.level === "error" || row.level === "fatal")) issues.push("JS errors in device logs");
            const nativeFatal = /\b(?:fatal (?:error|exception)|uncaught exception|EXC_BAD_ACCESS|SIG(?:SEGV|ABRT|BUS|ILL|TRAP))\b/i;
            if (native && native.lines.some(line => nativeFatal.test(line))) issues.push("Fatal errors in native logs");
            if (js?.truncated || native?.truncated) incomplete.push("the logs were truncated, so older entries were not inspected");
        }
        if (incomplete.length) issues.push("Observation incomplete: " + incomplete.join("; "));
        return {ok: issues.length === 0, issues, incomplete, elapsed_ms: Date.now() - started};
    }

    // Unicode case-fold mappings that differ from per-code-point lowercase.
    const caseFold = {
        "\u00b5": "\u03bc", "\u00df": "ss", "\u0149": "\u02bcn", "\u017f": "s", "\u01f0": "j\u030c",
        "\u0345": "\u03b9", "\u0390": "\u03b9\u0308\u0301", "\u03b0": "\u03c5\u0308\u0301", "\u03c2": "\u03c3", "\u03d0": "\u03b2",
        "\u03d1": "\u03b8", "\u03d5": "\u03c6", "\u03d6": "\u03c0", "\u03f0": "\u03ba", "\u03f1": "\u03c1",
        "\u03f5": "\u03b5", "\u0587": "\u0565\u0582",
        "\u1c80": "\u0432",
        "\u1c81": "\u0434", "\u1c82": "\u043e", "\u1c83": "\u0441", "\u1c84": "\u0442", "\u1c85": "\u0442",
        "\u1c86": "\u044a", "\u1c87": "\u0463", "\u1c88": "\ua64b", "\u1e96": "h\u0331", "\u1e97": "t\u0308",
        "\u1e98": "w\u030a", "\u1e99": "y\u030a", "\u1e9a": "a\u02be", "\u1e9b": "\u1e61", "\u1e9e": "ss",
        "\u1f50": "\u03c5\u0313", "\u1f52": "\u03c5\u0313\u0300", "\u1f54": "\u03c5\u0313\u0301", "\u1f56": "\u03c5\u0313\u0342", "\u1f80": "\u1f00\u03b9",
        "\u1f81": "\u1f01\u03b9", "\u1f82": "\u1f02\u03b9", "\u1f83": "\u1f03\u03b9", "\u1f84": "\u1f04\u03b9", "\u1f85": "\u1f05\u03b9",
        "\u1f86": "\u1f06\u03b9", "\u1f87": "\u1f07\u03b9", "\u1f88": "\u1f00\u03b9", "\u1f89": "\u1f01\u03b9", "\u1f8a": "\u1f02\u03b9",
        "\u1f8b": "\u1f03\u03b9", "\u1f8c": "\u1f04\u03b9", "\u1f8d": "\u1f05\u03b9", "\u1f8e": "\u1f06\u03b9", "\u1f8f": "\u1f07\u03b9",
        "\u1f90": "\u1f20\u03b9", "\u1f91": "\u1f21\u03b9", "\u1f92": "\u1f22\u03b9", "\u1f93": "\u1f23\u03b9", "\u1f94": "\u1f24\u03b9",
        "\u1f95": "\u1f25\u03b9", "\u1f96": "\u1f26\u03b9", "\u1f97": "\u1f27\u03b9", "\u1f98": "\u1f20\u03b9", "\u1f99": "\u1f21\u03b9",
        "\u1f9a": "\u1f22\u03b9", "\u1f9b": "\u1f23\u03b9", "\u1f9c": "\u1f24\u03b9", "\u1f9d": "\u1f25\u03b9", "\u1f9e": "\u1f26\u03b9",
        "\u1f9f": "\u1f27\u03b9", "\u1fa0": "\u1f60\u03b9", "\u1fa1": "\u1f61\u03b9", "\u1fa2": "\u1f62\u03b9", "\u1fa3": "\u1f63\u03b9",
        "\u1fa4": "\u1f64\u03b9", "\u1fa5": "\u1f65\u03b9", "\u1fa6": "\u1f66\u03b9", "\u1fa7": "\u1f67\u03b9", "\u1fa8": "\u1f60\u03b9",
        "\u1fa9": "\u1f61\u03b9", "\u1faa": "\u1f62\u03b9", "\u1fab": "\u1f63\u03b9", "\u1fac": "\u1f64\u03b9", "\u1fad": "\u1f65\u03b9",
        "\u1fae": "\u1f66\u03b9", "\u1faf": "\u1f67\u03b9", "\u1fb2": "\u1f70\u03b9", "\u1fb3": "\u03b1\u03b9", "\u1fb4": "\u03ac\u03b9",
        "\u1fb6": "\u03b1\u0342", "\u1fb7": "\u03b1\u0342\u03b9", "\u1fbc": "\u03b1\u03b9", "\u1fbe": "\u03b9", "\u1fc2": "\u1f74\u03b9",
        "\u1fc3": "\u03b7\u03b9", "\u1fc4": "\u03ae\u03b9", "\u1fc6": "\u03b7\u0342", "\u1fc7": "\u03b7\u0342\u03b9", "\u1fcc": "\u03b7\u03b9",
        "\u1fd2": "\u03b9\u0308\u0300", "\u1fd3": "\u03b9\u0308\u0301", "\u1fd6": "\u03b9\u0342", "\u1fd7": "\u03b9\u0308\u0342", "\u1fe2": "\u03c5\u0308\u0300",
        "\u1fe3": "\u03c5\u0308\u0301", "\u1fe4": "\u03c1\u0313", "\u1fe6": "\u03c5\u0342", "\u1fe7": "\u03c5\u0308\u0342", "\u1ff2": "\u1f7c\u03b9",
        "\u1ff3": "\u03c9\u03b9", "\u1ff4": "\u03ce\u03b9", "\u1ff6": "\u03c9\u0342", "\u1ff7": "\u03c9\u0342\u03b9", "\u1ffc": "\u03c9\u03b9",
        "\ufb00": "ff", "\ufb01": "fi", "\ufb02": "fl", "\ufb03": "ffi", "\ufb04": "ffl",
        "\ufb05": "st", "\ufb06": "st", "\ufb13": "\u0574\u0576", "\ufb14": "\u0574\u0565", "\ufb15": "\u0574\u056b",
        "\ufb16": "\u057e\u0576", "\ufb17": "\u0574\u056d"
    };
    const diff = (previous, current, max) => current.diff(previous, max);
    const alerts = max => snapshot().alerts(max);
    return Object.freeze({snapshot, diff, alerts, visible_text, wait_until, first, scroll_until, tap_and_diff, dismiss_alerts, assert_clean});
})();
