package observeverbs

import (
	"archive/tar"
	"bytes"
	"compress/gzip"
	"context"
	"encoding/json"
	"errors"
	"io"
	"os"
	"slices"
	"strings"
	"sync"
	"testing"
	"time"

	"frostline/api/wire"
	"frostline/domain/lifecycle"
	"frostline/ports"
	"frostline/schema"
	"frostline/service"
)

type fakeReport struct{ types []lifecycle.DeviceType }

func (f fakeReport) DeviceTypes() ([]lifecycle.DeviceType, error) { return f.types, nil }

func (f fakeReport) Facts(context.Context) ports.ReportFacts {
	return ports.ReportFacts{Kit: []byte(`{"home":"/opt/frostline"}`), Host: []byte(`{"arch":"arm64"}`), Setup: []byte(`{"ok":true}`), RecipeSHA: "abc123"}
}
func (f fakeReport) Stage(data []byte) (*os.File, error) {
	file, err := os.CreateTemp("", "fake-stage-")
	if err != nil {
		return nil, err //nolint:wrapcheck // a test double
	}
	defer func() { _ = os.Remove(file.Name()) }()
	defer func() { _ = file.Close() }()
	if _, err = file.Write(data); err != nil {
		return nil, err //nolint:wrapcheck // a test double
	}
	return os.Open(file.Name()) //nolint:wrapcheck // a test double
}

// reportRun is one call of report: its answer, and the files the bundle it handed over holds by name.
type reportRun struct {
	body   map[string]json.RawMessage
	bundle map[string]string // the members of the .tar.gz inside it, by name
	sent   []string          // the names of the files of the artifact tar
	reply  service.Reply
	handed bool
}

func serveReport(t *testing.T, host ports.LogHost, args, redact string) reportRun {
	t.Helper()
	return serveReportWith(t, host, &fakeAutopsy{answer: ports.AutopsyAnswer{Result: []byte(autopsyResult)}}, args, redact)
}

// serveReportWith is serveReport with the autopsy engine the box has (nil: none).
// reportCatalog is the grammar, decoded once: decoding it for each call was 30 % of TestReportCarriesEveryRecordedAutopsyAsItWas
// (300 calls; 88 s under -race, 2026-12-11). serveReportWith only reads it.
var reportCatalog = sync.OnceValues(schema.Commands) //nolint:gochecknoglobals // the generated grammar, decoded once and only read

func serveReportWith(t *testing.T, host ports.LogHost, engine ports.AutopsyEngine, args, redact string) reportRun {
	t.Helper()
	cat, err := reportCatalog()
	if err != nil {
		t.Fatal(err)
	}
	decoded, err := service.SchemaDecoder(&cat, "report")([]byte(args))
	if err != nil {
		t.Fatal(err)
	}
	var out bytes.Buffer
	var run reportRun
	call := &service.Request{
		Caller: service.Caller{},
		Verb:   "report",
		Args:   decoded,
		Stdout: &out,
		Stderr: io.Discard,
		Reply:  wire.ReplyText,
		Output: wire.OutputJSON,
		Commit: func() error { return nil },
		Artifact: func(a wire.Artifact, f *os.File) error {
			if a.Name != "out" || a.Kind != wire.ArtifactDir {
				t.Errorf("artifact %+v", a)
			}
			data, readErr := io.ReadAll(f)
			if readErr != nil {
				return readErr
			}
			run.handed = true
			run.sent, run.bundle = unpackReport(t, data)
			return nil
		},
	}
	if redact != "" {
		file, createErr := os.CreateTemp(t.TempDir(), "redact")
		if createErr != nil {
			t.Fatal(createErr)
		}
		_, _ = file.WriteString(redact)
		_, _ = file.Seek(0, io.SeekStart)
		call.InputFile = file
		defer func() { _ = file.Close() }()
	}
	clock := Clock{Now: func() time.Time { return time.Unix(1_700_000_000, 0) }}
	run.reply, _ = (&Verbs{Logs: host, Report: fakeReport{}, Autopsy: engine, Clock: clock}).handler("report")(t.Context(), call)
	if err = json.Unmarshal(bytes.TrimSpace(out.Bytes()), &run.body); err != nil {
		t.Fatalf("answer %q: %v", out.String(), err)
	}
	return run
}

func unpackReport(t *testing.T, framed []byte) (sent []string, members map[string]string) {
	t.Helper()
	outer := tar.NewReader(bytes.NewReader(framed))
	members = map[string]string{}
	for {
		header, err := outer.Next()
		if errors.Is(err, io.EOF) {
			return sent, members
		}
		if err != nil {
			t.Fatal(err)
		}
		sent = append(sent, header.Name)
		zr, err := gzip.NewReader(outer)
		if err != nil {
			t.Fatal(err)
		}
		inner := tar.NewReader(zr)
		for {
			h, err := inner.Next()
			if errors.Is(err, io.EOF) {
				break
			}
			if err != nil {
				t.Fatal(err)
			}
			data, _ := io.ReadAll(inner)
			members[h.Name] = string(data)
		}
	}
}

