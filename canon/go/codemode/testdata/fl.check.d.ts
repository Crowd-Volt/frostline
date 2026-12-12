// Generated from verbs.json for the pre-run type check: one signature per method. fl.d.ts is the documented surface.
type EventName = "alert" | "screen" | "log" | "crash";
type EventHandler = (e: FrostlineEvent) => void;
type Appearance = "light" | "dark";
type LocationAction = "set" | "route" | "clear";
type KeyboardAction = "add" | "remove" | "list";
type PrivacyAction = "grant" | "revoke" | "reset";
type PrivacyService = "all" | "calendar" | "camera" | "contacts" | "media-library" | "microphone" | "motion" | "notifications" | "photos" | "photos-add" | "reminders" | "siri" | "speech" | "tracking";
type ForkEnds = "run" | "session";
type Orientation = "portrait" | "upside-down" | "landscape-left" | "landscape-right" | "face-up" | "face-down";
type Point = { x: number; y: number };
type GesturePlan = { fingers: GestureFingers; frame_ms?: number; semantics?: "frames" | "xctest" } | GestureFingers;
type GestureSample = { t: number; x: number; y: number } | [number, number, number];
type GestureFingers = GestureSample[][];
type Rect = { x: number; y: number; w: number; h: number };
type RegionTarget = string | Rect | { label: string } | { id: string } | { rect: Rect };
type RecordAnalyze = { elements?: string[]; channels?: string[]; stutter?: boolean };
type TapTarget = string | Point | { label: string } | { ref: string } | { id: string } | { text: string };
type Conditions = { visible?: string | string[]; gone?: string | string[]; change?: boolean; navigated?: boolean; contains?: boolean; timeout?: number };
type FrostlineRegionTarget = string | FrostlineRect | { label: string } | { id: string } | { rect: FrostlineRect };
interface FrostlineMotionMove { channel: string; class: string; duration_s: number; overshoot_pct: number; curve?: string; residual_rms: number }
interface FrostlineRecordAnalysis { moves: { [element: string]: FrostlineMotionMove[] }; stutter?: { [key: string]: unknown }; refused?: { [element: string]: string }; error?: "budget"; message?: string; next?: string; note?: string }
interface FrostlineRecord extends FrostlineResult {
  presented: number | null; missed: number | null; kept?: number; fps?: number | null; seconds?: number; clock?: string; time_scale?: number; settled: boolean;
  artifact?: FrostlineArtifact; moved?: { id: number; label?: string; activity: number }[]; layers_error?: string; analysis?: FrostlineRecordAnalysis;
  region?: { frames: number; times_ms: number[]; present_times_ms: number[]; frame_exact: boolean; expected_presented: number | null; held_strip_samples: number; window_ms: number;
    image: { w: number; h: number; pixel_scale: number; claude_tokens: number };
    motion: { layer?: number; moves: FrostlineMotionMove[]; tracking_gaps: number; held_frames?: number; missed_app_ticks?: number; no_track_reason?: string };
    ended_where_expected: boolean | null };
  image_attached?: boolean; image_reason?: string;
}
type FrostlineLogSource = "js" | "native" | "app-stdout";
interface FrostlineJsLog { message: string; kind?: string; level?: string }
type FrostlineLogs = FrostlineResult & { truncated: boolean } & ({ source: "js"; lines: FrostlineJsLog[] } | { source: "native" | "app-stdout"; lines: string[] });
interface FrostlineProbePhase { state: string; ms?: number }
interface FrostlineAutopsy extends FrostlineResult { verdict: { kind: string; severity: string; summary: string }; redacted: true; truncated: boolean }
interface FrostlinePreviousInput { cmd: string; id?: string; settled?: boolean; settle_ms?: number; settle_note?: string; effect?: { screen_changed?: boolean; tree_changed?: boolean | null; navigated?: boolean | null; target_hittable?: boolean | null; covered?: boolean | null; target?: string; note?: string } }
interface FrostlineResult { ok: true; run_elapsed_ms: number; call_ms: number; previous_input?: FrostlinePreviousInput; [key: string]: unknown }
interface FrostlineGroupFailure { ok: false; error: string; message: string; next?: string; stopped?: true; [key: string]: unknown }
interface FrostlineGroupResult<T> { ok: boolean; failed: string[]; devices: ({ device: string } & (T | FrostlineGroupFailure))[]; run_elapsed_ms: number; call_ms: number }
interface FrostlineErrorReply { ok: false; error?: string; message?: string; [key: string]: unknown }
interface FrostlineRect { x: number; y: number; w: number; h: number }
interface FrostlineLook extends FrostlineResult { verdict: "ok" | "blank" | "unchanged"; labels?: { label: string; role: string; id?: string; frame?: [number, number, number, number]; x: number; y: number }[]; labels_total?: number; labels_note?: string; webgl_note?: string; nodes_hidden?: { [reason: string]: number }; rows?: FrostlineRow[]; rows_total?: number; blank_pct?: number; changed_vs_last?: boolean | null; diff?: { comparable: boolean; bounds?: FrostlineRect; sentence: string }; image_attached?: boolean; image_reason?: string; image_error?: string; image_bounds?: FrostlineRect; image_scale?: number }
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
  list(options?: { cursor?: string; limit?: number }): FrostlineArtifactPage;
  read(id: string, options?: { range?: FrostlineArtifactRange }): FrostlineArtifactChunk;
}
interface FrostlineTeardownResource { kind: "runtime-processes" | "private-mounts" | "supervisor" | "exec" | "device"; pid?: number; count?: number; device?: string | null }
interface FrostlineTeardown extends FrostlineLifecycle { teardown: "complete" | "already-stopped"; remaining_resources: FrostlineTeardownResource[] }
interface FrostlineForked extends FrostlineResult { parent: string; app: string; ends: "run" | "session"; paused_ms: number; waited_ms: number; bytes: number; copied: string[]; not_copied: string[]; recent_writes_may_be_missing?: true; devices: { device: string; ok: boolean; up_s?: number; error?: string; message?: string; landed?: { on: "first-screen" | "url"; matches_parent: boolean; missing?: string[]; error?: string } }[] }
interface FrostlineFork extends FrostlineDevice { readonly forked: FrostlineForked }
interface FrostlineLifecycle extends FrostlineResult { already?: boolean; state?: string; session?: string; device?: string; ready_by?: string; ready_wait_ms?: number; ready_reason?: string | null; generation?: number; relaunch_s?: number; cleanup_verified?: boolean; runtime_stopped?: boolean; app_alive?: boolean; remaining_s?: number; webgl?: { on?: boolean; next_up?: boolean; by?: string }; webgl_note?: string; restarted?: boolean; paused?: { why: string; until: string | null; next?: string } }
interface FrostlineExpectTimeout { met?: boolean; step?: number; waited_app_ms?: number; timeout_s?: number; timeout_default?: true; slow?: { waited_s: number; timeout_s: number }; [key: string]: unknown }
interface FrostlineAction extends FrostlineResult, FrostlineExpectTimeout { label?: string; x?: number; y?: number; settled?: boolean; keyboard?: "hidden" | "none" | "unknown"; first_responder?: boolean; effect?: { screen_changed?: boolean }; expect?: FrostlineExpectTimeout }
interface FrostlineExpectationScreen { labels: string[]; diff: { added: string[]; removed: string[]; changed: string[] } | null }
interface FrostlineError extends Error { name: "FrostlineError"; code: string; call: string; reply: FrostlineErrorReply; first_unmet?: string; screen?: FrostlineExpectationScreen; rows?: FrostlineRow[]; teardown?: "partial" | "unverified"; remaining_resources?: FrostlineTeardownResource[]; artifact?: FrostlineArtifact; image_reason?: string; url_schemes?: string[]; next?: string; last?: unknown; events?: EventName[]; event_failures?: { event: EventName; code: string; message: string }[] }
interface FrostlineWait extends FrostlineResult { run_elapsed_ms: number; waited_ms?: number; value?: unknown; polls?: number }
interface FrostlineFrame extends FrostlineResult { frozen?: boolean | "unknown"; available?: boolean; index?: number; frame?: number; changed?: boolean; presented?: number; expected?: number; artifact?: FrostlineArtifact }
interface FrostlineProbe extends FrostlineResult { origin: string; http_status: number; dns: FrostlineProbePhase | null; tcp: FrostlineProbePhase | null; tls: FrostlineProbePhase | null }
interface FrostlineNetStatus extends FrostlineResult { address?: string; forwards?: { id: string; name?: string; port: number; reach: string; target_health?: string; localhost_mapped?: boolean }[]; ended?: { id: string; why?: string; ended_at?: number }[] }
interface FrostlineTape extends FrostlineResult { mode: "record" | "replay" | "off"; entries?: number; served?: number; misses?: number }
interface FrostlineState extends FrostlineResult { snapshot?: string; snapshots?: { name: string; bundle_id?: string; bytes: number }[]; count?: number; bytes?: number; device?: string; removed?: string }
interface FrostlineEnvironment extends FrostlineResult { device?: string; interface?: string | number; appearance?: Appearance; applied_scenes?: number }
interface FrostlineOpenUrl extends FrostlineResult { delivered: true; scheme: string; frame: { present_count: number; present_ns: number; skipped: number; w: number; h: number } | null; next?: string }
interface FrostlineClipboard extends FrostlineResult { change_count: number; text?: string | null; text_bytes?: number; truncated?: boolean; types?: string[]; has_strings?: boolean; has_urls?: boolean; has_images?: boolean; set?: true; bytes?: number }
interface FrostlineShake extends FrostlineResult { shaken: true; route: string }
interface FrostlinePause extends FrostlineResult { device: string | null; paused: boolean; already: boolean }
interface FrostlinePush extends FrostlineResult { delivered: boolean; outcome: "offered" | "banner" | "not-authorized" | "silent"; foreground: boolean; id: string | null; bytes: number }
interface FrostlineKeyboard extends FrostlineResult { change: KeyboardAction; id?: string; enabled: string[] | null; available: string[]; next?: string }
interface FrostlineLocation extends FrostlineResult { change: LocationAction; latitude?: number; longitude?: number; points?: number; seconds?: number; metres?: number }
interface FrostlinePrivacy extends FrostlineResult { change: PrivacyAction; bundle: string; services: PrivacyService[]; next?: string }
interface FrostlineScene extends FrostlineResult { background?: true; foreground?: true; frame_returned?: boolean; for_s?: number }
interface FrostlineDevices extends FrostlineResult { devices: { device?: string | null; state?: string; app?: string; profile?: string; role?: "session" | "started"; ends?: "session" | null; paused?: { why: string; until: string | null; next?: string } }[]; truncated: boolean }
interface FrostlineTest extends FrostlineResult { passed?: number; failed?: number; skipped?: number; artifact?: FrostlineArtifact; artifacts?: FrostlineArtifact[] }

