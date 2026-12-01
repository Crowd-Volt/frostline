package observeverbs

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"os"
	"path/filepath"
	"reflect"
	"slices"
	"strconv"
	"strings"
	"testing"

	"frostline/api/wire"
	"frostline/domain/principal"
	"frostline/ports"
)

// The crash section of a bundle is the autopsy of its run: the same engine, asked the same question as `frostline autopsy` asks, so
// the two cannot name different causes (these tests are the goldens of that section).

const redactFile = `{"a":"hush-hush-value"}`

// What `autopsy` asks the engine about a run, and what `report` asks about it, differ in no field the analysis reads.
func TestReportAsksTheEngineWhatAutopsyAsks(t *testing.T) {
	t.Parallel()
	svc := principal.Principal{Role: principal.RoleService}
	for _, c := range []struct {
		name, autopsyArgs, reportArgs string
		forwards                      bool
	}{
		{"a named run", `{"run":"r-live"}`, `{"out":"/tmp/o","run":"r-live"}`, false},
		{"the device's last run", `{}`, `{"out":"/tmp/o"}`, true},
		{"last, named as such", `{"run":"last"}`, `{"out":"/tmp/o","run":"last"}`, false},
	} {
		w := reportWorld()
		w.Secrets = []string{"live-box-secret-1"}
		asked := &fakeAutopsy{answer: ports.AutopsyAnswer{Result: []byte(autopsyResult)}}
		serveAutopsy(t, openWorld(w), w, asked, c.autopsyArgs, svc, false, wire.OutputJSON)
		engine := &fakeAutopsy{answer: ports.AutopsyAnswer{Result: []byte(autopsyResult)}}
		run := serveReportWith(t, openWorld(w), w, engine, c.reportArgs, svc, false, "")
		if !run.handed || len(asked.asked) != 1 || len(engine.asked) != 1 {
			t.Fatalf("%s: handed %v, autopsy asked %d, report asked %d", c.name, run.handed, len(asked.asked), len(engine.asked))
		}
		want, got := asked.asked[0], engine.asked[0]
		// the engine hides every value the box hides, and in a report the caller's --redact values too (none here)
		if !reflect.DeepEqual(want.Secrets, got.Secrets) || len(got.Secrets) == 0 {
			t.Errorf("%s: report gave the engine the secrets %q, autopsy %q", c.name, got.Secrets, want.Secrets)
		}
		want.Human = false
		if !reflect.DeepEqual(want, got) {
			t.Errorf("%s: report asked\n%+v\nautopsy asked\n%+v", c.name, got, want)
		}
		if (got.ForwardDir != "") != c.forwards || len(got.Active) == 0 || got.Human {
			t.Errorf("%s: asked %+v", c.name, got)
		}
	}
}

// The engine redacts with every value the bundle hides, the caller's --redact values too.
func TestReportGivesTheEngineTheValuesTheBundleHides(t *testing.T) {
	t.Parallel()
	w := reportWorld()
	w.Secrets = []string{"live-box-secret-1"}
	engine := &fakeAutopsy{answer: ports.AutopsyAnswer{Result: []byte(autopsyResult)}}
	run := serveReportWith(t, openWorld(w), w, engine, `{"out":"/tmp/o","run":"r-live","redact":"/r.json"}`, principal.Principal{Role: principal.RoleService}, false, redactFile)
	if !run.handed || len(engine.asked) != 1 {
		t.Fatalf("handed %v, asked %d", run.handed, len(engine.asked))
	}
	var seen []string
	for _, s := range engine.asked[0].Secrets {
		seen = append(seen, string(s))
	}
	plain := &fakeAutopsy{answer: ports.AutopsyAnswer{Result: []byte(autopsyResult)}}
	serveReportWith(t, openWorld(w), w, plain, `{"out":"/tmp/o","run":"r-live"}`, principal.Principal{Role: principal.RoleService}, false, "")
	var box []string
	for _, s := range plain.asked[0].Secrets {
		box = append(box, string(s))
	}
	if len(box) == 0 || !slices.Equal(seen, append(append([]string(nil), box...), "hush-hush-value")) {
		t.Errorf("the engine was given %q: want the box's %q and then the --redact value", seen, box)
	}
}

