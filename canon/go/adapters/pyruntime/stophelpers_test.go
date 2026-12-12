package pyruntime

import (
	"os"
	"path/filepath"
	"testing"
)

// The stable-root release is the kit's views tool, as an update runs it; it answers the targets it released, and none when the
// tool fails or prints no answer.
func TestTheStableRootReleaseAnswersTheTargetsOrNone(t *testing.T) {
	kit := t.TempDir()
	tool := filepath.Join(kit, "stack", "tools", "frostline_views.py")
	if err := os.MkdirAll(filepath.Dir(tool), 0o750); err != nil {
		t.Fatal(err)
	}
	for script, want := range map[string]string{
		`import json, sys; assert sys.argv[1:] == ["--release-stable"], sys.argv; print(json.dumps({"released": [{"target": "/a", "view": "v"}, {"target": "/b"}], "errors": []}, indent=1))`: `["/a","/b"]`,
		`import sys; sys.exit(1)`: `[]`,
		`print("not json")`:       `[]`,
	} {
		if err := os.WriteFile(tool, []byte(script+"\n"), 0o600); err != nil {
			t.Fatal(err)
		}
		if got := string(Tools{Kit: kit}.ReleaseStable(t.Context())); got != want {
			t.Errorf("%s:\n got %s\nwant %s", script, got, want)
		}
	}
}
