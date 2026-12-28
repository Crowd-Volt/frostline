package autopsy_test

import (
	"bytes"
	"compress/gzip"
	"context"
	"encoding/json"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"reflect"
	"runtime"
	"sort"
	"strings"
	"testing"
	"time"

	"golang.org/x/sys/unix"

	"frostline/adapters/autopsy"
	"frostline/adapters/hostfacts"
	domain "frostline/domain/autopsy"
	"frostline/domain/domaintest"
	"frostline/ports"
)

// The corpus under testdata/cases is what frostline_autopsy.py answered before the Go engine took its place (testdata/gen records
// it): one folder per case, with what to ask (case.json), the state folder the box had (state/) and the answer the Python gave
// (want.json). The Go engine must answer the same, case by case, key by key and in the same order. A difference the port chose on
// purpose is named in deliberate below, with why.

type caseSpec struct {
	Args      map[string]json.RawMessage `json:"args"`
	Req       map[string]json.RawMessage `json:"req"`
	Mtimes    map[string]float64         `json:"mtimes"`
	Sparse    map[string]int64           `json:"sparse"`
	Modes     map[string]uint32          `json:"modes"`
	Name      string                     `json:"name"`
	Run       string                     `json:"run"`
	Via       string                     `json:"via"`
	Subst     []string                   `json:"subst"`
	Hardlinks [][]string                 `json:"hardlinks"`
	Symlinks  []struct{ Path, Target string }
	Fill      []struct {
		Dir   string `json:"dir"`
		Name  string `json:"name"`
		Text  string `json:"text"`
		Count int    `json:"count"`
	} `json:"fill"`
	Seconds float64 `json:"analysis_seconds"`
	Human   bool    `json:"human"`
}

// recordSeconds is the time the Python recorder gave an analysis (a case that asks for none gets none): the answers are not a matter
// of how fast a box is. The analysis spends it on threadClock, so waiting for a CPU does not count.
const recordSeconds = 120

// threadClock is the clock of one analysis: the wall time at its start, then only the CPU time of this OS thread. The analysis runs
// on the calling goroutine, which must stay locked to its thread while the clock is in use.
//
// The full -race gate runs the 356 cases eight at a time, next to every other package, and there a case waits for a CPU far longer
// than it reads. MEASURED: the two heaviest cases take about 7 s alone under -race (56 s of CPU for the whole corpus). In pr_check
// they took 124-126 s of wall, their 120 s ran out, and the truncated answer differed ("state unknown, want crashed"). Waiting
// is not reading. A scan that really got slower still spends this budget and fails the case.
func threadClock(t *testing.T) func() time.Time {
	t.Helper()
	cpu := func() time.Duration {
		var ts unix.Timespec
		if err := unix.ClockGettime(unix.CLOCK_THREAD_CPUTIME_ID, &ts); err != nil {
			t.Fatal(err)
		}
		return time.Duration(ts.Nano())
	}
	start, cpu0 := time.Now(), cpu()
	return func() time.Time { return start.Add(cpu() - cpu0) }
}

