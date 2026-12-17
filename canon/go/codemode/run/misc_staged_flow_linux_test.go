//go:build linux

package run

import (
	"context"
	"path/filepath"
	"strings"
	"testing"

	"frostline/codemode/runjson"
	"frostline/codemode/runverbs"
)

// A staged flow names a file the run staged, never a path on the machine: the broker refuses one before any call.
func TestStagedFlowMachinePathsAreRefusedByTheBroker(t *testing.T) {
	caller := &fakeCaller{reply: func([]string) jsonValue { return runjson.Object{"ok": true} }}
	b := newTestBroker(t, caller, nil)
	req, err := runjson.Decode([]byte(`{"op": "device", "args": {"path": "test.flow", "options": {"file": "/private/flow.yaml"}}}`))
	if err != nil {
		t.Fatal(err)
	}
	reply := b.HandleValue(context.Background(), req)
	declared, _ := runverbs.CallDeclaration("test.flow")
	if reply["error"] != "usage" || reply["accepted"] != declared || declared == "" || len(caller.made()) != 0 {
		t.Fatalf("reply %v, calls %q", reply, caller.made())
	}
}

// A flow path is read in the script folder, and every refusal names that folder: a relative path to a missing file says
// which file it looked for, an absolute path inside the folder is the same file, and one outside it says why not (#3332).
func TestAFlowPathNamesTheScriptFolder(t *testing.T) {
	caller := &fakeCaller{reply: func([]string) jsonValue { return runjson.Object{"ok": true} }}
	b := parityBroker(t, caller, "flow-path", nil)
	root, err := runverbs.ArtifactRoot(nil, b.opts.State)
	if err != nil {
		t.Fatal(err)
	}
	stageFile(t, filepath.Join(root, "flows", "check.yaml"))
	folder := "The folder: " + root[:min(len(root), 24)] // the message is clipped at 200 characters; the folder comes last
	for _, c := range []struct {
		file  string
		says  []string
		calls int
	}{
		{"flows/check.yaml", nil, 1},
		{filepath.Join(root, "flows", "check.yaml"), nil, 2},
		{"flows/missing.yaml", []string{"no flow flows/missing.yaml in the folder", "frostline test flow PATH", folder}, 2},
		{"/home/someone/check.yaml", []string{"/home/someone/check.yaml is outside the folder", "frostline test flow PATH", folder}, 2},
		{"flows/check.json", []string{".yaml or .yml"}, 2},
	} {
		reply := b.HandleValue(context.Background(), runjson.Object{"op": "device", "args": runjson.Object{
			"path": "test.flow", "options": runjson.Object{"app": "Demo", "file": c.file}}})
		if len(caller.made()) != c.calls {
			t.Errorf("%s: %d calls, want %d: %s", c.file, len(caller.made()), c.calls, runjson.Encode(reply))
		}
		if c.says == nil {
			if last := caller.made()[len(caller.made())-1]; last[len(last)-1] != filepath.Join(root, "flows", "check.yaml") {
				t.Errorf("%s ran %q", c.file, last)
			}
			continue
		}
		message, _ := reply["message"].(string)
		for _, part := range c.says {
			if reply["error"] != "usage" || !strings.Contains(message, part) {
				t.Errorf("%s: %s does not say %q", c.file, runjson.Encode(reply), part)
			}
		}
	}
}
