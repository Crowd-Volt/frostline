package runpolicy

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"os"
	"path/filepath"
	"reflect"
	"regexp"
	"slices"
	"strings"
	"testing"
	"time"

	"frostline/codemode/runjson"
)

func obj(t *testing.T, text string) runjson.Object {
	t.Helper()
	o, ok := runjson.DecodeObject([]byte(text))
	if !ok {
		t.Fatalf("not an object: %s", text)
	}
	return o
}

func str(s string) *string { return &s }

func refusal(t *testing.T, err error) *Refused {
	t.Helper()
	var r *Refused
	if !errors.As(err, &r) {
		t.Fatalf("want a Refused, got %v", err)
	}
	return r
}

var (
	pinnedMember = `{"scopes": ["drive"], "devices": ["d2"]}`
	pinnedAdmin  = `{"scopes": ["admin"], "devices": ["d2"]}`
	member       = `{"scopes": ["drive"], "devices": []}`
	admin        = `{"scopes": ["admin"], "devices": []}`
)

// test_wait_condition_reading: every spelling the core runs as run-done names its run in the one spelling a door writes, and
// every other is refused to a scoped token.
func TestRunNamesReadWaitConditionsAsADoorWritesThem(t *testing.T) {
	data, err := os.ReadFile("../../domain/waitcond/testdata/spellings.json")
	if err != nil {
		t.Fatal(err)
	}
	var rows []struct {
		Words []string `json:"words"`
		Core  []string `json:"core"`
	}
	if err := json.Unmarshal(data, &rows); err != nil {
		t.Fatal(err)
	}
	ruled := 0
	for _, row := range rows {
		if row.Core[0] != "run-done" {
			continue
		}
		ruled++
		argv := append([]string{"wait", "--for"}, row.Words...)
		at, implicit, err := runNames(argv)
		if row.Words[0] != "run-done" {
			if r := refusal(t, err); r.Kind != "usage" {
				t.Errorf("%v: %v", argv, r)
			}
			continue
		}
		if err != nil || !slices.Equal(at, []int{3}) || implicit {
			t.Errorf("%v: %v %v %v", argv, at, implicit, err)
		}
	}
	if ruled < 5 {
		t.Fatalf("only %d run-done spellings", ruled)
	}
	for _, tc := range []struct {
		argv     []string
		at       []int
		implicit bool
		refused  bool
	}{
		{[]string{"wait", "--for", "job", "r1"}, nil, false, true},
		{[]string{"wait", "--for=run-done"}, nil, false, true},
		{[]string{"wait", "--for", "ready", "--for", "run", "r1"}, nil, false, true},
		{[]string{"wait", "--", "--for", "job", "r1"}, nil, false, true},
		{[]string{"wait", "--for"}, nil, false, true},
		{[]string{"wait", "--for", "ready", "--for", "run-done", "r1"}, []int{5}, false, false},
		{[]string{"wait", "--", "-x", "--for", "run-done", "r1"}, []int{5}, false, false},
		{[]string{"wait", "--for", "quiet", "--hold", "3"}, []int{}, false, false},
		{[]string{"wait", "--for", "run-done"}, []int{}, false, false},
		{[]string{"run", "show", "r1"}, []int{2}, false, false},
		{[]string{"run", "show"}, []int{}, true, false},
		{[]string{"run", "show", "--json"}, []int{}, true, false},
		{[]string{"run", "list"}, []int{}, false, false},
		{[]string{"run"}, []int{}, false, false},
		{[]string{"logs", "--run=r1"}, []int{1}, false, false},
		{[]string{"logs", "--service=x"}, []int{}, true, false},
		{[]string{"logs", "--launcher"}, []int{}, true, false},
		{[]string{"logs"}, []int{}, false, false},
	} {
		at, implicit, err := runNames(tc.argv)
		if tc.refused {
			if r := refusal(t, err); r.Kind != "usage" || r.Status != 400 ||
				r.Message != "a scoped token spells wait --for CONDITION [ARG], the condition by its own name" {
				t.Errorf("%v: %+v", tc.argv, r)
			}
			continue
		}
		if err != nil || !slices.Equal(at, tc.at) || implicit != tc.implicit {
			t.Errorf("%v: %v %v %v", tc.argv, at, implicit, err)
		}
	}
}