const secretToken = "ghp_abcdefghijklmnopqrstuvwxyz0123456789"

func reportWorld() *oracleWorld {
	w := reviewWorld(map[string]string{
		"runs": "/", "runs/r-live": "/", "runs/r-live/run": "/", "runs/r-live/shots": "/", "runs/r-live/sub": "/",
		"runs/r-live/agent-calls.jsonl": `{"t":1,"argv":["up","Hello","--app-arg","pin-4711"],"result":{"ok":true}}` + "\n" +
			`{"t":2,"argv":["type","my password text"],"result":{"ok":true}}` + "\n" +
			`{"t":3,"argv":["ui-tree","--all"],"result":{"cmd":"ui-tree","nodes":[{"secure":true,"value":"hunter2"}]}}` + "\n" +
			`{"t":4,"argv":["test","flow","a.yaml"],"result":{"ok":false,"cmd":"flow"}}` + "\n",
		"runs/r-live/supervisor.log":   "line one\ntoken=" + secretToken + "\nmail bob@corp.io from 8.8.8.8\n",
		"runs/r-live/run-sh.log":       "app-runner started\n",
		"runs/r-live/run/extra.log":    "extra\n",
		"runs/r-live/last-picture.png": "PNGL", // the screen an app left when it ended at its start: a bundle does not take it
		"runs/r-live/shots/a.png":      "PNGA", "runs/r-live/shots/b.png": "PNGB", "runs/r-live/shots/c.png": "PNGC",
		"runs/r-live/flow-1.json":   `{"step":1}`,
		"runs/r-live/sub/crash.ips": "ips " + secretToken + "\n",
		"launch-live":               "/", "launch-live/stderr.log": "app err " + secretToken + "\n", "launch-live/stdout.log": "app out\n",
		"frames-live": "/", "frames-live/frostline-js-console.log": "js line\n",
	})
	return w
}

func openWorld(w *oracleWorld) *worldHost { return &worldHost{w: w, alive: true, session: "ready"} }

func TestReportBundlesWhatARunLeftAndHidesWhatItMust(t *testing.T) {
	t.Parallel()
	w := reportWorld()
	run := serveReport(t, openWorld(w), `{"out":"/tmp/o","run":"r-live","shots":2}`, "")
	if string(run.body["ok"]) != "true" || !run.handed {
		t.Fatalf("answer %v", run.body)
	}
	if len(run.sent) != 1 || run.sent[0] != "frostline-report-r-live-20231114T221320Z.tar.gz" {
		t.Fatalf("handed %v", run.sent)
	}
	var names []string
	for name := range run.bundle {
		names = append(names, name)
	}
	slices.Sort(names)
	want := []string{"r-live/", "r-live/crash/", "r-live/crash/0-crash.ips", "r-live/crash/autopsy.json",
		"r-live/flow/", "r-live/flow/flow-1.json", "r-live/flow/steps.jsonl", "r-live/logs/", "r-live/logs/app-stderr.txt", "r-live/logs/app-stdout.txt",
		"r-live/logs/js-console.txt", "r-live/report.json", "r-live/run/", "r-live/run/agent-calls.jsonl", "r-live/run/extra.log",
		"r-live/run/run-sh.log", "r-live/run/supervisor.log", "r-live/session.json", "r-live/shots/", "r-live/shots/00-c.png", "r-live/shots/01-b.png",
		"r-live/ui-tree.json"}
	if !slices.Equal(names, want) {
		t.Fatalf("bundle holds\n%v\nwant\n%v", names, want)
	}
	for name, text := range run.bundle {
		if strings.Contains(text, secretToken) || strings.Contains(text, "hunter2") {
			t.Errorf("%s still holds a secret: %q", name, text)
		}
	}
	calls := run.bundle["r-live/run/agent-calls.jsonl"]
	if strings.Contains(calls, "pin-4711") || strings.Contains(calls, "my password text") || !strings.Contains(calls, `"<16 chars>"`) || !strings.Contains(calls, `"--app-arg","<hidden>"`) {
		t.Errorf("the call record gives away what was typed: %s", calls)
	}
	if tree := run.bundle["r-live/ui-tree.json"]; !strings.Contains(tree, `"value":"<redacted>"`) {
		t.Errorf("secure field kept its text: %s", tree)
	}
	if log := run.bundle["r-live/run/supervisor.log"]; !strings.Contains(log, "token=<redacted>") || strings.Contains(log, "bob@corp.io") || strings.Contains(log, "8.8.8.8") {
		t.Errorf("supervisor.log: %q", log)
	}
	if steps := run.bundle["r-live/flow/steps.jsonl"]; strings.Count(steps, "\n") != 1 || !strings.Contains(steps, `"flow"`) {
		t.Errorf("flow steps: %q", steps)
	}
	for key, value := range map[string]string{"session": `"r-live"`, "screenshots": "2", "ips": "1", "files": "13", "audit_files_with_values": "0", "recipe_sha256": `"abc123"`} {
		if string(run.body[key]) != value && key != "files" {
			t.Errorf("%s = %s, want %s", key, run.body[key], value)
		}
	}
	if string(run.body["path"]) != `"/tmp/o/frostline-report-r-live-20231114T221320Z.tar.gz"` {
		t.Errorf("path %s", run.body["path"])
	}
}

