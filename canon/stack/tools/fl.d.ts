// Generated from verbs.json by generate_fl_types.py.
// Run JavaScript and TypeScript with frostline run.

/** How a script runs
 * The script is the body of an async function: top-level await and return work, and a returned value is printed
 * (text as is, anything else as JSON). Each d.* call is synchronous: it finishes before it returns. Results can also be
 * awaited or chained with .then and .catch. A failed call throws an Error that names the fix (a scope refusal returns
 * ok: false instead). An unknown d.* name throws with the operation to use. There are no timers: wait with d.wait.
 * Short forms: d.tap("Save"), d.tap(x, y), d.type("text", {target}), d.wait("Label", {timeout}), d.key("return"),
 * d.up("App"). d.verb(name, {pos, flags}) also takes its flags at the top level and in camelCase or snake_case. */

type FrostlineRegionTarget = string | FrostlineRect | { label: string } | { id: string } | { rect: FrostlineRect };
interface FrostlineMotionMove { channel: string; class: string; duration_s: number; overshoot_pct: number; curve?: string; residual_rms: number }
interface FrostlineWatch extends FrostlineResult {
  frames: number; times_ms: number[]; present_times_ms: number[]; clock: string; time_scale: number; settled: boolean; frame_exact: boolean;
  presented: number | null; expected_presented: number | null; missed_presentations: number | null; held_strip_samples: number;
  window_ms: number; image_attached: boolean; image: { w: number; h: number; pixel_scale: number; claude_tokens: number };
  motion: { layer?: number; moves: FrostlineMotionMove[]; tracking_gaps: number; held_frames?: number; missed_app_ticks?: number };
  ended_where_expected: boolean | null;
}
type FrostlineLogSource = "js" | "native" | "app-stdout";
interface FrostlineJsLog { message: string; kind?: string; level?: string }
type FrostlineLogs = FrostlineResult & { truncated: boolean } & ({ source: "js"; lines: FrostlineJsLog[] } | { source: "native" | "app-stdout"; lines: string[] });
interface FrostlineProbePhase { state: string; ms?: number }
interface FrostlineAutopsy extends FrostlineResult { verdict: { kind: string; severity: string; summary: string }; redacted: true; truncated: boolean }
interface FrostlineResult { ok: true; [key: string]: unknown }
interface FrostlineFailure { ok: false; error?: string; message?: string }
interface FrostlineScopeFailure extends FrostlineFailure { error: "scope"; message: string }
interface FrostlineRect { x: number; y: number; w: number; h: number }
interface FrostlineLook extends FrostlineResult { verdict: "ok" | "blank" | "unchanged"; labels?: { label: string; role: string; id?: string; frame?: [number, number, number, number]; x: number; y: number }[]; rows?: FrostlineRow[]; blank_pct?: number; changed_vs_last?: boolean | null; diff?: { comparable: boolean; bounds?: FrostlineRect; sentence: string }; image_attached?: boolean; image_reason?: string; image_error?: string; image_bounds?: FrostlineRect; image_scale?: number }
interface FrostlineRow { ref?: string; label?: string; role?: string; c?: [number, number]; [key: string]: unknown }
interface FrostlineRows extends FrostlineResult { rows: FrostlineRow[]; diff?: { added: FrostlineRow[]; removed: FrostlineRow[] } }
interface FrostlineTree extends FrostlineResult { nodes: { [key: string]: unknown }[]; truncated?: boolean; ax_skipped?: number; ax_budget_hit?: boolean; screen: [number, number]; run_elapsed_ms: number }
interface FrostlineArtifact {
  id: string;
  kind: "screenshot" | "recording" | "take" | "snapshot" | "report" | "output";
  bytes: number;
  created: string;
  run: string;
}
interface FrostlineArtifactRange { offset?: number; length?: number }
interface FrostlineArtifactPage { ok: true; artifacts: FrostlineArtifact[]; next: string | null }
interface FrostlineArtifactChunk {
  ok: true; artifact: FrostlineArtifact; offset: number; bytes: number; data_b64: string; next: number | null;
}

/** When to use each screen operation
 * Look | d.look() | labels, roles, frames and verdict.
 * Whole screen | d.look({image:true}) | 402×874 at 1x, about 470 Claude tokens.
 * Detail | d.look({zoom:"Continue"}) | crisp 3x crop, up to about 200 tokens.
 * After an action | d.look({diff:true}) | changed region at 1x or no visible change.
 * Motion | d.watch({target, during}) | how a region moves. Eight 1x frames by default, up to about 1,500 image tokens.
 * Evidence | d.screenshot({path:"out/evidence.png"}) or d.record({target}) | files to keep. A full 3x frame would cost about 4,200 image tokens.
 */

