package main

import (
	"errors"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

// REVIEW-1571-r1 B1: a whole-store walk (here forced by marking the store not fresh, as the 10-minute rescan does) that
// runs between an assembly file's create and its flock must not reap it. The walk waits for the cache's mutex, which
// the assembly holds from create to flock, so the assembly completes and its output commits.
func TestBlobRescanCannotReapANewAssembly(t *testing.T) {
	s, _ := testBlobStore(t, 1<<30)
	md := putCorpus(t, s, 1000, corpusTree())
	dir, err := s.dir(1000)
	if err != nil {
		t.Fatal(err)
	}
	absent := digestOf([]byte("never uploaded"))
	walked, done := make(chan error, 1), make(chan struct{})
	afterAssemblyCreateHook = func(string) {
		go func() {
			defer close(done)
			s.budget.blobLedger().dirty(filepath.Base(dir)) // the next refresh walks the whole store
			_, statErr := s.stat(t.Context(), 1000, absent)
			walked <- statErr
		}()
		select { // give the walk every chance to run here; with the fix it waits for the cache's mutex instead
		case <-done:
		case <-time.After(300 * time.Millisecond):
		}
	}
	t.Cleanup(func() { afterAssemblyCreateHook = nil })
	out, _, err := s.assemble(t.Context(), "alice", 1000, md)
	afterAssemblyCreateHook = nil
	if err != nil || out.String() != corpusSnapshotSHA {
		t.Fatalf("assembly raced by a rescan: %s %v", out, err)
	}
	if statErr := <-walked; statErr != nil {
		t.Fatalf("the racing stat: %v", statErr)
	}
	if st, statErr := s.stat(t.Context(), 1000, out); statErr != nil || !st.Committed {
		t.Fatalf("output not committed: %+v %v", st, statErr)
	}
}

// REVIEW-1571-r1 probe 2: an input whose name a crash lost after need said it was present. A restarted store (empty
// cache) refuses the assembly as missing and leaves no .asm, and need asks for the input again.
func TestBlobLostInputNameAfterNeed(t *testing.T) {
	s, budget := testBlobStore(t, 1<<30)
	tree := corpusTree()
	md := putCorpus(t, s, 1000, tree)
	if missing, err := s.need(t.Context(), 1000, md); err != nil || len(missing) != 0 {
		t.Fatalf("need before the crash: %v %v", missing, err)
	}
	dir, err := s.dir(1000)
	if err != nil {
		t.Fatal(err)
	}
	lost := -1
	for i, e := range tree {
		if !e.dir && e.link == "" && len(e.data) > 0 {
			lost = i
			if err = os.Remove(filepath.Join(dir, digestOf(e.data).String())); err != nil {
				t.Fatal(err)
			}
			break
		}
	}
	restarted := newBlobStore(s.state, &archiveBudget{probe: budget.probe})
	if _, _, err = restarted.assemble(t.Context(), "alice", 1000, md); !errors.Is(err, errBlobMissing) {
		t.Fatalf("assembly with a lost input: %v", err)
	}
	for _, name := range storeNames(t, restarted) {
		if strings.HasSuffix(name, blobAsmSuffix) {
			t.Fatalf("assembly file left: %s", name)
		}
	}
	missing, err := restarted.need(t.Context(), 1000, md)
	if err != nil || len(missing) != 1 || missing[0] != lost {
		t.Fatalf("need after the crash: %v %v (lost entry %d)", missing, err, lost)
	}
}
