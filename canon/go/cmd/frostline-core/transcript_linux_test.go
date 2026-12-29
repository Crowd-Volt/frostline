package main

import (
	"context"
	"encoding/json"
	"errors"
	"frostline/domain/observe"
	"os"
	"os/exec"
	"path/filepath"
	"slices"
	"strings"
	"sync/atomic"
	"testing"

	"frostline/adapters/hostfacts"
	"frostline/adapters/sqlite"
	"frostline/domain/model"
	"frostline/domain/report"
	"frostline/service"
	"frostline/service/tap"
	inputverbs "frostline/service/verbs/input"
)

type transcriptRow struct {
	Result map[string]any `json:"result"`
	Argv   []string       `json:"argv"`
	T      float64        `json:"t"`
}

func transcriptRows(t *testing.T, text string) []transcriptRow {
	t.Helper()
	var rows []transcriptRow
	for line := range strings.Lines(text) {
		var keys map[string]json.RawMessage
		must(t, json.Unmarshal([]byte(line), &keys))
		if len(keys) != 3 {
			t.Fatalf("a row holds t, argv and result only: %s", line)
		}
		var row transcriptRow
		must(t, json.Unmarshal([]byte(line), &row))
		rows = append(rows, row)
	}
	return rows
}

// A verb a Go handler serves leaves the row a Python verb leaves: run show counts it and report carries it, beside a row
// the real Python CLI wrote. The look here is the real native handler (a relaunching device, so it fails); the screenshot
// stands in for a successful Go verb that prints human text and hands its reply object over.
func TestAGoVerbCallIsInTheRunTranscriptThatReportReads(t *testing.T) {
	t.Parallel()
	var state string
	var b *box
	uid, _ := me(t)
	boxed := make(chan struct{}) // closed once state and b are set: the server is already running by then
	native := map[string]service.Handler{
		"look": func(ctx context.Context, c *service.Request) (service.Reply, error) {
			<-boxed
			return renderObservationFailure(c, lookLabels(ctx, c, state, uid, b.owners, &lookHistory{}, &observe.LabelMemory{}, nil, nil)), nil
		},
		"status": func(context.Context, *service.Request) (service.Reply, error) {
			return service.Reply{Started: true}, nil
		},
	}
	b = newBoxWith(t, 0, native)
	state = b.state
	close(boxed)
	run := filepath.Join(state, "runs", "r1")
	must(t, os.MkdirAll(run, 0o700))
	seedSession(t, b.owners, "d1", []byte(`{"id":"s1","state":"relaunching","run":"`+run+`","time_scale":{"n":4}}`))

	for _, verb := range []string{"look", "status"} {
		if r := roundTrip(t, b.sock, call(verb, "d1", `{}`, nil)); r.exit == nil {
			t.Fatalf("%s: %+v", verb, r)
		}
	}

	if _, err := exec.LookPath("python3"); err != nil {
		t.Skip("no python3")
	}
	tools, err := filepath.Abs(filepath.Join("..", "..", "..", "stack", "tools"))
	must(t, err)
	home := t.TempDir()
	cmd := exec.CommandContext(t.Context(), "python3", "-I", filepath.Join("testdata", "transcript_report_oracle.py"), //nolint:gosec // the kit's own oracle
		tools, run, t.TempDir())
	cmd.Env = []string{"PATH=" + os.Getenv("PATH"), "HOME=" + home, "TMPDIR=" + home, "FROSTLINE_STATE=" + state,
		"FROSTLINE_HOME=" + filepath.Dir(tools)}
	var stderr strings.Builder
	cmd.Stderr = &stderr
	raw, err := cmd.Output()
	if err != nil {
		t.Fatalf("oracle: %v\n%s", err, stderr.String())
	}
	var read struct {
		Calls struct {
			Last []struct {
				Verb  string `json:"verb"`
				Error string `json:"error"`
				OK    bool   `json:"ok"`
			} `json:"last"`
			Count  int `json:"count"`
			Failed int `json:"failed"`
		} `json:"calls"`
	}
	must(t, json.Unmarshal(raw, &read))
	if read.Calls.Count != 2 || read.Calls.Failed != 1 {
		t.Fatalf("run show counts %+v", read.Calls)
	}
	var verbs []string
	for _, c := range read.Calls.Last {
		verbs = append(verbs, c.Verb)
	}
	if !slices.Equal(verbs, []string{"look", "ui-tree"}) || read.Calls.Last[0].Error != "no-session" || !read.Calls.Last[1].OK {
		t.Fatalf("run show lists %+v", read.Calls.Last)
	}
	kept, err := os.ReadFile(filepath.Join(run, "agent-calls.jsonl")) //nolint:gosec // the test's own run folder
	must(t, err)
	carried := report.CallsForReport(string(kept)) // what the report puts in its bundle
	rows := transcriptRows(t, carried)
	if len(rows) != 2 {
		t.Fatalf("report carries %q", carried)
	}
	for _, row := range rows {
		if row.T <= 0 || row.Result["cmd"] != row.Argv[0] || row.Result["ok"] == nil {
			t.Errorf("row %+v is not shaped as the others", row)
		}
		if _, ok := row.Result["ms"].(float64); !ok {
			t.Errorf("row %+v has no ms", row)
		}
	}
	for _, row := range rows[:1] { // the scaled device's Go rows also say the app's time
		if row.Result["time_scale"] != 4.0 || row.Result["app_ms"] == nil {
			t.Errorf("row %+v does not say its app time", row)
		}
	}
}

