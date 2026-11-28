package main

import (
	"context"
	"encoding/json"
	"os"
	"os/exec"
	"path/filepath"
	"slices"
	"strings"
	"testing"

	"frostline/adapters/hostfacts"
	"frostline/domain/model"
	"frostline/service"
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
	uid, _, _ := me(t)
	owners := testOwners(t)
	native := map[string]service.Handler{
		"look": func(ctx context.Context, c *service.Call) service.Outcome {
			return renderObservationFailure(c, lookLabels(ctx, c, state, uid, owners, &lookHistory{}, nil))
		},
		"screenshot": func(_ context.Context, c *service.Call) service.Outcome {
			c.LogResult = json.RawMessage(`{"cmd":"screenshot","path":"/p.png","w":402,"_presented":"raw","ok":true}`)
			_, _ = c.Stdout.Write([]byte("saved\n"))
			return service.Outcome{Started: true}
		},
		"status": func(context.Context, *service.Call) service.Outcome { return service.Outcome{Started: true} },
	}
	b := newBoxWith(t, false, 0, native)
	state = b.state
	run := filepath.Join(state, "runs", "r1")
	must(t, os.MkdirAll(run, 0o700))
	device := filepath.Join(state, "frostline-agent", "devices", "d1")
	must(t, os.MkdirAll(device, 0o700))
	must(t, os.WriteFile(filepath.Join(device, "session.json"),
		[]byte(`{"id":"s1","state":"relaunching","run":"`+run+`","time_scale":{"n":4}}`), 0o600))

	for _, verb := range []string{"look", "screenshot", "status"} {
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
		Report string `json:"report"`
		Calls  struct {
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
	if read.Calls.Count != 3 || read.Calls.Failed != 1 {
		t.Fatalf("run show counts %+v", read.Calls)
	}
	var verbs []string
	for _, c := range read.Calls.Last {
		verbs = append(verbs, c.Verb)
	}
	if !slices.Equal(verbs, []string{"look", "screenshot", "ui-tree"}) || read.Calls.Last[0].Error != "no-session" || !read.Calls.Last[1].OK {
		t.Fatalf("run show lists %+v", read.Calls.Last)
	}
	rows := transcriptRows(t, read.Report)
	if len(rows) != 3 {
		t.Fatalf("report carries %q", read.Report)
	}
	for _, row := range rows {
		if row.T <= 0 || row.Result["cmd"] != row.Argv[0] || row.Result["ok"] == nil {
			t.Errorf("row %+v is not shaped as the others", row)
		}
		if _, ok := row.Result["ms"].(float64); !ok {
			t.Errorf("row %+v has no ms", row)
		}
	}
	for _, row := range rows[:2] { // the scaled device's Go rows also say the app's time
		if row.Result["time_scale"] != 4.0 || row.Result["app_ms"] == nil {
			t.Errorf("row %+v does not say its app time", row)
		}
	}
	if _, kept := rows[1].Result["_presented"]; kept || rows[1].Result["path"] != "/p.png" {
		t.Errorf("screenshot row %+v", rows[1])
	}
}

// A device with no session record has no run and no row, and a transcript that is a link is never written through.
func TestTheTranscriptWritesOnlyIntoTheSessionRun(t *testing.T) {
	t.Parallel()
	uid, _, _ := me(t)
	state := t.TempDir()
	must(t, os.Chmod(state, 0o700)) //nolint:gosec // owner-only state root for the pinned-directory check
	log := hostfacts.RunCalls{State: state, UID: uid}
	row := func(model.TimeScale) []byte { return []byte(`{}`) }
	must(t, os.MkdirAll(filepath.Join(state, "frostline-agent"), 0o700))
	must(t, log.RecordCall(t.Context(), "", row))
	run := filepath.Join(state, "runs", "r1")
	must(t, os.MkdirAll(run, 0o700))
	record := filepath.Join(state, "frostline-agent", "session.json")
	must(t, os.WriteFile(record, []byte(`{"state":"ended","run":"`+run+`"}`), 0o600))
	elsewhere := filepath.Join(t.TempDir(), "elsewhere")
	must(t, os.WriteFile(elsewhere, nil, 0o600))
	transcript := filepath.Join(run, "agent-calls.jsonl")
	must(t, os.Symlink(elsewhere, transcript))
	if err := log.RecordCall(t.Context(), "", row); err == nil {
		t.Fatal("a linked transcript was accepted")
	}
	if body, err := os.ReadFile(elsewhere); err != nil || len(body) != 0 { //nolint:gosec // a test file
		t.Fatalf("the link was written through: %q %v", body, err)
	}
	must(t, os.Remove(transcript))
	must(t, log.RecordCall(t.Context(), "", row))
	must(t, log.RecordCall(t.Context(), "", row))
	if body, err := os.ReadFile(transcript); err != nil || string(body) != "{}\n{}\n" { //nolint:gosec // a test file
		t.Fatalf("transcript %q %v", body, err)
	}
	must(t, os.WriteFile(record, []byte(`{"state":"ready","run":"`+t.TempDir()+`"}`), 0o600))
	if err := log.RecordCall(t.Context(), "", row); err == nil {
		t.Fatal("a run outside the host runs folder was accepted")
	}
}