func TestOwnRunsPinsTheRunsAScopedCallNames(t *testing.T) {
	var asked []string
	resolve := func(name string) (string, error) {
		asked = append(asked, name)
		return "agent-1", nil
	}
	for _, tc := range []struct {
		run       string
		rec, want []string
		argv      []string
	}{
		{argv: []string{"wait", "--for", "run-done", "mine"}, want: []string{"wait", "--for", "run-done", "agent-1"}, run: "agent-1", rec: []string{"mine"}},
		{argv: []string{"logs", "--run=mine", "--tail"}, want: []string{"logs", "--run=agent-1", "--tail"}, run: "agent-1", rec: []string{"mine"}},
		{argv: []string{"logs", "--launcher"}, want: []string{"logs", "--launcher", "--run=agent-1"}, run: "agent-1", rec: []string{"last"}},
		{argv: []string{"run", "show", "--json"}, want: []string{"run", "show", "agent-1", "--json"}, run: "agent-1", rec: []string{"last"}},
		{argv: []string{"status"}, want: []string{"status"}},
	} {
		asked = nil
		argv, run, resolved, err := ownRuns(obj(t, member), tc.argv, resolve)
		if err != nil || !slices.Equal(argv, tc.want) || run != tc.run || resolved != (tc.run != "") || !slices.Equal(asked, tc.rec) {
			t.Errorf("%v: %v %q %v %v asked %v", tc.argv, argv, run, resolved, err, asked)
		}
	}
	for _, rec := range []string{admin, pinnedAdmin} {
		argv, _, resolved, err := ownRuns(obj(t, rec), []string{"run", "show"}, resolve)
		if err != nil || resolved || !slices.Equal(argv, []string{"run", "show"}) {
			t.Errorf("an administrator's call is its own: %v %v", argv, err)
		}
	}
	if _, _, _, err := ownRuns(obj(t, member), []string{"wait", "--for", "job", "r1"}, resolve); refusal(t, err).Kind != "usage" {
		t.Error(err)
	}
}

// test_agent_runs: a slow lookup of either kind is answered at the next whole step.
func TestARefusedRunIsAnsweredAtTheNextStep(t *testing.T) {
	step := 200 * time.Millisecond
	for _, tc := range []struct{ spent, answered time.Duration }{
		{50 * time.Millisecond, 200 * time.Millisecond}, {250 * time.Millisecond, 400 * time.Millisecond},
		{450 * time.Millisecond, 600 * time.Millisecond}, {400 * time.Millisecond, 400 * time.Millisecond},
	} {
		if got := tc.spent + refusalPad(tc.spent, step); got != tc.answered {
			t.Errorf("spent %v: answered at %v, want %v", tc.spent, got, tc.answered)
		}
	}
}

// fakeRuns answers run show from a table of run records.
type fakeRuns struct {
	shows map[string]string // run name -> CLI output
	docs  map[string]runjson.Object
	calls [][]string
}

func (f *fakeRuns) CLI(_ context.Context, cmd []string) (int, []byte, error) {
	f.calls = append(f.calls, cmd)
	out, ok := f.shows[cmd[len(cmd)-2]]
	if !ok {
		return 1, []byte(`{"ok": false, "error": "not-found"}`), nil
	}
	return 0, []byte(out), nil
}

func (f *fakeRuns) RunSession(_ context.Context, runID string) (runjson.Object, bool) {
	doc, ok := f.docs[runID]
	return doc, ok
}