/** Check files
 * Keep a check: save it as a file on your machine (checks/NAME.ts) and run that file, not a copy of it.
 *   MCP: execute({file: "/work/checks/signin.ts"})   CLI: frostline run checks/signin.ts   CI: frostline up App && frostline run checks/signin.ts
 * The file's text is sent (up to 64 KiB); the Frostline machine never opens a path on your machine.
 * A check passes when its run is ok: every d.* call it makes succeeded and it did not throw. It starts from the app that is up.
 *   d.tap({label: "Sign in"}); d.wait({label: "Signed in as demo", timeout: 20});   // a wait that times out fails the check
 * Maestro flows (.yaml) run the same way and need their header: appId: <bundle id>, then a --- line.
 */

interface FrostlineVerbs {
  "add": { pos: [arg1: string]; flags: { "metro-url"?: string; "name": string; "no-metro"?: boolean; "no-warm"?: boolean; "replace"?: boolean } };
  "appearance": { pos: [arg1: string]; flags?: { "wait"?: number } };
  "apps": Record<string, never>;
  "back": { flags?: { "expect-change"?: boolean; "expect-contains"?: boolean; "expect-gone"?: string[]; "expect-navigated"?: boolean; "expect-timeout"?: string; "expect-visible"?: string[]; "no-wait"?: boolean; "settle-timeout"?: string; "step"?: string; "strict"?: boolean; "timeout"?: number } };
  "devices": Record<string, never>;
  "do": { pos: [arg1: string]; flags?: { "only"?: string } };
  "doctor": { pos?: [arg1?: string]; flags?: { "bisect"?: boolean; "bundle"?: boolean; "host"?: boolean; "last"?: boolean; "max-launches"?: number; "out"?: string } };
  "double-tap": { pos: [arg1: number | string, arg2?: number]; flags?: { "expect-change"?: boolean; "expect-contains"?: boolean; "expect-gone"?: string[]; "expect-navigated"?: boolean; "expect-timeout"?: string; "expect-visible"?: string[]; "gap"?: number; "hold"?: number; "no-wait"?: boolean; "settle-timeout"?: string; "step"?: string; "strict"?: boolean } };
  "down": { flags?: { "timeout"?: number; "wait"?: boolean } };
  "down-all": { flags?: { "timeout"?: number } };
  "expect": { flags?: { "change"?: boolean; "contains"?: boolean; "gone"?: string[]; "navigated"?: boolean; "step"?: string; "timeout"?: string; "visible"?: string[] } };
  "explore": { pos: [arg1: string]; flags?: { "alerts"?: string; "clear-state"?: boolean; "depth"?: number; "minutes"?: number; "only"?: string; "out"?: string; "per-screen"?: number; "scale"?: number; "screens"?: number; "sign-in-env"?: string; "sign-in-flow"?: string; "signed-in"?: string; "skip"?: string } };
  "explore-diff": { pos: [arg1: string, arg2: string]; flags?: { "names"?: string; "out"?: string } };
  "find": { pos: [arg1: string]; flags?: { "allow-occluded"?: boolean; "contains"?: boolean; "drawn"?: boolean; "exact"?: boolean; "hold"?: number; "index"?: number; "no-settle"?: boolean; "scroll"?: number; "scroll-dir"?: string; "strict-hit"?: boolean; "unique"?: boolean; "wait"?: number } };
  "first-hour": Record<string, never>;
  "forward": { pos?: [arg1?: "ls" | "address"] };
  "frame": { pos: [arg1: "freeze" | "step" | "resume" | "status", arg2?: number]; flags?: { "hz"?: number; "idle-timeout"?: number; "no-save"?: boolean } };
  "gc-plan": { flags?: { "free-to"?: number; "keep"?: number; "older-than"?: number; "snapshot-days"?: number } };
  "help": { pos?: [arg1?: string] };
  "hold": { pos: [arg1: number | string, arg2?: number]; flags?: { "after-ms"?: string; "expect-change"?: boolean; "expect-contains"?: boolean; "expect-gone"?: string[]; "expect-navigated"?: boolean; "expect-timeout"?: string; "expect-visible"?: string[]; "move-ms"?: string; "ms"?: string; "no-wait"?: boolean; "settle-timeout"?: string; "step"?: string; "strict"?: boolean; "to"?: [number, number] } };
  "key": { pos?: [arg1?: string]; flags?: { "count"?: number; "down"?: boolean; "expect-change"?: boolean; "expect-contains"?: boolean; "expect-gone"?: string[]; "expect-navigated"?: boolean; "expect-timeout"?: string; "expect-visible"?: string[]; "gap"?: string; "hold"?: string; "no-wait"?: boolean; "settle-timeout"?: string; "step"?: string; "strict"?: boolean; "timeline"?: string; "up"?: boolean } };
  "logs": { flags?: { "all"?: boolean; "app-stdout"?: boolean; "cursor"?: number; "grep"?: string; "head"?: number; "js"?: boolean; "launcher"?: boolean; "level"?: string; "native"?: boolean; "run"?: string; "service"?: string; "since"?: number; "tail"?: number } };
  "look": { flags?: { "all-labels"?: boolean; "compare"?: string; "diff"?: string; "labels"?: number; "mask"?: string[]; "only"?: string; "save-baseline"?: string; "zoom"?: string }; image?: boolean };
  "motion": { pos: [arg1: "start" | "stop" | "status" | "list" | "timeline" | "analyze" | "stutter", arg2?: string]; flags?: { "channel"?: string; "element"?: string; "every"?: number; "fields"?: string; "frames"?: number; "layers"?: number; "max-mb"?: number; "mb"?: number; "plot"?: string; "target-fps"?: number; "top"?: number } };
  "multitouch": { pos: [arg1: string]; flags?: { "no-wait"?: boolean; "only"?: string; "semantics"?: string; "settle-timeout"?: string; "strict"?: boolean } };
  "ocr": { flags?: { "contains"?: boolean; "text"?: string } };
  "pinch": { pos: [arg1: number, arg2?: number, arg3?: number, arg4?: number]; flags?: { "angle"?: number; "distance"?: number; "duration"?: string; "expect-change"?: boolean; "expect-contains"?: boolean; "expect-gone"?: string[]; "expect-navigated"?: boolean; "expect-timeout"?: string; "expect-visible"?: string[]; "ref"?: string; "step"?: string } };
  "ps": Record<string, never>;
  "push-file": { pos: [arg1: string, arg2: string, arg3?: string]; flags?: { "to"?: string } };
  "record": { pos: [arg1: string]; flags?: { "element"?: string; "every"?: string; "fps"?: number; "max-mb"?: number; "min-frames"?: number; "motion"?: boolean; "motion-timeout"?: string; "native"?: boolean; "no-audio"?: boolean; "quality"?: string; "raw"?: boolean; "rect"?: string; "region"?: string; "scale"?: string; "seconds"?: number; "slowmo"?: number; "start-on-motion"?: boolean; "status"?: boolean; "strip"?: boolean; "strip-count"?: number; "strip-every"?: number; "trim-idle"?: string; "video"?: boolean; "video-format"?: string } };
  "relaunch": { flags?: { "app"?: string; "app-only"?: boolean; "clear-state"?: boolean; "keep-all-state"?: boolean; "keep-keychain"?: boolean; "keychain"?: boolean; "reset"?: string[]; "timeout"?: number; "until"?: string } };
  "report": { flags?: { "max-mb"?: number; "out"?: string; "shots"?: number } };
  "restart-app": { flags?: { "timeout"?: number } };
  "rotate": { pos: [arg1: string]; flags?: { "wait"?: number } };
  "run-list": { flags?: { "all"?: boolean; "limit"?: number } };
  "run-show": { pos?: [arg1?: string] };
  "screenshot": { pos: [arg1: string]; flags?: { "native"?: boolean; "scale"?: string } };
  "skill": Record<string, never>;
  "snapshot": { flags?: { "timeout"?: number } };
  "stats": { flags?: { "seconds"?: number } };
  "status": Record<string, never>;
  "strip": { pos: [arg1: string]; flags?: { "cols"?: number; "count"?: number; "crop"?: string; "element"?: string; "every"?: number; "from"?: number; "motion"?: string; "name"?: string; "out"?: string; "to"?: number } };
  "swipe": { pos?: [arg1?: number, arg2?: number, arg3?: number, arg4?: number, arg5?: number]; flags?: { "curve"?: string; "duration"?: number; "ease"?: string; "expect-change"?: boolean; "expect-contains"?: boolean; "expect-gone"?: string[]; "expect-navigated"?: boolean; "expect-timeout"?: string; "expect-visible"?: string[]; "no-kick"?: boolean; "no-wait"?: boolean; "settle-timeout"?: string; "step"?: string; "strict"?: boolean } };
  "take": { pos: [arg1: string]; flags?: { "assert"?: string[]; "flow"?: string[]; "fps"?: number; "frame-step"?: number; "frames"?: number; "map"?: boolean; "max-mb"?: number; "max-s"?: number; "motion"?: string[]; "native"?: boolean; "pause-at"?: number; "quality"?: string; "save"?: string; "scale"?: string; "tail"?: number; "tiles"?: number; "until-still"?: number; "video"?: boolean } };
  "tap": { pos?: [arg1?: number | string, arg2?: number]; flags?: { "contains"?: boolean; "expect-change"?: boolean; "expect-contains"?: boolean; "expect-gone"?: string[]; "expect-navigated"?: boolean; "expect-timeout"?: string; "expect-visible"?: string[]; "hold"?: number; "locate"?: string; "no-wait"?: boolean; "nth"?: number; "ocr-only"?: boolean; "settle-timeout"?: string; "step"?: string; "strict"?: boolean; "text"?: string; "wait"?: number } };
  "tap-label": { pos: [arg1: string]; flags?: { "allow-occluded"?: boolean; "contains"?: boolean; "drawn"?: boolean; "exact"?: boolean; "expect-change"?: boolean; "expect-contains"?: boolean; "expect-gone"?: string[]; "expect-navigated"?: boolean; "expect-timeout"?: string; "expect-visible"?: string[]; "hold"?: number; "index"?: number; "no-settle"?: boolean; "no-wait"?: boolean; "scroll"?: number; "scroll-dir"?: string; "settle-timeout"?: string; "step"?: string; "strict"?: boolean; "strict-hit"?: boolean; "unique"?: boolean; "wait"?: number } };
  "tap-text": { flags: { "contains"?: boolean; "expect-change"?: boolean; "expect-contains"?: boolean; "expect-gone"?: string[]; "expect-navigated"?: boolean; "expect-timeout"?: string; "expect-visible"?: string[]; "hold"?: number; "no-wait"?: boolean; "nth"?: number; "ocr-only"?: boolean; "settle-timeout"?: string; "step"?: string; "strict"?: boolean; "text": string; "wait"?: number } };
  "test": { pos: [arg1: string]; flags?: { "junit"?: string; "list"?: boolean; "status-bar-time"?: string; "target"?: string; "timeout"?: string; "xctestrun"?: string } };
  "type": { pos: [arg1: string, arg2?: string]; flags?: { "expect-change"?: boolean; "expect-contains"?: boolean; "expect-gone"?: string[]; "expect-navigated"?: boolean; "expect-timeout"?: string; "expect-visible"?: string[]; "index"?: number; "into"?: string; "into-wait"?: string; "locate"?: string; "no-check"?: boolean; "no-verify"?: boolean; "no-wait"?: boolean; "replace"?: boolean; "settle-timeout"?: string; "step"?: string; "strict"?: boolean; "submit"?: string; "via"?: string } };
  "ui-tree": { flags?: { "all"?: boolean; "compact"?: boolean; "diff"?: boolean } };
  "up": { pos?: [arg1?: string]; flags?: { "app"?: string; "app-arg"?: string[]; "appearance"?: string; "auto-allow-alerts"?: boolean; "clear-state"?: boolean; "cpus"?: number; "dev"?: boolean; "doctor"?: boolean; "framestats"?: boolean; "from"?: string; "from-limit-mib"?: number; "keep-keychain"?: boolean; "keychain"?: boolean; "language"?: string; "locale"?: string; "location"?: string; "metro"?: boolean; "metro-url"?: string; "minutes"?: number; "name"?: string; "no-recipe"?: boolean; "no-wait"?: boolean; "scale"?: number; "secret-arg"?: string[]; "secret-env"?: string[]; "secrets"?: string; "slots"?: number; "status-bar-941"?: boolean; "status-bar-time"?: string; "take-over-data"?: boolean; "time-scale"?: number; "timeout"?: number; "timezone"?: string; "ui-timeout"?: number; "variant"?: string } };
  "wait": { flags: { "for": ["first-ui" | "ready" | "device-gone" | "cache-ready" | "background-idle"] | ["run-done" | "file", string]; "hold"?: number; "timeout"?: number } };
  "wait-for": { pos: [arg1: string]; flags?: { "appear-within"?: number; "contains"?: boolean; "fail-if"?: string[]; "gone"?: boolean; "ignore-alerts"?: boolean; "include-typed"?: boolean; "new"?: boolean; "still-for"?: number; "timeout"?: number } };
  "wait-stable": { pos?: [arg1?: number]; flags?: { "timeout"?: number; "whole"?: boolean } };
}
type FrostlineVerbName = keyof FrostlineVerbs;
type FrostlineVerbOptions<K extends FrostlineVerbName> = FrostlineVerbs[K];
type FrostlineVerbArgs<K extends FrostlineVerbName> =
  {} extends FrostlineVerbs[K] ? [args?: FrostlineVerbs[K]] : [args: FrostlineVerbs[K]];