// A device with no session record has no run and no row, and a transcript that is a link is never written through.
func TestTheTranscriptWritesOnlyIntoTheSessionRun(t *testing.T) {
	t.Parallel()
	uid, _ := me(t)
	state := t.TempDir()
	must(t, os.Chmod(state, 0o700)) //nolint:gosec // owner-only state root for the pinned-directory check
	store := testOwners(t)
	log := hostfacts.RunCalls{Sessions: store, State: state, UID: uid}
	row := func(model.TimeScale) []byte { return []byte(`{}`) }
	must(t, os.MkdirAll(filepath.Join(state, "frostline-agent"), 0o700))
	must(t, log.RecordCall(t.Context(), "", row, nil))
	run := filepath.Join(state, "runs", "r1")
	must(t, os.MkdirAll(run, 0o700))
	seedSession(t, store, sqlite.SoloSession, []byte(`{"state":"ended","run":"`+run+`"}`))
	elsewhere := filepath.Join(t.TempDir(), "elsewhere")
	must(t, os.WriteFile(elsewhere, nil, 0o600))
	transcript := filepath.Join(run, "agent-calls.jsonl")
	must(t, os.Symlink(elsewhere, transcript))
	if err := log.RecordCall(t.Context(), "", row, nil); err == nil {
		t.Fatal("a linked transcript was accepted")
	}
	if body, err := os.ReadFile(elsewhere); err != nil || len(body) != 0 { //nolint:gosec // a test file
		t.Fatalf("the link was written through: %q %v", body, err)
	}
	must(t, os.Remove(transcript))
	must(t, log.RecordCall(t.Context(), "", row, nil))
	must(t, log.RecordCall(t.Context(), "", row, nil))
	if body, err := os.ReadFile(transcript); err != nil || string(body) != "{}\n{}\n" { //nolint:gosec // a test file
		t.Fatalf("transcript %q %v", body, err)
	}
	seedSession(t, store, sqlite.SoloSession, []byte(`{"state":"ready","run":"`+t.TempDir()+`"}`))
	if err := log.RecordCall(t.Context(), "", row, nil); err == nil {
		t.Fatal("a run outside the host runs folder was accepted")
	}
}

// SEC-2613: a row is written into the run its call's session had when the row's writer pinned it (opened its folder), even if
// the store names a newer run by the time it writes; a row pinned only after its call let the device go is dropped.
func TestALateRowLandsOnlyInItsOwnRun(t *testing.T) {
	t.Parallel()
	uid, _ := me(t)
	state := t.TempDir()
	must(t, os.Chmod(state, 0o700)) //nolint:gosec // owner-only state root for the pinned-directory check
	store := testOwners(t)
	log := hostfacts.RunCalls{Sessions: store, State: state, UID: uid}
	row := func(model.TimeScale) []byte { return []byte(`{"argv":["look"]}`) }
	own, newer := filepath.Join(state, "runs", "r1"), filepath.Join(state, "runs", "r2")
	must(t, os.MkdirAll(own, 0o700))
	must(t, os.MkdirAll(newer, 0o700))
	seedSession(t, store, sqlite.SoloSession, []byte(`{"state":"ready","run":"`+own+`"}`))
	moved := func() bool { // a down and another up while the row's write was held up, after its run was pinned
		seedSession(t, store, sqlite.SoloSession, []byte(`{"state":"ready","run":"`+newer+`"}`))
		return true
	}
	must(t, log.RecordCall(t.Context(), "", row, moved))
	if body, err := os.ReadFile(filepath.Join(own, "agent-calls.jsonl")); err != nil || string(body) != `{"argv":["look"]}`+"\n" { //nolint:gosec // a test file
		t.Fatalf("the call's own run: %q %v", body, err)
	}
	if _, err := os.Stat(filepath.Join(newer, "agent-calls.jsonl")); !os.IsNotExist(err) {
		t.Fatalf("the row went into the newer run: %v", err)
	}
	late := func() bool { return false }
	if err := log.RecordCall(t.Context(), "", row, late); !errors.Is(err, hostfacts.ErrRowLate) {
		t.Fatalf("a row pinned after its call let the device go: %v", err)
	}
	if _, err := os.Stat(filepath.Join(newer, "agent-calls.jsonl")); !os.IsNotExist(err) {
		t.Fatalf("a late row was written: %v", err)
	}
}

