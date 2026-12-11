package observeverbs

import (
	"os"
	"path/filepath"
	"strings"
	"testing"

	"frostline/ports"
)

const pushID = "5A1B2C3D-0000-4E5F-8A9B-0123456789AB"

func pushDevice(outcome string, foreground bool) *fakeDevice {
	device := toolDevice(nil)
	device.push = ports.PushState{Outcome: outcome, ID: pushID, Foreground: foreground}
	return device
}

// The payload reaches the display host re-encoded from what the core parsed, and the reply says what the host did without
// repeating the payload.
func TestPushHandsTheHostTheParsedPayloadAndNeverRepeatsIt(t *testing.T) {
	t.Parallel()
	device := pushDevice("offered", true)
	got := newRig(device).serve(t, "device push",
		`{"bundle":"org.example.toy","payload_text":"{ \"aps\" : {\"alert\":{\"title\":\"Order <42>\",\"body\":\"code 123456\"}}, \"n\": 1e3 }"}`)
	if !got.flag("ok") || !got.flag("delivered") || got.str("outcome") != "offered" || !got.flag("foreground") || got.str("id") != pushID {
		t.Fatalf("answer %s", got.stdout)
	}
	want := `org.example.toy {"aps":{"alert":{"body":"code 123456","title":"Order <42>"}},"n":1e3}`
	if len(device.pushed) != 1 || device.pushed[0] != want {
		t.Fatalf("pushed %q, want %q", device.pushed, want)
	}
	if strings.Contains(got.stdout, "code 1") || strings.Contains(got.stdout, "Order") {
		t.Fatalf("the reply repeats the payload: %s", got.stdout)
	}
}

func TestPushReadsAFileTheFrontSentOrStdin(t *testing.T) {
	t.Parallel()
	path := filepath.Join(t.TempDir(), "payload.json")
	if err := os.WriteFile(path, []byte(`{"aps":{"alert":"hi"}}`), 0o600); err != nil {
		t.Fatal(err)
	}
	file, err := os.Open(path) //nolint:gosec // a test folder
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = file.Close() })
	device := pushDevice("banner", false)
	rig := newRig(device)
	rig.input = file
	if got := rig.serve(t, "device push", `{"bundle":"org.example.toy","payload":"/sent/payload.json"}`); !got.flag("delivered") ||
		device.pushed[0] != `org.example.toy {"aps":{"alert":"hi"}}` {
		t.Fatalf("a file: %s %q", got.stdout, device.pushed)
	}
	piped := pushDevice("offered", true)
	rig = newRig(piped)
	rig.stdin = strings.NewReader(`{"aps":{"badge":3}}` + "\n")
	if got := rig.serve(t, "device push", `{"bundle":"org.example.toy","payload":"-"}`); !got.flag("delivered") ||
		piped.pushed[0] != `org.example.toy {"aps":{"badge":3}}` {
		t.Fatalf("stdin: %s %q", got.stdout, piped.pushed)
	}
}

