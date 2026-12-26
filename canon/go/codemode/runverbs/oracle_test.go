package runverbs

import (
	"encoding/json"
	"errors"
	"os"
	"path/filepath"
	"reflect"
	"strings"
	"testing"

	"frostline/codemode/runjson"
	"frostline/codemode/runpolicy"
)

// The oracle is testdata/verbs_oracle.json, what the Python broker's helpers answered for the same inputs when they were
// deleted (testdata/oracle_gen.py wrote it, from main 8644179780). Paths under the generator's temp root read "ROOT".

type oracle struct {
	Translate []struct {
		Name       any             `json:"name"`
		Args       json.RawMessage `json:"args"`
		Rec        string          `json:"rec"`
		Device     *string         `json:"device"`
		Normalized json.RawMessage `json:"normalized"`
		Translate  json.RawMessage `json:"translate"`
	} `json:"translate"`
	Pinned []struct {
		Want *string  `json:"want"`
		Rec  string   `json:"rec"`
		Argv []string `json:"argv"`
	} `json:"pinned"`
	Usage   map[string]string `json:"usage"`
	Checked []struct {
		Name   string          `json:"name"`
		Rec    string          `json:"rec"`
		Device *string         `json:"device"`
		Want   json.RawMessage `json:"want"`
	} `json:"checked"`
	Caller []struct {
		Kind  string          `json:"kind"`
		Value json.RawMessage `json:"value"`
		Want  json.RawMessage `json:"want"`
	} `json:"caller"`
	Values []struct {
		Kind  string          `json:"kind"`
		Value json.RawMessage `json:"value"`
		Want  json.RawMessage `json:"want"`
	} `json:"values"`
	Mismatch []struct {
		Want  *string         `json:"want"`
		Path  string          `json:"path"`
		Value json.RawMessage `json:"value"`
	} `json:"mismatch"`
	RouteArgs []struct {
		Path string          `json:"path"`
		Args json.RawMessage `json:"args"`
		Want json.RawMessage `json:"want"`
	} `json:"route_args"`
	Project []struct {
		Result json.RawMessage `json:"result"`
		Want   json.RawMessage `json:"want"`
	} `json:"project"`
	Next []struct {
		Want   *string         `json:"want"`
		Value  json.RawMessage `json:"value"`
		Member bool            `json:"member"`
	} `json:"next"`
	Declarations   map[string]*string `json:"declarations"`
	WaitConditions []string           `json:"wait_conditions"`
	AdminOnlyFlags []string           `json:"admin_only_flags"`
}

// oracleRecs are the generator's RECS.
func oracleRecs(t *testing.T) map[string]runjson.Object {
	t.Helper()
	recs := map[string]runjson.Object{"none": nil}
	for name, text := range map[string]string{
		"admin":        `{"scopes": ["admin"], "devices": []}`,
		"member":       `{"scopes": ["drive"], "devices": [], "name": "m", "hash": "` + strings.Repeat("a", 64) + `"}`,
		"installer":    `{"scopes": ["install"], "devices": [], "name": "i", "hash": "` + strings.Repeat("b", 64) + `"}`,
		"pinned":       `{"scopes": ["drive"], "devices": ["d2"], "name": "p", "hash": "` + strings.Repeat("c", 64) + `"}`,
		"pinned-admin": `{"scopes": ["admin"], "devices": ["d2"], "name": "q", "hash": "` + strings.Repeat("d", 64) + `"}`,
	} {
		rec, ok := runjson.DecodeObject([]byte(text))
		if !ok {
			t.Fatalf("rec %s", name)
		}
		recs[name] = rec
	}
	return recs
}

func loadOracle(t *testing.T) *oracle {
	t.Helper()
	data, err := os.ReadFile("testdata/verbs_oracle.json")
	if err != nil {
		t.Fatal(err)
	}
	var o oracle
	if err := json.Unmarshal(data, &o); err != nil {
		t.Fatal(err)
	}
	return &o
}

// oracleRoot is a resolved area like the generator's: in/file and a link to /etc.
func oracleRoot(t *testing.T) string {
	t.Helper()
	root, err := filepath.EvalSymlinks(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	if err := os.Mkdir(filepath.Join(root, "in"), 0o700); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(root, "in", "file"), []byte("x"), 0o600); err != nil {
		t.Fatal(err)
	}
	if err := os.Symlink("/etc", filepath.Join(root, "link")); err != nil {
		t.Fatal(err)
	}
	return root
}