// 12-11, lab 5: a prewarm held the solo key for days and every `device list` on the box went into its run (17,359 rows). A verb that
// names no device's session leaves no row in any run; a call on the solo device still goes into the solo session's run.
func TestAVerbThatNamesNoDeviceLeavesTheHeldSessionsRunAlone(t *testing.T) {
	t.Parallel()
	ok := func(context.Context, *service.Request) (service.Reply, error) {
		return service.Reply{Started: true, Result: json.RawMessage(`{"ok":true}`)}, nil
	}
	b := newBoxWith(t, 0, map[string]service.Handler{"device list": ok, "look": ok})
	run := filepath.Join(b.state, "runs", "prewarm-1")
	must(t, os.MkdirAll(run, 0o700))
	seedSession(t, b.owners, sqlite.SoloSession, []byte(`{"id":"prewarm-1","state":"ready","run":"`+run+`"}`))
	transcript := filepath.Join(run, "agent-calls.jsonl")
	for range 3 {
		verb := "device list"
		if r := roundTrip(t, b.sock, call(verb, "", `{}`, nil)); r.exit == nil || r.exit.Code != 0 {
			t.Fatalf("%s: %+v", verb, r)
		}
	}
	if text, err := os.ReadFile(transcript); !errors.Is(err, os.ErrNotExist) { //nolint:gosec // the test's own run folder
		t.Fatalf("calls that name no device went into the held session's run: %q %v", text, err)
	}
	if r := roundTrip(t, b.sock, call("look", "", `{}`, nil)); r.exit == nil || r.exit.Code != 0 {
		t.Fatalf("look: %+v", r)
	}
	text, err := os.ReadFile(transcript) //nolint:gosec // the test's own run folder
	must(t, err)
	if rows := transcriptRows(t, string(text)); len(rows) != 1 || rows[0].Argv[0] != "look" {
		t.Fatalf("the solo device's call is not the run's one row: %q", text)
	}
}

// exitedRecords is the run records of a tap whose app has exited.
type exitedRecords struct{}

func (exitedRecords) AppExit(context.Context) *tap.AppExit { return &tap.AppExit{PID: 7} }
func (exitedRecords) LastAction(context.Context) []byte    { return nil }
func (exitedRecords) KeepAction(context.Context, []byte) error {
	return nil
}

// legacyTap stands for the Python tap, which writes its own row: the Go side of the call adds none.
type legacyTap struct{ calls atomic.Int32 }

func (l *legacyTap) Run(context.Context, *service.Request) service.Reply {
	l.calls.Add(1)
	return service.Reply{}
}

// A tap leaves one row in the run's transcript, the call log's: the reply it printed, a failure's too. A tap the Go handler
// hands to the Python tap leaves none from the Go side, because the Python tap writes its own.
func TestATapIsInTheRunTranscriptOnce(t *testing.T) {
	t.Parallel()
	python := &legacyTap{}
	handler := func(target inputverbs.TapTarget) map[string]service.Handler {
		return map[string]service.Handler{"tap": inputverbs.TapHandler(nil, target, inputverbs.TapFallback(python))}
	}
	exited := handler(func(context.Context, *service.Request) (tap.Call, error) {
		return tap.Call{Records: exitedRecords{}}, nil
	})
	noSession := handler(func(context.Context, *service.Request) (tap.Call, error) {
		return tap.Call{}, &inputverbs.TapNoSession{Device: "d1"}
	})
	for name, test := range map[string]struct {
		native  map[string]service.Handler
		message string
		rows    int
		legacy  int
	}{
		"served by Go": {native: exited, rows: 1, message: "exited while the session stayed up"},
		"to Python":    {native: noSession, rows: 0, legacy: 1},
	} {
		t.Run(name, func(t *testing.T) {
			b := newBoxWith(t, 0, test.native)
			state := b.state
			run := filepath.Join(state, "runs", "r1")
			must(t, os.MkdirAll(run, 0o700))
			seedSession(t, b.owners, "d1", []byte(`{"id":"s1","state":"ready","run":"`+run+`"}`))
			before := python.calls.Load()
			if r := roundTrip(t, b.sock, call("tap", "d1", `{"x":10,"y":20}`, nil)); r.exit == nil {
				t.Fatalf("tap: %+v", r)
			}
			text, _ := os.ReadFile(filepath.Join(run, "agent-calls.jsonl")) //nolint:gosec // the test's own run folder
			rows := 0
			for row := range strings.Lines(string(text)) {
				rows++
				if !strings.Contains(row, test.message) || !strings.Contains(row, `"argv":["tap","10","20"]`) ||
					!strings.Contains(row, `"result":{"why":"app-exited"`) {
					t.Errorf("row %s", row)
				}
			}
			if rows != test.rows || int(python.calls.Load()-before) != test.legacy {
				t.Fatalf("%d rows (want %d), %d Python taps (want %d):\n%s", rows, test.rows, python.calls.Load()-before, test.legacy, text)
			}
		})
	}
}