// The section is the engine's answer, indented as the bundle's other documents are, and scrubbed like every file of the bundle.
func TestReportCrashSectionIsTheEnginesAnswerScrubbed(t *testing.T) {
	t.Parallel()
	w := reportWorld()
	result := `{"ok":true,"cmd":"autopsy","schema_version":1,"run":{"name":"r-live"},"verdict":{"kind":"abort","summary":"it aborted near ` + secretToken + `"},"z":1,"a":[1,2]}`
	engine := &fakeAutopsy{answer: ports.AutopsyAnswer{Result: []byte(result)}}
	run := serveReportWith(t, openWorld(w), w, engine, `{"out":"/tmp/o","run":"r-live"}`, principal.Principal{Role: principal.RoleService}, false, "")
	doc, ok := run.bundle["r-live/crash/autopsy.json"]
	if !ok {
		t.Fatalf("no autopsy in the bundle: %v", names(run.bundle))
	}
	if strings.Contains(doc, secretToken) {
		t.Errorf("the autopsy gives away a secret: %s", doc)
	}
	var indented bytes.Buffer
	if err := json.Indent(&indented, []byte(strings.ReplaceAll(result, secretToken, "<redacted>")), "", " "); err != nil {
		t.Fatal(err)
	}
	if doc != indented.String() {
		t.Errorf("the crash section\n%s\nwant\n%s", doc, indented.String())
	}
	if strings.Index(doc, `"cmd"`) > strings.Index(doc, `"verdict"`) || strings.Index(doc, `"z"`) > strings.Index(doc, `"a"`) {
		t.Errorf("the engine's key order is lost: %s", doc)
	}
	if _, old := run.bundle["r-live/crash/doctor.json"]; old {
		t.Error("a doctor.json is still in the bundle")
	}
	if got := string(run.body["ips"]); got != "1" {
		t.Errorf("ips = %s: the crash reports are counted apart from the autopsy", got)
	}
}

// A bundle of what the run left is worth having when the analysis cannot be had: the section is missing, nothing else is.
func TestReportWithoutAnAutopsyStillBundlesTheRun(t *testing.T) {
	t.Parallel()
	w := reportWorld()
	full := serveReportWith(t, openWorld(w), w, &fakeAutopsy{answer: ports.AutopsyAnswer{Result: []byte(autopsyResult)}}, `{"out":"/tmp/o","run":"r-live"}`, principal.Principal{Role: principal.RoleService}, false, "")
	for name, engine := range map[string]ports.AutopsyEngine{
		"no engine":        nil,
		"a refusal":        &fakeAutopsy{answer: ports.AutopsyAnswer{Error: "permission", Message: "no"}},
		"not found":        &fakeAutopsy{answer: ports.AutopsyAnswer{Error: "not-found", Message: "no"}},
		"an unknown error": &fakeAutopsy{answer: ports.AutopsyAnswer{Error: "what"}},
		"a failure":        failingAutopsy{},
		"not an object":    &fakeAutopsy{answer: ports.AutopsyAnswer{Result: []byte(`nope`)}},
	} {
		run := serveReportWith(t, openWorld(w), w, engine, `{"out":"/tmp/o","run":"r-live"}`, principal.Principal{Role: principal.RoleService}, false, "")
		if !run.handed || string(run.body["ok"]) != "true" {
			t.Errorf("%s: answer %v", name, run.body)
			continue
		}
		var missing []string
		for file := range full.bundle {
			if _, has := run.bundle[file]; !has {
				missing = append(missing, file)
			}
		}
		if !slices.Equal(missing, []string{"r-live/crash/autopsy.json"}) || len(run.bundle) != len(full.bundle)-1 {
			t.Errorf("%s: the bundle lacks %v", name, missing)
		}
	}
}

type failingAutopsy struct{}

func (failingAutopsy) Analyze(context.Context, *ports.AutopsyRequest) (ports.AutopsyAnswer, error) {
	return ports.AutopsyAnswer{}, errors.New("boom")
}

// A run the caller may not read is refused before the engine is asked about it.
func TestReportNeverAsksTheEngineAboutARunTheCallerMayNotRead(t *testing.T) {
	t.Parallel()
	w := reportWorld()
	w.Owners["r-live"] = "alice"
	engine := &fakeAutopsy{answer: ports.AutopsyAnswer{Result: []byte(autopsyResult)}}
	bob := principal.Principal{Role: principal.RoleMember, Account: "bob"}
	for _, args := range []string{`{"out":"/tmp/o","run":"r-live"}`, `{"out":"/tmp/o"}`} {
		if run := serveReportWith(t, openWorld(w), w, engine, args, bob, true, ""); run.handed {
			t.Errorf("bob got a bundle for %s", args)
		}
	}
	if len(engine.asked) != 0 {
		t.Errorf("the engine was asked %d times", len(engine.asked))
	}
	alice := principal.Principal{Role: principal.RoleMember, Account: "alice"}
	if run := serveReportWith(t, openWorld(w), w, engine, `{"out":"/tmp/o","run":"r-live"}`, alice, true, ""); !run.handed || len(engine.asked) != 1 {
		t.Errorf("the owner: handed %v, asked %d", run.handed, len(engine.asked))
	}
}

