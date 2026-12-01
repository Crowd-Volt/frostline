package service

import (
	"context"
	"errors"
	"testing"
	"time"
)

func idle(context.Context, *Request) (Reply, error) { return Reply{}, nil }

func TestNewNativesRefusesWhatItCannotRegister(t *testing.T) {
	t.Parallel()
	good := Native{Name: "tap", Handle: idle, Repeat: Journaled, Gate: GrantRequired}
	for _, tc := range []struct {
		name  string
		verbs []Native
	}{
		{"no name", []Native{{Handle: idle, Repeat: Journaled, Gate: GrantRequired}}},
		{"twice", []Native{good, good}},
		{"no handler", []Native{{Name: "tap", Repeat: Journaled, Gate: GrantRequired}}},
		{"no repeat semantics", []Native{{Name: "tap", Handle: idle, Gate: GrantRequired}}},
		{"an unknown repeat", []Native{{Name: "tap", Handle: idle, Repeat: Journaled + 1, Gate: GrantRequired}}},
		{"no gate", []Native{{Name: "tap", Handle: idle, Repeat: Journaled}}},
		{"a late read declared as needing a grant", []Native{{Name: "look", Handle: idle, Repeat: ReadOnly, Gate: GrantRequired}}},
		{"a verb that is no late read declared as one", []Native{{Name: "tap", Handle: idle, Repeat: Journaled, Gate: LateRead, Read: ReadOwn}}},
		{"a late read with no read policy", []Native{{Name: "look", Handle: idle, Repeat: ReadOnly, Gate: LateRead}}},
		{"a read policy no late read has", []Native{{Name: "tap", Handle: idle, Repeat: Journaled, Gate: GrantRequired, Read: ReadStatus}}},
		{"a mutation declared read-only", []Native{{Name: "tap", Handle: idle, Repeat: ReadOnly, Gate: GrantRequired}}},
		{"a read declared as a mutation", []Native{{Name: "look", Handle: idle, Repeat: Converges, Gate: LateRead, Read: ReadOwn}}},
	} {
		if _, err := NewNatives(tc.verbs...); !errors.Is(err, ErrNative) {
			t.Errorf("%s: %v", tc.name, err)
		}
	}
	registry, err := NewNatives(good, Native{Name: "look", Handle: idle, Repeat: ReadOnly, Gate: LateRead, Read: ReadOwn},
		Native{Name: "_owner", Handle: idle, Repeat: Converges, Gate: GrantRequired})
	if err != nil {
		t.Fatal(err)
	}
	if names := registry.Names(); len(names) != 3 || names[0] != "_owner" || names[1] != "look" || names[2] != "tap" {
		t.Fatalf("names %v", names)
	}
	var none *Natives
	if _, ok := none.Lookup("tap"); ok || none.Names() != nil {
		t.Fatal("a nil registry holds a verb")
	}
}

// A registered verb the manifest does not call Go would never run: the server refuses to start with it.
func TestNewServerRefusesANativeTheManifestDoesNotCallGo(t *testing.T) {
	t.Parallel()
	natives, err := NewNatives(Native{Name: "tap", Handle: idle, Repeat: Journaled, Gate: GrantRequired})
	if err != nil {
		t.Fatal(err)
	}
	for impl, wantErr := range map[Impl]bool{ImplLegacy: true, ImplGo: false} {
		_, err := NewServer(&Config{Natives: natives, Verbs: NewManifest([]Verb{{Name: "tap", Impl: impl}}, nil)})
		if errors.Is(err, ErrNotGo) != wantErr || !wantErr && err != nil {
			t.Errorf("manifest says %s: %v", impl, err)
		}
	}
	if _, err := NewServer(&Config{Natives: natives, Verbs: NewManifest(nil, nil)}); !errors.Is(err, ErrNotGo) {
		t.Errorf("a verb the manifest does not list: %v", err)
	}
}

func TestStagesAddAndLap(t *testing.T) {
	t.Parallel()
	var stages Stages
	stages.Add("target", 3*time.Millisecond)
	stages.Add("target", 2*time.Millisecond)
	stages.Mark()
	stages.Lap("effect")
	stages.Add("effect", -time.Millisecond)
	got := stages.Snapshot()
	if got["target"] != int64(5*time.Millisecond) {
		t.Fatalf("target %d", got["target"])
	}
	if _, ok := got["effect"]; !ok || got["effect"] > int64(time.Second) {
		t.Fatalf("effect %v", got)
	}
	got["target"] = 0
	if stages.Snapshot()["target"] == 0 {
		t.Fatal("the snapshot is not a copy")
	}
	var none *Stages // a request a test built by hand
	none.Add("x", 1)
	none.Mark()
	none.Lap("x")
	if none.Snapshot() != nil {
		t.Fatal("a nil Stages recorded")
	}
}
