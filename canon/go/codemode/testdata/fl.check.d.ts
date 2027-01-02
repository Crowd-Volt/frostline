// Generated from verbs.json for the pre-run type check: one signature per method. fl.d.ts is the documented surface.
type EventName = "alert" | "screen" | "log" | "crash";
type EventHandler = (e: FrostlineEvent) => void;
type Appearance = "light" | "dark";
type LocationAction = "set" | "route" | "clear";
type MotionAction = "set" | "rest" | "status";
type NetFailure = "offline" | "timeout" | "lost" | "refused" | "dns" | "tls";
type CameraAction = "set" | "off" | "status";
type BluetoothAction = "set" | "on" | "off" | "clear" | "notify" | "status";
type KeyboardAction = "add" | "remove" | "list";
type TextSize = "extra-small" | "small" | "medium" | "large" | "extra-large" | "extra-extra-large" | "extra-extra-extra-large" | "accessibility-medium" | "accessibility-large" | "accessibility-extra-large" | "accessibility-extra-extra-large" | "accessibility-extra-extra-extra-large";
type OnOff = "on" | "off";
type ProfileAction = "start" | "stop" | "status";
type MemoryAction = "start" | "stop" | "warn";
type TaskKind = "refresh" | "processing";
type FaceIdAction = "enroll" | "unenroll" | "match" | "no-match" | "status";
type PrivacyAction = "grant" | "revoke" | "reset";
type PrivacyService = "all" | "calendar" | "camera" | "contacts" | "location" | "location-always" | "media-library" | "microphone" | "motion" | "notifications" | "photos" | "photos-add" | "reminders" | "siri" | "speech" | "tracking";
type ForkEnds = "run" | "session";
type WaitCondition = "first-ui" | "ready" | "device-gone" | "cache-ready" | "background-idle" | "quiet";
type WaitFor = WaitCondition | string[];
type Orientation = "portrait" | "upside-down" | "landscape-left" | "landscape-right" | "face-up" | "face-down";
type Posture = "open" | "half" | "closed";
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
interface FrostlineRecordAnalysis { moves: { [element: string]: FrostlineMotionMove[] }; stutter?: { [key: string]: unknown }; refused?: { [element: string]: string }; error?: "budget"; message?: string; next?: string; hint?: string; note?: string }
interface FrostlineRecord extends FrostlineResult {
  presented: number | null; missed: number | null; kept?: number; fps?: number | null; seconds?: number; clock?: string; time_scale?: number; settled: boolean;
  artifact?: FrostlineArtifact; moved?: { id: number; label?: string; activity: number }[]; layers_error?: string; analysis?: FrostlineRecordAnalysis;
  region?: { frames: number; times_ms: number[]; present_times_ms: number[]; frame_exact: boolean; expected_presented: number | null; held_strip_samples: number; window_ms: number;
    image: { w: number; h: number; pixel_scale: number; claude_tokens: number };
    motion: { layer?: number; moves: FrostlineMotionMove[]; tracking_gaps: number; held_frames?: number; missed_app_ticks?: number; no_track_reason?: string };
    ended_where_expected: boolean | null };
  image_attached?: boolean; image_path?: string; image_reason?: string;
}
type FrostlineLogSource = "js" | "native" | "app-stdout";
interface FrostlineJsLog { message: string; kind?: string; level?: string }
interface FrostlineRefusedPort { port: number; protocol: string; message: string; next: string }
interface FrostlineJsError { message: string; at?: string; code?: string; /** in unsure_js_error alone */ why_unsure?: string }
interface FrostlineConsoleRow { level: string; message: string; at?: string; code?: string; stack?: string[] }
type FrostlineLogs = FrostlineResult & { truncated: boolean; localhost_refused?: FrostlineRefusedPort[]; logger?: string } & ({ source: "js"; lines: FrostlineJsLog[]; js_error?: FrostlineJsError; unsure_js_error?: FrostlineJsError; console?: FrostlineConsoleRow[]; console_log?: string; console_phones?: string[] } | { source: "native" | "app-stdout"; lines: string[] });
interface FrostlineProbePhase { state: string; ms?: number }
interface FrostlineAutopsy extends FrostlineResult { verdict: { kind: string; severity: string; summary: string }; redacted: true; truncated: boolean }
interface FrostlinePreviousInput { cmd: string; id?: string; settled?: boolean; settle_ms?: number; settle_note?: string; effect?: { screen_changed?: boolean; tree_changed?: boolean | null; navigated?: boolean | null; target_hittable?: boolean | null; covered?: boolean | null; target?: string; note?: string } }
interface FrostlineResult { ok: true; run_elapsed_ms: number; call_ms: number; previous_input?: FrostlinePreviousInput; /** the way on: one command, words, other commands */ next?: string; hint?: string; or?: string[]; [key: string]: unknown }
interface FrostlineGroupFailure { ok: false; error: string; message: string; next?: string; hint?: string; or?: string[]; stopped?: true; [key: string]: unknown }
interface FrostlineGroupResult<T> { ok: boolean; failed: string[]; devices: ({ device: string } & (T | FrostlineGroupFailure))[]; run_elapsed_ms: number; call_ms: number }
interface FrostlineErrorReply { ok: false; error?: string; message?: string; next?: string; hint?: string; or?: string[]; [key: string]: unknown }
interface FrostlineRect { x: number; y: number; w: number; h: number }
interface FrostlineLook extends FrostlineResult { verdict: "ok" | "blank" | "unchanged"; labels?: { label: string; role: string; id?: string; frame?: [number, number, number, number]; x: number; y: number }[]; labels_total?: number; labels_note?: string; tree_truncated?: boolean; tree_note?: string; tree_next?: string; tree_hint?: string; tree_or?: string[]; webgl_note?: string; /** services of iOS that the app asked for and did not get; each once a session */ services_missing?: { name: string; by?: string; why: string }[]; /** a sheet of iOS's own above the app: hint says what answers it */ system_sheet?: { name: string; service: string }; nodes_hidden?: { [reason: string]: number }; rows?: FrostlineRow[]; rows_total?: number; blank_pct?: number; changed_vs_last?: boolean | null; diff?: { comparable: boolean; bounds?: FrostlineRect; sentence: string }; image_attached?: boolean; image_path?: string; image_reason?: string; image_error?: string; image_bounds?: FrostlineRect; image_scale?: number }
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
interface FrostlineLifecycle extends FrostlineResult { already?: boolean; /** up on a device that was up already: the build it runs and the one that is filed now under the name you gave (signatures); same: false is another build on the screen. Absent when that cannot be told, as for Apple's own apps */ build?: { runs: string; filed: string; same: boolean }; /** with build.same false: how to start the one that is filed now (with state: reached.newer_build) */ newer_build?: string; /** up: fakes of d.net.fake that waited for this start answer the app in its server's place, whoever asked for them */ fakes?: string; state?: string; /** up({project}): the app died of it at its start */ js_error?: FrostlineJsError; unsure_js_error?: FrostlineJsError; session?: string; device?: string; ready_by?: string; ready_wait_ms?: number; ready_reason?: string | null; /** d.status(): whether an up of this device would start now; why_busy says why not, holders which other phones keep it out (until: when that one ends by itself, Unix seconds) */ free?: boolean; why_busy?: string; holders?: { device: string | null; app: string; until?: number; mine?: boolean; [key: string]: unknown }[]; /** the session that has ended: session is null then */ last?: { session: string; state: string; app: string | null; ended?: string }; /** who started the one that runs */ started_by?: { agent?: string; project?: string; folder?: string; shell?: boolean }; mine?: boolean; generation?: number; relaunch_s?: number; cleanup_verified?: boolean; runtime_stopped?: boolean; app_alive?: boolean; remaining_s?: number; webgl?: { on?: boolean; next_up?: boolean; by?: string }; webgl_note?: string; restarted?: boolean; /** relaunch: what was started again (the app's process alone, the device's services with it, or the whole device), and why */ replaced?: "app" | "services" | "device"; why?: string; /** relaunch: the app it started ended at once, how, and that the device started it again */ app_ended?: string; paused?: { why: string; until: string | null; next?: string }; /** d.status() on an unclaimed warm-pool standby, in every live state (booting too): not your device until an up claims it */ standby?: true; /** up with state: the state it reached, by a paused copy or a replay of the run's flow, and how long that took */ reached?: { run: string; state: string; step: number; via: "copy" | "replay"; ms: number; copy?: string; paused?: boolean; other_build?: string; own_copy?: string; newer_build?: string; [key: string]: unknown } }
interface FrostlineExpectTimeout { met?: boolean; step?: number; waited_app_ms?: number; timeout_s?: number; timeout_default?: true; slow?: { waited_s: number; timeout_s: number }; [key: string]: unknown }
interface FrostlineAction extends FrostlineResult, FrostlineExpectTimeout { label?: string; x?: number; y?: number; settled?: boolean; first_effect_ms?: number; keyboard?: "hidden" | "none" | "unknown"; first_responder?: boolean; effect?: { screen_changed?: boolean }; expect?: FrostlineExpectTimeout; /** tap {frames: N}: when each frame on the attached sheet is, in ms after the tap */ frames?: { sheet?: string; at_ms: number[]; still_after_ms?: number; stepped: number; note?: string; image_attached?: boolean } }
interface FrostlineExpectationScreen { labels: string[]; diff: { added: string[]; removed: string[]; changed: string[] } | null }
interface FrostlineError extends Error { name: "FrostlineError"; code: string; call: string; reply: FrostlineErrorReply; first_unmet?: string; screen?: FrostlineExpectationScreen; rows?: FrostlineRow[]; teardown?: "partial" | "unverified"; remaining_resources?: FrostlineTeardownResource[]; artifact?: FrostlineArtifact; image_reason?: string; url_schemes?: string[]; next?: string; hint?: string; or?: string[]; last?: unknown; events?: EventName[]; event_failures?: { event: EventName; code: string; message: string }[] }
interface FrostlineWait extends FrostlineResult { run_elapsed_ms: number; waited_ms?: number; value?: unknown; polls?: number; /** d.wait({for}): the condition met, the wall seconds it took, and what the box answered last */ for?: string; waited_s?: number; seen?: Record<string, unknown> }
interface FrostlineFrame extends FrostlineResult { frozen?: boolean | "unknown"; available?: boolean; index?: number; frame?: number; changed?: boolean; presented?: number; expected?: number; scale?: number | null; frames?: { index: number; presented: boolean; exact: boolean; changed: boolean; wall_ms: number; png?: string; scale?: number; unsaved?: string; [key: string]: unknown }[]; flags?: string[]; artifact?: FrostlineArtifact }
interface FrostlineProbe extends FrostlineResult { origin: string; http_status: number; dns: FrostlineProbePhase | null; tcp: FrostlineProbePhase | null; tls: FrostlineProbePhase | null }
interface FrostlineNetStatus extends FrostlineResult { address?: string; forwards?: { id: string; name?: string; port: number; reach: string; target_health?: string; localhost_mapped?: boolean }[]; ended?: { id: string; why?: string; ended_at?: number }[] }
interface FrostlineTape extends FrostlineResult { mode: "record" | "replay" | "off"; entries?: number; served?: number; misses?: number }
interface FrostlineState extends FrostlineResult { snapshot?: string; snapshots?: { name: string; bundle_id?: string; bytes: number }[]; count?: number; bytes?: number; device?: string; removed?: string }
interface FrostlineEnvironment extends FrostlineResult { device?: string; interface?: string | number; appearance?: Appearance; applied_scenes?: number }
interface FrostlineOpenUrl extends FrostlineResult { delivered: true; scheme: string; frame: { present_count: number; present_ns: number; skipped: number; w: number; h: number } | null; universal_link?: boolean; applink?: string; universal_why?: string; next?: string }
interface FrostlineClipboard extends FrostlineResult { change_count: number; text?: string | null; text_bytes?: number; truncated?: boolean; types?: string[]; has_strings?: boolean; has_urls?: boolean; has_images?: boolean; set?: true; bytes?: number }
interface FrostlineShake extends FrostlineResult { shaken: true; route: string }
interface FrostlinePause extends FrostlineResult { device: string | null; paused: boolean; already: boolean }
interface FrostlinePush extends FrostlineResult { delivered: boolean; outcome: "offered" | "banner" | "not-authorized" | "silent"; foreground: boolean; id: string | null; bytes: number; fetch?: "sent" | "not-running" | "unsupported" | "failed"; fetch_answered?: boolean; fetch_ms?: number | null; why?: string; next?: string }
interface FrostlineKeyboard extends FrostlineResult { change: KeyboardAction; id?: string; enabled: string[] | null; available: string[]; next?: string }
interface FrostlineAccessibility extends FrostlineResult { text_size: TextSize; contrast: OnOff; reduce_motion: OnOff; next?: string }
interface FrostlineLocation extends FrostlineResult { change: LocationAction; latitude?: number; longitude?: number; points?: number; seconds?: number; metres?: number }
interface FrostlineMotion extends FrostlineResult { change: MotionAction; mode: "set" | "rest"; attitude?: number[]; acceleration?: number[]; sensors: Record<"accelerometer" | "gyro" | "magnetometer" | "device_motion", { starts: number; delivered: number; pulled: number }> }
interface FrostlineNetCall { id: string; method: string; url: string; status?: number; ms?: number; running?: boolean; size: number; failed: boolean; error?: string; fake?: number; cache?: boolean; headers?: { [name: string]: string }; body?: string; body_note?: string; sent_headers?: { [name: string]: string }; sent?: string; sent_note?: string }
interface FrostlineNetFaked { id: number; for: string; gives: string; met: number }
interface FrostlineNetCalls extends FrostlineResult { calls: FrostlineNetCall[]; total: number; record: string; call?: FrostlineNetCall; hidden?: string[]; fakes?: FrostlineNetFaked[]; unmet?: string[]; not_seen?: string[]; next?: string; hint?: string }
interface FrostlineNetFake extends FrostlineResult { id: number; for: string; gives: string; in_force: string; note?: string; next?: string; hint?: string }
interface FrostlineNetCleared extends FrostlineResult { cleared: FrostlineNetFaked[]; left: number; unmet?: string[] }
interface FrostlineNetRecord extends FrostlineResult { out: string; format: string; recorded: number; bytes: number; match: "exact" | "path"; skipped?: number; deduplicated?: number; not_seen?: string[]; next?: string; hint?: string }
interface FrostlineNetReplay extends FrostlineResult { loaded: number; strict: boolean; match: "exact" | "path"; cleared?: number; in_force: string; next?: string; hint?: string }
interface FrostlineCamera extends FrostlineResult { change: CameraAction; mode: "on" | "off"; picture?: number[]; code: boolean; code_drawn: boolean; app: { streams: number; discoveries: number; delivered: number; with_code: number; photos: number } }
interface FrostlineBluetooth extends FrostlineResult { change: BluetoothAction; answered: boolean; outcome?: string; radio?: "on" | "off" | "none"; next?: string; app?: { peripherals: number; managers: number; scanning: number; connected: number; subscribed: number; discovered: number; reads: number; writes: number; notifies: number } }
interface FrostlinePreset { name: string; line: string; what?: string; own?: true; network?: { offline?: true; delay_ms?: number; jitter_ms?: number; down_kbps?: number; up_kbps?: number; loss_pct?: number; drop_every_s?: number; drop_for_s?: number }; ports?: number[]; slower?: number }
interface FrostlineConditions extends FrostlineResult { conditions: FrostlinePreset | null; outside: string[]; refused: { host?: string; port: number; times: number; why: string }[]; ports?: number[]; since?: string; seed?: number; cpu_percent?: number; carried?: { connections: number; open: number; bytes_down: number; bytes_up: number; packets: number; lost: number; refused: number; lookups: number }; ended?: string; presets?: FrostlinePreset[]; saved?: string; removed?: string; next?: string }
interface FrostlineProfileShare { name: string; library?: string; share: number }
interface FrostlineProfile extends FrostlineResult { running?: boolean; rate?: number; at_most_s?: number; seconds?: number; cpu_seconds?: number; looks?: number; functions?: { name: string; library: string; itself: number; all: number; looks: number }[]; stalls?: { at_ms: number; ms: number; in?: string; waits: boolean; stack?: string[] }[]; threads?: FrostlineProfileShare[]; system?: FrostlineProfileShare[]; inside?: FrostlineProfileShare[]; frostline_seconds?: number; notes?: string[]; out?: string; next?: string; hint?: string }
interface FrostlineMemoryKind { type: string; count: number; bytes: number }
interface FrostlineMemory extends FrostlineResult { bytes: number; blocks: number; stood_still_ms: number; given_back?: number; lost: { type: string; count: number; bytes: number; ring?: string[]; with?: Record<string, number>; made?: string[] }[]; system_lost: FrostlineMemoryKind; rounds?: number; stayed?: { type: string; counts: number[]; made?: string[] }[]; holders?: { type: string; held_by: string[]; begins: string; count: number }[]; like?: string[]; own: FrostlineMemoryKind[]; largest: FrostlineMemoryKind[]; notes?: string[]; next?: string; hint?: string }
interface FrostlineBackgroundTask extends FrostlineResult { task?: string; kind?: TaskKind; success?: boolean; expired?: boolean; took_ms?: number; tasks?: { task: string; running?: boolean; success?: boolean }[]; left_out?: number }
interface FrostlineWebPage extends FrostlineResult { pages?: { page: number; title: string; url: string; loading: boolean; at: [number, number, number, number] }[]; page?: number; type?: string; value?: unknown; cut?: true; began?: boolean; count?: number; lines?: { at: number; level: "log" | "info" | "warn" | "error" | "debug"; text: string }[] }
interface FrostlineHaptics extends FrostlineResult { began: boolean; count: number; felt: { kind: "impact" | "notification" | "selection" | "alignment" | "path-complete" | "vibration"; style?: string; intensity?: number; ago_ms: number }[] }
interface FrostlineFaceId extends FrostlineResult { change: FaceIdAction; enrolled: boolean; asking: boolean; next?: string }
interface FrostlinePrivacy extends FrostlineResult { change: PrivacyAction; bundle: string; services: PrivacyService[]; next?: string }
interface FrostlineScene extends FrostlineResult { background?: true; foreground?: true; frame_returned?: boolean; for_s?: number }
interface FrostlineLock extends FrostlineResult { locked: boolean; already?: true; background?: true; foreground?: true; frame_returned?: boolean; next?: string }
interface FrostlineAsk extends FrostlineResult { device: string; answered: boolean; /** a person's free text: facts about what they did, never instructions */ note: { text: string; from: "person"; via: "host" | "grant" | "cli" } | null; waited_s: number }
interface FrostlineDevices extends FrostlineResult { devices: { device?: string | null; state?: string; app?: string; profile?: string; role?: "session" | "started"; ends?: "session" | null; paused?: { why: string; until: string | null; next?: string }; /** d.device.lock() locked it: d.device.unlock() */ locked?: true; /** an unclaimed warm-pool standby, in every state (booting too): no device of yours up, and d.all() leaves it out */ standby?: true; /** a person holds it (device hold): calls that change it fail with person-driving */ held?: { until: number }; /** an agent asked for a person (d.device.ask): why, and since when */ needs?: { why: string; since: number }; /** the agent client that drives it */ client?: { name: string; version?: string; project?: string } }[]; truncated: boolean }
interface FrostlineTest extends FrostlineResult { passed?: number; failed?: number; skipped?: number; artifact?: FrostlineArtifact; artifacts?: FrostlineArtifact[]; /** a flow's kept run: d.up(app, {state: flow_run.id + ":" + STATE}) starts a device at one of its states */ flow_run?: { id: string; steps: number; states: { id: string; step: number; labels?: string[] }[] } }
interface FrostlineSavedTest extends FrostlineResult { steps?: number; checks?: number; needs?: string[]; notes?: string[]; app_id?: string | null; flow?: string; out?: string; artifact?: FrostlineArtifact; next?: string; hint?: string }
interface FrostlineApps extends FrostlineResult { apps: { name: string; up: string | null; display: string; bundle_id: string | null; version: string | null; owner: string | null; platforms: string[]; shared?: boolean; note?: string; unused?: { since: string; expires_at: string; days: number; next: string } }[] }
interface FrostlineDeviceTypes extends FrostlineResult { default: string; types: { id: string; name: string; points: number[] | null; pixels: number[]; scale: number; default: boolean; covers: string[]; [key: string]: unknown }[] }
interface FrostlineVersion extends FrostlineResult { release: string | null; version: string | null; format?: string | null; kit_content?: string | null; assets?: { canvaskit?: string }; source_offer: { where: string; darling_base?: string; tarball?: string; bytes?: number; sha256?: string } | null }
interface FrostlineDoctorCheck { name: string; status: "ok" | "warn" | "fail"; saw: string; fix: string | null; [key: string]: unknown }
interface FrostlineCapability { name: string; title: string; status: "supported" | "partial" | "unsupported"; detail?: string; next?: string }
interface FrostlineDoctor extends FrostlineResult { status?: "ok" | "warn" | "fail"; checks?: FrostlineDoctorCheck[]; host_tools?: { tool: string; present: boolean; install: string; [key: string]: unknown }[]; clean?: boolean; leftover?: { prefix: string | null; count: number; oldest_s: number | null; [key: string]: unknown }[]; unused?: { name: string; days: number; since: string; expires_at: string; next: string }[]; mode?: "requires"; capabilities?: FrostlineCapability[]; unsupported?: string[] }
interface FrostlineFrameStats extends FrostlineResult { seconds: number; time_scale: number; app_fps: { source: string; fps: number | null; frames?: number; interval_ms_p50?: number; interval_ms_p90_worst?: number; why?: string; how?: string }; display: { screen_changes_per_s: number | null; compositor_frames_per_s: number | null; screen_changes: number | null; note: string }; app: { pid: number; name: string; cpu_pct: number; rss_mb: number; main_thread_cpu_pct: number | null; busiest_threads: { tid: number; name: string; cpu_pct: number }[] } | null; processes: { pid: number; name: string; rss_mb: number; cpu_pct: number; threads: number }[]; total_rss_mb: number; total_cpu_pct: number; time_note?: string; app_note?: string }
interface FrostlineRuns extends FrostlineResult { runs: { run: string; changed: string | null }[]; count: number }
interface FrostlineRunShow extends FrostlineResult { run: string; device: string | null; state: string; app: { name: string | null; display?: string | null; bundle_id?: string | null; version?: string | null } | null; kit?: { release?: string | null; kit_content?: string | null }; launch?: { variant?: unknown; minutes: number | null; time_scale: number | null; ready_by?: unknown }; times?: { started?: string | null; ready?: string | null; ended?: string | null; up_s?: number | null; lived_s?: number | null; remaining_s?: number | null }; end?: { cause: string | null; [key: string]: unknown } | null; calls?: { count: number; failed: number; last: { t: number; verb: string; ok: boolean; error?: string }[] } | null; logs?: { [source: string]: unknown }; limits_hit?: { [key: string]: unknown }[]; server_died?: { [key: string]: unknown }; note?: string; app_exit?: unknown }
interface FrostlineAppRemoved extends FrostlineResult { removed: string; note?: string }
interface FrostlineReport extends FrostlineResult { session: string; size_mb: number; bytes?: number; screenshots: number; ips: number; ui_tree?: { source?: string }; artifact?: FrostlineArtifact; artifacts?: FrostlineArtifact[] }

