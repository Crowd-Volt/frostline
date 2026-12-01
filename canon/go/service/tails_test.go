package service

import (
	"bytes"
	"context"
	"encoding/json"
	"io"
	"log/slog"
	"strings"
	"sync/atomic"
	"testing"
	"time"

	"frostline/api/wire"
	"frostline/domain/device"
	"frostline/domain/principal"
)

// svcUID is the service account's uid in these tests.
const svcUID = 990

func TestPreviousInputIsAddedAsTheLastKeyOfTheReplyObject(t *testing.T) {
	t.Parallel()
	for name, tc := range map[string]struct{ in, want string }{
		"a line":     {`{"ok":true}` + "\n", `{"ok":true,"previous_input":{"a":1}}` + "\n"},
		"no newline": {`{"ok":true}`, `{"ok":true,"previous_input":{"a":1}}`},
		"empty":      {`{}` + "\n", `{"previous_input":{"a":1}}` + "\n"},
		"nested":     {`{"x":{"y":[1,2]},"z":"}"}` + "\n", `{"x":{"y":[1,2]},"z":"}","previous_input":{"a":1}}` + "\n"},
		"spaced end": {`{ "ok": true }` + "\n", `{ "ok": true ,"previous_input":{"a":1}}` + "\n"},
	} {
		got, ok := splicePrevious([]byte(tc.in), []byte(`{"a":1}`))
		if !ok || string(got) != tc.want || !json.Valid(bytes.TrimRight(got, "\n")) {
			t.Errorf("%s: %q %v", name, got, ok)
		}
	}
	for name, in := range map[string]string{"text": "✓ tap 1 2\n", "two lines": "{\"a\":1}\n{\"b\":2}\n", "array": "[1]\n", "cut": `{"a":`} {
		if got, ok := splicePrevious([]byte(in), []byte(`{}`)); ok {
			t.Errorf("%s was spliced: %q", name, got)
		}
	}
}

// Every verb says in its manifest whether it reads or changes the screen (guard.screen), so a new verb cannot be added without
// the decision: a verb without it waits for the settle, but the manifest must still name it (REVIEW-1810 B1).
func TestEveryVerbIsClassifiedForTheSettle(t *testing.T) {
	t.Parallel()
	cat := catalog(t)
	manifest, err := ManifestFromSchema(cat)
	if err != nil {
		t.Fatal(err)
	}
	for name, verb := range cat.Verbs {
		var m struct {
			Guard struct {
				Screen *bool `json:"screen"`
			} `json:"guard"`
		}
		if err := json.Unmarshal(verb.Manifest, &m); err != nil || m.Guard.Screen == nil {
			t.Errorf("verb %q has no guard.screen in canon/stack/tools/verbs/%s.json: say whether it reads or changes the screen", name, name)
			continue
		}
		parent, _, _ := strings.Cut(name, " ")
		if top, ok := manifest.verbs[parent]; ok && top.Guard.Screen != nil && *top.Guard.Screen != *m.Guard.Screen {
			t.Errorf("%q says screen=%v and its verb %q says %v", name, *m.Guard.Screen, parent, *top.Guard.Screen)
		}
	}
	wait := []string{"ocr", "motion", "stats", "frame", "appearance", "posture", "data", "snapshot", "push-file", "flow", "record", "take",
		"watch", "pinch", "rotate", "open-url", "wait", "look", "tap", "tap-label", "swipe", "key", "type", "screenshot", "ui-tree",
		"wait-for", "wait-stable", "expect", "find", "down", "up", "relaunch", "back", "multitouch", "test", "audio", "_shot"}
	for _, name := range wait {
		if v, ok := manifest.Lookup(name); !ok || !settlesFirst(&v) {
			t.Errorf("%s does not wait for a settle", name)
		}
	}
	never := []string{"ps", "status", "devices", "apps", "logs", "version", "help", "doctor", "net", "trust", "forward", "artifacts",
		"add", "remove", "gc", "mcp", "run", "setup", "update", "skill", "selftest", "_session", "_owner", "_blob", "_runtime"}
	for _, name := range never {
		if v, ok := manifest.Lookup(name); !ok || settlesFirst(&v) {
			t.Errorf("%s waits for a settle", name)
		}
	}
	if !settlesFirst(&Verb{Name: "a-verb-nobody-has-classified"}) {
		t.Error("an unclassified verb must wait")
	}
}