func TestResolveRunChecksTheRunsDevice(t *testing.T) {
	runs := &fakeRuns{
		shows: map[string]string{
			"mine":  "noise\n{\"ok\": true, \"path\": \"/runs/agent-7/\"}\n",
			"other": `{"ok": true, "path": "/runs/agent-8"}`,
			"bad":   `{"ok": true, "path": "/runs/-x"}`,
			"rel":   `{"ok": true, "path": "runs/agent-7"}`,
		},
		docs: map[string]runjson.Object{"agent-7": {"device": "d2"}, "agent-8": {"device": "d3"}, "-x": {"device": "d2"}},
	}
	got, err := resolveRun(t.Context(), runs, str("d2"), "mine")
	if err != nil || got != "agent-7" {
		t.Fatalf("%q %v", got, err)
	}
	if !slices.Equal(runs.calls[0], []string{"frostline", "--device", "d2", "run", "show", "mine", "--json"}) {
		t.Error(runs.calls[0])
	}
	if testing.Short() {
		return
	}
	for _, name := range []string{"other", "missing", "bad", "rel"} {
		started := time.Now()
		_, err := resolveRun(t.Context(), runs, str("d2"), name)
		r := refusal(t, err)
		if r.Status != 404 || r.Kind != "not-found" || r.Message != "no run "+name+" on this device (frostline run list)" {
			t.Errorf("%s: %+v", name, r)
		}
		if time.Since(started) < runRefusalStep {
			t.Errorf("%s answered before the step", name)
		}
	}
}

func TestAgentRunsAndFilterOutputAnswerAsPythonDoes(t *testing.T) {
	data, err := os.ReadFile("testdata/runs_oracle.json")
	if err != nil {
		t.Fatal(err)
	}
	var oracle struct {
		Docs      map[string]runjson.Object `json:"docs"`
		AgentRuns []struct {
			Device  *string                    `json:"device"`
			Replies map[string]json.RawMessage `json:"replies"`
			Want    json.RawMessage            `json:"want"`
			Argv    []string                   `json:"argv"`
			Calls   [][]string                 `json:"calls"`
		} `json:"agent_runs"`
		FilterOutput []struct {
			Device *string         `json:"device"`
			Rec    json.RawMessage `json:"rec"`
			Reply  json.RawMessage `json:"reply"`
			Raw    *string         `json:"raw"`
			Got    json.RawMessage `json:"got"`
			First  *string         `json:"first"`
			Argv   []string        `json:"argv"`
			Want   int             `json:"want"`
			Lines  int             `json:"lines"`
		} `json:"filter_output"`
	}
	decoder := json.NewDecoder(strings.NewReader(string(data)))
	decoder.UseNumber()
	if err := decoder.Decode(&oracle); err != nil {
		t.Fatal(err)
	}
	same := func(got any, want json.RawMessage) bool {
		w, _ := runjson.Decode(want)
		return bytes.Equal(runjson.Encode(got), runjson.Encode(w))
	}
	for _, tc := range oracle.AgentRuns {
		var calls [][]string
		cli := func(_ context.Context, argv []string) (any, error) {
			calls = append(calls, argv)
			v, _ := runjson.Decode(tc.Replies[strings.Join(argv[:2], " ")])
			return v, nil
		}
		got, err := AgentRuns(t.Context(), tc.Argv, tc.Device, cli)
		if err != nil || !same(got, tc.Want) || (len(calls) > 0 || len(tc.Calls) > 0) && !reflect.DeepEqual(calls, tc.Calls) {
			t.Errorf("%v %v: %s calls %v, want %s calls %v", tc.Argv, tc.Device, runjson.Encode(got), calls, tc.Want, tc.Calls)
		}
	}
	runs := &fakeRuns{docs: map[string]runjson.Object{}}
	for path, doc := range oracle.Docs {
		if doc != nil {
			runs.docs[pathName(path)] = doc
		}
	}
	for _, tc := range oracle.FilterOutput {
		var raw []byte
		if tc.Raw != nil {
			raw = []byte(*tc.Raw)
		} else {
			var line bytes.Buffer
			if err := json.Compact(&line, tc.Reply); err != nil {
				t.Fatal(err)
			}
			raw = append([]byte("line one\n"), line.Bytes()...)
		}
		rec, _ := runjson.DecodeObject(tc.Rec)
		out := FilterOutput(t.Context(), rec, tc.Argv, tc.Device, raw, tc.Want, runs)
		lines := strings.Split(string(out), "\n")
		last, _ := runjson.Decode([]byte(lines[len(lines)-1]))
		if len(lines) != tc.Lines || !same(last, tc.Got) || tc.First != nil && lines[0] != *tc.First {
			t.Errorf("%s %v: %s, want %s", tc.Rec, tc.Argv, out, tc.Got)
		}
	}
}

