package main

import (
	"bytes"
	"context"
	"strings"
	"testing"
)

func TestTheDeviceHubStartsOnlyFromTheAccountsOwnShell(t *testing.T) {
	hub := func(uid int, env map[string]string, args ...string) (int, string) {
		t.Helper()
		var stdout, stderr bytes.Buffer
		lookup := func(key string) (string, bool) { v, ok := env[key]; return v, ok }
		app := &frontend{stdout: &stdout, stderr: &stderr, lookupEnv: lookup, uid: func() int { return uid },
			getenv: func(key string) string {
				if key == "HOME" {
					return "/home/someone"
				}
				return env[key]
			}}
		code, routed := app.routeDeviceHub(context.Background(), append([]string{"_device-hub"}, args...), false, "", "")
		if !routed {
			t.Fatal("_device-hub was not routed")
		}
		return code, stdout.String() + stderr.String()
	}
	if code, out := hub(0, nil); code != 2 || !strings.Contains(out, "without sudo") {
		t.Fatalf("root: %d %s", code, out)
	}
	for _, marker := range []string{"FROSTLINE_RUN_ID", "FROSTLINE_MCP_CHILD", "FROSTLINE_SERVE_CHILD", "SSH_ORIGINAL_COMMAND"} {
		if code, out := hub(1000, map[string]string{marker: "1"}); code != 2 || !strings.Contains(out, "direct shell") {
			t.Fatalf("%s: %d %s", marker, code, out)
		}
	}
	// The account's own shell gets past both: here an unknown word is what stops it.
	if code, out := hub(1000, nil, "--bogus"); code != 2 || !strings.Contains(strings.ToLower(out), "unknown argument --bogus") {
		t.Fatalf("own shell: %d %s", code, out)
	}
}