type UpArguments = { app: string; minutes?: number; appearance?: Appearance; clearState?: boolean; requires?: string; queue?: number };
type UpOptions = { minutes?: number; appearance?: Appearance; clearState?: boolean; requires?: string; queue?: number };
type ForkOptions = { name?: string; url?: string; ends?: ForkEnds; wait?: number };
type RelaunchOptions = { clearState?: boolean };
type OnArguments = { name: DeviceName };
type WhenOptions = { event: EventName; handler: EventHandler; once?: boolean };
type AllArguments = { devices?: DeviceName[] };
type LookOptions = { image?: boolean; labels?: number; allLabels?: boolean; raw?: boolean; only?: "buttons" | "fields" | "text" | "all"; zoom?: string | Rect; diff?: boolean };
type TapOptions = { count?: number; holdMs?: number; contains?: boolean; index?: number; wait?: number; scroll?: number; settle?: boolean; expect?: Conditions };
type TypeOptions = { into?: string; clear?: boolean; submit?: boolean | string; via?: "hid" | "text"; settle?: boolean; expect?: Conditions; field?: string };
type SwipeArguments = { x1: number; y1: number; x2: number; y2: number; ms?: number; curve?: "linear" | "ease" | "pan"; fingers?: 2 | 3; holdMs?: number; settle?: boolean; expect?: Conditions };
type KeyArguments = { name: string; count?: number; holdMs?: number; settle?: boolean; expect?: Conditions };
type KeyOptions = { count?: number; holdMs?: number; settle?: boolean; expect?: Conditions };
type WaitOptions = { gone?: boolean; contains?: boolean; timeout?: number; or_after?: number };
type ExpectOptions = { visible?: string | string[]; gone?: string | string[]; change?: boolean; navigated?: boolean; contains?: boolean; timeout?: number };
type RecordOptions = { during: () => void; target?: RegionTarget; layers?: boolean; analyze?: RecordAnalyze; keep?: boolean; seconds?: number; frames?: number; scale?: 1 | "native"; expectedEnd?: Rect };
type FrameFreezeOptions = { hz?: number };
type FrameStepOptions = { count?: number; hz?: number; output?: string };
type NetProbeArguments = { url: string; timeout?: number };
type NetProbeOptions = { timeout?: number };
type NetForwardOptions = { port: number; to?: string; end?: boolean };
type StateClearArguments = { app: string };
type StateSaveOptions = { name: string; app: string; replace?: boolean };
type StateRestoreArguments = { name: string };
type StatePushOptions = { app: string; source: string; destination?: string; to?: "documents" | "files" | "home" };
type StateRmArguments = { name: string };
type DeviceRotateArguments = { orientation: Orientation };
type DeviceAppearanceArguments = { style: Appearance };
type DeviceOpenUrlArguments = { url: string; wait?: number };
type DeviceOpenUrlOptions = { wait?: number };
type DeviceClipboardOptions = { set?: string };
type DevicePushOptions = { bundle: string; payload: string };
type DeviceKeyboardArguments = { change: KeyboardAction; id?: string };
type DeviceKeyboardOptions = { id?: string };
type DeviceLocationArguments = { change: LocationAction; points?: string; speed?: number };
type DeviceLocationOptions = { points?: string; speed?: number };
type DevicePrivacyOptions = { change: PrivacyAction; bundle: string; service: PrivacyService };
type DeviceHomeOptions = { for?: number };
type DeviceListOptions = { all?: boolean };
type TestXctestArguments = { project: string; target?: string; xctestrun?: string; timeout?: number; junit?: string };
type TestXctestOptions = { target?: string; xctestrun?: string; timeout?: number; junit?: string };
type TestFlowArguments = { file: string; output?: string; strict?: boolean };
type TestFlowOptions = { output?: string; strict?: boolean };
type ArtifactsListOptions = { cursor?: string; limit?: number };
type ArtifactsReadArguments = { id: string; range?: { offset?: number; length?: number } };
type ArtifactsReadOptions = { range?: { offset?: number; length?: number } };
type GroupUpArguments = { app: string; minutes?: number; appearance?: Appearance; clearState?: boolean; requires?: string; queue?: number };
type GroupUpOptions = { minutes?: number; appearance?: Appearance; clearState?: boolean; requires?: string; queue?: number };
type GroupRelaunchOptions = { clearState?: boolean };
type GroupLookOptions = { image?: boolean; labels?: number; allLabels?: boolean; raw?: boolean; only?: "buttons" | "fields" | "text" | "all"; zoom?: string | Rect; diff?: boolean };
type GroupTapOptions = { count?: number; holdMs?: number; contains?: boolean; index?: number; wait?: number; scroll?: number; settle?: boolean; expect?: Conditions };
type GroupTypeOptions = { into?: string; clear?: boolean; submit?: boolean | string; via?: "hid" | "text"; settle?: boolean; expect?: Conditions; field?: string };
type GroupSwipeArguments = { x1: number; y1: number; x2: number; y2: number; ms?: number; curve?: "linear" | "ease" | "pan"; fingers?: 2 | 3; holdMs?: number; settle?: boolean; expect?: Conditions };
type GroupKeyArguments = { name: string; count?: number; holdMs?: number; settle?: boolean; expect?: Conditions };
type GroupKeyOptions = { count?: number; holdMs?: number; settle?: boolean; expect?: Conditions };
type GroupWaitOptions = { gone?: boolean; contains?: boolean; timeout?: number; or_after?: number };
type GroupExpectOptions = { visible?: string | string[]; gone?: string | string[]; change?: boolean; navigated?: boolean; contains?: boolean; timeout?: number };
type GroupFrameFreezeOptions = { hz?: number };
type GroupFrameStepOptions = { count?: number; hz?: number; output?: string };
type GroupNetProbeArguments = { url: string; timeout?: number };
type GroupNetProbeOptions = { timeout?: number };
type GroupStateClearArguments = { app: string };
type GroupStateRestoreArguments = { name: string };
type GroupDeviceRotateArguments = { orientation: Orientation };
type GroupDeviceAppearanceArguments = { style: Appearance };
type GroupDeviceOpenUrlArguments = { url: string; wait?: number };
type GroupDeviceOpenUrlOptions = { wait?: number };
type GroupDeviceClipboardOptions = { set?: string };
type GroupDevicePushOptions = { bundle: string; payload: string };
type GroupDeviceKeyboardArguments = { change: KeyboardAction; id?: string };
type GroupDeviceKeyboardOptions = { id?: string };
type GroupDeviceLocationArguments = { change: LocationAction; points?: string; speed?: number };
type GroupDeviceLocationOptions = { points?: string; speed?: number };
type GroupDevicePrivacyOptions = { change: PrivacyAction; bundle: string; service: PrivacyService };
type GroupDeviceHomeOptions = { for?: number };