// test_run_artifacts: the daemon's authority decodes only in the shape it writes; a delegated one needs its name and id.
func TestMCPRunAuth(t *testing.T) {
	good := `"name": "alice", "hash": "` + strings.Repeat("a", 64) + `"`
	for _, tc := range []struct{ raw, want string }{
		{`{"scopes": ["drive"], "devices": []}`, "a delegated token must come with its name and id"},
		{`{"scopes": ["drive"], "devices": ["test1"]}`, "a delegated token must come with its name and id"},
		{`{"scopes": ["install"], "devices": []}`, "a delegated token must come with its name and id"},
		{`{"scopes": ["admin"], "devices": ["test1"]}`, "a delegated token must come with its name and id"},
		{`{"scopes": ["drive"], "devices": ["test1"], "name": "alice"}`, "invalid MCP artifact authority"},
		{`{"scopes": ["drive"], "devices": ["test1"], "hash": "` + strings.Repeat("a", 64) + `"}`, "invalid MCP artifact authority"},
		{`{"scopes": ["drive"], "devices": ["test1"], "name": "alice", "hash": "` + strings.Repeat("A", 64) + `"}`, "invalid MCP artifact authority"},
		{`{"scopes": ["drive"], "devices": ["test1"], "name": "../x", "hash": "` + strings.Repeat("a", 64) + `"}`, "invalid MCP artifact authority"},
		{`{"scopes": ["drive"], "devices": ["test1"], "name": "alice", "hash": "` + strings.Repeat("a", 63) + `"}`, "invalid MCP artifact authority"},
		{`{"scopes": ["admin"], "devices": [], "name": "x"}`, "invalid MCP artifact authority"},
		{`{"scopes": [], "devices": []}`, "invalid MCP execution authority"},
		{`{"scopes": ["root"], "devices": []}`, "invalid MCP execution authority"},
		{`{"scopes": ["admin"], "devices": ["-bad"]}`, "invalid MCP execution authority"},
		{`{"scopes": ["admin"], "devices": [1]}`, "invalid MCP execution authority"},
		{`{"scopes": ["admin"]}`, "invalid MCP execution authority"},
		{`{"scopes": "admin", "devices": []}`, "invalid MCP execution authority"},
		{`["admin"]`, "invalid MCP execution authority"},
	} {
		raw := strings.Replace(tc.raw, "{", `{"uid": 7, `, 1)
		if _, err := MCPRunAuth(raw, 7); err == nil || err.Error() != tc.want {
			t.Errorf("%s: %v, want %s", raw, err, tc.want)
		}
	}
	for _, raw := range []string{`{"uid": 8, "scopes": ["admin"], "devices": []}`, `{"uid": 7.0, "scopes": ["admin"], "devices": []}`,
		`{"uid": true, "scopes": ["admin"], "devices": []}`} {
		if _, err := MCPRunAuth(raw, 7); err == nil || err.Error() != "invalid MCP execution authority" {
			t.Errorf("%s: %v", raw, err)
		}
	}
	if _, err := MCPRunAuth("{", 7); err == nil {
		t.Error("undecodable JSON passed")
	}
	rec, err := MCPRunAuth(`{"uid": 7, "scopes": ["admin"], "devices": []}`, 7)
	if err != nil || string(runjson.Encode(rec)) != `{"devices":[],"scopes":["admin"],"uid":7}` {
		t.Errorf("%v %v", rec, err)
	}
	rec, err = MCPRunAuth(`{"uid": 7, "scopes": ["drive"], "devices": ["d1"], `+good+`}`, 7)
	if err != nil || rec["name"] != "alice" {
		t.Errorf("%v %v", rec, err)
	}
}

func TestRequireIdentityRefusesADelegatedAuthorityWithoutItsNameAndID(t *testing.T) {
	if err := RequireIdentity(nil); err != nil {
		t.Error(err)
	}
	if err := RequireIdentity(obj(t, admin)); err != nil {
		t.Error(err)
	}
	for _, rec := range []string{member, pinnedAdmin, `{"scopes": ["drive"], "devices": [], "name": "a"}`} {
		r := refusal(t, RequireIdentity(obj(t, rec)))
		if r.Status != 403 || r.Kind != "permission" || r.Message != "a delegated token must come with its name and id" {
			t.Errorf("%s: %+v", rec, r)
		}
	}
	named := `{"scopes": ["drive"], "devices": [], "name": "a", "hash": "` + strings.Repeat("0", 64) + `"}`
	if err := RequireIdentity(obj(t, named)); err != nil {
		t.Error(err)
	}
}