type FrostlineVerbRequest = { [K in FrostlineVerbName]: { name: K } &
  ({} extends FrostlineVerbs[K] ? { args?: FrostlineVerbs[K] } : { args: FrostlineVerbs[K] }) }[FrostlineVerbName];

interface FrostlineCalls {
  verb: { args: FrostlineVerbRequest; reply: FrostlineResult };
  up: { args: { app: string; minutes?: number; appearance?: "light" | "dark" }; reply: FrostlineResult & { state?: string; session?: string; ready_by?: string } };
  down: { args: Record<string, never>; reply: FrostlineResult & { cleanup_verified?: boolean; runtime_stopped?: boolean } };
  relaunch: { args: Record<string, never>; reply: FrostlineResult & { generation?: number; relaunch_s?: number } };
  devices: { args: Record<string, never>; reply: FrostlineResult & { devices: { device?: string | null; state?: string; app?: string; profile?: string }[]; truncated: boolean } };
  snapshot: { args: { timeout?: number }; reply: FrostlineResult & { artifact: FrostlineArtifact; processes: { role?: string; threads?: number }[]; truncated: boolean } };
  rotate: { args: { orientation: "portrait" | "upside-down" | "landscape-left" | "landscape-right" | "face-up" | "face-down" }; reply: FrostlineResult & { interface?: string | number; followed?: boolean | null } };
  appearance: { args: { style: "light" | "dark" }; reply: FrostlineResult & { appearance?: string; applied_scenes?: number } };
  inspect: { args: Record<string, never>; reply: FrostlineResult & { state?: string; app_alive?: boolean; remaining_s?: number } };
  open_url: { args: { url: string; wait?: number }; reply: FrostlineResult & { delivered: true; scheme: string; frame: { present_count: number; present_ns: number; skipped: number; w: number; h: number } } };
  logs: { args: { source?: FrostlineLogSource; tail?: number; grep?: string; since_last?: boolean }; reply: FrostlineLogs };
  net_probe: { args: { url: string; timeout?: number }; reply: FrostlineResult & { origin: string; http_status: number; dns: FrostlineProbePhase | null; tcp: FrostlineProbePhase | null; tls: FrostlineProbePhase | null } };
  autopsy: { args: Record<string, never>; reply: FrostlineAutopsy };
  tap: { args: { x: number; y: number; hold_ms?: number } | { ref: string; hold_ms?: number } | { label: string; contains?: boolean; index?: number; wait?: number; hold_ms?: number }; reply: FrostlineResult };
  type: { args: { text: string; target?: string; submit?: string; replace?: boolean; via?: "hid" | "text" }; reply: FrostlineResult };
  swipe: { args: { x1: number; y1: number; x2: number; y2: number; ms?: number }; reply: FrostlineResult };
  key: { args: { name: string; count?: number; hold?: string }; reply: FrostlineResult };
  back: { args: { timeout?: number }; reply: FrostlineResult };
  wait: { args: { label: string; gone?: boolean; contains?: boolean; timeout?: number } | { still: true; ms?: number; or_after?: number; timeout?: number }; reply: FrostlineResult & { run_elapsed_ms: number } };
  rows: { args: { only?: "buttons" | "fields" | "text" | "all"; diff?: boolean }; reply: FrostlineRows };
  tree: { args: { all?: boolean; compact?: boolean }; reply: FrostlineTree };
  look: { args: { image?: boolean; labels?: number; only?: "buttons" | "fields" | "text" | "all"; zoom?: string | FrostlineRect; diff?: boolean }; reply: FrostlineLook };
  record: { args: { target: FrostlineRegionTarget; path?: string; seconds?: number; scale?: 1 | "native"; video?: boolean }; reply: FrostlineResult & { artifact: FrostlineArtifact } };
  watch: { args: { target: FrostlineRegionTarget; during: () => void; frames?: number; scale?: 1 | "native"; expectedEnd?: FrostlineRect }; reply: FrostlineWatch };
  screenshot: { args: { path: string; native?: boolean; scale?: 1 | 2 | 3 }; reply: FrostlineResult & { artifact: FrostlineArtifact } };
  locate: { args: { query: string }; reply: FrostlineResult };
  recipe: { args: { name: string; env?: Record<string, string> }; reply: FrostlineResult };
  svc: { args: { action?: "status"; name?: string } | { action: "logs"; name: string; tail?: number }; reply: FrostlineResult };
  take: { args: { action?: "start"; seconds?: number; video?: boolean } | { action: "stop"; dir: string }; reply: FrostlineResult & { out?: string; artifact?: FrostlineArtifact } };
}