interface FrostlineDevice {
  up(app: UpArguments | string, options?: UpOptions): FrostlineLifecycle;
  down(options?: Record<string, never>): FrostlineTeardown;
  fork(options?: ForkOptions): FrostlineFork;
  relaunch(options?: RelaunchOptions): FrostlineLifecycle;
  status(options?: Record<string, never>): FrostlineLifecycle;
  on(name: string, options: { create: true }): FrostlineDevice;
  on(options: { name: string; create: true }): FrostlineDevice;
  on(name: OnArguments | DeviceName): FrostlineDevice;
  when(event: "alert", handler: (e: FrostlineAlertEvent) => void, options?: { once?: boolean }): FrostlineSubscription;
  when(event: "screen", handler: (e: FrostlineScreenEvent) => void, options?: { once?: boolean }): FrostlineSubscription;
  when(event: "crash", handler: (e: FrostlineCrashEvent) => void, options?: { once?: boolean }): FrostlineSubscription;
  when(event: "log", handler: (e: FrostlineLogEvent) => void, options?: { once?: boolean; source?: "js" | "native" | "app-stdout"; grep?: string }): FrostlineSubscription;
  when(options: WhenOptions): FrostlineSubscription;
  all(devices?: AllArguments | ((DeviceName | FrostlineDevice)[])): FrostlineGroup;
  look(options?: LookOptions): FrostlineLook;
  tap(target: TapTarget | TapTarget & { hold_ms?: number; contains?: boolean; index?: number; wait?: number; scroll?: number; settle?: boolean } | number, options?: TapOptions | number): FrostlineAction;
  type(text: string | { text: string; into?: string; clear?: boolean; submit?: boolean | string; via?: "hid" | "text"; settle?: boolean; expect?: Conditions } | { value: string; field?: string; into?: string }, options?: TypeOptions): FrostlineAction;
  swipe(x1: SwipeArguments | number, y1?: number, x2?: number, y2?: number, ms?: number): FrostlineAction;
  key(name: KeyArguments | string, options?: KeyOptions): FrostlineAction;
  gesture(options: { kind: "pinch"; center: Point; scale: number; durationMs?: number; expect?: Conditions } | { kind: "drag"; fromPoint: Point; to: Point; holdMs?: number; expect?: Conditions } | { kind: "rotate"; center: Point; degrees: number; distance?: number; durationMs?: number; expect?: Conditions } | { kind: "multitouch"; plan: GesturePlan; expect?: Conditions } | { kind: "multitouch"; planFile: string; expect?: Conditions }): FrostlineAction;
  wait(predicate: () => unknown, options?: { timeout?: number; every?: number }): FrostlineWait;
  wait(label: { label: string; gone?: boolean; contains?: boolean; timeout?: number } | { still: true; ms?: number; orAfter?: number; timeout?: number } | { ms: number } | string | { still: true; ms?: number; or_after?: number; timeout?: number } | { for: string; orAfter?: number; gone?: boolean; contains?: boolean; timeout?: number } | { text: string; gone?: boolean; contains?: boolean; timeout?: number }, options?: WaitOptions): FrostlineWait;
  expect(options: ExpectOptions): FrostlineAction;
  logs(options?: { source?: "js" | "native" | "app-stdout"; tail?: number; grep?: string; sinceLast?: boolean } | { since_last?: boolean }): FrostlineLogs;
  autopsy(options?: Record<string, never>): FrostlineAutopsy;
  record(options: RecordOptions): FrostlineRecord;
  readonly frame: FrostlineFrameNamespace;
  readonly net: FrostlineNetNamespace;
  readonly state: FrostlineStateNamespace;
  readonly device: FrostlineDeviceNamespace;
  readonly test: FrostlineTestNamespace;
  readonly artifacts: FrostlineArtifactsNamespace;
}
declare const d: FrostlineDevice;

