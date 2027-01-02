package rn

import (
	"encoding/json"
	"net/http"
	"os/exec"
	"reflect"
	"slices"
	"strings"
	"testing"
	"time"
)

// worldOf has node work out an expression in the app of testdata/react_world.js.
func worldOf(t *testing.T, kind string) func(string) string {
	t.Helper()
	node, err := exec.LookPath("node")
	if err != nil {
		t.Skip("node stands in for the app's own JavaScript")
	}
	return func(expression string) string {
		run := exec.CommandContext(t.Context(), node, "testdata/react_world.js", kind) // #nosec G204 -- node on a file of ours
		run.Stdin = strings.NewReader(expression)
		out, rerr := run.Output()
		if rerr != nil {
			t.Errorf("node: %v", rerr)
		}
		return string(out)
	}
}

// namesLines is Metro's /symbolicate for the bundle of that app: its line says the file, as react_world.js writes them.
func namesLines(w http.ResponseWriter, r *http.Request) {
	var asked struct {
		Stack []jsFrame `json:"stack"`
	}
	_ = json.NewDecoder(r.Body).Decode(&asked)
	named := make([]namedFrame, len(asked.Stack))
	for i, frame := range asked.Stack {
		file := map[int]string{0: "/work/app/node_modules/react/cjs/react-jsx-dev-runtime.development.js", 1: "/work/app/src/App.jsx", 2: "/work/app/src/Login.jsx",
			3: "/work/app/src/Button.jsx", 9: "/work/app/node_modules/react-native/Libraries/Lists/FlatList.js"}[frame.Line/100]
		named[i] = namedFrame{Method: map[bool]string{true: "forwardRef$argument_0", false: frame.Method}[frame.Method == "Button"], File: file, Line: frame.Line % 100}
	}
	_ = json.NewEncoder(w).Encode(told{"stack": named})
}

// treeSession is a session whose app is that one.
func treeSession(t *testing.T, kind string) *session {
	t.Helper()
	pages := []told{debugPage("d-1", true), debugPage("other-1", true)}
	front := debuggedMetroOf(t, "d", pages, nil, nil, worldOf(t, kind), namesLines)
	front.app.lastBundle = "/index.bundle?platform=ios&dev=true"
	return &session{front: front, opts: &Options{Project: "/work/app"}}
}

// brief is a component of an answer in one line.
func brief(row any) string {
	raw, _ := json.Marshal(row)
	var r treeRow
	_ = json.Unmarshal(raw, &r)
	out := strings.Repeat(" ", r.Depth) + r.Name
	for _, word := range []string{r.At, r.Defined, r.Text, r.ID} {
		out += "|" + word
	}
	return strings.TrimRight(out, "|")
}

func TestTheTreeNamesWhoDrawsTheScreen(t *testing.T) {
	said := controlSays(t, treeSession(t, "app"), "tree {}")
	rows, _ := said["components"].([]any)
	got := make([]string, len(rows))
	for i, row := range rows {
		got[i] = brief(row)
	}
	want := []string{"App||src/App.jsx", " Login||src/Login.jsx", "  TextInput|src/Login.jsx:10|||password",
		"  Row|src/Login.jsx:30|src/Login.jsx|Row 0", "  Row|src/Login.jsx:30|src/Login.jsx|Row 1", "  Row|src/Login.jsx:30|src/Login.jsx|Row 2",
		"  Button|src/Login.jsx:20|src/Button.jsx|Sign in"}
	if !slices.Equal(got, want) {
		t.Errorf("got\n%s\nwant\n%s", strings.Join(got, "\n"), strings.Join(want, "\n"))
	}
	if last, _ := rows[5].(told); last["more"] != 6.0 {
		t.Errorf("the last row of the list stands for %v more", last["more"])
	}
}

// A large screen takes the app's JavaScript some seconds to tell, and nothing comes meanwhile.
func TestASlowAppIsWaitedFor(t *testing.T) {
	world := worldOf(t, "app")
	slow := func(expression string) string {
		time.Sleep(debuggerWait + 300*time.Millisecond)
		return world(expression)
	}
	front := debuggedMetroOf(t, "d", []told{debugPage("d-1", true)}, nil, nil, slow, namesLines)
	front.app.lastBundle = "/index.bundle?platform=ios&dev=true"
	said := controlSays(t, &session{front: front, opts: &Options{Project: "/work/app"}}, "tree {}")
	if rows, _ := said["components"].([]any); len(rows) == 0 {
		t.Errorf("%v", said)
	}
}