// deliberate are the cases the Go engine answers differently from the Python engine on purpose, and what is different; want.json
// holds Go's answer for each (AUTOPSY_REWRITE_DELIBERATE=1 go test -run TestCorpus rewrites them, and only them).
func deliberate() map[string]string {
	const app = "the app's own fields of the session record are dropped when the answer is still over its 128 KiB bound (Python left it over)"
	// density-5 (an app abort in the middle of a 10 MB log of 13 launches read as "ok"): a log over 2 MiB is read in one bounded pass,
	// every line of its head and tail windows and the process lines of its middle; Python lost the line across the head's edge and
	// read only the head of a log over 4 MiB
	const long = "a long log's tail, the line across its head's edge and its middle's process lines are read"
	const procs = "the logs launched the app more than once: processes lists how each launch ended"
	// 12-25: a second crash that wrote nothing was told with the place of the first
	const last = "the verdict is about the last of several deaths, and says so; Python told the first"
	const reason = "the abort's reason is the app's own fatal line just before it"
	// SEC-2592 S4-2: a NUL the app wrote first hid every launcher line after it, its crash receipt too
	const nul = "a log the app writes into is read whatever its bytes; Python skipped one with a NUL in its first 512 bytes"
	// SEC-2595 R2: the app shares the log the bootstrap-stage line is in and can write it, so the line is evidence only; how DisplayHost
	// ended comes from the runner's host record (control/<app run>/stage-reaps.json), which these old cases have none of
	// SEC-2595-delta D3: with no record, a failed stage line is named in the summary and the hints as the app-writable log's claim, and a
	// SIGKILL is no sign of an app fault
	const stage = "a bootstrap-stage image line never decides the verdict, and with no host record it is shown as the log's claim; Python's engine took DisplayHost's end from it"
	// D367 (#3039): the runner's frostline-server-fatal line (darlingserver's own fatal-signal line, copied at its death) adds the signal
	// code, fault address and thread to a darlingserver death; Python had no such line
	const fatal = "a darlingserver death carries the code, fault address or sender and thread of the runner's frostline-server-fatal line"
	const phone = "a command names the phone of the run: without it, it is about the last run of another one"
	out := map[string]string{"budget-over-128k": app, "budget-over-128k-frames": app, "rand-155": reason, "engine-saved-session-no-extra-roots": phone,
		"missing-and-partial-artifacts-graceful-01": nul, "lines-crlf-and-binary": nul}
	for _, c := range []string{"logs-2mib-exact-boundary", "logs-3mib-head-and-tail", "logs-3mib-no-final-newline", "logs-5mib-head-only"} {
		out[c] = long
	}
	for _, c := range []string{"controller-server-fatal-worker", "controller-server-fatal-sent", "controller-server-fatal-none",
		"controller-server-fatal-other-pid", "controller-server-fatal-queued", "controller-server-fatal-other-sig"} {
		out[c] = fatal
	}
	// density-5 (REPRO cv-openlink-exit: autopsy said ok on a scan that was cut, and the app had aborted in the part it did not read):
	// scan_cut says where the scan stopped reading and why, and a run whose scan was cut is unknown, never ok
	const cut = "scan_cut names where the scan stopped reading; ok becomes unknown when it did; the summary quotes the file (SEC-2608-delta D2)"
	for _, c := range []string{"budget-deadline-zero", "deadline-returns-a-partial-bundle-01", "discovery-over-96-files", "entries-over-4096",
		"ok-but-truncated", "oversized-json-and-jsonl-are-reported-01", "ok-is-not-said-past-a-cut", "redact-long-lines"} {
		out[c] = cut
	}
	// a phone at rest has more than 96 files to read: the scan reads up to 512, so these cases of 110 and of 101 files are read whole
	for _, c := range []string{"discovery-over-96-files", "ok-but-truncated"} {
		out[c] = "every file is read; Python read 96"
	}
	// SEC-2608: a line too long to keep that holds a death mark is a cut (redact-long-lines' 9 KB fatal line), and a long log's middle,
	// read for its death lines only, is said: sampled lists it, and a summary of no death names it
	const sampled = "sampled names the long log's middle read for its death lines only, and a summary of no death says so, the file quoted"
	for _, c := range []string{"logs-2mib-exact-boundary", "logs-3mib-head-and-tail", "logs-3mib-no-final-newline", "logs-5mib-head-only",
		"bounded-output-and-fast-on-large-log-01", "ok-is-not-said-past-a-cut"} {
		if out[c] != "" {
			out[c] += "; "
		}
		out[c] += sampled
	}
	for _, c := range []string{"rand-004", "rand-005", "rand-011", "rand-013", "rand-018", "rand-049", "rand-054", "rand-067", "rand-074",
		"rand-086", "rand-122", "rand-127", "rand-144", "rand-145", "rand-151"} {
		out[c] = procs
	}
	for _, c := range []string{"rand-074", "rand-086"} {
		out[c] += "; " + last
	}
	for _, c := range []string{"rand-002", "rand-052", "rand-053", "rand-060", "rand-074", "rand-080", "rand-088", "rand-099", "rand-100", "rand-103",
		"rand-112", "rand-137", "rand-138", "rand-144", "exit-stage-image-only", "real-displayhost-sigkill-ish", "real-lab3-xpc-trap",
		"real-many-anomalies-c41", "real-many-anomalies-lab3-161", "real-lab2-displayhost-sigkill"} {
		if out[c] != "" {
			out[c] += "; "
		}
		out[c] += stage
	}
	const quoted = "words, programs and places from a log stand in quotation marks unless they are one plain name"
	for _, c := range []string{"crash-text-report-segv", "discovery-subdir-extra-dirs", "engine-not-in-runs-folder",
		"extras-missing-and-symlink", "fatal-abort-word", "fatal-assertion", "fatal-bug-in-client", "fatal-displayhost", "fatal-exc-line",
		"fatal-js", "fatal-js-redbox", "fatal-secret-in-line", "fatal-swift-error", "fatal-uncaught-exception", "ips-non-ascii",
		"lines-crlf-and-binary", "lines-invalid-utf8", "logs-3mib-head-and-tail", "logs-5mib-head-only", "pem-end-without-begin",
		"rand-004", "rand-050", "rand-096", "rand-102", "rand-115", "rand-117", "rand-125", "rand-132", "rand-141", "rand-145", "rand-149",
		"rand-152", "real-ips-codeapp-extension", "real-ips-fullmoon", "redact-long-lines", "redact-mono-us-suffix", "redact-pem-inline",
		"redact-private-key-unclosed", "redact-secrets-known", "redact-shapes-and-pem", "secret-redaction-tokens-pem-and-known-se-01",
		"text-cmd-marker", "ui-tree-rich"} {
		if out[c] != "" {
			out[c] += "; "
		}
		out[c] += quoted
	}
	return out
}