// A member whose device's last run is another member's is offered no bundle of it, not of their own newest run in its place with
// that session's evidence: the answer names their run, and the engine is not asked.
func TestReportOfAMembersLastRunNeverCarriesAnotherMembersSession(t *testing.T) {
	t.Parallel()
	w := reportWorld()
	w.World["runs/r-bob"] = reviewWorld(map[string]string{"x": "/"}).World["x"]
	w.Owners["r-live"], w.Owners["r-bob"] = "alice", "bob"
	engine := &fakeAutopsy{answer: ports.AutopsyAnswer{Result: []byte(autopsyResult)}}
	bob := principal.Principal{Role: principal.RoleMember, Account: "bob"}
	run := serveReportWith(t, openWorld(w), w, engine, `{"out":"/tmp/o"}`, bob, true, "")
	if run.handed || len(engine.asked) != 0 || string(run.body["error"]) != `"not-found"` || !strings.Contains(string(run.body["newest_run"]), "r-bob") {
		t.Errorf("handed %v, asked %d, answer %v", run.handed, len(engine.asked), run.body)
	}
}

func names(m map[string]string) []string {
	var out []string
	for name := range m {
		out = append(out, name)
	}
	slices.Sort(out)
	return out
}

// The corpus of the autopsy engine (adapters/autopsy/testdata/cases: what the Python answered, case by case, which the Go engine
// answers the same) is the set of documents this section carries. Whatever the engine answers, the bundle holds as that document:
// valid JSON, in its key order, with only what the scrubber hides changed.
func TestReportCarriesEveryRecordedAutopsyAsItWas(t *testing.T) {
	t.Parallel()
	corpus := filepath.Join("..", "..", "..", "adapters", "autopsy", "testdata", "cases")
	dirs, err := filepath.Glob(filepath.Join(corpus, "*"))
	if err != nil || len(dirs) < 100 {
		t.Fatalf("the corpus is missing: %d cases, %v", len(dirs), err)
	}
	carried := 0
	for _, dir := range dirs {
		var want struct {
			Result json.RawMessage `json:"result"`
		}
		readJSONFile(t, filepath.Join(dir, "want.json"), &want)
		if len(want.Result) == 0 {
			continue // a refusal: the section is left out, as TestReportWithoutAnAutopsyStillBundlesTheRun shows
		}
		var compact bytes.Buffer
		if err := json.Compact(&compact, want.Result); err != nil {
			t.Fatal(err)
		}
		w := reportWorld()
		engine := &fakeAutopsy{answer: ports.AutopsyAnswer{Result: compact.Bytes()}}
		run := serveReportWith(t, openWorld(w), w, engine, `{"out":"/tmp/o","run":"r-live"}`, principal.Principal{Role: principal.RoleService}, false, "")
		doc, ok := run.bundle["r-live/crash/autopsy.json"]
		if !ok {
			t.Errorf("%s: no autopsy in the bundle", filepath.Base(dir))
			continue
		}
		carried++
		var indented bytes.Buffer
		if err := json.Indent(&indented, compact.Bytes(), "", " "); err != nil {
			t.Fatal(err)
		}
		if doc != indented.String() && !scrubbedOnly(doc, indented.String()) {
			t.Errorf("%s: the bundle's autopsy is not the engine's answer:\n%s", filepath.Base(dir), firstLineDiff(doc, indented.String()))
		}
	}
	if carried < 300 {
		t.Errorf("only %d of the recorded autopsies were carried", carried)
	}
}

// scrubbedOnly says the document is the answer with some values replaced by the mark, line for line, and still valid JSON.
func scrubbedOnly(doc, answer string) bool {
	if !json.Valid([]byte(doc)) {
		return false
	}
	got, want := strings.Split(doc, "\n"), strings.Split(answer, "\n")
	if len(got) != len(want) {
		return false
	}
	for i := range got {
		if got[i] != want[i] && !strings.Contains(got[i], "<redacted") {
			return false
		}
	}
	return true
}

func firstLineDiff(got, want string) string {
	g, w := strings.Split(got, "\n"), strings.Split(want, "\n")
	for i := range min(len(g), len(w)) {
		if g[i] != w[i] {
			return "line " + strconv.Itoa(i+1) + ":\n got  " + g[i] + "\n want " + w[i]
		}
	}
	return "lengths differ: " + strconv.Itoa(len(g)) + " lines, want " + strconv.Itoa(len(w))
}

func readJSONFile(t *testing.T, path string, into any) {
	t.Helper()
	data, err := os.ReadFile(path) //nolint:gosec // a corpus file of this repository
	if err != nil {
		t.Fatal(err)
	}
	if err := json.Unmarshal(data, into); err != nil {
		t.Fatalf("%s: %v", path, err)
	}
}