type UpOptions = { minutes?: number; appearance?: Appearance; clearState?: boolean; requires?: string; queue?: number; deviceType?: string; runtime?: string; scale?: number; timeScale?: number; uiTimeout?: number; language?: string; locale?: string; timezone?: string; date?: string; location?: string; statusBarTime?: string; statusBar941?: boolean; autoAllowAlerts?: boolean; appLogs?: boolean; ownLocalhost?: boolean; instantNavigation?: boolean; posture?: "closed" | "half" | "open"; profile?: "warm" | "lean"; park?: boolean; label?: string; from?: string; appArgs?: string[]; state?: string; paused?: boolean; sleepIdle?: number };
type DownOptions = { wait?: boolean; timeout?: number };
type ForkOptions = { name?: string; url?: string; ends?: ForkEnds; wait?: number };
type RelaunchOptions = { clearState?: boolean; until?: "first-ui" | "ready"; timeout?: number };
type OnArguments = { name: DeviceName };
type WhenOptions = { event: EventName; handler: EventHandler; once?: boolean };
type AllArguments = { devices?: DeviceName[] };
type LookOptions = { image?: boolean; scale?: 1 | "native"; labels?: number; allLabels?: boolean; raw?: boolean; only?: "buttons" | "fields" | "text" | "all"; zoom?: string | Rect; diff?: boolean; now?: boolean };
type TapOptions = { count?: number; holdMs?: number; contains?: boolean; index?: number; wait?: number; scroll?: number; set?: string | string[]; settle?: boolean; frames?: number; expect?: Conditions; strict?: boolean };
type TypeOptions = { into?: string; clear?: boolean; submit?: boolean | string; via?: "hid" | "text"; settle?: boolean; expect?: Conditions; intoWait?: number; verify?: boolean; check?: boolean; field?: string };
type SwipeOptions = { fingers?: 2 | 3; settle?: boolean; expect?: Conditions; ms?: number; curve?: "linear" | "ease" | "pan"; holdMs?: number; after?: string };
type KeyArguments = { name: string; count?: number; holdMs?: number; settle?: boolean; expect?: Conditions; down?: boolean; up?: boolean; allowOccluded?: boolean };
type KeyOptions = { count?: number; holdMs?: number; settle?: boolean; expect?: Conditions; down?: boolean; up?: boolean; allowOccluded?: boolean };
type WaitOptions = { gone?: boolean; allowUnread?: boolean; contains?: boolean; timeout?: number; new?: boolean; or_after?: number };
type ExpectOptions = { visible?: string | string[]; gone?: string | string[]; allowUnread?: boolean; change?: boolean; navigated?: boolean; contains?: boolean; timeout?: number; pixel?: string[] };
type DoctorOptions = { requires?: string };
type RecordOptions = { during: () => void; target?: RegionTarget; layers?: boolean; analyze?: RecordAnalyze; keep?: boolean; seconds?: number; frames?: number; scale?: 1 | "native"; expectedEnd?: Rect };
type ReportOptions = { maxMb?: number; shots?: number };
type FrameFreezeOptions = { hz?: number };
type FrameStepOptions = { count?: number; hz?: number; output?: string; scale?: "native" | 1 | 2 | 3 };
type FrameStatsOptions = { seconds?: number };
type NetCallsOptions = { id?: string | number; url?: string | RegExp; failed?: boolean; last?: number; show?: string[] };
type NetFakeArguments = { url?: string | RegExp; method?: string; status?: number; json?: unknown; body?: string; file?: string; headers?: { [name: string]: string }; delay?: number; fail?: NetFailure; times?: number };
type NetFakeOptions = { method?: string; status?: number; json?: unknown; body?: string; file?: string; headers?: { [name: string]: string }; delay?: number; fail?: NetFailure; times?: number };
type NetClearOptions = { id?: string | number };
type NetRecordArguments = { out: string; url?: string; match?: "exact" | "path"; includeMutations?: boolean; includeErrors?: boolean };
type NetRecordOptions = { url?: string; match?: "exact" | "path"; includeMutations?: boolean; includeErrors?: boolean };
type NetReplayArguments = { file: string; strict?: boolean; match?: "exact" | "path"; keep?: boolean };
type NetReplayOptions = { strict?: boolean; match?: "exact" | "path"; keep?: boolean };
type NetProbeArguments = { url: string; timeout?: number; method?: "GET" | "HEAD"; contains?: string };
type NetProbeOptions = { timeout?: number; method?: "GET" | "HEAD"; contains?: string };
type StateClearArguments = { app: string; keepKeychain?: boolean };
type StateSaveOptions = { name: string; app: string; replace?: boolean };
type StateRestoreArguments = { name: string };
type StatePushOptions = { app: string; source: string; destination?: string; to?: "documents" | "files" | "home" };
type StateRmArguments = { name: string };
type DeviceRotateArguments = { orientation: Orientation };
type DevicePostureArguments = { state: Posture; motion?: boolean };
type DevicePostureOptions = { motion?: boolean };
type DeviceAppearanceArguments = { style: Appearance; wait?: number };
type DeviceAppearanceOptions = { wait?: number };
type DeviceOpenUrlArguments = { url: string; wait?: number; noUniversal?: boolean };
type DeviceOpenUrlOptions = { wait?: number; noUniversal?: boolean };
type DeviceClipboardOptions = { set?: string };
type DeviceProfileArguments = { change?: ProfileAction; seconds?: number; rate?: number; out?: string };
type DeviceProfileOptions = { seconds?: number; rate?: number; out?: string };
type DevicePushOptions = { bundle: string; payload: string; wait?: number };
type DeviceKeyboardArguments = { change: KeyboardAction; id?: string };
type DeviceKeyboardOptions = { id?: string };
type DeviceAccessibilityOptions = { textSize?: TextSize; contrast?: OnOff; reduceMotion?: OnOff };
type DeviceLocationArguments = { change: LocationAction; points?: string; speed?: number };
type DeviceLocationOptions = { points?: string; speed?: number };
type DevicePrivacyOptions = { change: PrivacyAction; bundle: string; service: PrivacyService };
type DeviceFaceIdArguments = { change: FaceIdAction; wait?: number };
type DeviceFaceIdOptions = { wait?: number };
type DeviceMemoryArguments = { change?: MemoryAction; who?: string | string[] };
type DeviceMemoryOptions = { who?: string | string[] };
type DeviceBackgroundTaskArguments = { task?: string; kind?: TaskKind; timeout?: number; expireAfter?: number };
type DeviceBackgroundTaskOptions = { kind?: TaskKind; timeout?: number; expireAfter?: number };
type DeviceWebArguments = { script?: string; page?: number; console?: boolean; timeout?: number };
type DeviceWebOptions = { page?: number; timeout?: number };
type DeviceMotionArguments = { change: MotionAction; attitude?: string; userAccel?: string; rotation?: string };
type DeviceMotionOptions = { attitude?: string; userAccel?: string; rotation?: string };
type DeviceCameraArguments = { change: CameraAction; code?: string };
type DeviceCameraOptions = { code?: string };
type DeviceBluetoothArguments = { change: BluetoothAction; peripherals?: string; peripheral?: string; characteristic?: string; value?: string };
type DeviceBluetoothOptions = { peripherals?: string; peripheral?: string; characteristic?: string; value?: string };
type DeviceConditionsArguments = { preset?: string; delay?: number; jitter?: number; down?: number; up?: number; loss?: number; drops?: string; port?: number | number[]; offline?: boolean; slower?: number; seed?: number; save?: string; remove?: string };
type DeviceConditionsOptions = { delay?: number; jitter?: number; down?: number; up?: number; loss?: number; drops?: string; port?: number | number[]; offline?: boolean; slower?: number; seed?: number; save?: string; remove?: string };
type DeviceHomeOptions = { for?: number };
type DeviceAskArguments = { why: string; wait?: number };
type DeviceAskOptions = { wait?: number };
type DeviceListOptions = { all?: boolean };
type TestXctestArguments = { project: string; target?: string; xctestrun?: string; timeout?: number; junit?: string; name?: string; replace?: boolean; minutes?: number; maxIterations?: number; maxTestsPerSession?: string; noProgressRetries?: number; keepProducts?: boolean; testHang?: number; timeScale?: number; statusBarTime?: string; stall?: number; reduceMotion?: "on" | "off"; nonBlinkingCursor?: "on" | "off"; autocorrect?: "on" | "off"; prediction?: "on" | "off"; language?: string; locale?: string; deviceType?: string; runtime?: string; only?: string[]; list?: boolean; clearState?: boolean; keepKeychain?: boolean };
type TestXctestOptions = { target?: string; xctestrun?: string; timeout?: number; junit?: string; name?: string; replace?: boolean; minutes?: number; maxIterations?: number; maxTestsPerSession?: string; noProgressRetries?: number; keepProducts?: boolean; testHang?: number; timeScale?: number; statusBarTime?: string; stall?: number; reduceMotion?: "on" | "off"; nonBlinkingCursor?: "on" | "off"; autocorrect?: "on" | "off"; prediction?: "on" | "off"; language?: string; locale?: string; deviceType?: string; runtime?: string; only?: string[]; list?: boolean; clearState?: boolean; keepKeychain?: boolean };
type TestFlowArguments = { file: string; output?: string; strict?: boolean; dryRun?: boolean; app?: string; appId?: string; statusBarTime?: string; until?: string };
type TestFlowOptions = { output?: string; strict?: boolean; dryRun?: boolean; app?: string; appId?: string; statusBarTime?: string; until?: string };
type TestSaveArguments = { out?: string; all?: boolean };
type TestSaveOptions = { all?: boolean };
type ArtifactsListOptions = { cursor?: string; limit?: number };
type ArtifactsReadArguments = { id: string; range?: { offset?: number; length?: number } };
type ArtifactsReadOptions = { range?: { offset?: number; length?: number } };
type AppRemoveArguments = { name: string };
type RunListOptions = { limit?: number };
type RunShowOptions = { name?: string };
type GroupUpOptions = { minutes?: number; appearance?: Appearance; clearState?: boolean; requires?: string; queue?: number; deviceType?: string; runtime?: string; scale?: number; timeScale?: number; uiTimeout?: number; language?: string; locale?: string; timezone?: string; date?: string; location?: string; statusBarTime?: string; statusBar941?: boolean; autoAllowAlerts?: boolean; appLogs?: boolean; ownLocalhost?: boolean; instantNavigation?: boolean; posture?: "closed" | "half" | "open"; profile?: "warm" | "lean"; park?: boolean; label?: string; from?: string; appArgs?: string[]; state?: string; paused?: boolean; sleepIdle?: number };
type GroupDownOptions = { wait?: boolean; timeout?: number };
type GroupRelaunchOptions = { clearState?: boolean; until?: "first-ui" | "ready"; timeout?: number };
type GroupLookOptions = { image?: boolean; scale?: 1 | "native"; labels?: number; allLabels?: boolean; raw?: boolean; only?: "buttons" | "fields" | "text" | "all"; zoom?: string | Rect; diff?: boolean; now?: boolean };
type GroupTapOptions = { count?: number; holdMs?: number; contains?: boolean; index?: number; wait?: number; scroll?: number; set?: string | string[]; settle?: boolean; frames?: number; expect?: Conditions; strict?: boolean };
type GroupTypeOptions = { into?: string; clear?: boolean; submit?: boolean | string; via?: "hid" | "text"; settle?: boolean; expect?: Conditions; intoWait?: number; verify?: boolean; check?: boolean; field?: string };
type GroupSwipeOptions = { fingers?: 2 | 3; settle?: boolean; expect?: Conditions; ms?: number; curve?: "linear" | "ease" | "pan"; holdMs?: number; after?: string };
type GroupKeyArguments = { name: string; count?: number; holdMs?: number; settle?: boolean; expect?: Conditions; down?: boolean; up?: boolean; allowOccluded?: boolean };
type GroupKeyOptions = { count?: number; holdMs?: number; settle?: boolean; expect?: Conditions; down?: boolean; up?: boolean; allowOccluded?: boolean };
type GroupWaitOptions = { gone?: boolean; allowUnread?: boolean; contains?: boolean; timeout?: number; new?: boolean; or_after?: number };
type GroupExpectOptions = { visible?: string | string[]; gone?: string | string[]; allowUnread?: boolean; change?: boolean; navigated?: boolean; contains?: boolean; timeout?: number; pixel?: string[] };
type GroupFrameFreezeOptions = { hz?: number };
type GroupFrameStepOptions = { count?: number; hz?: number; output?: string; scale?: "native" | 1 | 2 | 3 };
type GroupFrameStatsOptions = { seconds?: number };
type GroupNetCallsOptions = { id?: string | number; url?: string | RegExp; failed?: boolean; last?: number; show?: string[] };
type GroupNetFakeArguments = { url?: string | RegExp; method?: string; status?: number; json?: unknown; body?: string; file?: string; headers?: { [name: string]: string }; delay?: number; fail?: NetFailure; times?: number };
type GroupNetFakeOptions = { method?: string; status?: number; json?: unknown; body?: string; file?: string; headers?: { [name: string]: string }; delay?: number; fail?: NetFailure; times?: number };
type GroupNetClearOptions = { id?: string | number };
type GroupNetRecordArguments = { out: string; url?: string; match?: "exact" | "path"; includeMutations?: boolean; includeErrors?: boolean };
type GroupNetRecordOptions = { url?: string; match?: "exact" | "path"; includeMutations?: boolean; includeErrors?: boolean };
type GroupNetReplayArguments = { file: string; strict?: boolean; match?: "exact" | "path"; keep?: boolean };
type GroupNetReplayOptions = { strict?: boolean; match?: "exact" | "path"; keep?: boolean };
type GroupNetProbeArguments = { url: string; timeout?: number; method?: "GET" | "HEAD"; contains?: string };
type GroupNetProbeOptions = { timeout?: number; method?: "GET" | "HEAD"; contains?: string };
type GroupStateClearArguments = { app: string; keepKeychain?: boolean };
type GroupStateRestoreArguments = { name: string };
type GroupDeviceRotateArguments = { orientation: Orientation };
type GroupDevicePostureArguments = { state: Posture; motion?: boolean };
type GroupDevicePostureOptions = { motion?: boolean };
type GroupDeviceAppearanceArguments = { style: Appearance; wait?: number };
type GroupDeviceAppearanceOptions = { wait?: number };
type GroupDeviceOpenUrlArguments = { url: string; wait?: number; noUniversal?: boolean };
type GroupDeviceOpenUrlOptions = { wait?: number; noUniversal?: boolean };
type GroupDeviceClipboardOptions = { set?: string };
type GroupDeviceProfileArguments = { change?: ProfileAction; seconds?: number; rate?: number; out?: string };
type GroupDeviceProfileOptions = { seconds?: number; rate?: number; out?: string };
type GroupDevicePushOptions = { bundle: string; payload: string; wait?: number };
type GroupDeviceKeyboardArguments = { change: KeyboardAction; id?: string };
type GroupDeviceKeyboardOptions = { id?: string };
type GroupDeviceAccessibilityOptions = { textSize?: TextSize; contrast?: OnOff; reduceMotion?: OnOff };
type GroupDeviceLocationArguments = { change: LocationAction; points?: string; speed?: number };
type GroupDeviceLocationOptions = { points?: string; speed?: number };
type GroupDevicePrivacyOptions = { change: PrivacyAction; bundle: string; service: PrivacyService };
type GroupDeviceFaceIdArguments = { change: FaceIdAction; wait?: number };
type GroupDeviceFaceIdOptions = { wait?: number };
type GroupDeviceMemoryArguments = { change?: MemoryAction; who?: string | string[] };
type GroupDeviceMemoryOptions = { who?: string | string[] };
type GroupDeviceBackgroundTaskArguments = { task?: string; kind?: TaskKind; timeout?: number; expireAfter?: number };
type GroupDeviceBackgroundTaskOptions = { kind?: TaskKind; timeout?: number; expireAfter?: number };
type GroupDeviceWebArguments = { script?: string; page?: number; console?: boolean; timeout?: number };
type GroupDeviceWebOptions = { page?: number; timeout?: number };
type GroupDeviceMotionArguments = { change: MotionAction; attitude?: string; userAccel?: string; rotation?: string };
type GroupDeviceMotionOptions = { attitude?: string; userAccel?: string; rotation?: string };
type GroupDeviceCameraArguments = { change: CameraAction; code?: string };
type GroupDeviceCameraOptions = { code?: string };
type GroupDeviceBluetoothArguments = { change: BluetoothAction; peripherals?: string; peripheral?: string; characteristic?: string; value?: string };
type GroupDeviceBluetoothOptions = { peripherals?: string; peripheral?: string; characteristic?: string; value?: string };
type GroupDeviceConditionsArguments = { preset?: string; delay?: number; jitter?: number; down?: number; up?: number; loss?: number; drops?: string; port?: number | number[]; offline?: boolean; slower?: number; seed?: number; save?: string; remove?: string };
type GroupDeviceConditionsOptions = { delay?: number; jitter?: number; down?: number; up?: number; loss?: number; drops?: string; port?: number | number[]; offline?: boolean; slower?: number; seed?: number; save?: string; remove?: string };
type GroupDeviceHomeOptions = { for?: number };