func TestScopes(t *testing.T) {
	if _, ok := verbScopes()["posture"]; ok { // test_posture_verb: no verb is called posture
		t.Error("posture has a scope")
	}
	if got := verbScopes()["device posture"]; !slices.Equal(got, []string{"drive"}) {
		t.Error(got)
	}
	r := refusal(t, RequireVerbScope(obj(t, `{"scopes": ["install", "drive"]}`), "frobnicate"))
	if r.Message != "frobnicate requires admin permission. This token holds drive, install." ||
		r.Next != "mint a token with the admin scope yourself on the box, outside this token: frostline token create --name NAME --scope drive,install,admin" {
		t.Errorf("%+v", r)
	}
	r = refusal(t, RequireVerbScope(obj(t, `{"scopes": []}`), "app add"))
	if r.Message != "app add requires install permission. This token holds no scopes." || r.Status != 403 || r.Kind != "scope" {
		t.Errorf("%+v", r)
	}
	r = refusal(t, RequireVerbScope(obj(t, `{"scopes": ["install"]}`), "tap"))
	if r.Message != "tap requires drive permission. This token holds install." {
		t.Errorf("%+v", r)
	}
	for _, tc := range []struct {
		rec, verb string
	}{{`{"scopes": ["install"]}`, "version"}, {`{"scopes": ["drive"]}`, "app list"}, {admin, "anything"}, {`{"scopes": {"admin": 1}}`, "x"}} {
		if err := RequireVerbScope(obj(t, tc.rec), tc.verb); err != nil {
			t.Errorf("%s %s: %v", tc.rec, tc.verb, err)
		}
	}
	if IsAdmin(obj(t, `{"scopes": "admin"}`)) { // set("admin") is its letters
		t.Error("a scope string is admin")
	}
}

func TestDeviceForAndAuthorizeCodeCall(t *testing.T) {
	two := `{"scopes": ["drive"], "devices": ["d1", "d2"]}`
	for _, tc := range []struct {
		device *string
		want   *string
		rec    string
		text   string
		status int
	}{
		{rec: pinnedMember, want: str("d2")},
		{rec: pinnedMember, device: str(""), status: 400, text: "device is a name"},
		{rec: pinnedMember, device: str("d2"), want: str("d2")},
		{rec: pinnedMember, device: str("d3"), status: 403, text: "this token may not act on device d3"},
		{rec: two, status: 403, text: "this token acts on d1,d2: pass device"},
		{rec: pinnedAdmin, device: str("d3"), want: str("d3")},
		{rec: member},
		{rec: member, device: str("d9"), want: str("d9")},
		{rec: member, device: str("bad/name"), status: 400, text: "device is a name"},
	} {
		got, err := DeviceFor(obj(t, tc.rec), tc.device)
		if tc.status != 0 {
			if r := refusal(t, err); r.Status != tc.status || r.Message != tc.text {
				t.Errorf("%s %v: %+v", tc.rec, tc.device, r)
			}
			continue
		}
		if err != nil || !SameDevice(got, tc.want) {
			t.Errorf("%s %v: %v %v", tc.rec, tc.device, got, err)
		}
	}
	for _, tc := range []struct {
		device *string
		rec    string
		text   string
		argv   []string
	}{
		{rec: pinnedMember, argv: []string{"tap", "x"}, text: "the token needs permission for the selected device"},
		{rec: pinnedMember, device: str("d2"), argv: []string{"record", "out/x"}, text: "record requires admin permission"},
		{rec: pinnedMember, device: str("d2"), argv: []string{"tap", "--", "--x"}, text: "tap cannot use flag-like positional text with scoped permission"},
		{rec: pinnedMember, device: str("d2"), argv: []string{"app", "add", "x"}, text: "app add requires install permission. This token holds drive."},
		{rec: pinnedMember, device: str("d2"), argv: []string{"tap", "--", "x"}},
		{rec: pinnedMember, device: str("d2"), argv: []string{"net", "status"}},
		{rec: pinnedMember, device: str("d2"), argv: []string{"test", "flow", "x"}},
		{rec: pinnedAdmin, argv: []string{"record"}},
	} {
		err := AuthorizeCodeCall(obj(t, tc.rec), tc.device, tc.argv)
		if tc.text == "" {
			if err != nil {
				t.Errorf("%v: %v", tc.argv, err)
			}
			continue
		}
		if r := refusal(t, err); r.Message != tc.text || r.Status != 403 {
			t.Errorf("%v: %+v", tc.argv, r)
		}
	}
}