func value(t *testing.T, raw json.RawMessage) any {
	t.Helper()
	v, err := runjson.Decode(raw)
	if err != nil {
		t.Fatalf("%s: %v", raw, err)
	}
	return v
}

// outcome is the generator's outcome() of a Go result.
func outcome(got any, err error) any {
	var verbErr *VerbArgsError
	var refused *runpolicy.Refused
	var valueErr *ValueError
	switch {
	case errors.As(err, &verbErr):
		return runjson.Object{"error": "VerbArgsError", "message": verbErr.Error(), "record": verbErr.Record()}
	case errors.As(err, &refused):
		return runjson.Object{"error": "Refused", "status": refused.Status, "kind": refused.Kind, "message": refused.Message}
	case errors.As(err, &valueErr):
		return runjson.Object{"error": "ValueError", "message": valueErr.Message}
	case err != nil:
		return runjson.Object{"error": "other", "message": err.Error()}
	}
	return runjson.Object{"ok": got}
}

// same compares a Go value with the oracle's, both as compact JSON with the area read as ROOT.
func same(t *testing.T, root string, got any, want json.RawMessage) (gotText, wantText string, ok bool) {
	t.Helper()
	gotText = strings.ReplaceAll(string(runjson.Encode(got)), root, "ROOT")
	wantText = string(runjson.Encode(value(t, want)))
	return gotText, wantText, reflect.DeepEqual(value(t, json.RawMessage(gotText)), value(t, want))
}

func strs(list []string) any {
	if list == nil {
		return nil
	}
	out := make([]any, len(list))
	for i, s := range list {
		out[i] = s
	}
	return out
}

func TestTranslateAndNormalizedMatchPython(t *testing.T) {
	o, recs, root := loadOracle(t), oracleRecs(t), oracleRoot(t)
	for _, c := range o.Translate {
		rec := recs[c.Rec]
		args := value(t, c.Args)
		norm, err := Normalized(c.Name, args, rec == nil || runpolicy.IsAdmin(rec))
		if g, w, ok := same(t, root, outcome(norm, err), withoutNext(t, c.Normalized)); !ok {
			t.Errorf("normalized(%v, %s):\n got %s\nwant %s", c.Name, c.Args, g, w)
		}
		var got any
		if name, isText := c.Name.(string); isText {
			_, argv, err := Translate(name, args, Area{Root: root}, rec, c.Device)
			got = outcome(strs(argv), err)
		} else {
			_, err := CheckedRoute(c.Name, rec, c.Device)
			got = outcome(nil, err)
		}
		if g, w, ok := same(t, root, got, withoutNext(t, c.Translate)); !ok {
			t.Errorf("translate(%v, %s, %s, %v):\n got %s\nwant %s", c.Name, c.Args, c.Rec, c.Device, g, w)
		}
	}
}

// withoutNext is a recorded refusal without its way on: Python wrote that as one text, here it is a step (runpolicy.Refused).
func withoutNext(t *testing.T, recorded json.RawMessage) json.RawMessage {
	t.Helper()
	answer, isObject := runjson.DecodeObject(recorded)
	if !isObject || answer["error"] != "Refused" {
		return recorded
	}
	delete(answer, "next")
	return runjson.Encode(answer)
}

func TestPinnedRefusalMatchesPython(t *testing.T) {
	o, recs := loadOracle(t), oracleRecs(t)
	for _, c := range o.Pinned {
		got, refused := PinnedRefusal(recs[c.Rec], c.Argv)
		if refused != (c.Want != nil) || c.Want != nil && got != *c.Want {
			t.Errorf("pinned_refusal(%s, %q) = %q %v, want %v", c.Rec, c.Argv, got, refused, c.Want)
		}
	}
}

