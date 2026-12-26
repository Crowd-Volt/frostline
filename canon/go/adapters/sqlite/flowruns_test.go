package sqlite_test

import (
	"errors"
	"fmt"
	"path/filepath"
	"testing"
	"time"

	"frostline/adapters/sqlite"
	"frostline/domain/domaintest"
	"frostline/ports"
)

func TestFlowRunsKeepTheNewestAndRefuseWhatTheyNeverHold(t *testing.T) {
	now := time.Unix(1_800_000_000, 0)
	store := open(t, filepath.Join(t.TempDir(), "s.sqlite"), sqlite.Options{Now: func() time.Time { now = now.Add(time.Millisecond); return now }})
	ctx := t.Context()
	for i := range sqlite.MaxFlowRuns + 3 {
		must(t, store.PutFlowRun(ctx, ports.FlowRunID(fmt.Sprintf("%012x", i)), []byte(`{"n":1}`), []byte("tar")))
	}
	if _, _, found, err := store.FlowRun(ctx, "000000000000"); err != nil || found {
		t.Fatalf("the oldest was kept: %v %v", found, err)
	}
	doc, tree, found, err := store.FlowRun(ctx, ports.FlowRunID(fmt.Sprintf("%012x", sqlite.MaxFlowRuns+2)))
	if err != nil || !found || string(doc) != `{"n":1}` || string(tree) != "tar" {
		t.Fatalf("the newest: %s %s %v %v", doc, tree, found, err)
	}
	for _, bad := range []struct {
		id   ports.FlowRunID
		doc  string
		tree []byte
	}{{"short", `{}`, []byte("x")}, {"0123456789ab", `[]`, []byte("x")}, {"0123456789ab", `{}`, nil},
		{"0123456789ab", `{}`, make([]byte, sqlite.MaxFlowRunTree+1)}} {
		if err := store.PutFlowRun(ctx, bad.id, []byte(bad.doc), bad.tree); !errors.Is(err, sqlite.ErrFlowRun) {
			t.Errorf("%s %s %d: %v", bad.id, bad.doc, len(bad.tree), err)
		}
	}
	if _, _, found, err := store.FlowRun(ctx, "../etc"); found || err != nil {
		t.Fatalf("a bad id: %v %v", found, err)
	}
}

// SEC-3252: the kept folders together stay under MaxFlowRunBytes: the oldest go first, and the newest always stays.
func TestFlowRunsKeepTheirFoldersUnderAByteBound(t *testing.T) {
	domaintest.NoneStarted(t)
	now := time.Unix(1_800_000_000, 0)
	store := open(t, filepath.Join(t.TempDir(), "s.sqlite"), sqlite.Options{Now: func() time.Time { now = now.Add(time.Millisecond); return now }})
	ctx := t.Context()
	full := make([]byte, sqlite.MaxFlowRunTree)
	per := sqlite.MaxFlowRunBytes / sqlite.MaxFlowRunTree // full folders the bound holds
	for i := range per + 2 {
		must(t, store.PutFlowRun(ctx, ports.FlowRunID(fmt.Sprintf("%012x", i)), []byte(`{}`), full))
	}
	kept := 0
	for i := range per + 2 {
		_, _, found, err := store.FlowRun(ctx, ports.FlowRunID(fmt.Sprintf("%012x", i)))
		must(t, err)
		if found {
			kept++
			if i < 2 {
				t.Errorf("run %d, among the oldest, was kept", i)
			}
		}
	}
	if kept != per {
		t.Fatalf("%d full folders kept, want %d", kept, per)
	}
}