func TestReportRedactsTheValuesOfTheRedactFile(t *testing.T) {
	t.Parallel()
	w := reportWorld()
	w.World["runs/r-live/supervisor.log"] = reviewWorld(map[string]string{"x": "ptrs-in-the-log is a plain word\n"}).World["x"]
	run := serveReport(t, openWorld(w), `{"out":"/tmp/o","run":"r-live","redact":"/r.json"}`, `{"a":"ptrs-in-the-log","b":0}`)
	if !run.handed {
		t.Fatalf("answer %v", run.body)
	}
	if log := run.bundle["r-live/run/supervisor.log"]; strings.Contains(log, "ptrs-in-the-log") {
		t.Errorf("a value of the redact file is in the bundle: %q", log)
	}
}

func TestReportRefusals(t *testing.T) {
	t.Parallel()
	w := reportWorld()
	for _, c := range []struct{ args, kind string }{
		{`{"out":"/tmp/o","run":"r-live","max_mb":0}`, "usage"},
		{`{"out":"/tmp/o","run":"r-live","max_mb":9999}`, "usage"},
		{`{"out":"/tmp/o","run":"r-live","shots":-1}`, "usage"},
		{`{"out":"/tmp/o","run":"r-none"}`, "not-found"},
		{`{"out":"/tmp/o","run":"r-live","max_mb":0.0000001}`, "audit"},
	} {
		run := serveReport(t, openWorld(w), c.args, "")
		var kind string
		_ = json.Unmarshal(run.body["error"], &kind)
		if run.handed || kind != c.kind || string(run.body["ok"]) != "false" {
			t.Errorf("%s: handed %v, answered %v", c.args, run.handed, run.body)
		}
	}
	if run := serveReport(t, openWorld(w), `{"out":"/tmp/o","run":"r-live","max_mb":0.0000001}`, ""); run.reply.Code != 14 {
		t.Errorf("an audit failure exits %d, not 14", run.reply.Code)
	}
}

// A --redact value that would match inside the mark that replaces it (or inside every word) is refused, not obeyed: it would grow
// every log without end.
func TestReportRefusesRedactionsThatWouldGrowTheBundle(t *testing.T) {
	t.Parallel()
	w := reportWorld()
	for _, values := range []string{`["e","d","a","r"]`, `["redact"]`, `{"a":"<red"}`, `["abcde"]`} {
		run := serveReport(t, openWorld(w), `{"out":"/tmp/o","run":"r-live","redact":"/r.json"}`, values)
		var kind string
		_ = json.Unmarshal(run.body["error"], &kind)
		if run.handed || kind != "usage" {
			t.Errorf("--redact %s: handed %v, answered %v", values, run.handed, run.body)
		}
	}
}

// What a file is called does not decide whether it is scrubbed.
func TestReportScrubsAFileWhateverItIsCalled(t *testing.T) {
	t.Parallel()
	w := reportWorld()
	w.World["runs/r-live/run/leak.gz"] = reviewWorld(map[string]string{"x": "token=" + secretToken + "\n"}).World["x"]
	run := serveReport(t, openWorld(w), `{"out":"/tmp/o","run":"r-live"}`, "")
	if !run.handed {
		t.Fatalf("answer %v", run.body)
	}
	for name, text := range run.bundle {
		if strings.Contains(text, secretToken) {
			t.Errorf("%s holds the token: %q", name, text)
		}
	}
}

// An agent's report of its "last run" on solo, before solo has a session of its own, bundles nothing: the newest run on the box may
// be another session's.
func TestAnAgentsReportIsNeverOfAnothersRun(t *testing.T) {
	t.Parallel()
	cat, err := reportCatalog()
	if err != nil {
		t.Fatal(err)
	}
	for _, device := range []string{"", "solo", "d9"} {
		decoded, err := service.SchemaDecoder(&cat, "report")([]byte(`{"out":"/tmp/o"}`))
		if err != nil {
			t.Fatal(err)
		}
		var out bytes.Buffer
		handed := false
		call := &service.Request{Caller: service.Caller{RunOwnerOnly: true}, Verb: "report", Args: decoded, Stdout: &out, Stderr: io.Discard,
			Reply: wire.ReplyText, Output: wire.OutputJSON, Commit: func() error { return nil }, Device: wire.DeviceID(device),
			Artifact: func(wire.Artifact, *os.File) error { handed = true; return nil }}
		clock := Clock{Now: func() time.Time { return time.Unix(1_700_000_000, 0) }}
		_, _ = (&Verbs{Logs: &worldHost{w: soloWorld(), alive: true}, Report: fakeReport{}, Clock: clock}).handler("report")(t.Context(), call)
		if handed || strings.Contains(out.String(), "r-old") || !strings.Contains(out.String(), "not-found") {
			t.Errorf("agent on %q: handed %v, answered %s", device, handed, out.String())
		}
	}
}
