package hostfacts

import (
	"context"
	"errors"
	"os"
	"path/filepath"
	"testing"
	"time"
)

// launchingBook is a book that keeps a run's launch, as the core's store does.
type launchingBook struct {
	book
	err      error
	recorded time.Time
	launch   string
}

func (b *launchingBook) RunLaunch(context.Context, string) (launch, device string, recorded time.Time, found bool, err error) {
	return b.launch, "d1", b.recorded, b.launch != "", b.err
}

func TestRunLaunchOpensOnlyTheRecordedFolderAndNoLaterOne(t *testing.T) {
	t.Parallel()
	h, state := newLogReads(t)
	folder := filepath.Join(state, "demoapp-launch", "r", "L1")
	put(t, filepath.Join(folder, "stderr.log"), "app\n")
	put(t, filepath.Join(state, "elsewhere", "stderr.log"), "another's\n")
	if err := os.Symlink(filepath.Join(state, "elsewhere"), filepath.Join(state, "demoapp-launch", "r", "linked")); err != nil {
		t.Fatal(err)
	}
	put(t, filepath.Join(state, "demoapp-launch", "r", "a-file"), "x")
	ask := func(b *launchingBook) (string, bool, error) {
		h.Book = b
		kept, found, err := h.RunLaunch(t.Context(), "r1")
		if found && kept.Device != "d1" {
			t.Errorf("device %q", kept.Device)
		}
		return kept.AppRun.UnsafeGuestPath(), found, err
	}
	later := time.Now().Add(time.Minute)
	if got, found, err := ask(&launchingBook{launch: "L1", recorded: later}); err != nil || !found || got != folder {
		t.Fatalf("the recorded folder: %q %v %v", got, found, err)
	}
	for name, b := range map[string]*launchingBook{
		"no record":                      {},
		"a folder that is gone":          {launch: "L9", recorded: later},
		"a folder made after the record": {launch: "L1", recorded: time.Now().Add(-time.Hour)},
		"a link":                         {launch: "linked", recorded: later},
		"a file":                         {launch: "a-file", recorded: later},
		"no plain name":                  {launch: "../../elsewhere", recorded: later},
	} {
		if got, found, err := ask(b); err != nil || found {
			t.Errorf("%s: %q %v %v", name, got, found, err)
		}
	}
	broken := errors.New("broken store")
	if _, found, err := ask(&launchingBook{err: broken}); found || !errors.Is(err, broken) {
		t.Errorf("a store that fails: %v %v", found, err)
	}
	h.UID++ // a folder that is not the service account's
	if got, found, _ := ask(&launchingBook{launch: "L1", recorded: later}); found {
		t.Errorf("another account's folder: %q", got)
	}
}
