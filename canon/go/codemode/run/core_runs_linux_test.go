//go:build linux

package run

import (
	"context"
	"encoding/json"
	"os"
	"path/filepath"
	"slices"
	"sort"
	"strconv"
	"strings"
	"testing"
	"time"

	"frostline/codemode/runjson"
)

// test_agent_runs: d.run.show() and d.run.list() of an agent session with no scoped token give only its own
// session's last run, by the rule the Go core applies to an agent's logs and report. The cases are the file the core's tests
// read too (service/verbs/observe/testdata/agent_runs.json). A scoped token keeps its own rule: the runs made on its device, by
// name too.

type arRunCase struct {
	Ask     *string         `json:"ask"`
	Record  *string         `json:"record"`
	Want    runjson.Object  `json:"-"`
	Case    string          `json:"case"`
	Device  string          `json:"device"`
	RawWant json.RawMessage `json:"want"`
	Runs    []string        `json:"runs"`
	List    []string        `json:"list"`
	HasList bool            `json:"-"`
}

type arRunCases struct {
	Runs  []string          `json:"runs"`
	Cases []json.RawMessage `json:"cases"`
}

func arLoadRunCases(t *testing.T) []*arRunCase {
	t.Helper()
	data, err := os.ReadFile("../../service/verbs/observe/testdata/agent_runs.json")
	if err != nil {
		t.Fatal(err)
	}
	var file arRunCases
	if err = json.Unmarshal(data, &file); err != nil {
		t.Fatal(err)
	}
	cases := make([]*arRunCase, 0, len(file.Cases))
	for _, raw := range file.Cases {
		c := &arRunCase{}
		if err = json.Unmarshal(raw, c); err != nil {
			t.Fatal(err)
		}
		var keys map[string]json.RawMessage
		if err = json.Unmarshal(raw, &keys); err != nil {
			t.Fatal(err)
		}
		_, c.HasList = keys["list"]
		if _, given := keys["runs"]; !given {
			c.Runs = file.Runs
		}
		c.Want, _ = runjson.DecodeObject(c.RawWant)
		cases = append(cases, c)
	}
	return cases
}

// arInternal are the kit's own launches, not the caller's (frostline_runs.INTERNAL).
var arInternal = []string{"prewarm-", "bgcache-", "prewarm-order-", "lsprep-", "cache-"} //nolint:gochecknoglobals // a constant list

func arIsInternal(name string) bool {
	for _, prefix := range arInternal {
		if strings.HasPrefix(name, prefix) {
			return true
		}
	}
	return false
}

// arBox is the box's run folders and the call device's session record, and a `frostline` client answering run show and run
// list over them as the core does (frostline_runs.resolve and list_runs).
type arBox struct {
	t      *testing.T
	record runjson.Object
	runs   string
	calls  [][]string
}

func arNewBox(t *testing.T, folder string, runs []string, record *string, device string) *arBox {
	t.Helper()
	box := &arBox{t: t, runs: filepath.Join(folder, "runs")}
	if err := os.Mkdir(box.runs, 0o700); err != nil {
		t.Fatal(err)
	}
	for age, name := range runs { // newest first
		if err := os.Mkdir(filepath.Join(box.runs, name), 0o700); err != nil {
			t.Fatal(err)
		}
		stamp := time.Now().Add(-time.Duration(10*(age+1)) * time.Second)
		if err := os.Chtimes(filepath.Join(box.runs, name), stamp, stamp); err != nil {
			t.Fatal(err)
		}
	}
	if record != nil {
		if device == "" {
			device = "solo"
		}
		box.record = runjson.Object{"run": filepath.Join(box.runs, *record), "device": device}
	}
	return box
}

func arIsDir(path string) bool {
	info, err := os.Stat(path)
	if err != nil {
		return false
	}
	return info.IsDir()
}