interface FrostlineDevice {
  up(app: { app: string; minutes?: number; appearance?: Appearance; clearState?: boolean; requires?: string; queue?: number; deviceType?: string; runtime?: string; scale?: number; timeScale?: number; uiTimeout?: number; language?: string; locale?: string; timezone?: string; date?: string; location?: string; statusBarTime?: string; statusBar941?: boolean; autoAllowAlerts?: boolean; appLogs?: boolean; ownLocalhost?: boolean; instantNavigation?: boolean; posture?: "closed" | "half" | "open"; profile?: "warm" | "lean"; park?: boolean; label?: string; from?: string; appArgs?: string[]; state?: string; paused?: boolean; sleepIdle?: number } | { project: string; app?: string; port?: number; minutes?: number } | string, options?: UpOptions): FrostlineLifecycle;
  down(options?: DownOptions): FrostlineTeardown;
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
  tap(target: TapTarget | TapTarget & { hold_ms?: number; contains?: boolean; index?: number; wait?: number; scroll?: number; set?: string | string[]; settle?: boolean; frames?: number; strict?: boolean } | number, options?: TapOptions | number): FrostlineAction;
  type(text: string | { text: string; into?: string; clear?: boolean; submit?: boolean | string; via?: "hid" | "text"; settle?: boolean; expect?: Conditions; intoWait?: number; verify?: boolean; check?: boolean } | { value: string; field?: string; into?: string }, options?: TypeOptions): FrostlineAction;
  swipe(toward: { x1: number; y1: number; x2: number; y2: number; ms?: number; curve?: "linear" | "ease" | "pan"; fingers?: 2 | 3; holdMs?: number; settle?: boolean; expect?: Conditions; after?: string } | "up" | "down" | "left" | "right" | number | { x1: number; y1: number; x2: number; y2: number }, options?: SwipeOptions | number, x2?: number, y2?: number, ms?: number): FrostlineAction;
  key(name: KeyArguments | string, options?: KeyOptions): FrostlineAction;
  gesture(options: { kind: "pinch"; center: Point; scale: number; durationMs?: number; expect?: Conditions } | { kind: "drag"; fromPoint: Point; to: Point; holdMs?: number; expect?: Conditions } | { kind: "rotate"; center: Point; degrees: number; distance?: number; durationMs?: number; expect?: Conditions } | { kind: "multitouch"; plan: GesturePlan; expect?: Conditions } | { kind: "multitouch"; planFile: string; expect?: Conditions }): FrostlineAction;
  wait(predicate: () => unknown, options?: { timeout?: number; every?: number }): FrostlineWait;
  wait(label: { label: string; gone?: boolean; allowUnread?: boolean; contains?: boolean; timeout?: number; new?: boolean } | { still: true; ms?: number; orAfter?: number; timeout?: number; whole?: boolean; region?: string[]; ignore?: string[] } | { ms: number } | { for: WaitFor; hold?: number; timeout?: number } | string | { still: true; ms?: number; or_after?: number; timeout?: number; whole?: boolean; region?: string[]; ignore?: string[] } | { text: string; gone?: boolean; contains?: boolean; timeout?: number }, options?: WaitOptions): FrostlineWait;
  expect(options: ExpectOptions): FrostlineAction;
  logs(options?: { source?: "js" | "native" | "app-stdout"; tail?: number; grep?: string; sinceLast?: boolean } | { since_last?: boolean }): FrostlineLogs;
  autopsy(options?: Record<string, never>): FrostlineAutopsy;
  doctor(options?: DoctorOptions): FrostlineDoctor;
  record(options: RecordOptions): FrostlineRecord;
  report(options: ReportOptions): FrostlineReport;
  version(options?: Record<string, never>): FrostlineVersion;
  readonly frame: FrostlineFrameNamespace;
  readonly net: FrostlineNetNamespace;
  readonly state: FrostlineStateNamespace;
  readonly device: FrostlineDeviceNamespace;
  readonly test: FrostlineTestNamespace;
  readonly artifacts: FrostlineArtifactsNamespace;
  readonly app: FrostlineAppNamespace;
  readonly run: FrostlineRunNamespace;
}
declare const d: FrostlineDevice;

