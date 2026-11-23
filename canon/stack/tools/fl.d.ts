// Generated from verbs.json by generate_fl_types.py.
// Run JavaScript with frostline run --engine goru.

type FrostlineLogSource = "js" | "native" | "app-stdout";
interface FrostlineJsLog { message: string; kind?: string; level?: string }
type FrostlineLogs = FrostlineResult & { truncated: boolean } & ({ source: "js"; lines: FrostlineJsLog[] } | { source: "native" | "app-stdout"; lines: string[] });
interface FrostlineProbePhase { state: string; ms?: number }
interface FrostlineAutopsy extends FrostlineResult { verdict: { kind: string; severity: string; summary: string }; redacted: true; truncated: boolean }
interface FrostlineResult { ok: true; [key: string]: unknown }
interface FrostlineFailure { ok: false; error?: string; message?: string }
interface FrostlineRow { ref?: string; label?: string; role?: string; c?: [number, number]; [key: string]: unknown }
interface FrostlineRows extends FrostlineResult { rows: FrostlineRow[]; diff?: { added: FrostlineRow[]; removed: FrostlineRow[] } }
interface FrostlineTree extends FrostlineResult { nodes: { [key: string]: unknown }[]; truncated?: boolean; ax_skipped?: number; ax_budget_hit?: boolean; screen: [number, number]; run_elapsed_ms: number }

interface FrostlineCalls {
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
  look: { args: { image?: boolean; labels?: number; only?: "buttons" | "fields" | "text" | "all" }; reply: FrostlineResult & { rows?: FrostlineRow[]; path?: string } };
  locate: { args: { query: string }; reply: FrostlineResult };
  recipe: { args: { name: string; env?: Record<string, string> }; reply: FrostlineResult };
  svc: { args: { action?: "status"; name?: string } | { action: "logs"; name: string; tail?: number }; reply: FrostlineResult };
  take: { args: { action?: "start"; seconds?: number; video?: boolean } | { action: "stop"; dir: string }; reply: FrostlineResult & { out?: string } };
}

type FrostlineOperation = keyof FrostlineCalls;
type FrostlineArgs<K extends FrostlineOperation> = FrostlineCalls[K]["args"];
type FrostlineReply<K extends FrostlineOperation> = FrostlineCalls[K]["reply"];
type FrostlineParameters<K extends FrostlineOperation> =
  {} extends FrostlineArgs<K> ? [args?: FrostlineArgs<K>] : [args: FrostlineArgs<K>];
declare const d: {
  /** Deliver a registered app URL. Optional wait is the inner call's wall limit in seconds (0.1 to 20). */
  readonly open_url: (...args: FrostlineParameters<"open_url">) => FrostlineReply<"open_url">;
  /** Read up to 100 scrubbed lines (16 KiB). Grep is literal. Since_last uses the script's previous read of this source, or the recent tail on first use. Check truncated before treating an incremental result as complete. */
  readonly logs: (...args: FrostlineParameters<"logs">) => FrostlineReply<"logs">;
  /** Probe an HTTP(S) endpoint from the device. Optional timeout caps the inner call in seconds (0.1 to 12). */
  readonly net_probe: (...args: FrostlineParameters<"net_probe">) => FrostlineReply<"net_probe">;
  /** Read the selected device's active or most recent run autopsy. */
  readonly autopsy: (...args: FrostlineParameters<"autopsy">) => FrostlineReply<"autopsy">;
  readonly tap: (...args: FrostlineParameters<"tap">) => FrostlineReply<"tap">;
  readonly type: (...args: FrostlineParameters<"type">) => FrostlineReply<"type">;
  readonly swipe: (...args: FrostlineParameters<"swipe">) => FrostlineReply<"swipe">;
  readonly key: (...args: FrostlineParameters<"key">) => FrostlineReply<"key">;
  readonly back: (...args: FrostlineParameters<"back">) => FrostlineReply<"back">;
  readonly wait: (...args: FrostlineParameters<"wait">) => FrostlineReply<"wait">;
  readonly rows: (...args: FrostlineParameters<"rows">) => FrostlineReply<"rows">;
  readonly tree: (...args: FrostlineParameters<"tree">) => FrostlineReply<"tree">;
  readonly look: (...args: FrostlineParameters<"look">) => FrostlineReply<"look">;
  readonly locate: (...args: FrostlineParameters<"locate">) => FrostlineReply<"locate">;
  readonly recipe: (...args: FrostlineParameters<"recipe">) => FrostlineReply<"recipe">;
  readonly svc: (...args: FrostlineParameters<"svc">) => FrostlineReply<"svc">;
  readonly take: (...args: FrostlineParameters<"take">) => FrostlineReply<"take">;
};
declare function asyncCall<K extends FrostlineOperation>(operation: K, args: FrostlineArgs<K>):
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
  snapshot(): FrostlineSnapshot;
  visible_text(max?: number): FrostlineSelection<string>;
  wait_until<T>(predicate: (snapshot: FrostlineSnapshot) => T, timeout: number, interval?: number): NonNullable<T>;
  /** Returns the first truthy match, or null at the swipe limit or on an unchanged screen. Directions refer to the content to reveal. */
  scroll_until<T>(predicate: (snapshot: FrostlineSnapshot) => T, options?: { dir?: "down" | "up" | "left" | "right"; max_swipes?: number; settle_ms?: number }): NonNullable<T> | null;
  tap_and_diff(target: FrostlineArgs<"tap">, options?: { max?: number }): { changed: boolean; diff: FrostlineDiff; alerts: FrostlineSelection<FrostlineAlert> };
  /** Dismisses at most max alerts by exact, verified action labels. */
  dismiss_alerts(allow?: readonly string[], max?: number): string[];
  /** Optionally check recent JS and native logs, or new entries when the script already read that source. */
  assert_clean(options?: { check_logs?: boolean }): { ok: boolean; issues: string[] };
  first<T>(items: Iterable<T>, required: true): T;
  first<T>(items: Iterable<T>, required?: boolean): T | null;
};
