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
	"frostline/domain/principal"
)

// svcUID is the service account's uid in these tests.
const svcUID = 990

// member is the sender of a call a member makes as themselves; delegate is one the service account (uid svc) makes for acct.
func member(uid uint32) sender {
	return senderOf(principal.Principal{UID: uid, Account: "u" + string(rune('a'+uid%26))})
}

func delegate(acct string) sender {
	return senderOf(principal.Principal{UID: svcUID, Account: acct, Role: principal.RoleMember, Delegated: true})
}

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

func TestATailResultGoesToTheSameAccountOnceAndExpires(t *testing.T) {
	t.Parallel()
	tl := newTails()
	device := wire.DeviceID("d1")
	own := tl.begin(device, member(1000), func() {})
	tl.finish(device, own, &Tail{JSON: json.RawMessage(`{}`)})
	if tl.take(device, member(1001)) != nil {
		t.Fatal("another account took the result")
	}
	if tl.take(device, member(1000)) == nil {
		t.Fatal("the account's own result is gone")
	}
	if tl.take(device, member(1000)) != nil {
		t.Fatal("a result was taken twice")
	}
	tl.putBack(device, member(1000), &Tail{})
	held := tl.kept[device]
	if held == nil {
		t.Fatal("a result put back is not kept")
	}
	held.at = time.Now().Add(-2 * tailKeep)
	if tl.take(device, member(1000)) != nil {
		t.Fatal("a stale result was carried")
	}
}

func TestANewInputEndsTheWatchOfTheOldOne(t *testing.T) {
	t.Parallel()
	tl := newTails()
	device := wire.DeviceID("d1")
	cancelled := false
	old := tl.begin(device, member(1), func() { cancelled = true })
	fresh := tl.begin(device, member(1), func() {})
	if !cancelled {
		t.Fatal("the old watch still runs")
	}
	tl.finish(device, old, &Tail{JSON: json.RawMessage(`{"old":true}`)})
	if tl.take(device, member(1)) != nil {
		t.Fatal("the old watch's result was kept over the new input")
	}
	tl.finish(device, fresh, nil)
}

func TestAwaitReturnsWhenTheWatchEndsOrTheCallDoes(t *testing.T) {
	t.Parallel()
	tl := newTails()
	device := wire.DeviceID("d1")
	own := tl.begin(device, member(1), func() {})
	done := make(chan struct{})
	go func() { tl.await(context.Background(), device); close(done) }()
	select {
	case <-done:
		t.Fatal("await returned while the watch ran")
	case <-time.After(50 * time.Millisecond):
	}
	tl.finish(device, own, nil)
	<-done
	ctx, cancel := context.WithTimeout(context.Background(), 20*time.Millisecond)
	defer cancel()
	tl.begin(device, member(1), func() {})
	tl.await(ctx, device) // returns when the caller's own deadline does
	tl.cancel(device)
}

// The service account makes every delegated call with its own uid: alice's input result is hers alone, and bob's next call on
// the same device, made by the same service uid for bob, does not take it (REVIEW-1810 B3).
func TestADelegatedCallsTailResultGoesToTheAccountItWasMadeFor(t *testing.T) {
	t.Parallel()
	tl := newTails()
	device := wire.DeviceID("shared")
	own := tl.begin(device, delegate("alice"), func() {})
	tl.finish(device, own, &Tail{JSON: json.RawMessage(`{"cmd":"tap","id":"alice-req"}`)})
	if tl.take(device, delegate("bob")) != nil {
		t.Fatal("bob took alice's previous_input through the service route")
	}
	if tl.take(device, senderOf(principal.Principal{UID: svcUID, Account: "svc"})) != nil {
		t.Fatal("the service's own call took the result made for alice")
	}
	if tl.take(device, member(1000)) != nil {
		t.Fatal("a member's own call took a result made through the service")
	}
	if tl.take(device, delegate("alice")) == nil {
		t.Fatal("alice's own result is gone after the others were refused")
	}
	if tl.take(device, delegate("alice")) != nil {
		t.Fatal("a result was taken twice")
	}
	// a result put back keeps its owner
	tl.putBack(device, delegate("alice"), &Tail{})
	if tl.take(device, delegate("bob")) != nil || tl.take(device, delegate("alice")) == nil {
		t.Fatal("a result put back lost its owner")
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
	s := &Server{tails: newTails(), stopped: make(chan struct{}), cfg: Config{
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
	running := make(chan struct{})
	end := s.track(call, func(context.Context) *Tail { close(running); return &Tail{} }, "d1", time.Now().Add(time.Minute))
	if held.Load() != 1 || released.Load() != 0 || deviceHeld != "d1" {
		t.Fatalf("held %d released %d on %q before the watch ran", held.Load(), released.Load(), deviceHeld)
	}
	end()
	<-running
	if released.Load() != 1 {
		t.Fatalf("the mark outlived its watch: released %d", released.Load())
	}
	if s.tails.take("d1", senderOf(call.Principal)) == nil {
		t.Fatal("the watch's result is gone")
	}
}