interface FrostlineFrameNamespace {
  freeze(options?: FrameFreezeOptions): FrostlineFrame;
  step(options?: FrameStepOptions): FrostlineFrame;
  resume(options?: Record<string, never>): FrostlineFrame;
  stats(options?: FrameStatsOptions): FrostlineFrameStats;
  // Advanced
  status(options?: Record<string, never>): FrostlineFrame;
}

interface FrostlineNetNamespace {
  calls(options?: NetCallsOptions): FrostlineNetCalls;
  fake(url: NetFakeArguments | string | RegExp, options?: NetFakeOptions): FrostlineNetFake;
  clear(options?: NetClearOptions): FrostlineNetCleared;
  record(out: NetRecordArguments | string, options?: NetRecordOptions): FrostlineNetRecord;
  replay(file: NetReplayArguments | string, options?: NetReplayOptions): FrostlineNetReplay;
  probe(url: NetProbeArguments | string, options?: NetProbeOptions): FrostlineProbe;
  status(options?: Record<string, never>): FrostlineNetStatus;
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
  posture(state: DevicePostureArguments | Posture, options?: DevicePostureOptions): FrostlineEnvironment;
  appearance(style: DeviceAppearanceArguments | Appearance, options?: DeviceAppearanceOptions): FrostlineEnvironment;
  openUrl(url: DeviceOpenUrlArguments | string, options?: DeviceOpenUrlOptions): FrostlineOpenUrl;
  clipboard(options?: DeviceClipboardOptions): FrostlineClipboard;
  profile(change?: DeviceProfileArguments | ProfileAction, options?: DeviceProfileOptions): FrostlineProfile;
  push(options: DevicePushOptions): FrostlinePush;
  keyboard(change: DeviceKeyboardArguments | KeyboardAction, options?: DeviceKeyboardOptions): FrostlineKeyboard;
  accessibility(options?: DeviceAccessibilityOptions): FrostlineAccessibility;
  location(change: DeviceLocationArguments | LocationAction, options?: DeviceLocationOptions): FrostlineLocation;
  privacy(options: DevicePrivacyOptions): FrostlinePrivacy;
  faceId(change: DeviceFaceIdArguments | FaceIdAction, options?: DeviceFaceIdOptions): FrostlineFaceId;
  shake(options?: Record<string, never>): FrostlineShake;
  memory(change?: DeviceMemoryArguments | MemoryAction, options?: DeviceMemoryOptions): FrostlineMemory;
  backgroundTask(task?: DeviceBackgroundTaskArguments | string, options?: DeviceBackgroundTaskOptions): FrostlineBackgroundTask;
  web(script?: DeviceWebArguments | string, options?: DeviceWebOptions): FrostlineWebPage;
  haptics(options?: Record<string, never>): FrostlineHaptics;
  motion(change: DeviceMotionArguments | MotionAction, options?: DeviceMotionOptions): FrostlineMotion;
  camera(change: DeviceCameraArguments | CameraAction, options?: DeviceCameraOptions): FrostlineCamera;
  bluetooth(change: DeviceBluetoothArguments | BluetoothAction, options?: DeviceBluetoothOptions): FrostlineBluetooth;
  conditions(preset?: DeviceConditionsArguments | string, options?: DeviceConditionsOptions): FrostlineConditions;
  pause(options?: Record<string, never>): FrostlinePause;
  resume(options?: Record<string, never>): FrostlinePause;
  home(options?: DeviceHomeOptions): FrostlineScene;
  foreground(options?: Record<string, never>): FrostlineScene;
  lock(options?: Record<string, never>): FrostlineLock;
  unlock(options?: Record<string, never>): FrostlineLock;
  ask(why: DeviceAskArguments | string, options?: DeviceAskOptions): FrostlineAsk;
  list(options?: DeviceListOptions): FrostlineDevices;
  types(options?: Record<string, never>): FrostlineDeviceTypes;
}