func TestOneThingIsToldWithWhatItWasGiven(t *testing.T) {
	s := treeSession(t, "app")
	for ask, want := range map[string][]string{
		`{"words":"Sign in"}`:    {"Text|src/Button.jsx:10||Sign in", "Button|src/Login.jsx:20|src/Button.jsx", "Login||src/Login.jsx", "App||src/App.jsx"},
		`{"point":[50,215]}`:     {"Text|src/Login.jsx:60||Row 0", "Row|src/Login.jsx:30|src/Login.jsx", "Login||src/Login.jsx", "App||src/App.jsx"},
		`{"words":"password"}`:   {"TextInput|src/Login.jsx:10|||password", "Login||src/Login.jsx", "App||src/App.jsx"},
		`{"words":"Button"}`:     {"Button|src/Login.jsx:20|src/Button.jsx|Sign in", "Login||src/Login.jsx", "App||src/App.jsx"},
		`{"words":"row 7"}`:      {"Text|src/Login.jsx:60||Row 7", "Row|src/Login.jsx:30|src/Login.jsx", "Login||src/Login.jsx", "App||src/App.jsx"},
		`{"words":"Covered"}`:    nil, // the screen below
		`{"words":"Kept and"}`:   nil,
		`{"point":[399.5,5000]}`: nil,
	} {
		said := controlSays(t, s, "tree "+ask)
		var got []string
		if one, found := said["component"]; found {
			inside, _ := said["inside"].([]any)
			for _, row := range append([]any{one}, inside...) {
				got = append(got, brief(row))
			}
		} else if said["error"] != "not-found" {
			t.Errorf("%s: %v", ask, said)
		}
		if !slices.Equal(got, want) {
			t.Errorf("%s: got\n%s\nwant\n%s", ask, strings.Join(got, "\n"), strings.Join(want, "\n"))
		}
	}
	said := controlSays(t, s, `tree {"words":"Sign in"}`)
	inside, _ := said["inside"].([]any)
	button, _ := inside[0].(told)
	login, _ := inside[1].(told)
	one, _ := said["component"].(told)
	for name, c := range map[string]struct{ got, want any }{
		"a style that React Native closed is read, a getter of the app's is not": {one["props"], told{"style": `{color: "#fff"}`, "lazy": "{work: a getter}"}},
		"a token stays out":                               {button["props"], told{"title": `"Sign in"`, "apiToken": "<secret>", "onPress": "ƒ onPress"}},
		"a password too, and a name keeps to its line":    {login["props"], told{"user": `{name: "Ann\nLee", password: <secret>}`}},
		"what the secret field holds stays out of states": {login["state"], []any{"<secret>", "{open: false}"}},
	} {
		if !reflect.DeepEqual(c.got, c.want) {
			t.Errorf("%s: got %v, want %v", name, c.got, c.want)
		}
	}
}

func TestAnAppWithoutATreeSaysWhy(t *testing.T) {
	for kind, want := range map[string]error{"release": errNoReact, "paper": errOldReact} {
		if said := controlSays(t, treeSession(t, kind), "tree {}"); said["ok"] != false || said["message"] != want.Error() {
			t.Errorf("%s: %v", kind, said)
		}
	}
}

// The answer comes from the app, which can send anything: no number of it leads out of the lists, and no name begins a line.
func TestATreeThatNoScriptOfOursWroteIsRefused(t *testing.T) {
	for raw, fine := range map[string]bool{
		`{"screen":[9,9],"stacks":["x"],"nodes":[[-1,"A",[0,0,9,9],"","","",-1,[0]]],"hosts":1,"placed":1}`: true,
		`{"stacks":[],"nodes":[[0,"A",null,"","","",-1,[]]]}`:                                               false,
		`{"stacks":[],"nodes":[[-1,"A",null,"","","",1,[]]]}`:                                               false,
		`{"stacks":[],"nodes":[[-1,"A",null,"","","",-1,[0]]]}`:                                             false,
		`{"stacks":[],"nodes":[]}`:                                                                          false,
	} {
		tree := &reactTree{}
		if err := json.Unmarshal([]byte(raw), tree); err != nil {
			t.Fatal(err)
		}
		if err := tree.sane(); (err == nil) != fine {
			t.Errorf("%s: %v", raw, err)
		}
	}
	var n reactNode
	if err := json.Unmarshal([]byte(`[-1,"A\nB\u001b[2J",null,"\u202ex","","",-1,[]]`), &n); err != nil || strings.ContainsAny(n.name+n.text, "\n\x1b\u202e") {
		t.Errorf("%q %q %v", n.name, n.text, err)
	}
}

func TestAPersonReadsTheTreeInLines(t *testing.T) {
	got, isTree := treeLines([]byte(`{"ok":true,"component":{"name":"Text","at":"src/B.jsx:8","text":"Sign in","frame":[1,2,3,4.5],"props":{"b":"2","a":"1"}},
		"inside":[{"name":"Button","at":"src/L.jsx:3","defined":"src/B.jsx","state":["false"]},{"name":"L","at":"src/L.jsx:1","defined":"src/L.jsx"}],"others":2}`))
	want := "Text \"Sign in\"  src/B.jsx:8  [1, 2, 3, 4.5]\n    a = 1\n    b = 2\nin Button  src/L.jsx:3, made in src/B.jsx\n       state false\nin L  src/L.jsx:1\n" +
		"2 more on this screen fit: give X and Y for another\n"
	if !isTree || got != want {
		t.Errorf("got\n%swant\n%s", got, want)
	}
}

func TestWhatTreeIsAskedFor(t *testing.T) {
	for _, args := range [][]string{{"a", "b"}, {"1", "2", "3"}, {"--all", "x"}, {"--deep"}} {
		if _, err := (&Env{}).runTree(t.Context(), args); err == nil {
			t.Errorf("%q was taken", args)
		}
	}
}
