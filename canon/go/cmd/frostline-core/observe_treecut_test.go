package main

import (
	"encoding/json"
	"os/exec"
	"path/filepath"
	"strings"
	"testing"

	"frostline/domain/observe"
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
	cutReply.noteTreeCut(&observe.TreeCut{CapNodes: 5000, CapVisited: 30000, Frontmost: intPtr(43)})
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
		"an older observer, no counts": {`{"truncated":1}`, observe.TreeCut{}},
		"caps and frontmost nodes":     {`{"truncated":1,"cap_nodes":5000,"cap_visited":30000,"frontmost_nodes":43}`, observe.TreeCut{CapNodes: 5000, CapVisited: 30000, Frontmost: intPtr(43)}},
		"no frontmost nodes kept":      {`{"truncated":1,"cap_nodes":4000,"cap_visited":9000,"frontmost_nodes":0}`, observe.TreeCut{CapNodes: 4000, CapVisited: 9000, Frontmost: intPtr(0)}},
		"caps only":                    {`{"truncated":true,"cap_nodes":123,"cap_visited":456}`, observe.TreeCut{CapNodes: 123, CapVisited: 456}},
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