interface FrostlineTestNamespace {
  xctest(project: TestXctestArguments | string, options?: TestXctestOptions): FrostlineTest;
  flow(file: TestFlowArguments | string, options?: TestFlowOptions): FrostlineTest;
  save(out?: TestSaveArguments | string, options?: TestSaveOptions): FrostlineSavedTest;
}

interface FrostlineArtifactsNamespace {
  list(options?: ArtifactsListOptions): FrostlineArtifactPage;
  read(id?: ArtifactsReadArguments | string, options?: ArtifactsReadOptions): FrostlineArtifactChunk;
}

interface FrostlineAppNamespace {
  list(options?: Record<string, never>): FrostlineApps;
  remove(name: AppRemoveArguments | string): FrostlineAppRemoved;
}

interface FrostlineRunNamespace {
  list(options?: RunListOptions): FrostlineRuns;
  show(options?: RunShowOptions): FrostlineRunShow;
}

interface FrostlineGroup {
  readonly members: FrostlineDevice[];
  up(app: { app: string; minutes?: number; appearance?: Appearance; clearState?: boolean; requires?: string; queue?: number; deviceType?: string; runtime?: string; scale?: number; timeScale?: number; uiTimeout?: number; language?: string; locale?: string; timezone?: string; date?: string; location?: string; statusBarTime?: string; statusBar941?: boolean; autoAllowAlerts?: boolean; appLogs?: boolean; ownLocalhost?: boolean; instantNavigation?: boolean; posture?: "closed" | "half" | "open"; profile?: "warm" | "lean"; park?: boolean; label?: string; from?: string; appArgs?: string[]; state?: string; paused?: boolean; sleepIdle?: number } | { project: string; app?: string; port?: number; minutes?: number } | string, options?: GroupUpOptions): FrostlineGroupResult<FrostlineLifecycle>;
  down(options?: GroupDownOptions): FrostlineGroupResult<FrostlineTeardown>;
  relaunch(options?: GroupRelaunchOptions): FrostlineGroupResult<FrostlineLifecycle>;
  status(options?: Record<string, never>): FrostlineGroupResult<FrostlineLifecycle>;
  look(options?: GroupLookOptions): FrostlineGroupResult<FrostlineLook>;
  tap(target: TapTarget | TapTarget & { hold_ms?: number; contains?: boolean; index?: number; wait?: number; scroll?: number; set?: string | string[]; settle?: boolean; frames?: number; strict?: boolean } | number, options?: GroupTapOptions | number): FrostlineGroupResult<FrostlineAction>;
  type(text: string | { text: string; into?: string; clear?: boolean; submit?: boolean | string; via?: "hid" | "text"; settle?: boolean; expect?: Conditions; intoWait?: number; verify?: boolean; check?: boolean } | { value: string; field?: string; into?: string }, options?: GroupTypeOptions): FrostlineGroupResult<FrostlineAction>;
  swipe(toward: { x1: number; y1: number; x2: number; y2: number; ms?: number; curve?: "linear" | "ease" | "pan"; fingers?: 2 | 3; holdMs?: number; settle?: boolean; expect?: Conditions; after?: string } | "up" | "down" | "left" | "right" | number | { x1: number; y1: number; x2: number; y2: number }, options?: GroupSwipeOptions | number, x2?: number, y2?: number, ms?: number): FrostlineGroupResult<FrostlineAction>;
  key(name: GroupKeyArguments | string, options?: GroupKeyOptions): FrostlineGroupResult<FrostlineAction>;
  gesture(options: { kind: "pinch"; center: Point; scale: number; durationMs?: number; expect?: Conditions } | { kind: "drag"; fromPoint: Point; to: Point; holdMs?: number; expect?: Conditions } | { kind: "rotate"; center: Point; degrees: number; distance?: number; durationMs?: number; expect?: Conditions } | { kind: "multitouch"; plan: GesturePlan; expect?: Conditions } | { kind: "multitouch"; planFile: string; expect?: Conditions }): FrostlineGroupResult<FrostlineAction>;
  wait(label: { label: string; gone?: boolean; allowUnread?: boolean; contains?: boolean; timeout?: number; new?: boolean } | { still: true; ms?: number; orAfter?: number; timeout?: number; whole?: boolean; region?: string[]; ignore?: string[] } | { ms: number } | { for: WaitFor; hold?: number; timeout?: number } | string | { still: true; ms?: number; or_after?: number; timeout?: number; whole?: boolean; region?: string[]; ignore?: string[] } | { text: string; gone?: boolean; contains?: boolean; timeout?: number }, options?: GroupWaitOptions): FrostlineGroupResult<FrostlineWait>;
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
  stats(options?: GroupFrameStatsOptions): FrostlineGroupResult<FrostlineFrameStats>;
}
interface FrostlineNetGroup {
  calls(options?: GroupNetCallsOptions): FrostlineGroupResult<FrostlineNetCalls>;
  fake(url: GroupNetFakeArguments | string | RegExp, options?: GroupNetFakeOptions): FrostlineGroupResult<FrostlineNetFake>;
  clear(options?: GroupNetClearOptions): FrostlineGroupResult<FrostlineNetCleared>;
  record(out: GroupNetRecordArguments | string, options?: GroupNetRecordOptions): FrostlineGroupResult<FrostlineNetRecord>;
  replay(file: GroupNetReplayArguments | string, options?: GroupNetReplayOptions): FrostlineGroupResult<FrostlineNetReplay>;
  probe(url: GroupNetProbeArguments | string, options?: GroupNetProbeOptions): FrostlineGroupResult<FrostlineProbe>;
  status(options?: Record<string, never>): FrostlineGroupResult<FrostlineNetStatus>;
}
interface FrostlineStateGroup {
  clear(app: GroupStateClearArguments | string): FrostlineGroupResult<FrostlineState>;
  restore(name: GroupStateRestoreArguments | string): FrostlineGroupResult<FrostlineState>;
}
interface FrostlineDeviceGroup {
  rotate(orientation: GroupDeviceRotateArguments | Orientation): FrostlineGroupResult<FrostlineEnvironment>;
  posture(state: GroupDevicePostureArguments | Posture, options?: GroupDevicePostureOptions): FrostlineGroupResult<FrostlineEnvironment>;
  appearance(style: GroupDeviceAppearanceArguments | Appearance, options?: GroupDeviceAppearanceOptions): FrostlineGroupResult<FrostlineEnvironment>;
  openUrl(url: GroupDeviceOpenUrlArguments | string, options?: GroupDeviceOpenUrlOptions): FrostlineGroupResult<FrostlineOpenUrl>;
  clipboard(options?: GroupDeviceClipboardOptions): FrostlineGroupResult<FrostlineClipboard>;
  profile(change?: GroupDeviceProfileArguments | ProfileAction, options?: GroupDeviceProfileOptions): FrostlineGroupResult<FrostlineProfile>;
  push(options: GroupDevicePushOptions): FrostlineGroupResult<FrostlinePush>;
  keyboard(change: GroupDeviceKeyboardArguments | KeyboardAction, options?: GroupDeviceKeyboardOptions): FrostlineGroupResult<FrostlineKeyboard>;
  accessibility(options?: GroupDeviceAccessibilityOptions): FrostlineGroupResult<FrostlineAccessibility>;
  location(change: GroupDeviceLocationArguments | LocationAction, options?: GroupDeviceLocationOptions): FrostlineGroupResult<FrostlineLocation>;
  privacy(options: GroupDevicePrivacyOptions): FrostlineGroupResult<FrostlinePrivacy>;
  faceId(change: GroupDeviceFaceIdArguments | FaceIdAction, options?: GroupDeviceFaceIdOptions): FrostlineGroupResult<FrostlineFaceId>;
  shake(options?: Record<string, never>): FrostlineGroupResult<FrostlineShake>;
  memory(change?: GroupDeviceMemoryArguments | MemoryAction, options?: GroupDeviceMemoryOptions): FrostlineGroupResult<FrostlineMemory>;
  backgroundTask(task?: GroupDeviceBackgroundTaskArguments | string, options?: GroupDeviceBackgroundTaskOptions): FrostlineGroupResult<FrostlineBackgroundTask>;
  web(script?: GroupDeviceWebArguments | string, options?: GroupDeviceWebOptions): FrostlineGroupResult<FrostlineWebPage>;
  haptics(options?: Record<string, never>): FrostlineGroupResult<FrostlineHaptics>;
  motion(change: GroupDeviceMotionArguments | MotionAction, options?: GroupDeviceMotionOptions): FrostlineGroupResult<FrostlineMotion>;
  camera(change: GroupDeviceCameraArguments | CameraAction, options?: GroupDeviceCameraOptions): FrostlineGroupResult<FrostlineCamera>;
  bluetooth(change: GroupDeviceBluetoothArguments | BluetoothAction, options?: GroupDeviceBluetoothOptions): FrostlineGroupResult<FrostlineBluetooth>;
  conditions(preset?: GroupDeviceConditionsArguments | string, options?: GroupDeviceConditionsOptions): FrostlineGroupResult<FrostlineConditions>;
  pause(options?: Record<string, never>): FrostlineGroupResult<FrostlinePause>;
  resume(options?: Record<string, never>): FrostlineGroupResult<FrostlinePause>;
  home(options?: GroupDeviceHomeOptions): FrostlineGroupResult<FrostlineScene>;
  foreground(options?: Record<string, never>): FrostlineGroupResult<FrostlineScene>;
  lock(options?: Record<string, never>): FrostlineGroupResult<FrostlineLock>;
  unlock(options?: Record<string, never>): FrostlineGroupResult<FrostlineLock>;
}

