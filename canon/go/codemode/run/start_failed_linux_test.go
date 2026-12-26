//go:build linux

package run

import (
	"context"
	"strings"
	"testing"

	"frostline/codemode/runjson"
)

// What `up` answers for an app that lacks a framework it links (its message, next and hint, as on a real device).
const (
	loaderMessage = "app exited before first UI: dyld: Library not loaded: @rpath/GreensKit.framework/GreensKit Referenced from: <99075C14> " +
		"/Volumes/SystemRoot/var/lib/frostline/frostline-apps/com.example.greens-3d24/expanded/Greens.app/Greens Reason: tried: " +
		"'/Volumes/SystemRoot/var/lib/frostline/dn-7a/p/run/GreensKit' (no such file); the session is kept on device mine (screenshot, logs, " +
		"snapshot, doctor); end it with frostline --device mine down"
	loaderNext = "frostline --device mine down"
	loaderHint = "the build lacks a library it links: add the complete .app from Build/Products; then start the app again"
)

func startFailed(t *testing.T, token runjson.Object) runjson.Object {
	t.Helper()
	caller := &fakeCaller{reply: func([]string) jsonValue {
		return runjson.Object{"ok": false, "cmd": "up", "error": "launch-failed", "message": loaderMessage, "next": loaderNext, "hint": loaderHint, "why": "loader"}
	}}
	b, err := NewBroker(&BrokerOptions{Caller: caller, RunID: "r-greens", Device: "mine", Token: token})
	if err != nil {
		t.Fatal(err)
	}
	req, err := runjson.Decode([]byte(`{"op": "device", "args": {"path": "up", "options": {"app": "Greens"}}}`))
	if err != nil {
		t.Fatal(err)
	}
	return b.HandleValue(context.Background(), req)
}

// A script whose app did not start reads why, as its shell would, and which device stays up.
func TestAFailedStartSaysWhyInAScript(t *testing.T) {
	reply := startFailed(t, nil)
	message := runjson.Text(reply["message"])
	for _, word := range []string{"GreensKit.framework/GreensKit", "Reason: tried", "no such file", "frostline --device mine down"} {
		if !strings.Contains(message, word) {
			t.Errorf("no %q in %q", word, message)
		}
	}
	if strings.Contains(message, "/var/lib/frostline") {
		t.Errorf("a folder of the machine in %q", message)
	}
	if reply["error"] != "launch-failed" || reply["next"] != loaderNext || reply["hint"] != loaderHint {
		t.Errorf("reply %s", runjson.Encode(reply))
	}
}

func TestAFailedStartKeepsTheBrokersWordsForADelegatedRun(t *testing.T) {
	reply := startFailed(t, runjson.Object{"scopes": []any{"drive"}, "devices": []any{"mine"}, "name": "ci", "hash": strings.Repeat("5", 64)})
	if reply["message"] != "up failed (launch-failed)" || reply["next"] != nil || reply["hint"] != nil {
		t.Errorf("reply %s", runjson.Encode(reply))
	}
}