func TestWhichVerbsCarryAndStop(t *testing.T) {
	t.Parallel()
	if carriesPrevious("pinch") || carriesPrevious("ocr") || !carriesPrevious("ui-tree") || !carriesPrevious("look") {
		t.Error("carries")
	}
	for _, c := range [][2]string{{"down", ""}, {"up", ""}, {"relaunch", ""}, {"snapshot", "restore"}, {"data", "clear"}} {
		if !stopsSettle(c[0], c[1]) {
			t.Errorf("%s %s does not cancel the settle watch", c[0], c[1])
		}
	}
	for _, c := range [][2]string{{"look", ""}, {"snapshot", "save"}, {"snapshot", "list"}, {"data", "list"}, {"push-file", ""}, {"tap", ""}} {
		if stopsSettle(c[0], c[1]) {
			t.Errorf("%s %s cancels the settle watch", c[0], c[1])
		}
	}
}

// The server asks the call's decoded args for the action, so `snapshot restore` and `data clear` cancel a watch and the rest of
// their verbs do not.
func TestTheActionOfASnapshotAndDataCallComesFromItsArgs(t *testing.T) {
	t.Parallel()
	cat := catalog(t)
	for _, tc := range []struct {
		verb, args, sub string
		stops           bool
	}{
		{"snapshot", `{"action":"restore","snapshot_name":"base"}`, "restore", true},
		{"snapshot", `{"action":"list"}`, "list", false},
		{"data", `{"action":"clear","target":"Ice Cubes"}`, "clear", true},
		{"data", `{"action":"list"}`, "list", false},
	} {
		args, err := SchemaDecoder(cat, tc.verb)(json.RawMessage(tc.args))
		if err != nil || args == nil {
			t.Fatalf("%s %s: %v", tc.verb, tc.args, err)
		}
		if args.Sub() != tc.sub || stopsSettle(tc.verb, args.Sub()) != tc.stops {
			t.Errorf("%s %s: sub %q stops %v", tc.verb, tc.args, args.Sub(), stopsSettle(tc.verb, args.Sub()))
		}
	}
}

// A watch marks its device as settling from the moment the call answers until the watch ends, so a verb the server never admits
// (the Python CLI's) can wait for it too.
func TestAWatchHoldsItsDeviceUntilItEnds(t *testing.T) {
	t.Parallel()
	var held, released atomic.Int32
	var deviceHeld wire.DeviceID
	d, _ := testDevices(t)
	s := &Server{devices: d, stopped: make(chan struct{}), cfg: Config{
		Log: slog.New(slog.NewTextHandler(io.Discard, nil)),
		SettleHold: func(device string, until time.Time) func() {
			held.Add(1)
			deviceHeld = wire.DeviceID(device)
			if time.Until(until) <= 0 {
				t.Error("a mark without a future end")
			}
			return func() { released.Add(1) }
		}}}
	call := &Request{Caller: Caller{Principal: principal.Principal{UID: 1000, Account: "alice"}}, Device: "d1"}
	place := mustAdmit(t, d, "d1", device.Call{ID: "tap", Sender: senderOf(call.Principal), Class: Exclusive, Screen: true})
	running := make(chan struct{})
	end := s.track(place, call, func(context.Context) *Tail { close(running); return &Tail{} }, time.Now().Add(time.Minute))
	if held.Load() != 1 || released.Load() != 0 || deviceHeld != "d1" {
		t.Fatalf("held %d released %d on %q before the watch ran", held.Load(), released.Load(), deviceHeld)
	}
	settled(t, d, func(v device.View) bool { return v.Watcher != "" })
	end()
	<-running
	if released.Load() != 1 {
		t.Fatalf("the mark outlived its watch: released %d", released.Load())
	}
	place.finish()
	next := mustAdmit(t, d, "d1", device.Call{ID: "look", Sender: senderOf(call.Principal), Class: Shared, Screen: true, Carries: true})
	if next.Previous == nil {
		t.Fatal("the watch's result is gone")
	}
}
