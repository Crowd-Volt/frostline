// Generated from verbs.json by generate_fl_types.py.
// Device calls finish synchronously and their replies can also be awaited.
type Appearance = "light" | "dark";
type Orientation = "portrait" | "upside-down" | "landscape-left" | "landscape-right" | "face-up" | "face-down";
type MotionChannel = "cx" | "cy" | "w" | "h" | "opacity" | "eff_opacity" | "sx" | "sy" | "rot";
type MotionField = "t" | "x" | "y" | "w" | "h" | "cx" | "cy" | "opacity" | "eff_opacity" | "sx" | "sy" | "rot" | "tx" | "ty" | "hidden" | "gone";
type Point = { x: number; y: number };
type Rect = { x: number; y: number; w: number; h: number };
type RegionTarget = string | Rect | { label: string } | { id: string } | { rect: Rect };
type TapTarget = string | Point | { label: string } | { ref: string } | { id: string } | { text: string };
type Conditions = { visible?: string | string[]; gone?: string | string[]; change?: boolean; navigated?: boolean; contains?: boolean; timeout?: number };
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
interface FrostlineUpFailure extends FrostlineFailure { running_app?: string }
interface FrostlineScopeFailure extends FrostlineFailure { error: "scope"; message: string }
interface FrostlineRect { x: number; y: number; w: number; h: number }
interface FrostlineLook extends FrostlineResult { verdict: "ok" | "blank" | "unchanged"; labels?: { label: string; role: string; id?: string; frame?: [number, number, number, number]; x: number; y: number }[]; rows?: FrostlineRow[]; blank_pct?: number; changed_vs_last?: boolean | null; diff?: { comparable: boolean; bounds?: FrostlineRect; sentence: string }; image_attached?: boolean; image_reason?: string; image_error?: string; image_bounds?: FrostlineRect; image_scale?: number; baseline?: { name: string; labels: number }; artifact?: FrostlineArtifact; artifacts?: FrostlineArtifact[] }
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
interface FrostlineArtifacts {
  list(options?: { cursor?: string; limit?: number }): FrostlineArtifactPage | FrostlineFailure;
  read(id: string, options?: { range?: FrostlineArtifactRange }): FrostlineArtifactChunk | FrostlineFailure;
}
interface FrostlineTeardownResource { kind: "runtime-processes" | "private-mounts" | "supervisor" | "exec" | "device"; pid?: number; count?: number; device?: string | null }
interface FrostlineTeardown extends FrostlineLifecycle { teardown: "complete" | "already-stopped"; remaining_resources: FrostlineTeardownResource[] }
interface FrostlineTeardownFailure extends FrostlineFailure { teardown: "partial" | "unverified"; remaining_resources: FrostlineTeardownResource[] }
interface FrostlineLifecycle extends FrostlineResult { already?: boolean; state?: string; session?: string; device?: string; ready_by?: string; generation?: number; relaunch_s?: number; cleanup_verified?: boolean; runtime_stopped?: boolean; app_alive?: boolean; remaining_s?: number }
interface FrostlineAction extends FrostlineResult { label?: string; x?: number; y?: number; settled?: boolean; effect?: { screen_changed?: boolean } }
interface FrostlineExpectationScreen { labels: string[]; diff: { added: string[]; removed: string[]; changed: string[] } | null }
interface FrostlineExpectationError extends Error { code: "expectation"; first_unmet?: string; screen?: FrostlineExpectationScreen }
interface FrostlineWait extends FrostlineResult { run_elapsed_ms: number }
interface FrostlineFrame extends FrostlineResult { frozen?: boolean | "unknown"; available?: boolean; index?: number; frame?: number; changed?: boolean; presented?: number; expected?: number; artifact?: FrostlineArtifact }
interface FrostlineMotion extends FrostlineResult { on?: boolean; time_scale?: number; frames?: number; layers?: number; moves?: FrostlineMotionMove[]; samples?: number; timeline?: { t: number; [field: string]: number | boolean | null }[]; hitch_count?: number; hitches?: { t_s: number; gap_ms: number; missed: number }[]; artifact?: FrostlineArtifact; artifacts?: FrostlineArtifact[] }
interface FrostlineMotionCapture extends FrostlineMotion { capture: string }
interface FrostlineProbe extends FrostlineResult { origin: string; http_status: number; dns: FrostlineProbePhase | null; tcp: FrostlineProbePhase | null; tls: FrostlineProbePhase | null }
interface FrostlineForwardStatus extends FrostlineResult { forwards?: { id: string; name?: string; port: number; reach: string; target_health?: string; localhost_mapped?: boolean }[]; ended?: { id: string; why?: string; ended_at?: number }[] }
interface FrostlineTape extends FrostlineResult { mode: "record" | "replay" | "off"; entries?: number; served?: number; misses?: number }
interface FrostlineState extends FrostlineResult { snapshot?: string; snapshots?: { name: string; bundle_id?: string; bytes: number }[]; count?: number; bytes?: number; device?: string; removed?: string }
interface FrostlineEnvironment extends FrostlineResult { device?: string; interface?: string | number; appearance?: Appearance; posture?: "closed" | "half" | "open"; applied_scenes?: number }
interface FrostlineOpenUrl extends FrostlineResult { delivered: true; scheme: string; frame: { present_count: number; present_ns: number; skipped: number; w: number; h: number } }
interface FrostlineDevices extends FrostlineResult { devices: { device?: string | null; state?: string; app?: string; profile?: string }[]; truncated: boolean }
interface FrostlineTest extends FrostlineResult { passed?: number; failed?: number; skipped?: number; artifact?: FrostlineArtifact; artifacts?: FrostlineArtifact[] }

