package main

import (
	"encoding/json"
	"os/exec"
	"path/filepath"
	"strings"
	"testing"

	"frostline/adapters/guest"
	"frostline/domain/observe"
	"frostline/render"
)

func intPtr(v int) *int { return &v }

// soak 11-25 (B18): a look whose tree the observer cut says so, in JSON and in words; one that was not cut says nothing.
func TestALookSaysWhenItsTreeWasCut(t *testing.T) {
	t.Parallel()
	var plain lookLabelReply
	plain.noteTreeCut(nil)
	body, err := json.Marshal(&plain)
	if err != nil {
		t.Fatal(err)
	}
	for _, key := range []string{"tree_truncated", "tree_note", "tree_next"} {
		if strings.Contains(string(body), key) {
			t.Errorf("a tree that was not cut must not mention %s: %s", key, body)
		}
	}
	var cutReply lookLabelReply
	cutReply.noteTreeCut(&observe.TreeCut{Limits: true, CapNodes: 5000, CapVisited: 30000, Frontmost: intPtr(43)})
	body, err = json.Marshal(&cutReply)
	if err != nil {
		t.Fatal(err)
	}
	var fields map[string]any
	if err = json.Unmarshal(body, &fields); err != nil {
		t.Fatal(err)
	}
	if fields["tree_truncated"] != true {
		t.Errorf("tree_truncated: %v", fields["tree_truncated"])
	}
	note, _ := fields["tree_note"].(string)
	next, _ := fields["tree_next"].(string)
	if !strings.Contains(note, "at most 5000 nodes listed or 30000 views read") || !strings.Contains(note, "its 43 nodes are here") || !strings.Contains(note, "search this same cut list") || !strings.Contains(next, "take a look --out PATH") {
		t.Errorf("note %q next %q", note, next)
	}
}

// The words are the Python reader's (frostline_human.tree_cut), word for word.
func TestTheCutWordsMatchPython(t *testing.T) {
	t.Parallel()
	if _, err := exec.LookPath("python3"); err != nil {
		t.Skip("python3 is not installed")
	}
	tools, err := filepath.Abs(filepath.Join("..", "..", "..", "stack", "tools"))
	if err != nil {
		t.Fatal(err)
	}
	for name, tc := range map[string]struct {
		reply string
		cut   observe.TreeCut
	}{
		"an older observer, no counts": {`{"truncated":1}`, observe.TreeCut{Limits: true}},
		"caps and frontmost nodes":     {`{"truncated":1,"cap_nodes":5000,"cap_visited":30000,"frontmost_nodes":43}`, observe.TreeCut{Limits: true, CapNodes: 5000, CapVisited: 30000, Frontmost: intPtr(43)}},
		"no frontmost nodes kept":      {`{"truncated":1,"cap_nodes":4000,"cap_visited":9000,"frontmost_nodes":0}`, observe.TreeCut{Limits: true, CapNodes: 4000, CapVisited: 9000, Frontmost: intPtr(0)}},
		"caps only":                    {`{"truncated":true,"cap_nodes":123,"cap_visited":456}`, observe.TreeCut{Limits: true, CapNodes: 123, CapVisited: 456}},
	} {
		script := "import json,sys\nsys.path.insert(0, sys.argv[1])\nimport frostline_human as H\nr = H.tree_cut(json.loads(sys.argv[2]))\nprint(json.dumps([r['note'], r['next']]))"
		out, runErr := exec.CommandContext(t.Context(), "python3", "-I", "-c", script, tools, tc.reply).Output() //nolint:gosec // fixed script, test data
		if runErr != nil {
			t.Fatalf("%s: %v", name, runErr)
		}
		var python []string
		if err = json.Unmarshal(out, &python); err != nil || len(python) != 2 {
			t.Fatalf("%s: %q: %v", name, out, err)
		}
		note, next := tc.cut.Words()
		if note != python[0] || next != python[1] {
			t.Errorf("%s: Go and Python differ:\nGo     %q\nPython %q", name, note, python[0])
		}
	}
}

