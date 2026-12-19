package lifecycleverbs

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"strings"
	"sync"
	"testing"

	"frostline/domain/lifecycle"
	"frostline/schema"
	"frostline/service"
)

type freezerStub struct {
	fails error         // Release's answer
	at    func() string // what Release records of the store when it runs (nil: nothing)
	calls []string
	mu    sync.Mutex
}

func (f *freezerStub) Watch(key, unit string) {
	f.mu.Lock()
	defer f.mu.Unlock()
	f.calls = append(f.calls, "watch "+key+" "+unit)
}

func (f *freezerStub) Release(_ context.Context, key, unit string) error {
	f.mu.Lock()
	defer f.mu.Unlock()
	call := "release " + key + " " + unit
	if f.at != nil {
		call += " (" + f.at() + ")"
	}
	f.calls = append(f.calls, call)
	return f.fails
}

func (f *freezerStub) told() string {
	f.mu.Lock()
	defer f.mu.Unlock()
	return fmt.Sprint(f.calls)
}

const freezeUnit = "ios-linux-app-h85-I-a"

func freezeMerge(t *testing.T, h *Session) func(doc string, fields ...string) {
	t.Helper()
	merge := freezeMergeWrote(t, h)
	return func(doc string, fields ...string) {
		t.Helper()
		merge(doc, fields...)
	}
}

// freezeMergeWrote is freezeMerge that answers whether the merge wrote.
func freezeMergeWrote(t *testing.T, h *Session) func(doc string, fields ...string) bool {
	t.Helper()
	cat, err := schema.Commands()
	if err != nil {
		t.Fatal(err)
	}
	return func(doc string, fields ...string) bool {
		t.Helper()
		names, merr := json.Marshal(fields)
		if merr != nil {
			t.Fatal(merr)
		}
		raw, merr := json.Marshal(map[string]string{"action": "merge", "device": "d1", "doc": doc, "fields": string(names)})
		if merr != nil {
			t.Fatal(merr)
		}
		args, derr := service.NativeDecoders(&cat)["_session"](raw)
		if derr != nil {
			t.Fatal(derr)
		}
		reply, herr := h.Handle(t.Context(), &service.Request{Args: args})
		if herr != nil || reply.Code != 0 {
			t.Fatalf("merge: code %d, err %v", reply.Code, herr)
		}
		var body struct {
			Wrote bool `json:"wrote"`
		}
		if uerr := json.Unmarshal(reply.Result, &body); uerr != nil {
			t.Fatal(uerr)
		}
		return body.Wrote
	}
}

// A free warm-pool standby waits frozen: the supervisor's flip to a ready standby starts its watch; a claim (frostline_warm_pool
// _up_warm's publication) releases it, which thaws the unit before the merge is answered, so the claim's request reaches a running
// runner. Writes of other fields, and the claimed session's later writes, tell the freezer nothing.
func TestAFreeStandbyIsWatchedAndItsClaimReleasesIt(t *testing.T) {
	t.Parallel()
	booting := `{"id":"s1","state":"launching","unit":"` + freezeUnit + `","standby":{"idle_s":1800}}`
	freezer := &freezerStub{}
	h := &Session{Store: &mergeStore{docs: map[string][]byte{"d1": []byte(booting)}}, State: t.TempDir(), Freezer: freezer}
	merge := freezeMerge(t, h)

	merge(`{"id":"s1","reason":"booting"}`, "reason")
	merge(`{"id":"s1","state":"standby","standby":{"idle_s":1800,"ready_at":1700000000.1}}`, "state", "standby")
	if got, want := freezer.told(), "[watch d1 "+freezeUnit+"]"; got != want {
		t.Fatalf("the ready flip told the freezer %s, want %s", got, want)
	}
	merge(`{"id":"s1","app_run":"r"}`, "app_run")
	merge(`{"id":"s1","state":"launching","standby":{"idle_s":1800,"ready_at":1700000000.1,"claimed_at":1700000001.5}}`, "state", "standby")
	if got, want := freezer.told(), "[watch d1 "+freezeUnit+" release d1 "+freezeUnit+"]"; got != want {
		t.Fatalf("the claim told the freezer %s, want %s", got, want)
	}
	merge(`{"id":"s1","state":"ready"}`, "state")
	if got, want := freezer.told(), "[watch d1 "+freezeUnit+" release d1 "+freezeUnit+"]"; got != want {
		t.Fatalf("the claimed session's writes told the freezer %s", got)
	}
}

