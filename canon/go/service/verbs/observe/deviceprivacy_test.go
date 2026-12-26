package observeverbs

import (
	"encoding/json"
	"strings"
	"testing"

	"frostline/ports"
)

func privacyDevice(outcome, service string) *fakeDevice {
	device := toolDevice(nil)
	device.privacy = ports.PrivacyState{Outcome: outcome, Service: service}
	return device
}

// The host gets the three checked words, and the reply names what was set: "all" is every service.
func TestPrivacyHandsTheHostTheCheckedWords(t *testing.T) {
	t.Parallel()
	device := privacyDevice("done", "")
	got := newRig(device).serve(t, "device privacy", `{"change":"grant","bundle":"org.example.toy","service":"camera"}`)
	if !got.flag("ok") || got.str("change") != "grant" || got.str("bundle") != "org.example.toy" ||
		string(got.body["services"]) != `["camera"]` || got.str("next") != "" {
		t.Fatalf("answer %s", got.stdout)
	}
	if len(device.privacies) != 1 || device.privacies[0] != "grant org.example.toy camera" {
		t.Fatalf("asked %q", device.privacies)
	}
	all := privacyDevice("done", "")
	got = newRig(all).serve(t, "device privacy", `{"change":"reset","bundle":"org.example.toy","service":"all"}`)
	if !got.flag("ok") || all.privacies[0] != "reset org.example.toy all" ||
		string(got.body["services"]) != `["calendar","camera","contacts","location","media-library","microphone","motion","notifications",`+
			`"photos","photos-add","reminders","siri","speech","tracking"]` {
		t.Fatalf("all: %s", got.stdout)
	}
	for _, service := range []string{"location", "location-always"} { // the place: while the app is used, and at any time
		place := privacyDevice("done", "")
		got = newRig(place).serve(t, "device privacy", `{"change":"grant","bundle":"org.example.toy","service":"`+service+`"}`)
		if !got.flag("ok") || len(place.privacies) != 1 || place.privacies[0] != "grant org.example.toy "+service ||
			string(got.body["services"]) != `["`+service+`"]` {
			t.Fatalf("%s: %s (asked %q)", service, got.stdout, place.privacies)
		}
	}
	silent := privacyDevice("done", "location") // an app that declares no use of the location: "all" sets the rest and says so
	got = newRig(silent).serve(t, "device privacy", `{"change":"grant","bundle":"org.example.toy","service":"all"}`)
	if !got.flag("ok") || string(got.body["services"]) != `["calendar","camera","contacts","media-library","microphone","motion",`+
		`"notifications","photos","photos-add","reminders","siri","speech","tracking"]` {
		t.Fatalf("all without a location service: %s", got.stdout)
	}
	nowhere := privacyDevice("no-locationd", "location")
	if got = newRig(nowhere).serve(t, "device privacy", `{"change":"grant","bundle":"org.example.toy","service":"location"}`); got.flag("ok") ||
		got.str("error") != "unsupported" || !strings.Contains(got.str("message"), "NSLocationWhenInUseUsageDescription") {
		t.Fatalf("a device without locationd: %s", got.stdout)
	}
	revoked := privacyDevice("done", "")
	if got = newRig(revoked).serve(t, "device privacy", `{"change":"revoke","bundle":"org.example.toy","service":"microphone"}`); !got.flag("ok") ||
		!strings.Contains(got.str("next"), "relaunch") {
		t.Fatalf("a revoke says the app is not ended: %s", got.stdout)
	}
}

// Every refusal happens before anything reaches the device.
func TestPrivacyRefusesBadWordsBeforeSendingAnything(t *testing.T) {
	t.Parallel()
	for _, c := range []struct{ name, args string }{
		{"no action", `{"bundle":"org.example.toy","service":"camera"}`},
		{"an unknown action", `{"change":"allow","bundle":"org.example.toy","service":"camera"}`},
		{"no bundle", `{"change":"grant","service":"camera"}`},
		{"a bundle with a space", `{"change":"grant","bundle":"org.example.toy camera","service":"camera"}`},
		{"a bundle with a newline", `{"change":"grant","bundle":"org.example.toy\nreset","service":"camera"}`},
		{"a bundle too long", `{"change":"grant","bundle":"` + strings.Repeat("a", 156) + `","service":"camera"}`},
		{"no service", `{"change":"grant","bundle":"org.example.toy"}`},
		{"an unknown service", `{"change":"grant","bundle":"org.example.toy","service":"kTCCServiceCamera"}`},
		{"a location that is no word", `{"change":"grant","bundle":"org.example.toy","service":"location-inuse"}`},
		{"a service with a space", `{"change":"grant","bundle":"org.example.toy","service":"camera all"}`},
	} {
		device := privacyDevice("done", "")
		got := newRig(device).serve(t, "device privacy", c.args)
		if got.flag("ok") || got.str("error") != "usage" || len(device.privacies) != 0 {
			t.Errorf("%s: %s (asked %q)", c.name, got.stdout, device.privacies)
		}
	}
}

