package sqlite_test

import (
	"errors"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"frostline/adapters/sqlite"
	"frostline/domain/load"
)

func build(c byte) string { return strings.Repeat(string(c), 64) }

// A key's figures round-trip; the cached and uncached rows of one build are kept apart; rows come back newest first.
func TestAppCostRoundTripsByBuildAndCacheState(t *testing.T) {
	now := time.UnixMilli(1_000)
	store := open(t, filepath.Join(t.TempDir(), "state.sqlite"), sqlite.Options{Now: func() time.Time { return now }})
	cached := load.Key{Bundle: "xyz.blueskyweb.app", Build: build('a')}
	uncached := cached
	uncached.Uncached = true
	if err := store.SaveAppCost(t.Context(), cached, load.Figures{ActiveCores: 0.5, ActiveN: 3}); err != nil {
		t.Fatal(err)
	}
	now = now.Add(time.Second)
	if err := store.SaveAppCost(t.Context(), uncached, load.Figures{ActiveCores: 0.7, ActiveN: 1, AnonBytes: 2.6e9, AnonN: 1}); err != nil {
		t.Fatal(err)
	}
	kept, err := store.AppCosts(t.Context(), "xyz.blueskyweb.app")
	if err != nil || len(kept) != 2 {
		t.Fatalf("%+v %v", kept, err)
	}
	if kept[0].Key != uncached || kept[0].Figures.AnonBytes != 2.6e9 || kept[1].Key != cached || kept[1].Figures.ActiveN != 3 {
		t.Fatalf("%+v", kept)
	}
	if other, err := store.AppCosts(t.Context(), "dev.frostline.parity.lab"); err != nil || len(other) != 0 {
		t.Fatalf("another app: %+v %v", other, err)
	}
}

// Only the app's newest builds are kept, so a box that sees many builds of one app keeps a bounded table.
func TestAppCostKeepsTheNewestBuildsOnly(t *testing.T) {
	now := time.UnixMilli(1_000)
	store := open(t, filepath.Join(t.TempDir(), "state.sqlite"), sqlite.Options{Now: func() time.Time { return now }})
	for _, c := range []byte("abcdef") {
		now = now.Add(time.Hour)
		if err := store.SaveAppCost(t.Context(), load.Key{Bundle: "a.b", Build: build(c)}, load.Figures{ActiveN: 1}); err != nil {
			t.Fatal(err)
		}
	}
	kept, err := store.AppCosts(t.Context(), "a.b")
	if err != nil || len(kept) != 4 || kept[0].Key.Build != build('f') || kept[3].Key.Build != build('c') {
		t.Fatalf("%d rows %+v %v", len(kept), kept, err)
	}
}

// Seven builds of one app that run at the same time keep their rows, minute after minute; once they are down, the next build's
// writes leave the newest ones only.
func TestBuildsThatRunTogetherKeepTheirFigures(t *testing.T) {
	now := time.UnixMilli(1_000)
	store := open(t, filepath.Join(t.TempDir(), "state.sqlite"), sqlite.Options{Now: func() time.Time { return now }})
	save := func(c byte) {
		t.Helper()
		key := load.Key{Bundle: "a.b", Build: build(c)}
		kept, err := store.AppCosts(t.Context(), key.Bundle)
		if err != nil {
			t.Fatal(err)
		}
		own, _ := load.BasisFrom(key, kept)
		if err := store.SaveAppCost(t.Context(), key, own.Observe(load.Observation{AnonBytes: 500 << 20, Active: true})); err != nil {
			t.Fatal(err)
		}
	}
	for range 30 {
		now = now.Add(time.Minute)
		for _, c := range []byte("abcdef0") {
			save(c)
		}
	}
	kept, err := store.AppCosts(t.Context(), "a.b")
	if err != nil || len(kept) != 7 {
		t.Fatalf("%d rows %+v %v", len(kept), kept, err)
	}
	for _, k := range kept {
		if k.Figures.AnonN != 30 {
			t.Fatalf("a build that ran 30 minutes has %d samples: %+v", k.Figures.AnonN, k)
		}
	}
	now = now.Add(time.Hour)
	save('1')
	if kept, err = store.AppCosts(t.Context(), "a.b"); err != nil || len(kept) != 4 || kept[0].Key.Build != build('1') {
		t.Fatalf("an hour later: %d rows %+v %v", len(kept), kept, err)
	}
}

// A key that is not a bundle id and a sha256 is refused before any SQL.
func TestAppCostRefusesAMalformedKey(t *testing.T) {
	store := open(t, filepath.Join(t.TempDir(), "state.sqlite"), sqlite.Options{})
	for _, k := range []load.Key{{Bundle: "", Build: build('a')}, {Bundle: "a'; DROP", Build: build('a')}, {Bundle: "a.b", Build: "x"}} {
		if err := store.SaveAppCost(t.Context(), k, load.Figures{}); !errors.Is(err, sqlite.ErrAppCostKey) {
			t.Errorf("%+v: %v", k, err)
		}
	}
	if _, err := store.AppCosts(t.Context(), "../x"); !errors.Is(err, sqlite.ErrAppCostKey) {
		t.Errorf("bundle ../x: %v", err)
	}
}