interface FrostlineDevice {
  /** Launch on the selected device, or return already: true if the app is running. A different running app is a busy refusal. Omit this call in saved checks. */
  up(options: { app: string; minutes?: number; appearance?: Appearance }): FrostlineLifecycle | FrostlineUpFailure;
  up(app: string, options?: { minutes?: number; appearance?: Appearance }): FrostlineLifecycle | FrostlineUpFailure;
  /** Stop the selected device and release its resources. */
  down(): FrostlineTeardown | FrostlineScopeFailure | FrostlineTeardownFailure;
  down(options: Record<string, never>): FrostlineTeardown | FrostlineScopeFailure | FrostlineTeardownFailure;
  /** Restart the live app. */
  relaunch(): FrostlineLifecycle | FrostlineScopeFailure;
  relaunch(options: Record<string, never>): FrostlineLifecycle | FrostlineScopeFailure;
  /** Check the selected device and app lifecycle. */
  status(): FrostlineLifecycle | FrostlineScopeFailure;
  /** Read the screen, attach an image or zoom, and compare or keep baselines. */
  look(options?: { image?: boolean; labels?: number; allLabels?: boolean; only?: "buttons" | "fields" | "text" | "all"; zoom?: string | Rect; diff?: boolean; compare?: string; saveBaseline?: string }): FrostlineLook | FrostlineFailure;
  /** Track a region and its motion while the synchronous callback acts. */
  watch(options: { target: RegionTarget; during: () => void; frames?: number; scale?: 1 | "native"; expectedEnd?: Rect }): FrostlineWatch | FrostlineFailure;
  /** Tap a label, accessibility ID, fresh ref, visible text or screen point. */
  tap(target: TapTarget, options?: { count?: number; holdMs?: number; contains?: boolean; index?: number; wait?: number; expect?: Conditions }): FrostlineAction | FrostlineScopeFailure;
  tap(target: TapTarget & { hold_ms?: number; contains?: boolean; index?: number; wait?: number }): FrostlineAction | FrostlineScopeFailure;
  tap(x: number, y: number): FrostlineAction | FrostlineScopeFailure;
  /** Enter text in a field or the current focus. */
  type(text: string, options?: { into?: string; clear?: boolean; submit?: boolean | string; via?: "hid" | "text"; expect?: Conditions }): FrostlineAction | FrostlineScopeFailure;
  type(options: { text: string; into?: string; clear?: boolean; submit?: boolean | string; via?: "hid" | "text"; expect?: Conditions }): FrostlineAction | FrostlineScopeFailure;
  type(text: string, options: { target?: string; replace?: boolean; submit?: boolean | string; via?: "hid" | "text"; expect?: Conditions }): FrostlineAction | FrostlineScopeFailure;
  /** Swipe between points in interface coordinates. */
  swipe(options: { x1: number; y1: number; x2: number; y2: number; ms?: number }): FrostlineAction | FrostlineScopeFailure;
  swipe(x1: number, y1: number, x2: number, y2: number, ms?: number): FrostlineAction | FrostlineScopeFailure;
  /** Press or hold a key or chord. */
  key(options: { name: string; count?: number; holdMs?: number; expect?: Conditions }): FrostlineAction | FrostlineScopeFailure;
  key(name: string, options?: { count?: number; holdMs?: number; expect?: Conditions }): FrostlineAction | FrostlineScopeFailure;
  /** Pinch, drag after a hold, or play a caller-owned multi-touch plan. */
  gesture(options: { kind: "pinch"; center: Point; scale: number; durationMs?: number; distance?: number; angle?: number; expect?: Conditions } | { kind: "drag"; fromPoint: Point; to: Point; holdMs?: number; moveMs?: number; afterMs?: number; expect?: Conditions } | { kind: "multitouch"; plan: string }): FrostlineAction | FrostlineScopeFailure;
  /** Wait for a label, its disappearance, or screen stability. */
  wait(options: { label: string; gone?: boolean; contains?: boolean; timeout?: number } | { still: true; ms?: number; orAfter?: number; timeout?: number }): FrostlineWait | FrostlineScopeFailure;
  wait(label: string, options?: { gone?: boolean; contains?: boolean; timeout?: number }): FrostlineWait | FrostlineScopeFailure;
  wait(options: { still: true; ms?: number; or_after?: number; timeout?: number }): FrostlineWait | FrostlineScopeFailure;
  /** Assert visibility, disappearance, change or navigation. An unmet assertion throws FrostlineExpectationError with first_unmet and the last visible screen labels. */
  expect(options: { visible?: string | string[]; gone?: string | string[]; change?: boolean; navigated?: boolean; contains?: boolean; timeout?: number }): FrostlineAction | FrostlineScopeFailure;
  /** Read a bounded, redacted window of device logs. */
  logs(options?: { source?: "js" | "native" | "app-stdout"; tail?: number; grep?: string; sinceLast?: boolean }): FrostlineLogs | FrostlineScopeFailure;
  /** Summarize the last device failure with redacted diagnostics. */
  autopsy(): FrostlineAutopsy | FrostlineScopeFailure;
  readonly frame: FrostlineFrameNamespace;
  readonly motion: FrostlineMotionNamespace;
  readonly net: FrostlineNetNamespace;
  readonly forward: FrostlineForwardNamespace;
  readonly state: FrostlineStateNamespace;
  readonly device: FrostlineDeviceNamespace;
  readonly test: FrostlineTestNamespace;
}
declare const d: FrostlineDevice;

