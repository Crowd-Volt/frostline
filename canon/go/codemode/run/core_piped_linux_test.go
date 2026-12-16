//go:build linux

package run

import (
	"context"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"frostline/codemode/runjson"
	"frostline/codemode/runpolicy"
	"frostline/codemode/runverbs"
)

// test_piped_paths (REVIEW-1685 finding 2): in a piped session a flow file the script names is read for file references too,
// and refused before it reaches the device.
func TestAFlowTheScriptNamesIsReadForFileReferencesToo(t *testing.T) {
	state, err := filepath.EvalSymlinks(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	root := filepath.Join(state, "code-mode-files")
	flow, err := runverbs.ArtifactPath(runverbs.Area{Root: root}, "flows/check.yaml", false)
	if err != nil {
		t.Fatal(err)
	}
	if err = os.MkdirAll(filepath.Dir(flow), 0o700); err != nil {
		t.Fatal(err)
	}
	if err = os.WriteFile(flow, []byte("appId: a.b\n---\n- runFlow: /etc/x.yaml\n"), 0o600); err != nil {
		t.Fatal(err)
	}
	t.Setenv(runpolicy.PipeEnv, "") // the run's environment says it is piped, whatever this process's says
	caller := &fakeCaller{reply: func([]string) jsonValue { return runjson.Object{"ok": true} }}
	b, err := NewBroker(&BrokerOptions{Caller: caller, RunID: "r", Device: "d1", State: state, Environ: []string{runpolicy.PipeEnv + "=id"}})
	if err != nil {
		t.Fatal(err)
	}
	reply := b.HandleValue(context.Background(),
		runjson.Object{"op": "device", "args": runjson.Object{"path": "test.flow", "options": runjson.Object{"file": "flows/check.yaml"}}})
	if reply["ok"] != false || !strings.Contains(string(runjson.Encode(reply)), "runFlow cannot open a file") {
		t.Fatalf("reply %v", reply)
	}
	if made := caller.made(); len(made) != 0 {
		t.Fatalf("the flow reached the device: %q", made)
	}
}