// Every refusal happens before anything reaches the device.
func TestPushRefusesABadBundleOrPayloadBeforeSendingAnything(t *testing.T) {
	t.Parallel()
	for _, c := range []struct{ name, args string }{
		{"no bundle", `{"payload_text":"{\"aps\":{}}"}`},
		{"a bundle with a slash", `{"bundle":"../org.example.toy","payload_text":"{\"aps\":{}}"}`},
		{"a bundle with a newline", `{"bundle":"org.example.toy\nx","payload_text":"{\"aps\":{}}"}`},
		{"a bundle too long", `{"bundle":"` + strings.Repeat("a", 156) + `","payload_text":"{\"aps\":{}}"}`},
		{"no payload", `{"bundle":"org.example.toy"}`},
		{"two payloads", `{"bundle":"org.example.toy","payload":"-","payload_text":"{\"aps\":{}}"}`},
		{"stdin with none", `{"bundle":"org.example.toy","payload":"-"}`},
		{"a path the front did not send", `{"bundle":"org.example.toy","payload":"/etc/passwd"}`},
		{"not JSON", `{"bundle":"org.example.toy","payload_text":"aps"}`},
		{"an array", `{"bundle":"org.example.toy","payload_text":"[{\"aps\":{}}]"}`},
		{"no aps", `{"bundle":"org.example.toy","payload_text":"{\"alert\":\"hi\"}"}`},
		{"aps not an object", `{"bundle":"org.example.toy","payload_text":"{\"aps\":\"hi\"}"}`},
		{"trailing data", `{"bundle":"org.example.toy","payload_text":"{\"aps\":{}} {}"}`},
		{"a repeated member", `{"bundle":"org.example.toy","payload_text":"{\"aps\":{\"alert\":\"a\",\"alert\":\"b\"}}"}`},
		{"a repeated top member", `{"bundle":"org.example.toy","payload_text":"{\"aps\":{},\"x\":[{\"k\":1}],\"aps\":{}}"}`},
		{"an array 2000 deep", `{"bundle":"org.example.toy","payload_text":"{\"aps\":{},\"x\":` + strings.Repeat("[", 2000) +
			strings.Repeat("]", 2000) + `}"}`},
		{"objects 65 deep", `{"bundle":"org.example.toy","payload_text":"{\"aps\":{}` + strings.Repeat(`,\"a\":{`, 64) + `\"b\":1` +
			strings.Repeat("}", 65) + `"}`},
		{"over APNs' limit", `{"bundle":"org.example.toy","payload_text":"{\"aps\":{},\"x\":\"` + strings.Repeat("a", pushPayloadMax) + `\"}"}`},
		// 700 U+2028 are 2100 bytes as sent and 4200 once re-encoded (each a 6-byte escape): the cap holds for what goes out
		{"over APNs' limit once encoded", `{"bundle":"org.example.toy","payload_text":"{\"aps\":{},\"x\":\"` + strings.Repeat("\u2028", 700) + `\"}"}`},
	} {
		device := pushDevice("offered", true)
		got := newRig(device).serve(t, "device push", c.args)
		if got.flag("ok") || got.str("error") != "usage" || len(device.pushed) != 0 {
			t.Errorf("%s: %s (pushed %q)", c.name, got.stdout, device.pushed)
		}
	}
}

func TestPushRefusesStdinPastTheLimitWithoutReadingItAll(t *testing.T) {
	t.Parallel()
	stdin := &countingReader{r: strings.NewReader(`{"aps":{},"x":"` + strings.Repeat("a", 1<<20) + `"}`)}
	device := pushDevice("offered", true)
	rig := newRig(device)
	rig.stdin = stdin
	if got := rig.serve(t, "device push", `{"bundle":"org.example.toy","payload":"-"}`); got.flag("ok") || len(device.pushed) != 0 {
		t.Fatalf("a 1 MiB payload: %s", got.stdout)
	}
	if stdin.read > pushPayloadMax+1 {
		t.Fatalf("read %d bytes of stdin, want at most %d", stdin.read, pushPayloadMax+1)
	}
}

// A bundle id starts with a letter or digit: one that starts with '.' is refused even when the session's record names it (a leading
// '-' never gets that far: the call's words refuse what could read as an option).
func TestPushRefusesABundleStartingWithAPeriod(t *testing.T) {
	t.Parallel()
	device := pushDevice("offered", true)
	device.session.BundleID = ".org.example.toy"
	got := newRig(device).serve(t, "device push", `{"bundle":".org.example.toy","payload_text":"{\"aps\":{\"alert\":\"hi\"}}"}`)
	if got.flag("ok") || got.str("error") != "usage" || len(device.pushed) != 0 {
		t.Fatalf("a leading period: %s (pushed %q)", got.stdout, device.pushed)
	}
}