// What was not read is said in the same words by the core and by the Python steps (taps by coordinates, flows).
func TestTheUnreadWordsMatchPython(t *testing.T) {
	t.Parallel()
	if _, err := exec.LookPath("python3"); err != nil {
		t.Skip("python3 is not installed")
	}
	tools, err := filepath.Abs(filepath.Join("..", "..", "..", "stack", "tools"))
	if err != nil {
		t.Fatal(err)
	}
	const script = "import json,sys\nsys.path.insert(0, sys.argv[1])\nimport frostline_human as H\nprint(json.dumps(H.unread(json.loads(sys.argv[2]))))"
	for _, marks := range []string{`"x":1`, `"ax_skipped":0,"ax_slow":["A"]`, `"ax_skipped":"1"`, `"ax_skipped":1`, `"ax_budget_hit":true`, `"ax_budget_hit":1`, `"truncated":1,"ax_skipped":1`,
		`"ax_budget_hit":1,"ax_skipped":2,"ax_slow":["Shop.List"]`, `"ax_budget_hit":true,"ax_skipped":0`, `"ax_rest":true`, `"ax_rest":1,"ax_budget_hit":true`, `"ax_rest":1,"ax_skipped":1`, `"ax_rest":0`,
		`"ax_skipped":2,"ax_slow":["Shop.List"]`, `"ax_skipped":2,"ax_slow":["A","B","C"]`, `"ax_skipped":9,"ax_slow":["A","B","C","D","E"]`, `"ax_skipped":1,"ax_slow":["` + strings.Repeat("Long", 30) + `"]`} {
		reply := `{"status":"ok","nodes":[{"i":0,"c":[60,20]}],` + marks + `}`
		checked, treeErr := guest.ValidateTree([]byte(reply))
		if treeErr != nil {
			t.Fatal(treeErr)
		}
		tree, _ := checked.Value()
		out, runErr := exec.CommandContext(t.Context(), "python3", "-I", "-c", script, tools, reply).Output() //nolint:gosec // fixed script, test data
		if runErr != nil {
			t.Fatalf("%s: %v", marks, runErr)
		}
		var python string
		if err = json.Unmarshal(out, &python); err != nil || python != tree.Cut().Unread() {
			t.Errorf("%s: Go %q, Python %q (%v)", marks, tree.Cut().Unread(), python, err)
		}
	}
}

// From the observer's reply to what a caller reads: a look with a slow part missing says so and what to do, as JSON (which Code Mode
// and MCP hand on as it is) and as text; so does look --raw.
func TestALookSaysWhenAPartOfTheAppWasTooSlow(t *testing.T) {
	t.Parallel()
	const slow = "Part of the app answered too slowly and is missing here."
	for mark, words := range map[string][2]string{
		`"ax_skipped":1`: {slow, "look again later (the slow part is read again in 30 s at the earliest)"},
		`"ax_budget_hit":true`: {
			"There was no time to read all of the app in one look, so a part of it is missing here.",
			"look --out PATH to see the screen, or wait LABEL to search all of it (it reads on where a look had no more time)",
		},
		`"ax_skipped":1,"ax_budget_hit":true,"ax_retry_ms":1500`: {
			"Part of the app answered too slowly and is missing here, and there was no time for all of the rest.",
			"look --out PATH to see the screen, or wait LABEL to search all of it (it reads on where a look had no more time, and the slow part is read again in 2 s at the earliest)",
		},
	} {
		note, next := words[0], words[1]
		checked, err := guest.ValidateTree([]byte(`{"status":"ok","nodes":[{"i":0,"c":[60,20],"f":[40,10,40,20],"label":"9:41","vis":true}],` + mark + `}`))
		if err != nil {
			t.Fatal(err)
		}
		tree, _ := checked.Value()
		labels := tree.Labels(observe.LabelOptions{Width: 402, Height: 874})
		reply := lookLabelReply{LabelSummary: &labels, Verdict: "ok", OK: true}
		reply.noteTreeCut(tree.Cut())
		body, err := json.Marshal(&reply)
		if err != nil {
			t.Fatal(err)
		}
		var fields struct {
			Note      string `json:"tree_note"`
			Next      string `json:"tree_next"`
			Truncated bool   `json:"tree_truncated"`
		}
		if err = json.Unmarshal(body, &fields); err != nil || !fields.Truncated || fields.Note != note || !strings.HasPrefix(fields.Next, next) {
			t.Errorf("%s: %+v %v", mark, fields, err)
		}
		var page strings.Builder
		if err = render.Look(&page, body); err != nil || !strings.HasPrefix(page.String(), "Screen: 1 label\n") || !strings.Contains(page.String(), "\n  "+note+"\n  Next:  "+next) {
			t.Errorf("%s: %q %v", mark, page.String(), err)
		}
	}
	both := observe.TreeCut{Limits: true, Slow: true}
	if words, _ := both.Words(); !strings.HasPrefix(words, slow+" This screen is bigger than one tree read keeps") {
		t.Errorf("both: %q", words)
	}
}