func TestCorpus(t *testing.T) {
	domaintest.NoneStarted(t)
	dirs, err := filepath.Glob("testdata/cases/*")
	if err != nil || len(dirs) < 100 {
		t.Fatalf("the corpus is missing: %d cases, %v", len(dirs), err)
	}
	for _, dir := range dirs {
		name := filepath.Base(dir)
		t.Run(name, func(t *testing.T) {
			runCase(t, dir, name)
		})
	}
}

func runCase(t *testing.T, dir, name string) {
	t.Helper()
	var c caseSpec
	readJSON(t, filepath.Join(dir, "case.json"), &c)
	state := filepath.Join(t.TempDir(), "state")
	build(t, dir, &c, state)
	// the recorded calls read the log of the phone's last run; since then a call names the run the answer is about
	recorded := strings.ReplaceAll(string(mustRead(t, filepath.Join(dir, "want.json"))), " logs --run last ", " logs --run "+filepath.Base(c.Run)+" ")
	want, err := domain.ParseObject(recorded)
	if err != nil {
		t.Fatal(err)
	}
	got := ask(t, &c, state)
	normalize(got, state)
	if _, isErr := want.Get("error").(string); isErr {
		// the message of a refusal that came from the operating system is its own words, the kind of refusal is the answer
		if gotObj := got.Obj(); gotObj == nil || gotObj.Str("error") != want.Str("error") {
			t.Fatalf("%s: got %s, want error %s", name, domain.Marshal(got.Obj()), want.Str("error"))
		}
		return
	}
	if _, ok := deliberate()[name]; ok {
		res := got.Obj().Obj("result")
		if n := len(domain.Marshal(res)); n > 128<<10 {
			t.Fatalf("%s: the answer is %d bytes, over its bound", name, n)
		}
		if os.Getenv("AUTOPSY_REWRITE_DELIBERATE") == "1" {
			var pretty bytes.Buffer
			if err := json.Indent(&pretty, domain.Marshal(got.Obj()), "", " "); err != nil {
				t.Fatal(err)
			}
			if err := os.WriteFile(filepath.Join(dir, "want.json"), append(pretty.Bytes(), '\n'), 0o644); err != nil { //nolint:gosec // test data
				t.Fatal(err)
			}
			return
		}
	}
	if diff := firstDiff("", got.Obj(), want); diff != "" {
		t.Fatalf("%s differs from the recorded answer:\n%s", name, diff)
	}
}

type answer struct{ v any }

func (a answer) Obj() *domain.Obj { o, _ := a.v.(*domain.Obj); return o }