// A payload exactly pushDepthMax deep goes; the refusal of a repeated name does not repeat the name.
func TestPushTakesSixtyFourLevelsAndNeverQuotesARepeatedName(t *testing.T) {
	t.Parallel()
	deep := `{"aps":{}` + strings.Repeat(`,"a":{`, pushDepthMax-1) + `"b":1` + strings.Repeat("}", pushDepthMax) // 64 objects
	if why := payloadShape([]byte(deep)); why != "" {
		t.Fatalf("%d levels: %s", pushDepthMax, why)
	}
	device := pushDevice("offered", true)
	got := newRig(device).serve(t, "device push", `{"bundle":"org.example.toy","payload_text":"{\"aps\":{},\"secret-key-9\":1,\"secret-key-9\":2}"}`)
	if got.flag("ok") || strings.Contains(got.stdout, "secret-key-9") || len(device.pushed) != 0 {
		t.Fatalf("a repeated name: %s", got.stdout)
	}
}

// A different repeated name in two objects is not a repeat; the same name twice in one object is.
func TestRepeatedMemberLooksWithinEachObject(t *testing.T) {
	t.Parallel()
	for raw, want := range map[string]bool{
		`{"aps":{"alert":"a"},"alert":"b"}`:         false,
		`{"a":[{"k":1},{"k":2}],"k":3}`:             false,
		`{"a":{"b":{"c":1,"c":2}}}`:                 true,
		`{"a":["k","k"],"k":1}`:                     false,
		`{"a":1,"b":{"x":[1,{"y":2}],"z":3},"a":2}`: true,
	} {
		if got := payloadShape([]byte(raw)) != ""; got != want {
			t.Errorf("%s: repeated %v, want %v", raw, got, want)
		}
	}
}

func TestPushGoesOnlyToTheAppThatIsUp(t *testing.T) {
	t.Parallel()
	device := pushDevice("offered", true)
	got := newRig(device).serve(t, "device push", `{"bundle":"org.example.other","payload_text":"{\"aps\":{\"alert\":\"hi\"}}"}`)
	if got.flag("ok") || got.str("error") != "usage" || len(device.pushed) != 0 || !strings.Contains(got.str("message"), "org.example.toy") {
		t.Fatalf("another app: %s (pushed %q)", got.stdout, device.pushed)
	}
	gone := pushDevice("offered", true)
	gone.exited = true
	if got := newRig(gone).serve(t, "device push", `{"bundle":"org.example.toy","payload_text":"{\"aps\":{\"alert\":\"hi\"}}"}`); got.flag("ok") ||
		len(gone.pushed) != 0 {
		t.Fatalf("an app that exited: %s", got.stdout)
	}
}

// What the host's engine did decides the reply: delivered, not delivered with what to do, or a failure.
func TestPushSaysWhatTheHostDid(t *testing.T) {
	t.Parallel()
	args := `{"bundle":"org.example.toy","payload_text":"{\"aps\":{\"alert\":\"hi\"}}"}`
	for outcome, want := range map[string]struct {
		error, next   string
		ok, delivered bool
	}{
		"offered":          {ok: true, delivered: true},
		"banner":           {ok: true, delivered: true},
		"not-authorized":   {ok: true, next: "permission"},
		"silent":           {ok: true, next: "aps.alert"},
		"no-engine":        {error: "unsupported"},
		"unsupported":      {error: "unsupported"},
		"rejected":         {error: "device-failed"},
		"malformed":        {error: "device-failed"},
		"engine-busy":      {error: "device-failed", next: "before pushing again"},
		"not-running":      {error: "device-failed", next: "once the app is up"},
		"something-unseen": {error: "device-failed"},
	} {
		got := newRig(pushDevice(outcome, true)).serve(t, "device push", args)
		if got.flag("ok") != want.ok || got.flag("delivered") != want.delivered || got.str("error") != want.error ||
			!strings.Contains(got.str("next"), want.next) {
			t.Errorf("%s: %s", outcome, got.stdout)
		}
	}
	stalled := pushDevice("offered", true)
	stalled.pushErr = &ports.ReadError{Kind: ports.ReadTimedOut, WaitedMS: 8000}
	if got := newRig(stalled).serve(t, "device push", args); got.flag("ok") || got.str("error") != "unsupported" ||
		!strings.Contains(got.str("next"), "version") {
		t.Fatalf("no answer from the host (a kit before the follower): %s", got.stdout)
	}
}