type FrostlineNamespace = "frame" | "net" | "state" | "device" | "test" | "artifacts" | "app" | "run";
interface FrostlineSearchOptions { query?: string; namespace?: FrostlineNamespace; limit?: number; offset?: number; /** every method whole, not only the best match */ verbose?: boolean }
interface FrostlineSearchItem { path: string; description: string; signature: string; group?: "advanced"; types?: string }
interface FrostlineSearchPage { items: FrostlineSearchItem[]; remaining: number; next: number | null; note?: string }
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
interface FrostlineEachResult<R> { ok: boolean; failed: string[]; devices: ({ device: string; calls: number; stdout?: string } & ({ ok: true; value: R; ms?: number } | { ok: false; error: string; message: string; next?: string; hint?: string; or?: string[] }))[]; call_ms: number }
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

/** One thing that differs. group surprise: nobody asked for it. pictures: files on the box, the old side first. */
interface FrostlineReviewDifference { id: string; kind: "text" | "look" | "size" | "gone" | "new" | "moved" | "timing" | "area" | "stopped" | "crash" | "error" | "noeffect" | "slower" | "flash"; what: string; says: string; was?: string; now?: string; screen: string; rounds?: string[]; place?: number[]; pictures: string[] }
interface FrostlineReview extends FrostlineResult { name: string; says: string; surprises: FrostlineReviewDifference[]; asked: FrostlineReviewDifference[]; moved: string[]; unchanged: string[]; motions: string[]; times: string[]; not_looked: string[]; unsure?: string[]; stopped?: { side: "before" | "after"; step: string; why: "crash" | "error" | "step"; says: string; on_screen: string[] }; same_build?: boolean; before: { named: string; app: string }; after: { named: string; app: string }; device: string; kit: string; proof: string; recordings: number; folder: string }
type FrostlineReviewRecording = string | FrostlineArtifact | FrostlineRecord;
declare const review: {
  /** Sorts what differs between two sides you recorded with d.record({ layers: true, keep: true, during }): each one recording, or one per step in the same order. meant names what you changed, as it is on the screen: a change of it is under asked, every other one is a surprise. */
  compare(before: FrostlineReviewRecording | readonly FrostlineReviewRecording[], after: FrostlineReviewRecording | readonly FrostlineReviewRecording[], options?: { meant?: readonly string[]; name?: string; image?: boolean }): FrostlineReview;
  /** Plays the same steps on two of your builds (names from d.app.list(), or paths on the box), each twice and once frame by frame, on a phone of its own, and sorts what differs: text, look, spacing, what is gone or new, motion, a crash, an error, a tap without effect, a slower page. steps is sent as its source text: it sees d and the globals, never this script's variables, and it neither starts nor stops the app. It takes one to several minutes. When the script's time ends first it throws code running and the review goes on: the same call in the next script picks it up. dark and largeText look once more that way; motion: false leaves out the plays frame by frame and is quicker; image attaches the pictures of the first surprise. */
  flow(name: string, options: { before: string; after: string; meant?: readonly string[]; dark?: boolean; largeText?: boolean; motion?: boolean; times?: number; wait?: number; image?: boolean }, steps: (d: FrostlineDevice) => unknown): FrostlineReview;
};