func TestListLimit(t *testing.T) {
	for _, tc := range []struct {
		argv, want []string
		limit      int
		ok         bool
	}{
		{[]string{"run", "list"}, []string{"run", "--limit=200", "list"}, 20, true},
		{[]string{"run", "list", "--limit=5"}, []string{"run", "list", "--limit=200"}, 5, true},
		{[]string{"run", "list", "--limit=0"}, []string{"run", "list", "--limit=200"}, 1, true},
		{[]string{"run", "list", "--limit=900.7"}, []string{"run", "list", "--limit=200"}, 200, true},
		{[]string{"run", "list", "--limit=7.9"}, []string{"run", "list", "--limit=200"}, 7, true},
		{[]string{"run", "list", "--limit= 1_0 "}, []string{"run", "list", "--limit=200"}, 10, true},
		{[]string{"run", "show"}, []string{"run", "show"}, 0, false},
	} {
		argv, limit, ok, err := ListLimit(obj(t, member), tc.argv)
		if err != nil || !slices.Equal(argv, tc.want) || limit != tc.limit || ok != tc.ok {
			t.Errorf("%v: %v %d %v %v", tc.argv, argv, limit, ok, err)
		}
	}
	if _, _, ok, _ := ListLimit(obj(t, admin), []string{"run", "list"}); ok {
		t.Error("an administrator's list is cut")
	}
	for raw, text := range map[string]string{
		"x": "could not convert string to float: 'x'", "inf": "cannot convert float infinity to integer",
		"nan": "cannot convert float NaN to integer", "1e400": "cannot convert float infinity to integer", "1__0": "could not convert string to float: '1__0'",
	} {
		if _, _, _, err := ListLimit(obj(t, member), []string{"run", "list", "--limit=" + raw}); err == nil || err.Error() != text {
			t.Errorf("%s: %v", raw, err)
		}
	}
}

func setBox(t *testing.T) string {
	t.Helper()
	dir := t.TempDir()
	t.Setenv("FROSTLINE_SERVE_HOME", filepath.Join(dir, "conf"))
	t.Setenv("FROSTLINE_SERVE_SPOOL", filepath.Join(dir, "spool"))
	return dir
}

func token(name, hash string) runjson.Object {
	return runjson.Object{"scopes": []any{"drive"}, "devices": []any{"d2"}, "name": name, "hash": hash}
}

// test_run_artifacts: the area, the app list and the quota ledger key on the credential's id.
func TestATokenMadeAgainStartsWithNoFilesAndNoApps(t *testing.T) {
	dir := setBox(t)
	alice, again := token("alice", strings.Repeat("a", 64)), token("alice", strings.Repeat("c", 64))
	first, err := Area(alice)
	if err != nil {
		t.Fatal(err)
	}
	second, err := Area(again)
	if err != nil {
		t.Fatal(err)
	}
	if first == second || filepath.Dir(first) != filepath.Join(dir, "spool") || filepath.Dir(second) != filepath.Join(dir, "spool") {
		t.Fatal(first, second)
	}
	for _, folder := range []string{filepath.Base(first), filepath.Base(second)} {
		if !regexp.MustCompile(`^[A-Za-z0-9][A-Za-z0-9_.-]*$`).MatchString(folder) || !strings.HasPrefix(folder, "alice-") {
			t.Error(folder)
		}
	}
	if filepath.Base(first) != "alice-"+strings.Repeat("a", 12) {
		t.Error(first)
	}
	for _, d := range []string{first, filepath.Dir(first)} {
		st, err := os.Stat(d)
		if err != nil {
			t.Errorf("%s: %v", d, err)
			continue
		}
		if st.Mode().Perm() != 0o700 {
			t.Errorf("%s: %v", d, st.Mode())
		}
	}
	a, _ := TokenID(alice)
	b, _ := TokenID(again)
	if a == b || len(a) != 17 || a[0] != 't' {
		t.Error(a, b)
	}
	fa, _ := appsFile(alice)
	fb, _ := appsFile(again)
	if fa == fb {
		t.Error(fa)
	}
	if _, err := Area(runjson.Object{"scopes": []any{"drive"}}); refusal(t, err).Message != "a token area needs the token's name and id" {
		t.Error(err)
	}
	if _, err := TokenID(runjson.Object{}); refusal(t, err).Message != "a token needs its name and id" {
		t.Error(err)
	}
}