interface FrostlineFrameNamespace {
  freeze(options?: FrameFreezeOptions): FrostlineFrame;
  step(options?: FrameStepOptions): FrostlineFrame;
  resume(options?: Record<string, never>): FrostlineFrame;
  // Advanced
  status(options?: Record<string, never>): FrostlineFrame;
}

interface FrostlineNetNamespace {
  probe(url: NetProbeArguments | string, options?: NetProbeOptions): FrostlineProbe;
  status(options?: Record<string, never>): FrostlineNetStatus;
  forward(options: NetForwardOptions): FrostlineResult;
}

interface FrostlineStateNamespace {
  list(options?: Record<string, never>): FrostlineState;
  clear(app: StateClearArguments | string): FrostlineState;
  save(options: StateSaveOptions): FrostlineState;
  restore(name: StateRestoreArguments | string): FrostlineState;
  push(options: StatePushOptions): FrostlineState;
  // Advanced
  rm(name: StateRmArguments | string): FrostlineState;
}

interface FrostlineDeviceNamespace {
  rotate(orientation: DeviceRotateArguments | Orientation): FrostlineEnvironment;
  appearance(style: DeviceAppearanceArguments | Appearance): FrostlineEnvironment;
  openUrl(url: DeviceOpenUrlArguments | string, options?: DeviceOpenUrlOptions): FrostlineOpenUrl;
  clipboard(options?: DeviceClipboardOptions): FrostlineClipboard;
  push(options: DevicePushOptions): FrostlinePush;
  keyboard(change: DeviceKeyboardArguments | KeyboardAction, options?: DeviceKeyboardOptions): FrostlineKeyboard;
  location(change: DeviceLocationArguments | LocationAction, options?: DeviceLocationOptions): FrostlineLocation;
  privacy(options: DevicePrivacyOptions): FrostlinePrivacy;
  shake(options?: Record<string, never>): FrostlineShake;
  pause(options?: Record<string, never>): FrostlinePause;
  resume(options?: Record<string, never>): FrostlinePause;
  home(options?: DeviceHomeOptions): FrostlineScene;
  foreground(options?: Record<string, never>): FrostlineScene;
  list(options?: DeviceListOptions): FrostlineDevices;
}