func TestPrivacyGoesOnlyToTheAppThatIsUp(t *testing.T) {
	t.Parallel()
	device := privacyDevice("done", "")
	got := newRig(device).serve(t, "device privacy", `{"change":"grant","bundle":"org.example.other","service":"camera"}`)
	if got.flag("ok") || got.str("error") != "usage" || len(device.privacies) != 0 || !strings.Contains(got.str("message"), "org.example.toy") ||
		!strings.Contains(got.str("next"), "device privacy grant org.example.toy camera") {
		t.Fatalf("another app: %s (asked %q)", got.stdout, device.privacies)
	}
	gone := privacyDevice("done", "")
	gone.exited = true
	if got := newRig(gone).serve(t, "device privacy", `{"change":"grant","bundle":"org.example.toy","service":"camera"}`); got.flag("ok") ||
		len(gone.privacies) != 0 {
		t.Fatalf("an app that exited: %s", got.stdout)
	}
}

// The app writes its own bundle id, so a session bundle with a space or a line break must not reach the host's request line
// even when the caller names that same bundle: the bundle check refuses it first.
func TestPrivacyRefusesABundleTheRequestLineCannotCarry(t *testing.T) {
	t.Parallel()
	for _, bundle := range []string{"org.example toy", "a\nreset", ".org.example.toy"} {
		device := privacyDevice("done", "")
		device.session.BundleID = bundle
		args, _ := json.Marshal(map[string]string{"change": "grant", "bundle": bundle, "service": "camera"})
		if got := newRig(device).serve(t, "device privacy", string(args)); got.flag("ok") || got.str("error") != "usage" ||
			len(device.privacies) != 0 {
			t.Errorf("%q: %s (asked %q)", bundle, got.stdout, device.privacies)
		}
	}
}

// What the host did decides the reply.
func TestPrivacySaysWhatTheHostDid(t *testing.T) {
	t.Parallel()
	args := `{"change":"grant","bundle":"org.example.toy","service":"all"}`
	for outcome, want := range map[string]struct{ error, message string }{
		"no-tcc":           {error: "unsupported", message: `"camera"`},
		"no-engine":        {error: "unsupported", message: "notifications"},
		"unsupported":      {error: "unsupported", message: `"camera"`},
		"failed":           {error: "device-failed", message: "tried each of the others"},
		"not-running":      {error: "device-failed", message: "set nothing"},
		"malformed":        {error: "device-failed", message: "malformed"},
		"something-unseen": {error: "device-failed", message: "something-unseen"},
	} {
		got := newRig(privacyDevice(outcome, "camera")).serve(t, "device privacy", args)
		if got.flag("ok") || got.str("error") != want.error || !strings.Contains(got.str("message"), want.message) {
			t.Errorf("%s: %s", outcome, got.stdout)
		}
	}
	if got := newRig(privacyDevice("malformed", "")).serve(t, "device privacy", args); strings.Contains(got.str("message"), "tried each of the others") {
		t.Errorf("a malformed answer says the others were set: %s", got.stdout)
	}
	gone := privacyDevice("done", "")
	gone.checkErr = &ports.ReadError{Kind: ports.ReadTimedOut}
	if got := newRig(gone).serve(t, "device privacy", args); got.flag("ok") {
		t.Errorf("a device that went away during the call answered ok: %s", got.stdout)
	}
	stalled := privacyDevice("done", "")
	stalled.privacyErr = &ports.ReadError{Kind: ports.ReadTimedOut, WaitedMS: 10000}
	if got := newRig(stalled).serve(t, "device privacy", args); got.flag("ok") || got.str("error") != "unsupported" ||
		!strings.Contains(got.str("next"), "version") {
		t.Fatalf("no answer from the host (a kit before the follower): %s", got.stdout)
	}
}