func (box *arBox) list(limit int) []any {
	entries, _ := os.ReadDir(box.runs)
	type dated struct {
		stamp time.Time
		name  string
	}
	found := make([]dated, 0, len(entries))
	for _, entry := range entries {
		info, err := entry.Info()
		if err != nil || !entry.IsDir() || strings.HasPrefix(entry.Name(), ".") || arIsInternal(entry.Name()) {
			continue
		}
		found = append(found, dated{info.ModTime(), entry.Name()})
	}
	sort.Slice(found, func(i, j int) bool { return found[i].stamp.After(found[j].stamp) })
	rows := []any{}
	for _, d := range found[:min(limit, len(found))] {
		rows = append(rows, runjson.Object{"run": d.name, "path": filepath.Join(box.runs, d.name)})
	}
	return rows
}

func (box *arBox) resolve(name string) (string, string) {
	if name == "" || name == "last" {
		if box.record != nil {
			run := runjson.Text(box.record["run"])
			if arIsDir(run) && !arIsInternal(filepath.Base(run)) {
				return run, "this device's last session"
			}
		}
		if rows := box.list(1); len(rows) > 0 {
			return runjson.Text(rows[0].(runjson.Object)["path"]), "the newest run record" //nolint:forcetypeassert // list's rows
		}
		return "", "no run records yet"
	}
	path := name
	if !filepath.IsAbs(path) {
		path = filepath.Join(box.runs, name)
	}
	if arIsDir(path) && filepath.Dir(path) == box.runs {
		return path, "named"
	}
	return "", "no run named " + name
}

func (box *arBox) answer(argv []string) jsonValue {
	box.calls = append(box.calls, argv)
	words := slices.DeleteFunc(slices.Clone(argv), func(w string) bool { return w == "--json" })
	if words[0] == "--device" {
		words = words[2:]
	}
	if slices.Equal(words[:2], []string{"run", "show"}) {
		name := ""
		if len(words) > 2 {
			name = words[2]
		}
		found, how := box.resolve(name)
		if found == "" {
			return runjson.Object{"ok": false, "cmd": "run", "error": "not-found", "message": how, "next": "frostline run list"}
		}
		return runjson.Object{"ok": true, "cmd": "run", "run": filepath.Base(found), "found_by": how, "state": "ended"}
	}
	if words[0] != "run" || !slices.Contains(words, "list") { // a scoped list puts its --limit first (list_limit)
		box.t.Errorf("the box was asked %q", words)
		return runjson.Object{"ok": false}
	}
	limit := 20
	for _, w := range words {
		if value, cut := strings.CutPrefix(w, "--limit="); cut {
			limit, _ = strconv.Atoi(value)
		}
	}
	rows := box.list(limit)
	return runjson.Object{"ok": true, "cmd": "run", "runs": rows, "count": len(rows)}
}

func arRunAnswer(t *testing.T, c *arRunCase, path string) (runjson.Object, *arBox) {
	t.Helper()
	box := arNewBox(t, t.TempDir(), c.Runs, c.Record, c.Device)
	b, err := NewBroker(&BrokerOptions{Caller: &fakeCaller{reply: box.answer}, RunID: "r-agent", Device: c.Device, State: t.TempDir()})
	if err != nil {
		t.Fatal(err)
	}
	options := runjson.Object{}
	if c.Ask != nil && path == "run.show" {
		options["name"] = *c.Ask
	}
	return b.HandleValue(context.Background(), runjson.Object{"op": "device", "args": runjson.Object{"path": path, "options": options}}), box
}