interface FrostlineTestNamespace {
  xctest(project: TestXctestArguments | string, options?: TestXctestOptions): FrostlineTest;
  flow(file: TestFlowArguments | string, options?: TestFlowOptions): FrostlineTest;
}

interface FrostlineArtifactsNamespace {
  list(options?: ArtifactsListOptions): FrostlineArtifactPage;
  read(id?: ArtifactsReadArguments | string, options?: ArtifactsReadOptions): FrostlineArtifactChunk;
}

interface FrostlineGroup {
  readonly members: FrostlineDevice[];
  up(app: GroupUpArguments | string, options?: GroupUpOptions): FrostlineGroupResult<FrostlineLifecycle>;
  down(options?: Record<string, never>): FrostlineGroupResult<FrostlineTeardown>;
  relaunch(options?: GroupRelaunchOptions): FrostlineGroupResult<FrostlineLifecycle>;
  status(options?: Record<string, never>): FrostlineGroupResult<FrostlineLifecycle>;
  look(options?: GroupLookOptions): FrostlineGroupResult<FrostlineLook>;
  tap(target: TapTarget | TapTarget & { hold_ms?: number; contains?: boolean; index?: number; wait?: number; scroll?: number; settle?: boolean } | number, options?: GroupTapOptions | number): FrostlineGroupResult<FrostlineAction>;
  type(text: string | { text: string; into?: string; clear?: boolean; submit?: boolean | string; via?: "hid" | "text"; settle?: boolean; expect?: Conditions } | { value: string; field?: string; into?: string }, options?: GroupTypeOptions): FrostlineGroupResult<FrostlineAction>;
  swipe(x1: GroupSwipeArguments | number, y1?: number, x2?: number, y2?: number, ms?: number): FrostlineGroupResult<FrostlineAction>;
  key(name: GroupKeyArguments | string, options?: GroupKeyOptions): FrostlineGroupResult<FrostlineAction>;
  gesture(options: { kind: "pinch"; center: Point; scale: number; durationMs?: number; expect?: Conditions } | { kind: "drag"; fromPoint: Point; to: Point; holdMs?: number; expect?: Conditions } | { kind: "rotate"; center: Point; degrees: number; distance?: number; durationMs?: number; expect?: Conditions } | { kind: "multitouch"; plan: GesturePlan; expect?: Conditions } | { kind: "multitouch"; planFile: string; expect?: Conditions }): FrostlineGroupResult<FrostlineAction>;
  wait(label: { label: string; gone?: boolean; contains?: boolean; timeout?: number } | { still: true; ms?: number; orAfter?: number; timeout?: number } | { ms: number } | string | { still: true; ms?: number; or_after?: number; timeout?: number } | { for: string; orAfter?: number; gone?: boolean; contains?: boolean; timeout?: number } | { text: string; gone?: boolean; contains?: boolean; timeout?: number }, options?: GroupWaitOptions): FrostlineGroupResult<FrostlineWait>;
  expect(options: GroupExpectOptions): FrostlineGroupResult<FrostlineAction>;
  logs(options?: { source?: "js" | "native" | "app-stdout"; tail?: number; grep?: string; sinceLast?: boolean } | { since_last?: boolean }): FrostlineGroupResult<FrostlineLogs>;
  autopsy(options?: Record<string, never>): FrostlineGroupResult<FrostlineAutopsy>;
  readonly frame: FrostlineFrameGroup;
  readonly net: FrostlineNetGroup;
  readonly state: FrostlineStateGroup;
  readonly device: FrostlineDeviceGroup;
}
interface FrostlineFrameGroup {
  freeze(options?: GroupFrameFreezeOptions): FrostlineGroupResult<FrostlineFrame>;
  step(options?: GroupFrameStepOptions): FrostlineGroupResult<FrostlineFrame>;
  resume(options?: Record<string, never>): FrostlineGroupResult<FrostlineFrame>;
  status(options?: Record<string, never>): FrostlineGroupResult<FrostlineFrame>;
}
interface FrostlineNetGroup {
  probe(url: GroupNetProbeArguments | string, options?: GroupNetProbeOptions): FrostlineGroupResult<FrostlineProbe>;
  status(options?: Record<string, never>): FrostlineGroupResult<FrostlineNetStatus>;
}
interface FrostlineStateGroup {
  clear(app: GroupStateClearArguments | string): FrostlineGroupResult<FrostlineState>;
  restore(name: GroupStateRestoreArguments | string): FrostlineGroupResult<FrostlineState>;
}
interface FrostlineDeviceGroup {
  rotate(orientation: GroupDeviceRotateArguments | Orientation): FrostlineGroupResult<FrostlineEnvironment>;
  appearance(style: GroupDeviceAppearanceArguments | Appearance): FrostlineGroupResult<FrostlineEnvironment>;
  openUrl(url: GroupDeviceOpenUrlArguments | string, options?: GroupDeviceOpenUrlOptions): FrostlineGroupResult<FrostlineOpenUrl>;
  clipboard(options?: GroupDeviceClipboardOptions): FrostlineGroupResult<FrostlineClipboard>;
  push(options: GroupDevicePushOptions): FrostlineGroupResult<FrostlinePush>;
  keyboard(change: GroupDeviceKeyboardArguments | KeyboardAction, options?: GroupDeviceKeyboardOptions): FrostlineGroupResult<FrostlineKeyboard>;
  location(change: GroupDeviceLocationArguments | LocationAction, options?: GroupDeviceLocationOptions): FrostlineGroupResult<FrostlineLocation>;
  privacy(options: GroupDevicePrivacyOptions): FrostlineGroupResult<FrostlinePrivacy>;
  shake(options?: Record<string, never>): FrostlineGroupResult<FrostlineShake>;
  pause(options?: Record<string, never>): FrostlineGroupResult<FrostlinePause>;
  resume(options?: Record<string, never>): FrostlineGroupResult<FrostlinePause>;
  home(options?: GroupDeviceHomeOptions): FrostlineGroupResult<FrostlineScene>;
  foreground(options?: Record<string, never>): FrostlineGroupResult<FrostlineScene>;
}