func TestCheckedRouteAndUsageMatchPython(t *testing.T) {
	o, recs := loadOracle(t), oracleRecs(t)
	if len(o.Usage) != len(Routes()) {
		t.Errorf("%d routes, Python has %d", len(Routes()), len(o.Usage))
	}
	for name, want := range o.Usage {
		if got := VerbUsage(name); got != want {
			t.Errorf("verb_usage(%s):\n got %s\nwant %s", name, got, want)
		}
	}
	for _, c := range o.Checked {
		route, err := CheckedRoute(c.Name, recs[c.Rec], c.Device)
		var cli any
		if route != nil {
			cli = strs(route.CLI)
		}
		if g, w, ok := same(t, "\x00", outcome(cli, err), withoutNext(t, c.Want)); !ok {
			t.Errorf("checked_route(%s, %s, %v):\n got %s\nwant %s", c.Name, c.Rec, c.Device, g, w)
		}
	}
}

func TestCallerPathAndValueForMatchPython(t *testing.T) {
	o, root := loadOracle(t), oracleRoot(t)
	for _, c := range o.Caller {
		if g, w, ok := same(t, "\x00", CallerPath(c.Kind, value(t, c.Value)), c.Want); !ok {
			t.Errorf("caller_path(%s, %s) = %s, want %s", c.Kind, c.Value, g, w)
		}
	}
	for _, c := range o.Values {
		got, err := ValueFor(c.Kind, value(t, c.Value), Area{Root: root})
		if g, w, ok := same(t, root, outcome(got, err), c.Want); !ok {
			t.Errorf("value_for(%s, %.80s):\n got %s\nwant %s", c.Kind, c.Value, g, w)
		}
	}
}

func TestContractHelpersMatchPython(t *testing.T) {
	o := loadOracle(t)
	for _, c := range o.Mismatch {
		method, ok := Method(c.Path)
		if !ok {
			t.Fatalf("no method %s", c.Path)
		}
		shape, _ := method.Get("args")
		sample := value(t, c.Value)
		got, bad := Mismatch(sample, shape)
		if bad != (c.Want != nil) {
			t.Errorf("mismatch(%s, %s) = %q %v, want %v", c.Path, c.Value, got, bad, c.Want)
			continue
		}
		if !bad || got == *c.Want {
			continue
		}
		// Python names the first bad key in the order the caller wrote them, Go the first in sorted order: either is a key the
		// value does not fit by.
		obj, isObj := sample.(runjson.Object)
		_, hasGot := obj[got]
		_, hasWant := obj[*c.Want]
		if !isObj || !hasGot || !hasWant || len(obj) < 2 {
			t.Errorf("mismatch(%s, %s) = %q, want %q", c.Path, c.Value, got, *c.Want)
		}
	}
	for _, c := range o.RouteArgs {
		method, _ := Method(c.Path)
		args, _ := value(t, c.Args).(runjson.Object)
		if g, w, ok := same(t, "\x00", RouteArgs(SpecOf(method), args), c.Want); !ok {
			t.Errorf("route_args(%s, %s) = %s, want %s", c.Path, c.Args, g, w)
		}
	}
	if keys := Methods().Keys(); len(keys) != len(o.Declarations) {
		t.Errorf("%d methods, Python has %d", len(keys), len(o.Declarations))
	}
	for path, want := range o.Declarations {
		got, ok := CallDeclaration(path)
		if ok != (want != nil) || want != nil && got != *want {
			t.Errorf("call_declaration(%s):\n got %s\nwant %v", path, got, *want)
		}
	}
	if _, ok := CallDeclaration(5); ok {
		t.Error("a number names a method")
	}
	if got := WaitConditionNames(); !reflect.DeepEqual(got, o.WaitConditions) {
		t.Errorf("wait conditions %v, want %v", got, o.WaitConditions)
	}
}

func TestProjectAndNextMatchPython(t *testing.T) {
	o := loadOracle(t)
	if got := AdminOnlyFlags(); !reflect.DeepEqual(got, o.AdminOnlyFlags) {
		t.Errorf("admin_only_flags %v, want %v", got, o.AdminOnlyFlags)
	}
	for _, c := range o.Project {
		result, _ := value(t, c.Result).(runjson.Object)
		if g, w, ok := same(t, "\x00", Project(result), c.Want); !ok {
			t.Errorf("project(%.200s):\n got %.2000s\nwant %.2000s", c.Result, g, w)
		}
	}
	for _, c := range o.Next {
		got, ok := SafeNext(value(t, c.Value), c.Member)
		if ok != (c.Want != nil) || c.Want != nil && got != *c.Want {
			t.Errorf("safe_next(%s, member=%v) = %q %v, want %v", c.Value, c.Member, got, ok, c.Want)
		}
	}
}