func arRunCheck(t *testing.T, c *arRunCase) {
	t.Helper()
	reply, box := arRunAnswer(t, c, "run.show")
	if run, has := c.Want["run"]; has {
		if reply["ok"] != true || reply["run"] != run {
			t.Fatalf("%s: %v, want run %v", c.Case, reply, run)
		}
	} else {
		for _, key := range []string{"error", "message", "next"} {
			if reply["ok"] != false || reply[key] != c.Want[key] {
				t.Fatalf("%s: %v, want %v", c.Case, reply, c.Want)
			}
		}
	}
	if c.Ask != nil {
		for _, argv := range box.calls {
			if argv[len(argv)-1] == *c.Ask {
				t.Fatalf("%s: a named run reached the client: %q", c.Case, argv)
			}
		}
	}
	if c.HasList {
		listed, _ := arRunAnswer(t, c, "run.list")
		if listed["ok"] != true {
			t.Fatalf("%s: list %v", c.Case, listed)
		}
		rows, _ := listed["runs"].([]any)
		names := []string{}
		for _, row := range rows {
			names = append(names, runjson.Text(row.(runjson.Object)["run"])) //nolint:forcetypeassert // the broker's rows
		}
		if count, isInt := runjson.Int(listed["count"]); !slices.Equal(names, c.List) || !isInt || int(count) != len(c.List) {
			t.Fatalf("%s: listed %v, want %q", c.Case, listed, c.List)
		}
	}
}

func arRunCasesNamed(t *testing.T, names ...string) []*arRunCase {
	t.Helper()
	cases := arLoadRunCases(t)
	var chosen []*arRunCase
	for _, c := range cases {
		if slices.Contains(names, c.Case) {
			chosen = append(chosen, c)
		}
	}
	if len(chosen) != len(names) {
		t.Fatalf("found %d of %q", len(chosen), names)
	}
	return chosen
}

// The newest run on the box is another agent session's: never read as this session's last run, nor listed.
func TestWithNoSessionRecordOfItsOwnTheLastRunIsNotFound(t *testing.T) {
	for _, c := range arRunCasesNamed(t, "no session record of its own", "no session record of its own, on a named device",
		"a record whose run folder is gone", "a record that names a kit launch") {
		arRunCheck(t, c)
		if reply, _ := arRunAnswer(t, c, "run.show"); strings.Contains(string(runjson.Encode(reply)), "r-other-agent") {
			t.Fatalf("%s: %v", c.Case, reply)
		}
	}
}

func TestItsOwnSessionsRunIsReadAndListed(t *testing.T) {
	for _, c := range arRunCasesNamed(t, "its own session's run", "its own session's run, on a named device") {
		arRunCheck(t, c)
	}
}

func TestAnotherSessionsRunIsRefusedByName(t *testing.T) {
	for _, c := range arRunCasesNamed(t, "another session's run by name", "another session's run by name, with no record of its own") {
		arRunCheck(t, c)
	}
}

// The Go core's tests read the same file: a case one side answers otherwise fails there or here.
func TestEveryAgentRunCaseIsAnsweredAsTheGoCoreAnswersIt(t *testing.T) {
	cases := arLoadRunCases(t)
	if len(cases) < 8 {
		t.Fatalf("only %d cases", len(cases))
	}
	for _, c := range cases {
		arRunCheck(t, c)
	}
}

// arScoped is a broker of a token pinned to d2 over a box whose session record of r-new names another device: the device's last
// session is r-old, an older run.
func arScoped(t *testing.T) (*Broker, *arBox) {
	t.Helper()
	root := t.TempDir()
	t.Setenv("XDG_STATE_HOME", root)
	t.Setenv("FROSTLINE_SERVE_SPOOL", filepath.Join(root, "spool"))
	t.Setenv("FROSTLINE_SERVE_HOME", filepath.Join(root, "conf"))
	record := "r-new"
	box := arNewBox(t, root, []string{"r-new", "r-old", "r-other"}, &record, "d2")
	madeOn := map[string]string{"r-new": "d9", "r-old": "d2", "r-other": "d9"}
	answer := func(argv []string) jsonValue {
		if argv[0] == "--json" {
			return box.answer(argv)
		}
		// the policy's own run show NAME --json: its path, whose run record says which device made it
		name := argv[slices.Index(argv, "show")+1]
		if strings.HasPrefix(name, "r-gone") { // no such run on the account
			return runjson.Object{"ok": false, "error": "not-found"}
		}
		if name == "last" {
			name = "r-old" // the CLI's last run of d2
		}
		return runjson.Object{"ok": true, "path": filepath.Join(box.runs, name)}
	}
	runSession := func(_ context.Context, runID string) (runjson.Object, bool) {
		device, made := madeOn[runID]
		return runjson.Object{"device": device}, made
	}
	token := runjson.Object{"scopes": []any{"drive"}, "devices": []any{"d2"}, "name": "scoped", "hash": strings.Repeat("d", 64)}
	b, err := NewBroker(&BrokerOptions{Caller: &fakeCaller{reply: answer}, RunID: "r-token", Device: "d2", Token: token, State: root,
		RunSession: runSession})
	if err != nil {
		t.Fatal(err)
	}
	return b, box
}