type FrostlineOperation = keyof FrostlineCalls;
type FrostlineArgs<K extends FrostlineOperation> = FrostlineCalls[K]["args"];
type FrostlineReply<K extends FrostlineOperation> = FrostlineCalls[K]["reply"];
type FrostlineParameters<K extends FrostlineOperation> =
  {} extends FrostlineArgs<K> ? [args?: FrostlineArgs<K>] : [args: FrostlineArgs<K>];
declare const d: {
  /** Launch an added app on the selected device. Minutes must be an integer between 1 and 1440. */
  readonly up: (...args: FrostlineParameters<"up">) => FrostlineReply<"up"> | FrostlineScopeFailure;
  /** Stop the selected device and return the cleanup verdict. */
  readonly down: (...args: FrostlineParameters<"down">) => FrostlineReply<"down"> | FrostlineScopeFailure;
  /** Relaunch the current app and preserve its saved data. */
  readonly relaunch: (...args: FrostlineParameters<"relaunch">) => FrostlineReply<"relaunch"> | FrostlineScopeFailure;
  /** List up to 64 devices visible to this account. */
  readonly devices: (...args: FrostlineParameters<"devices">) => FrostlineReply<"devices"> | FrostlineScopeFailure;
  /** Capture thread counts and retain the full diagnostic snapshot as an artifact. Timeout is 1 to 30 seconds. */
  readonly snapshot: (...args: FrostlineParameters<"snapshot">) => FrostlineReply<"snapshot"> | FrostlineFailure;
  /** Turn the selected device and check whether its app followed. */
  readonly rotate: (...args: FrostlineParameters<"rotate">) => FrostlineReply<"rotate"> | FrostlineScopeFailure;
  /** Apply light or dark appearance to the current app. */
  readonly appearance: (...args: FrostlineParameters<"appearance">) => FrostlineReply<"appearance"> | FrostlineScopeFailure;
  /** Read selected-device state, app liveness and remaining session time. */
  readonly inspect: (...args: FrostlineParameters<"inspect">) => FrostlineReply<"inspect"> | FrostlineScopeFailure;
  /** Deliver a registered app URL. Optional wait is the inner call's wall limit in seconds (0.1 to 20). */
  readonly open_url: (...args: FrostlineParameters<"open_url">) => FrostlineReply<"open_url"> | FrostlineScopeFailure;
  /** Read up to 100 scrubbed lines (16 KiB). Grep is literal. Since_last uses the script's previous read of this source, or the recent tail on first use. Check truncated before treating an incremental result as complete. */
  readonly logs: (...args: FrostlineParameters<"logs">) => FrostlineReply<"logs"> | FrostlineScopeFailure;
  /** Probe an HTTP(S) endpoint from the device. Optional timeout caps the inner call in seconds (0.1 to 12). */
  readonly net_probe: (...args: FrostlineParameters<"net_probe">) => FrostlineReply<"net_probe"> | FrostlineScopeFailure;
  /** Read the selected device's active or most recent run autopsy. */
  readonly autopsy: (...args: FrostlineParameters<"autopsy">) => FrostlineReply<"autopsy"> | FrostlineScopeFailure;
  /** Tap an element by its exact accessibility label (contains: true matches a substring, index picks the Nth match, wait is seconds to wait for it to appear), by ref from d.rows(), or at x, y in points. hold_ms makes a long press. Short forms: d.tap("Save"), d.tap(120, 300). */
  readonly tap: (...args: FrostlineParameters<"tap">) => FrostlineReply<"tap"> | FrostlineScopeFailure;
  /** Type text into the focused field, or into target (a field label or placeholder; tapped first unless it has focus). submit presses a key after typing ("return"); replace clears the field first. Short form: d.type("hello", {target: "Name"}). */
  readonly type: (...args: FrostlineParameters<"type">) => FrostlineReply<"type"> | FrostlineScopeFailure;
  /** Swipe from x1,y1 to x2,y2 in points over ms milliseconds (default 300). To scroll a list down, swipe upward. */
  readonly swipe: (...args: FrostlineParameters<"swipe">) => FrostlineReply<"swipe"> | FrostlineScopeFailure;
  /** Press a keyboard key by name (return, backspace, escape, tab, space, up, down, left, right, a letter or digit). count repeats it; hold keeps it down ("500ms"). Short form: d.key("return"). */
  readonly key: (...args: FrostlineParameters<"key">) => FrostlineReply<"key"> | FrostlineScopeFailure;
  /** Go back one screen (the navigation back button or the edge swipe). timeout bounds the wait for the change, in seconds. */
  readonly back: (...args: FrostlineParameters<"back">) => FrostlineReply<"back"> | FrostlineScopeFailure;
  /** Wait until label is on screen (gone: true waits until it is not; contains matches a substring) for up to timeout seconds (default 10); a still screen does not end the wait early. Or wait for a still screen: {still: true, ms} (or_after ends it after that many seconds anyway). Throws with the screen rows when the condition never holds. Short form: d.wait("Done", {timeout: 30}). */
  readonly wait: (...args: FrostlineParameters<"wait">) => FrostlineReply<"wait"> | FrostlineScopeFailure;
  /** Read the screen as rows (role, label, ref, centre c). only keeps buttons, fields or text; diff: true also returns rows added and removed since the last read. */
  readonly rows: (...args: FrostlineParameters<"rows">) => FrostlineReply<"rows"> | FrostlineScopeFailure;
  /** Read the accessibility tree, compact by default; all: true includes nodes that are not visible. */
  readonly tree: (...args: FrostlineParameters<"tree">) => FrostlineReply<"tree"> | FrostlineScopeFailure;
  /** Perceive the screen. Zoom takes an exact label, accessibility id or region in points. Choose one image, zoom or diff mode. */
  readonly look: (...args: FrostlineParameters<"look">) => FrostlineReply<"look"> | FrostlineFailure;
  /** Keep a cropped recording as an artifact. Use a label, identifier or fixed point rectangle. */
  readonly record: (...args: FrostlineParameters<"record">) => FrostlineReply<"record"> | FrostlineFailure;
  /** Watch a moving element or fixed point rectangle during synchronous device calls. Returns one MCP image and measured app-time evidence. Eight native crops of 300×200 points would cost about 5,760 image tokens, so use fewer frames or a smaller region. */
  readonly watch: (...args: FrostlineParameters<"watch">) => FrostlineReply<"watch"> | FrostlineFailure;
  /** Save a PNG to out/ in the caller artifact area for sharing or comparison. */
  readonly screenshot: (...args: FrostlineParameters<"screenshot">) => FrostlineReply<"screenshot"> | FrostlineFailure;
  /** Find an element from a plain description (label, role, position, next-to, ordinal) over the current rows; returns up to 5 candidates with scores. */
  readonly locate: (...args: FrostlineParameters<"locate">) => FrostlineReply<"locate"> | FrostlineScopeFailure;
  /** Run a recipe kept in the app repository (.frostline/recipes/NAME.yaml), such as a sign-in. env passes variables to it. */
  readonly recipe: (...args: FrostlineParameters<"recipe">) => FrostlineReply<"recipe"> | FrostlineScopeFailure;
  /** The app's services (a backend, a tunnel): their status, or one service's logs with {action: "logs", name, tail}. */
  readonly svc: (...args: FrostlineParameters<"svc">) => FrostlineReply<"svc"> | FrostlineScopeFailure;
  /** Start a take (a background recording of the screen, bounded by seconds), then keep it with {action: "stop", dir}. A take still running when the script ends is stopped. */
  readonly take: (...args: FrostlineParameters<"take">) => FrostlineReply<"take"> | FrostlineScopeFailure;
  /** Dispatch a declared verb on the selected device. Paths are relative to the caller output area.
   * forward lists tunnels or shows the device address. To create one, run frostline --device DEVICE forward 8081 on the laptop.
   * Use frostline --device DEVICE forward rm 8081 on the laptop to remove it. */
  readonly verb: <K extends FrostlineVerbName>(name: K, ...args: FrostlineVerbArgs<K>) => (FrostlineResult & { artifact?: FrostlineArtifact; artifacts?: FrostlineArtifact[] }) | FrostlineFailure;
  /** Retained files from this run and earlier runs. Read ranges are at most 64 KiB. */
  readonly artifacts: {
    list(options?: { cursor?: string; limit?: number }): FrostlineArtifactPage | FrostlineFailure;
    read(id: string, options?: { range?: FrostlineArtifactRange }): FrostlineArtifactChunk | FrostlineFailure;
  };
};
declare function asyncCall<K extends Exclude<FrostlineOperation, "watch">>(operation: K, args: FrostlineArgs<K>):
  Promise<FrostlineReply<K> | FrostlineFailure>;