// ask puts the case's question to the Go engine and returns what the Python recorded: {"result", "human"} or {"error", "message"}.
func ask(t *testing.T, c *caseSpec, state string) answer {
	t.Helper()
	runtime.LockOSThread() // threadClock reads this thread's CPU time
	defer runtime.UnlockOSThread()
	now := threadClock(t)
	engine := &autopsy.Engine{Now: now, Forwards: hostfacts.ForwardsDown, Seconds: recordSeconds}
	var req ports.AutopsyRequest
	run := filepath.Join(state, c.Run)
	switch c.Via {
	case "engine":
		req = ports.AutopsyRequest{RunDir: run, State: state, Runs: filepath.Join(state, "runs"), Device: str(t, c.Req["device"]),
			Human: boolOf(c.Req["human"]), ForwardDir: sub(str(t, c.Req["forward_dir"]), state)}
		if raw, ok := c.Req["active"]; ok && string(raw) != "null" {
			req.Active = []byte(sub(string(raw), state))
		}
		for _, s := range strList(t, c.Req["secrets"]) {
			req.Secrets = append(req.Secrets, []byte(s))
		}
	default:
		return askAnalyze(t, c, state, run, now)
	}
	got, err := engine.Analyze(context.Background(), &req)
	if err != nil {
		t.Fatal(err)
	}
	return wrap(t, &got)
}

// wrap is the answer of the engine as the Python's main() printed it.
func wrap(t *testing.T, got *ports.AutopsyAnswer) answer {
	t.Helper()
	if got.Error != "" {
		return answer{domain.NewObj("error", got.Error, "message", got.Message)}
	}
	res, err := domain.ParseObject(string(got.Result))
	if err != nil {
		t.Fatal(err)
	}
	out := domain.NewObj("result", res)
	if got.Human != nil {
		human := make([]any, len(got.Human))
		for i, l := range got.Human {
			human[i] = l
		}
		out.Set("human", human)
	}
	return answer{out}
}

// askAnalyze is analyze_run, which the Python tests called directly: the case names the session, extra folders and controller state.
func askAnalyze(t *testing.T, c *caseSpec, state, run string, now func() time.Time) answer {
	t.Helper()
	f, rerr := autopsy.OpenFolder("", run)
	if rerr != nil {
		kind := "not-found"
		if rerr.Class == "PermissionError" {
			kind = "permission"
		}
		return answer{domain.NewObj("error", kind, "message", rerr.Message)}
	}
	abs, _ := filepath.Abs(run)
	src := &domain.Source{Run: f, Name: filepath.Base(abs), Path: abs, OpenExtra: func(label, path string) (domain.Folder, *domain.RootError) {
		f, err := autopsy.OpenFolder(label, path)
		if err != nil {
			return nil, err
		}
		return f, nil
	}}
	if raw, ok := c.Args["session"]; ok && string(raw) != "null" {
		doc, err := domain.ParseObject(sub(string(raw), state))
		if err != nil {
			t.Fatal(err)
		}
		src.Session = doc
	}
	if d := str(t, c.Args["device"]); d != "" {
		src.Device = d
	}
	if raw, ok := c.Args["extra_roots"]; ok {
		o, err := domain.ParseObject(sub(string(raw), state))
		if err != nil {
			t.Fatal(err)
		}
		for _, k := range o.Keys() {
			src.Extra = append(src.Extra, domain.ExtraRoot{Label: k, Path: o.Str(k)})
		}
	}
	if cs := sub(str(t, c.Args["controller_state"]), state); cs != "" {
		resolved, _ := filepath.EvalSymlinks(cs)
		src.ControllerParent = resolved + "/controller-runs"
		src.OpenCtl = func(path string) (domain.Folder, domain.ControllerStep) {
			resolved, err := filepath.EvalSymlinks(path)
			if err != nil {
				return nil, domain.ControllerStop
			}
			if resolved != path {
				return nil, domain.ControllerSkip
			}
			f, rerr := autopsy.OpenFolder("controller", path)
			if rerr != nil {
				return nil, domain.ControllerStop
			}
			return f, domain.ControllerFound
		}
	}
	for _, s := range strList(t, c.Args["secrets"]) {
		src.Secrets = append(src.Secrets, []byte(s))
	}
	seconds := c.Seconds
	if seconds > 0 {
		seconds = recordSeconds
	}
	result := domain.Analyze(src, domain.Options{Now: now, Seconds: seconds})
	out := domain.NewObj("result", result)
	if c.Human {
		human := []any{}
		for _, l := range domain.RenderHuman(result) {
			human = append(human, l)
		}
		out.Set("human", human)
	}
	return answer{out}
}