func arCall(b *Broker, path string, options runjson.Object) runjson.Object {
	return b.HandleValue(context.Background(), runjson.Object{"op": "device", "args": runjson.Object{"path": path, "options": options}})
}

func TestANamedRunOfItsDeviceIsReadAndTheLastIsItsDevices(t *testing.T) {
	b, box := arScoped(t)
	for _, options := range []runjson.Object{{"name": "r-old"}, {}} {
		reply := arCall(b, "run.show", options)
		if reply["ok"] != true || reply["run"] != "r-old" {
			t.Fatalf("%v: %v", options, reply)
		}
		if last := box.calls[len(box.calls)-1]; !slices.Equal(last[len(last)-3:], []string{"run", "show", "r-old"}) {
			t.Fatalf("%v: the box was asked %q", options, last)
		}
	}
	if refused := arCall(b, "run.show", runjson.Object{"name": "r-other"}); refused["ok"] != false {
		t.Fatalf("another device's run: %v", refused)
	}
	if last := box.calls[len(box.calls)-1]; last[len(last)-1] == "r-other" {
		t.Fatalf("another device's run reached the box: %q", last)
	}
}

// Whether a run name exists on another device of the account is not told by the reply, nor by when it comes (the pad itself:
// runpolicy TestARefusedRunIsAnsweredAtTheNextStep).
func TestAnotherDevicesRunAndAMissingOneGetOneAnswerNoSooner(t *testing.T) {
	if testing.Short() {
		t.Skip("each refusal waits a whole step")
	}
	b, _ := arScoped(t)
	replies := map[string]string{}
	for _, name := range []string{"r-other", "r-gone1"} {
		t0 := time.Now()
		reply := arCall(b, "run.show", runjson.Object{"name": name})
		if time.Since(t0) < 900*time.Millisecond {
			t.Fatalf("%s answered after %v", name, time.Since(t0))
		}
		if reply["ok"] != false {
			t.Fatalf("%s: %v", name, reply)
		}
		for _, key := range []string{"failure_id", "run_elapsed_ms", "call_ms"} {
			delete(reply, key)
		}
		if status, has := reply["status"]; has && status != json.Number("404") {
			t.Fatalf("%s: status %v", name, status)
		}
		replies[name] = strings.ReplaceAll(string(runjson.Encode(reply)), name, "NAME")
	}
	if replies["r-other"] != replies["r-gone1"] {
		t.Fatalf("the answers differ: %s and %s", replies["r-other"], replies["r-gone1"])
	}
}

func TestItsRunListIsItsDevicesRuns(t *testing.T) {
	b, box := arScoped(t)
	listed := arCall(b, "run.list", runjson.Object{})
	if last := box.calls[len(box.calls)-1]; !slices.Equal(last[len(last)-3:], []string{"run", "--limit=200", "list"}) {
		t.Fatalf("the box was asked %q", last)
	}
	rows, _ := listed["runs"].([]any)
	if len(rows) != 1 || rows[0].(runjson.Object)["run"] != "r-old" { //nolint:forcetypeassert // the broker's rows
		t.Fatalf("listed %v", listed)
	}
}