// An idle or pressure expiry (state stopping, standby.expired_at) and down's own stop_by both release a free standby, so the runner
// reads its expiry marker and the stop reaches running processes.
func TestAnExpiryAndADownReleaseAFreeStandby(t *testing.T) {
	t.Parallel()
	free := `{"id":"s1","state":"standby","unit":"` + freezeUnit + `","standby":{"idle_s":1800,"ready_at":1700000000.1}}`
	for name, write := range map[string]func(h *Session, merge func(string, ...string)){
		"expiry": func(_ *Session, merge func(string, ...string)) {
			merge(`{"id":"s1","state":"stopping","standby":{"idle_s":1800,"ready_at":1700000000.1,"expired_at":1700000900}}`, "state", "standby")
		},
		"down": func(h *Session, _ func(string, ...string)) {
			if _, err := h.Merge(t.Context(), "d1", []byte(`{"id":"s1","stop_by":{"why":"down"}}`), []string{"stop_by"},
				map[string]json.RawMessage{"id": json.RawMessage(`"s1"`)}); err != nil {
				t.Fatal(err)
			}
		},
	} {
		freezer := &freezerStub{}
		h := &Session{Store: &mergeStore{docs: map[string][]byte{"d1": []byte(free)}}, State: t.TempDir(), Freezer: freezer}
		write(h, freezeMerge(t, h))
		if got, want := freezer.told(), "[release d1 "+freezeUnit+"]"; got != want {
			t.Fatalf("%s told the freezer %s, want %s", name, got, want)
		}
	}
}

const freeRecord = `{"id":"s1","state":"standby","unit":"` + freezeUnit + `","standby":{"idle_s":1800,"ready_at":1700000000.1}}`
const claimDoc = `{"id":"s1","state":"launching","standby":{"idle_s":1800,"ready_at":1700000000.1,"claimed_at":1700000001.5}}`

// SEC-3471 F2: a claim thaws the standby before it writes (the store still holds the free record when Release runs), and a
// thaw that fails refuses the claim: nothing is written, so the claimer reads the standby no longer free and launches cold.
func TestAClaimThawsBeforeItWritesAndAFailedThawRefusesIt(t *testing.T) {
	t.Parallel()
	store := &mergeStore{docs: map[string][]byte{"d1": []byte(freeRecord)}}
	state := func() string {
		doc, _, _, _ := store.Session(context.Background(), "d1")
		got, _ := lifecycle.FreeStandby(doc)
		return "free on " + got
	}
	freezer := &freezerStub{at: state}
	h := &Session{Store: store, State: t.TempDir(), Freezer: freezer}
	merge := freezeMergeWrote(t, h)

	freezer.fails = errors.New("systemd did not report the standby's unit running after its thaw")
	if merge(claimDoc, "state", "standby") {
		t.Fatal("a claim whose thaw failed was written")
	}
	if doc, _, _, _ := store.Session(t.Context(), "d1"); string(doc) != freeRecord {
		t.Fatalf("a refused claim changed the record: %s", doc)
	}
	freezer.fails = nil
	if !merge(claimDoc, "state", "standby") {
		t.Fatal("a claim whose thaw worked was not written")
	}
	want := "[release d1 " + freezeUnit + " (free on " + freezeUnit + ") release d1 " + freezeUnit + " (free on " + freezeUnit + ")]"
	if got := freezer.told(); got != want {
		t.Fatalf("the freezer was told %s, want %s (each Release before its write)", got, want)
	}
}

// A claim that thaws but then does not land (the store refuses it: here the record is another session's by then) leaves a record
// still free watched again.
func TestAClaimThatDoesNotLandWatchesTheStandbyAgain(t *testing.T) {
	t.Parallel()
	store := &mergeStore{docs: map[string][]byte{"d1": []byte(freeRecord)}}
	freezer := &freezerStub{}
	h := &Session{Store: store, State: t.TempDir(), Freezer: freezer}
	stale := strings.Replace(claimDoc, `"id":"s1"`, `"id":"s0"`, 1)
	if wrote, _, err := h.merge(t.Context(), "d1", []byte(stale), []string{"state", "standby"}, nil, nil); err != nil || wrote {
		t.Fatalf("a claim the store refused: wrote %v, err %v", wrote, err)
	}
	if got, want := freezer.told(), "[release d1 "+freezeUnit+" watch d1 "+freezeUnit+"]"; got != want {
		t.Fatalf("the freezer was told %s, want %s", got, want)
	}
}