// pythonTokenID is sha256("alice\0" + "a"*64).hexdigest()[:16], from Python.
const pythonTokenID = "ded77159f9a41420" //nolint:gosec // a token id (a hash prefix), no credential

func TestTokenIDIsPythons(t *testing.T) {
	got, err := TokenID(token("alice", strings.Repeat("a", 64)))
	if err != nil || got != "t"+pythonTokenID {
		t.Errorf("%s %v", got, err)
	}
}

func TestAppCount(t *testing.T) {
	setBox(t)
	t.Setenv("FROSTLINE_SERVE_ADD_MAX", "2")
	rec := token("bob", strings.Repeat("b", 64))
	add := func(name string) []string { return []string{"app", "add", "/area/x.app", "--name=" + name} }
	if r := refusal(t, AddAllowed(rec, []string{"app", "add", "/area/x.app"})); r.Status != 400 ||
		r.Message != "add needs --name NAME for this token (the app count is kept by name)" {
		t.Errorf("%+v", r)
	}
	for _, name := range []string{"one", "owner/two"} {
		if err := AddAllowed(rec, add(name)); err != nil {
			t.Fatal(err)
		}
		if err := NoteApp(rec, add(name), true); err != nil {
			t.Fatal(err)
		}
	}
	if err := NoteApp(rec, add("three"), false); err != nil {
		t.Fatal(err)
	}
	path, _ := appsFile(rec)
	if data, _ := os.ReadFile(path); string(data) != `["one", "two"]` { //nolint:gosec // the test's own temp file
		t.Errorf("%s", data)
	}
	if r := refusal(t, AddAllowed(rec, add("three"))); r.Status != 507 || r.Message != "this token has 2 apps (the most it may): remove one first" {
		t.Errorf("%+v", r)
	}
	if err := AddAllowed(rec, add("two")); err != nil { // a replace is free
		t.Error(err)
	}
	if err := NoteApp(rec, []string{"app", "remove", "--force", "owner/one"}, true); err != nil {
		t.Fatal(err)
	}
	if err := AddAllowed(rec, add("three")); err != nil {
		t.Error(err)
	}
	if err := os.WriteFile(path, []byte(`{"x": 1}`), 0o600); err != nil {
		t.Fatal(err)
	}
	if r := refusal(t, AddAllowed(rec, add("four"))); r.Message != "this token's app list cannot be read: ask the box admin" {
		t.Errorf("%+v", r)
	}
	if err := NoteApp(rec, add("four"), true); err != nil { // an unreadable list is left alone
		t.Error(err)
	}
	if data, _ := os.ReadFile(path); string(data) != `{"x": 1}` { //nolint:gosec // the test's own temp file
		t.Errorf("%s", data)
	}
}