interface FrostlineFrameNamespace {
  /** Freeze the device clock. */
  freeze(options?: { hz?: number; idleTimeout?: number }): FrostlineFrame | FrostlineFailure;
  /** Advance an exact number of frames. */
  step(options?: { count?: number; hz?: number; idleTimeout?: number; save?: boolean; output?: string }): FrostlineFrame | FrostlineFailure;
  /** Resume the device clock. */
  resume(): FrostlineFrame | FrostlineFailure;
  // Advanced
  /** Check whether the frame clock is frozen. */
  status(): FrostlineFrame | FrostlineFailure;
}

interface FrostlineMotionNamespace {
  /**
   * Start a bounded animation capture.
   * Example: d.motion.start({"layers": 400, "frames": 1800, "maxMiB": 64})
   */
  start(options?: { layers?: number; frames?: number; maxMiB?: number }): FrostlineMotion | FrostlineFailure;
  /**
   * Stop the capture and retain its evidence. The reply’s capture can be passed to a motion reader.
   * Example: d.motion.stop()
   * Example: d.motion.stop({"output": "out/tap-motion", "maxMiB": 128})
   */
  stop(options?: { output?: string; maxMiB?: number }): FrostlineMotionCapture | FrostlineFailure;
  /**
   * Fit animation curves for a label or layer ID. Omit capture to use the latest stop on this device. Channel selects one curve, such as cx for horizontal center.
   * Example: d.motion.analyze({"element": "EaseInOut"})
   * Example: d.motion.analyze({"element": "EaseInOut", "capture": "out/tap-motion", "channel": "cx", "plot": "out/curve.png"})
   */
  analyze(options: { element: string; capture?: string; channel?: MotionChannel; plot?: string }): FrostlineMotion | FrostlineFailure;
  /**
   * Measure missed frames. Omit capture to use the latest stop on this device.
   * Example: d.motion.stutter()
   * Example: d.motion.stutter({"capture": "out/tap-motion", "targetFps": 59.94, "element": "Badge"})
   */
  stutter(options?: { capture?: string; targetFps?: number; element?: string }): FrostlineMotion | FrostlineFailure;
  /**
   * Read sampled values for a label or layer ID. Omit capture to use the latest stop on this device. Every selects every Nth sample and t is always returned.
   * Example: d.motion.timeline({"element": "Badge", "every": 1, "fields": ["t", "x"]})
   * Example: d.motion.timeline({"element": "Badge", "capture": "out/tap-motion"})
   */
  timeline(options: { element: string; capture?: string; every?: number; fields?: MotionField[] }): FrostlineMotion | FrostlineFailure;
}