// normalize is the Python recorder's: the state folder is a placeholder, the time the analysis took is zero, and what the box lists
// in no fixed order is sorted.
func normalize(a answer, state string) {
	o := a.Obj()
	replace(o, state)
	res := o.Obj("result")
	if res == nil {
		return
	}
	res.Obj("run").Set("elapsed_ms", int64(0))
	art := res.Obj("artifacts")
	list := art.List("refused_symlinks")
	names := make([]string, len(list))
	for i, v := range list {
		names[i], _ = v.(string)
	}
	sort.Strings(names)
	sorted := make([]any, len(names))
	for i, n := range names {
		sorted[i] = n
	}
	art.Set("refused_symlinks", sorted)
	errs := res.Obj("artifact_errors")
	keys := append([]string(nil), errs.Keys()...)
	sort.Strings(keys)
	ordered := domain.NewObj()
	for _, k := range keys {
		ordered.Set(k, errs.Get(k))
	}
	res.Set("artifact_errors", ordered)
}

func replace(v any, state string) any {
	switch v := v.(type) {
	case string:
		return strings.ReplaceAll(v, state, "@STATE@")
	case []any:
		for i := range v {
			v[i] = replace(v[i], state)
		}
		return v
	case *domain.Obj:
		if v == nil {
			return nil
		}
		out := domain.NewObj()
		for _, k := range v.Keys() {
			out.Set(strings.ReplaceAll(k, state, "@STATE@"), replace(v.Get(k), state))
		}
		*v = *out
		return v
	}
	return v
}

// firstDiff describes where two answers first differ, "" when they are the same, comparing every value as JSON text and the keys of
// every object in order.
func firstDiff(path string, got, want any) string {
	switch w := want.(type) {
	case *domain.Obj:
		g, ok := got.(*domain.Obj)
		if !ok {
			return fmt.Sprintf("%s: got %s, want an object %s", path, show(got), show(want))
		}
		if gk, wk := strings.Join(g.Keys(), ","), strings.Join(w.Keys(), ","); gk != wk {
			return fmt.Sprintf("%s: keys %s, want %s", path, gk, wk)
		}
		for _, k := range w.Keys() {
			if d := firstDiff(path+"."+k, g.Get(k), w.Get(k)); d != "" {
				return d
			}
		}
		return ""
	case []any:
		g, ok := got.([]any)
		if !ok || len(g) != len(w) {
			return fmt.Sprintf("%s: got %s\nwant %s", path, show(got), show(want))
		}
		for i := range w {
			if d := firstDiff(fmt.Sprintf("%s[%d]", path, i), g[i], w[i]); d != "" {
				return d
			}
		}
		return ""
	}
	if !reflect.DeepEqual(got, want) {
		return fmt.Sprintf("%s: got %s, want %s", path, show(got), show(want))
	}
	return ""
}

// show prints a value of an answer for a failure message.
func show(v any) string {
	switch v := v.(type) {
	case *domain.Obj:
		return clip(domain.Marshal(v))
	case []any:
		parts := make([]string, len(v))
		for i, x := range v {
			parts[i] = show(x)
		}
		return clip([]byte("[" + strings.Join(parts, ",") + "]"))
	}
	return fmt.Sprintf("%#v", v)
}

func clip(b []byte) string {
	if len(b) > 400 {
		return string(b[:400]) + "..."
	}
	return string(b)
}

