//go:build linux

package run

import (
	"context"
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