interface FrostlineNetNamespace {
  /** Probe an HTTP(S) backend from the selected device. */
  probe(options: { url: string; timeout?: number }): FrostlineProbe | FrostlineFailure;
}

interface FrostlineForwardNamespace {
  /** Read the selected device's forwarding health. */
  status(): FrostlineForwardStatus | FrostlineFailure;
}

interface FrostlineStateNamespace {
  /** Save a stopped app’s data as a named snapshot. */
  save(options: { name: string; app: string; limitMiB?: number; replace?: boolean }): FrostlineState | FrostlineFailure;
  /** Restore a named snapshot to the selected device. */
  restore(options: { name: string; limitMiB?: number }): FrostlineState | FrostlineFailure;
  /** List the caller’s saved app-data snapshots. */
  list(): FrostlineState | FrostlineFailure;
  /** Copy a caller-owned file or directory into an app container. */
  pushFile(options: { app: string; source: string; destination?: string; to?: "documents" | "files" | "home" }): FrostlineState | FrostlineFailure;
  // Advanced
  /** Remove a named app-data snapshot. */
  rm(options: { name: string }): FrostlineState | FrostlineFailure;
}

interface FrostlineDeviceNamespace {
  /** Rotate the selected device. */
  rotate(options: { orientation: Orientation }): FrostlineEnvironment | FrostlineFailure;
  /** Set the device’s light or dark appearance. */
  appearance(options: { style: Appearance }): FrostlineEnvironment | FrostlineFailure;
  /** Set the device’s folding posture. */
  posture(options: { state: "closed" | "half" | "open"; wait?: number }): FrostlineEnvironment | FrostlineFailure;
  /** Open a URL on the selected device. */
  openUrl(options: { url: string; wait?: number }): FrostlineOpenUrl | FrostlineFailure;
  /** Add a caller-owned CA certificate for subsequent launches. */
  trustAddRoot(options: { certificate: string }): FrostlineEnvironment | FrostlineFailure;
  /** List devices available to the caller. */
  list(): FrostlineDevices | FrostlineFailure;
}

interface FrostlineTestNamespace {
  /** Run an XCTest plan staged in the caller area. */
  xctest(options: { project: string; target?: string; xctestrun?: string; timeout?: number; junit?: string }): FrostlineTest | FrostlineFailure;
  /** Run a staged Maestro YAML flow and retain its results. */
  flow(options: { file: string; output?: string; strict?: boolean }): FrostlineTest | FrostlineFailure;
  /** List retained evidence, or read a bounded byte range by handle. */
  artifacts(options?: { cursor?: string; limit?: number } | { id: string; range?: { offset?: number; length?: number } }): FrostlineArtifactPage | FrostlineArtifactChunk | FrostlineFailure;
}

type FrostlineNamespace = "frame" | "motion" | "net" | "forward" | "state" | "device" | "test";
interface FrostlineSearchOptions { query?: string; namespace?: FrostlineNamespace; limit?: number; offset?: number }
interface FrostlineSearchItem { path: string; description: string; signature: string; group?: "advanced" }
interface FrostlineSearchPage { items: FrostlineSearchItem[]; remaining: number; next: number | null }
declare function search(query?: string | FrostlineSearchOptions): FrostlineSearchPage;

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
  tap_and_diff(target: TapTarget, options?: { max?: number }): { changed: boolean; diff: FrostlineDiff; alerts: FrostlineSelection<FrostlineAlert> } | FrostlineScopeFailure;
  /** Dismisses at most max alerts by exact, verified action labels. */
  dismiss_alerts(allow?: readonly string[], max?: number): string[] | FrostlineScopeFailure;
  /** Optionally check recent JS and native logs, or new entries when the script already read that source. */
  assert_clean(options?: { check_logs?: boolean }): { ok: boolean; issues: string[] } | FrostlineScopeFailure;
  diff(previous: FrostlineSnapshot, current: FrostlineSnapshot, max?: number): FrostlineDiff;
  alerts(max?: number): FrostlineSelection<FrostlineAlert> | FrostlineScopeFailure;
  readonly artifacts: FrostlineArtifacts;
  first<T>(items: Iterable<T>, required: true): T;
  first<T>(items: Iterable<T>, required?: boolean): T | null;
};