// build makes the state folder of a case: its files, then what git cannot keep (times, links, sparse files, gzipped files).
func build(t *testing.T, dir string, c *caseSpec, state string) {
	t.Helper()
	src := filepath.Join(dir, "state")
	if _, err := os.Stat(src); err != nil {
		src = t.TempDir() // a case of nothing but empty folders: git keeps none
	}
	err := filepath.WalkDir(src, func(p string, d os.DirEntry, err error) error {
		if err != nil {
			return err
		}
		rel, _ := filepath.Rel(src, p)
		dst := filepath.Join(state, rel)
		switch {
		case d.IsDir():
			return os.MkdirAll(dst, 0o750)
		case d.Type()&os.ModeSymlink != 0:
			target, lerr := os.Readlink(p)
			if lerr != nil {
				return fmt.Errorf("readlink: %w", lerr)
			}
			return os.Symlink(target, dst)
		}
		data, rerr := os.ReadFile(p) //nolint:gosec // a fixture of the test's own corpus
		if rerr != nil {
			return fmt.Errorf("read fixture: %w", rerr)
		}
		if strings.HasSuffix(dst, ".fixture.gz") {
			zr, zerr := gzip.NewReader(bytes.NewReader(data))
			if zerr != nil {
				return fmt.Errorf("gunzip fixture: %w", zerr)
			}
			if data, zerr = io.ReadAll(zr); zerr != nil {
				return fmt.Errorf("gunzip fixture: %w", zerr)
			}
			dst = strings.TrimSuffix(dst, ".fixture.gz")
		}
		return os.WriteFile(dst, data, 0o600) //nolint:gosec // a test fixture
	})
	if err != nil {
		t.Fatal(err)
	}
	if err := os.MkdirAll(state, 0o750); err != nil {
		t.Fatal(err)
	}
	for _, f := range c.Fill {
		if err := os.MkdirAll(filepath.Join(state, f.Dir), 0o750); err != nil {
			t.Fatal(err)
		}
		for i := range f.Count {
			must(t, os.WriteFile(filepath.Join(state, f.Dir, fmt.Sprintf(f.Name, i)), []byte(f.Text), 0o600)) //nolint:gosec // a test fixture
		}
	}
	for rel, size := range c.Sparse {
		must(t, os.MkdirAll(filepath.Dir(filepath.Join(state, rel)), 0o750))
		fh, err := os.Create(filepath.Join(state, rel)) //nolint:gosec // a fixture of the test's own corpus
		must(t, err)
		must(t, fh.Truncate(size))
		must(t, fh.Close())
	}
	for _, rel := range c.Subst {
		p := filepath.Join(state, rel)
		must(t, os.WriteFile(p, []byte(strings.ReplaceAll(string(mustRead(t, p)), "@STATE@", state)), 0o600)) //nolint:gosec // a test fixture
	}
	for _, group := range c.Hardlinks {
		for _, other := range group[1:] {
			_ = os.Remove(filepath.Join(state, other))
			must(t, os.Link(filepath.Join(state, group[0]), filepath.Join(state, other)))
		}
	}
	for _, l := range c.Symlinks {
		p := filepath.Join(state, l.Path)
		_ = os.Remove(p)
		must(t, os.MkdirAll(filepath.Dir(p), 0o750))
		must(t, os.Symlink(strings.ReplaceAll(l.Target, "@STATE@", state), p))
	}
	for rel, mode := range c.Modes {
		must(t, os.Chmod(filepath.Join(state, rel), os.FileMode(mode)))
	}
	for rel, mt := range c.Mtimes {
		p := filepath.Join(state, rel)
		if info, err := os.Lstat(p); err == nil && info.Mode()&os.ModeSymlink == 0 {
			sec := int64(mt)
			at := time.Unix(sec, int64((mt-float64(sec))*1e9))
			must(t, os.Chtimes(p, at, at))
		}
	}
}

func readJSON(t *testing.T, path string, v any) {
	t.Helper()
	if err := json.Unmarshal(mustRead(t, path), v); err != nil {
		t.Fatalf("%s: %v", path, err)
	}
}

func mustRead(t *testing.T, path string) []byte {
	t.Helper()
	data, err := os.ReadFile(path) //nolint:gosec // a fixture of the test's own corpus
	must(t, err)
	return data
}

func must(t *testing.T, err error) {
	t.Helper()
	if err != nil {
		t.Fatal(err)
	}
}

func sub(s, state string) string { return strings.ReplaceAll(s, "@STATE@", state) }

func str(t *testing.T, raw json.RawMessage) string {
	t.Helper()
	if len(raw) == 0 || string(raw) == "null" {
		return ""
	}
	var s string
	must(t, json.Unmarshal(raw, &s))
	return s
}

func strList(t *testing.T, raw json.RawMessage) []string {
	t.Helper()
	if len(raw) == 0 {
		return nil
	}
	var out []string
	must(t, json.Unmarshal(raw, &out))
	return out
}

func boolOf(raw json.RawMessage) bool { return string(raw) == "true" }