declare function flushAsync(): void;

interface FrostlineSelection<T> extends ReadonlyArray<T> { readonly items: T[]; readonly total: number; readonly omitted: number; readonly complete: boolean }
interface FrostlineDeltaRow { role: string; label: string; id?: string; selected?: boolean; checked?: boolean; heading?: boolean; disabled?: boolean; value?: string; placeholder?: string; keyboard?: boolean }
interface FrostlineMatch { role: string; label: string; c: number[]; id: string | null; selected: boolean; checked: boolean | null; heading: boolean; disabled: boolean; value: string | null; placeholder: string | null; keyboard: boolean }
interface FrostlineAlertAction { label: string; c: number[]; ref(): string }
interface FrostlineAlert { kind: "dialog" | "system"; title: string; error: boolean; text: FrostlineSelection<string>; actions: FrostlineSelection<FrostlineAlertAction>; action(label: string): FrostlineAlertAction }
interface FrostlineDiff { complete: boolean; changed: {before: FrostlineDeltaRow; after: FrostlineDeltaRow}[]; added: FrostlineDeltaRow[]; removed: FrostlineDeltaRow[] | null; omitted: { changed: number; added: number; removed: number | null } }
interface FrostlineSnapshot {
  readonly complete: boolean; readonly source_truncated: boolean; readonly ax_skipped: number; readonly ax_budget_hit: boolean;
  /** Up to 200 cleaned visible nodes in screen order. Rows and centers are read-only. */
  all(max?: number): ReadonlyArray<Readonly<Omit<FrostlineMatch, "c"> & { c: readonly number[] }>>;
  /** Filters are combined. ID is exact; text and contains fold case and quotes. */
  find(options?: { role?: string; id?: string; text?: string; text_re?: string; contains?: string; disabled?: boolean; selected?: boolean; checked?: boolean; keyboard?: boolean; max?: number }): FrostlineSelection<FrostlineMatch>;
  visible_text(max?: number): FrostlineSelection<string>;
  diff(previous: FrostlineSnapshot, max?: number): FrostlineDiff;
  alerts(max?: number): FrostlineSelection<FrostlineAlert>;
}
declare const fl: {
  snapshot(): FrostlineSnapshot | FrostlineScopeFailure;
  visible_text(max?: number): FrostlineSelection<string> | FrostlineScopeFailure;
  wait_until<T>(predicate: (snapshot: FrostlineSnapshot) => T, timeout: number, interval?: number): NonNullable<T> | FrostlineScopeFailure;
  /** Returns the first truthy match, or null at the swipe limit or on an unchanged screen. Directions refer to the content to reveal. */
  scroll_until<T>(predicate: (snapshot: FrostlineSnapshot) => T, options?: { dir?: "down" | "up" | "left" | "right"; max_swipes?: number; settle_ms?: number }): NonNullable<T> | null | FrostlineScopeFailure;
  tap_and_diff(target: FrostlineArgs<"tap">, options?: { max?: number }): { changed: boolean; diff: FrostlineDiff; alerts: FrostlineSelection<FrostlineAlert> } | FrostlineScopeFailure;
  /** Dismisses at most max alerts by exact, verified action labels. */
  dismiss_alerts(allow?: readonly string[], max?: number): string[] | FrostlineScopeFailure;
  /** Optionally check recent JS and native logs, or new entries when the script already read that source. */
  assert_clean(options?: { check_logs?: boolean }): { ok: boolean; issues: string[] } | FrostlineScopeFailure;
  first<T>(items: Iterable<T>, required: true): T;
  first<T>(items: Iterable<T>, required?: boolean): T | null;
};