func TestRoomReservesTheTokensQuota(t *testing.T) {
	dir := setBox(t)
	t.Setenv("FROSTLINE_SERVE_SPOOL_GB", "1")
	rec := token("carol", strings.Repeat("c", 64))
	release, err := Room(rec, 600<<20, false)
	if err != nil {
		t.Fatal(err)
	}
	ledger := filepath.Join(dir, "conf", "space-reservations.json")
	data, err := os.ReadFile(ledger) //nolint:gosec // the test's own temp file
	if err != nil || !strings.Contains(string(data), `"n":629145600`) {
		t.Fatalf("%s %v", data, err)
	}
	if _, fullErr := Room(rec, 600<<20, false); refusal(t, fullErr).Message != "your area quota is full" {
		t.Errorf("%v", fullErr)
	}
	other := token("dave", strings.Repeat("d", 64))
	if release2, otherErr := Room(other, 600<<20, false); otherErr != nil { // another token's quota is its own
		t.Error(otherErr)
	} else if releaseErr := release2(); releaseErr != nil {
		t.Error(releaseErr)
	}
	if releaseErr := release(); releaseErr != nil {
		t.Fatal(releaseErr)
	}
	if data, _ := os.ReadFile(ledger); string(data) != "{}" { //nolint:gosec // the test's own temp file
		t.Errorf("%s", data)
	}
	if _, bigErr := Room(rec, 2<<30, false); refusal(t, bigErr).Status != 507 {
		t.Error(bigErr)
	}
	if writeErr := os.WriteFile(ledger, []byte(`{"k": {"pid": 1, "birth": "nope", "n": 5, "name": "x", "upfront": true}}`), 0o600); writeErr != nil {
		t.Fatal(writeErr)
	}
	release, err = Room(rec, 1, false) // a row whose process is gone is dropped
	if err != nil {
		t.Fatal(err)
	}
	if data, _ := os.ReadFile(ledger); strings.Contains(string(data), "nope") { //nolint:gosec // the test's own temp file
		t.Errorf("%s", data)
	}
	_ = release()
	if err := os.WriteFile(ledger, []byte(`[1]`), 0o600); err != nil {
		t.Fatal(err)
	}
	if _, err := Room(rec, 1, false); refusal(t, err).Message != "the shared disk reservation ledger is unavailable" {
		t.Error(err)
	}
	if release, err := Room(rec, 0, false); err != nil || release() != nil { // nothing to hold: the ledger is not read
		t.Error(err)
	}
}

func TestSourceBytes(t *testing.T) {
	dir := t.TempDir()
	app := filepath.Join(dir, "My.app")
	if err := os.MkdirAll(filepath.Join(app, "sub"), 0o700); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(app, "sub", "f"), make([]byte, 10), 0o600); err != nil {
		t.Fatal(err)
	}
	if err := os.Symlink("/etc", filepath.Join(app, "link")); err != nil {
		t.Fatal(err)
	}
	if err := os.Symlink("sub/f", filepath.Join(app, "flink")); err != nil {
		t.Fatal(err)
	}
	// sub (dir) + link (a link to a folder counts as one) + f + flink (its own size: 5 bytes of "sub/f")
	want := int64(inodeCost + inodeCost + 10 + inodeCost + 5 + inodeCost)
	for _, tc := range []struct {
		argv []string
		want int64
	}{
		{[]string{"app", "add", app, "--name=x"}, want},
		{[]string{"state", "push", "Demo", filepath.Join(app, "sub", "f")}, 10},
		{[]string{"app", "add", "rel/My.app"}, 0},
		{[]string{"app", "add", filepath.Join(dir, "missing")}, 0},
		{[]string{"tap", app}, 0},
	} {
		if got := SourceBytes(tc.argv); got != tc.want {
			t.Errorf("%v: %d, want %d", tc.argv, got, tc.want)
		}
	}
}

func TestExpectTables(t *testing.T) {
	var flags []string
	for _, o := range ExpectOpts("tap") {
		flags = append(flags, o.Flag+"="+o.Kind)
	}
	if strings.Join(flags, " ") != "--expect-visible=T+ --expect-timeout=W --expect-gone=T+ --expect-change=F --expect-contains=F" {
		t.Error(flags)
	}
	if ExpectOpts("look") != nil || len(ExpectOpts("gesture")) != 2 || !slices.Equal(ExpectActions(), []string{"tap", "swipe", "key", "type", "gesture"}) {
		t.Error("expect tables")
	}
	if arg, ok := WaitCondArg("run-done"); !ok || arg != "RUN" {
		t.Error(arg)
	}
	if arg, ok := WaitCondArg("quiet"); !ok || arg != "" {
		t.Error(arg)
	}
	if !IsAppName("owner/My.App") || IsAppName("a/b/c") || !IsRunName("r:1") || IsWord("a/b") || !IsWord("Hello (1)") {
		t.Error("patterns")
	}
}
