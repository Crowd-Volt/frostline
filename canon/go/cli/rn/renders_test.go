package rn

import (
	"bytes"
	"encoding/json"
	"os/exec"
	"strings"
	"testing"
)

// commitsOf has node work out the expression that ends the counting in the app of testdata/react_commits.js.
func commitsOf(t *testing.T, kind string) *session {
	t.Helper()
	node, err := exec.LookPath("node")
	if err != nil {
		t.Skip("node stands in for the app's own JavaScript")
	}
	front := debuggedMetroOf(t, "d", []told{debugPage("d-1", true)}, nil, nil, func(expression string) string {
		run := exec.CommandContext(t.Context(), node, "testdata/react_commits.js", kind) // #nosec G204 -- node on a file of ours
		run.Stdin = strings.NewReader(expression)
		out, rerr := run.CombinedOutput()
		if rerr != nil {
			t.Errorf("node: %v: %s", rerr, out)
		}
		return string(out)
	}, namesLines)
	front.app.lastBundle = "/index.bundle?platform=ios&dev=true"
	return &session{front: front, opts: &Options{Project: "/work/app"}}
}

func TestRendersAreCountedWithTheirReasons(t *testing.T) {
	raw, _ := json.Marshal(controlSays(t, commitsOf(t, "app"), `renders {"do":"stop"}`))
	var said struct {
		Advice     string      `json:"advice"`
		Components []renderRow `json:"components"`
		Notes      []string    `json:"notes"`
		Commits    int         `json:"commits"`
		Library    int         `json:"library_renders"`
	}
	if err := json.Unmarshal(raw, &said); err != nil {
		t.Fatal(err)
	}
	got := map[string]renderRow{}
	for _, row := range said.Components {
		got[row.Name] = row
	}
	for name, want := range map[string]renderRow{
		"App": {Defined: "src/App.jsx", Renders: 3, Causes: 21, MS: 15, Why: []string{"its useState 1 changed (last from 2 to 3), 3 times"}}, // 9 less the two rows, three times
		"Row": {At: "src/App.jsx:10", Renders: 6, Unneeded: 6, MS: 12, Why: []string{"nothing of its own changed: what it lies in rendered, 6 times"}},
		"Careful": {At: "src/App.jsx:20", Renders: 3, Unneeded: 2, Why: []string{"prop style was made anew with the same contents, 3 times", "prop list was made anew with the same contents, 3 times",
			"prop onPress is a function that was made anew, 3 times", "prop lazy changed, 3 times"}},
		"Themed": {At: "src/App.jsx:30", Renders: 3, Unneeded: 2, Why: []string{"nothing of its own changed: what it lies in rendered, 2 times", "the context Theme changed, once"}},
		"Login": {At: "src/App.jsx:40", Renders: 3, Why: []string{`its state.typed changed (last from "hunt2" to "hunt3"), 3 times`, "its state.n changed (last from 2 to 3), 3 times",
			"prop token changed, 3 times"}},
	} {
		have, _ := json.Marshal(got[name])
		want.Name = name
		if name == "Row" {
			want.Defined = "src/Login.jsx"
		}
		if name == "Careful" { // the getter of the app is not read, so its prop counts as another one
			want.Unneeded = 0
		}
		if wish, _ := json.Marshal(want); !bytes.Equal(have, wish) {
			t.Errorf("%s:\n%s\nwant\n%s", name, have, wish)
		}
	}
	if len(said.Components) != 5 || said.Commits != 3 || said.Library != 6 || len(said.Notes) != 0 {
		t.Errorf("%s", raw)
	}
	if said.Advice != "Row rendered 6 times without a change that shows: React.memo around it would spare that" {
		t.Error(said.Advice)
	}
}

// Each letter of a password goes through a state, so beside such a field no text is told.
func TestRendersBesideAPasswordTellNoText(t *testing.T) {
	raw, _ := json.Marshal(controlSays(t, commitsOf(t, "secure"), `renders {"do":"stop"}`))
	if said := string(raw); strings.Contains(said, "hunt") || !strings.Contains(said, `its state.n changed (last from 2 to 3), 3 times`) || !strings.Contains(said, "no text of a state is told") {
		t.Error(said)
	}
}