type FrostlineNamespace = "frame" | "net" | "state" | "device" | "test" | "artifacts";
interface FrostlineSearchOptions { query?: string; namespace?: FrostlineNamespace; limit?: number; offset?: number }
interface FrostlineSearchItem { path: string; description: string; signature: string; group?: "advanced"; types?: string }
interface FrostlineSearchPage { items: FrostlineSearchItem[]; remaining: number; next: number | null }
declare function search(query?: string | FrostlineSearchOptions): FrostlineSearchPage;

interface FrostlineSelection<T> extends ReadonlyArray<T> { readonly items: T[]; readonly total: number; readonly omitted: number; readonly complete: boolean }
interface FrostlineDeltaRow { role: string; label: string; id?: string; selected?: boolean; checked?: boolean; heading?: boolean; disabled?: boolean; value?: string; placeholder?: string; keyboard?: boolean }
interface FrostlineMatch { role: string; label: string; c: number[]; id: string | null; selected: boolean; checked: boolean | null; heading: boolean; disabled: boolean; value: string | null; placeholder: string | null; keyboard: boolean }
interface FrostlineAlertAction { label: string; c: number[]; ref(): string }
interface FrostlineAlert { kind: "dialog" | "system"; title: string; error: boolean; text: FrostlineSelection<string>; actions: FrostlineSelection<FrostlineAlertAction>; action(label: string): FrostlineAlertAction }
interface FrostlineAlertEvent { event: "alert"; call: string; alert: FrostlineAlert; tap(label: string): FrostlineAction }
interface FrostlineScreenEvent { event: "screen"; call: string }
type FrostlineLogEvent = { event: "log"; call: string } & ({ source: "js"; line: FrostlineJsLog } | { source: "native" | "app-stdout"; line: string });
interface FrostlineCrashEvent { event: "crash"; call: string; app_alive: false; code?: string; message?: string }
type FrostlineEvent = FrostlineAlertEvent | FrostlineScreenEvent | FrostlineLogEvent | FrostlineCrashEvent;
interface FrostlineSubscription { readonly event: EventName; readonly fired: number; off(): void }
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
interface FrostlineEachResult<R> { ok: boolean; failed: string[]; devices: ({ device: string; calls: number; stdout?: string } & ({ ok: true; value: R; ms?: number } | { ok: false; error: string; message: string; next?: string }))[]; call_ms: number }
interface FrostlineHelpers {
  /** Reads the screen's accessibility tree once: find, all, visible_text, alerts and diff then work on that copy without another device call. */
  snapshot(): FrostlineSnapshot;
  /** Returns the first truthy match, or null at the swipe limit or on an unchanged screen. Directions refer to the content to reveal. */
  scroll_until<T>(predicate: (snapshot: FrostlineSnapshot) => T, options?: { dir?: "down" | "up" | "left" | "right"; max_swipes?: number; settle_ms?: number }): NonNullable<T> | null;
  /** Dismisses at most max alerts by exact, verified action labels. */
  dismiss_alerts(allow?: readonly string[], max?: number): string[];
  /** Optionally check recent JS and native logs, or new entries when the script already read that source. issues says what was wrong. incomplete says why the check could not be conclusive (a truncated tree, skipped accessibility nodes, truncated logs). It stays within timeout app seconds (default 20): each log read is skipped, and reported, once the budget is spent. */
  assert_clean(options?: { check_logs?: boolean; timeout?: number }): { ok: boolean; issues: string[]; incomplete: string[]; elapsed_ms: number };
  /** Runs fn on each device at once, each in a run of its own where d is that device. fn is sent as its source text: it sees (d, args) and the globals, never this script's variables. args and each returned value are JSON (64 KiB each). Never throws for one device: its row says why. */
  each<A, R>(devices: readonly (FrostlineDevice | string)[] | { readonly members: readonly FrostlineDevice[] }, fn: (d: FrostlineDevice, args: A) => R | Promise<R>, options?: { args?: A; timeout?: number }): FrostlineEachResult<R>;
}
declare const fl: FrostlineHelpers;
declare const console: { log(...values: unknown[]): void; info(...values: unknown[]): void; warn(...values: unknown[]): void; error(...values: unknown[]): void; debug(...values: unknown[]): void };
declare function print(...values: unknown[]): void;
declare function setTimeout(...values: unknown[]): never;
declare function setInterval(...values: unknown[]): never;
