package main

import (
	"bytes"
	"crypto/sha256"
	"encoding/json"
	"fmt"
	"frostline/adapters/workspace/workspacetest"
	"os"
	"path/filepath"
	"testing"

	"frostline/adapters/pyruntime"
	"frostline/api/wire"
	"frostline/domain/principal"
	"frostline/service"
)

// A control socket that is there but is not the resident's (wrong kind of file) is an untrusted endpoint, not an absent one.
func TestLookWithAnUntrustedControlSocketStaysAFailure(t *testing.T) {
	t.Parallel()
	state := t.TempDir()
	must(t, os.Chmod(state, 0o700)) //nolint:gosec // owner-only state root for the pinned-directory check
	agent := filepath.Join(state, "frostline-agent")
	must(t, os.MkdirAll(agent, 0o700))
	doc, err := json.Marshal(map[string]any{"id": "s1", "boot_id": "b", "state": "ready", "frames": "/f", "run": "/r",
		"t_up": 5.0, "supervisor_pid": 7})
	must(t, err)
	seedSolo(t, state, doc)
	sockets := filepath.Join(state, "control-socket")
	must(t, os.MkdirAll(sockets, 0o700))
	hash := sha256.Sum256([]byte(`["s1","b",5,7]`))
	must(t, os.WriteFile(filepath.Join(sockets, fmt.Sprintf("%x.sock", hash[:12])), nil, 0o600)) // a file, not a socket
	uid := uint32(os.Getuid())                                                                   //nolint:gosec // a process uid is not negative
	bridge := &legacyBridge{procRoot: workspacetest.HostProc(t), owners: stateStore(t, state), r: &pyruntime.Runner{State: state, Wrapper: "/bin/true"}}
	args, decodeErr := service.SchemaDecoder(catalog(), "look")(json.RawMessage(`{}`))
	must(t, decodeErr)
	call := &service.Request{
		Caller: service.Caller{Principal: principal.Principal{UID: uid, Role: principal.RoleService}},
		Verb:   "look",
		Args:   args,
		Reply:  wire.ReplyText,
		Output: wire.OutputJSON,
		Stdout: &bytes.Buffer{},
		Stderr: &bytes.Buffer{},
		Commit: func() error { return nil },
	}
	outcome, _ := observationHandlers(state, bridge, uid)["look"](t.Context(), call)
	if outcome.Err == nil || outcome.Err.Code != wire.CodeEvidenceUnavailable || outcome.Code != 21 {
		t.Fatalf("outcome %+v: an untrusted socket must fail as evidence-unavailable", outcome)
	}
}