func TestRendersThatNobodyCounts(t *testing.T) {
	for kind, want := range map[string]error{"nobody": errNotCounting, "no-hook": errNotCounting} {
		if said := controlSays(t, commitsOf(t, kind), `renders {"do":"stop"}`); said["ok"] != false || said["message"] != want.Error() {
			t.Errorf("%s: %v", kind, said)
		}
	}
	if said := controlSays(t, commitsOf(t, "app"), `renders {"do":"later"}`); said["error"] != "usage" {
		t.Errorf("%v", said)
	}
	for _, args := range [][]string{{"now"}, {"start", "stop"}, {"start", "--all"}, {"--deep"}} {
		if _, err := (&Env{}).runRenders(t.Context(), args); err == nil {
			t.Errorf("%q was taken", args)
		}
	}
}

// The answer comes from the app: no number leads out of its lists, no name begins a line.
func TestACountThatNoScriptOfOursWroteIsRefused(t *testing.T) {
	for raw, want := range map[string]error{
		`{"stacks":["x"],"parts":[["A",1,0,0,0,0,false,[0],[],0,[],[],[]]]}`:  nil,
		`{"stacks":["x"],"parts":[["A",1,0,0,0,0,false,[1],[],0,[],[],[]]]}`:  errRenderShape,
		`{"stacks":["x"],"parts":[["A",1,0,0,0,0,false,[],[-1],0,[],[],[]]]}`: errRenderShape,
		`{"error":"no-hook"}`: errNoCommits, `{"error":"x"}`: errNoReact,
	} {
		book := &renderBook{}
		if err := json.Unmarshal([]byte(raw), book); err != nil {
			t.Fatal(err)
		}
		if err := book.sane(); err != want { //nolint:errorlint // one of ours, as it is
			t.Errorf("%s: %v", raw, err)
		}
	}
	var p renderPart
	if err := json.Unmarshal([]byte(`["A\nB\u001b[2J",1,0,0,0,0,false,[],[],0,[["s\n",1,"\u001b[2J","b\nc"]],[["p\n",1,0,0,0]],[["c\n",1]]]`), &p); err != nil || strings.ContainsAny(p.name+strings.Join(p.why(), ""), "\n\x1b") {
		t.Errorf("%q %q %v", p.name, p.why(), err)
	}
}

func TestAdviceForAComponentThatIsInMemoAlready(t *testing.T) {
	for want, p := range map[string]renderPart{
		"A rendered 5 times without a change that shows: it is in React.memo already, so keep style, onPress between renders (useMemo, useCallback, or outside the component)":    {memo: true, props: []whyProp{{name: "style", same: 5}, {name: "onPress", function: 5}}},
		"A rendered 5 times without a change that shows: React.memo around it, and keep style between renders (useMemo, useCallback, or outside the component), would spare that": {props: []whyProp{{name: "style", same: 5}}},
		"A rendered 5 times without a change that shows": {memo: true},
	} {
		p.name, p.unneeded = "A", 5
		if got := (&renderBook{}).advice([]*renderPart{{name: "B", unneeded: 1}, &p}); got != want {
			t.Errorf("got  %s\nwant %s", got, want)
		}
	}
}

func TestAPersonReadsTheRendersInLines(t *testing.T) {
	got, isCount := renderLines([]byte(`{"ok":true,"commits":3,"library_renders":9,"advice":"Do it","notes":["a part"],"components":[{"name":"Row","at":"src/A.jsx:3","defined":"src/R.jsx","renders":6,"unneeded":5,"ms":1.5,"why":["x, 6 times"]},
		{"name":"App","defined":"src/A.jsx","renders":1,"causes":8}]}`))
	want := "React drew 3 times\nRow  src/A.jsx:3, made in src/R.jsx  rendered again 6 times, 5 in vain, 1.5 ms\n    x, 6 times\nApp  src/A.jsx  rendered again once\n" +
		"    8 renders of others came with its changes\ncomponents of libraries rendered 9 times (--all tells of them)\nDo it\na part\n"
	if !isCount || got != want {
		t.Errorf("got\n%swant\n%s", got, want)
	}
}
