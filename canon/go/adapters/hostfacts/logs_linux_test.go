package hostfacts

import (
	"context"
	"encoding/json"
	"errors"
	"io"
	"os"
	"path/filepath"
	"slices"
	"testing"
	"time"

	"frostline/domain/model"
)

// listingBook is a book that also lists its sessions, as the core's store does.
type listingBook struct{ book }

func (b listingBook) Sessions(context.Context) (map[string]json.RawMessage, error) {
	out := map[string]json.RawMessage{}
	for k, v := range b.sessions {
		out[k] = v
	}
	return out, nil
}

func newLogReads(t *testing.T) (*LogReads, string) {
	t.Helper()
	state := t.TempDir()
	b := listingBook{book{owners: map[string]string{"run:r1": "alice"}, sessions: map[string][]byte{"dev": []byte(`{"id":"s"}`)}}}
	return &LogReads{Book: b, State: state, Kit: filepath.Join(state, "kit"), UID: ownUID()}, state
}

func TestLogReadsRunsAreNewestFirstAndOnlyRealFolders(t *testing.T) {
	t.Parallel()
	h, state := newLogReads(t)
	for name, age := range map[string]time.Duration{"old": 3 * time.Hour, "new": time.Minute, ".hidden": 0} {
		put(t, filepath.Join(state, "runs", name, "x"), "x")
		when := time.Now().Add(-age)
		if err := os.Chtimes(filepath.Join(state, "runs", name), when, when); err != nil {
			t.Fatal(err)
		}
	}
	put(t, filepath.Join(state, "runs", "a-file"), "x")
	if err := os.Symlink(filepath.Join(state, "runs", "new"), filepath.Join(state, "runs", "a-link")); err != nil {
		t.Fatal(err)
	}
	runs, err := h.Runs(t.Context())
	if err != nil {
		t.Fatal(err)
	}
	var names []string
	for _, r := range runs {
		names = append(names, r.Name)
	}
	if !slices.Equal(names, []string{"new", "old"}) {
		t.Fatalf("runs %v: newest first, no dot folder, file or link", names)
	}
	for name, want := range map[string]bool{"new": true, ".hidden": true, "a-file": false, "a-link": false, "absent": false, "../runs": false} {
		if got, existsErr := h.RunExists(t.Context(), name); existsErr != nil || got != want {
			t.Errorf("RunExists(%q) = %v, %v; want %v", name, got, existsErr, want)
		}
	}
}

func TestLogReadsOpenPinsTheLogAndRefusesWhatIsNotOne(t *testing.T) {
	t.Parallel()
	h, state := newLogReads(t)
	dir := filepath.Join(state, "frames")
	put(t, filepath.Join(dir, "app.log"), "one\ntwo\n")
	if err := os.Symlink(filepath.Join(dir, "app.log"), filepath.Join(dir, "link.log")); err != nil {
		t.Fatal(err)
	}
	if err := os.Link(filepath.Join(dir, "app.log"), filepath.Join(dir, "hard.log")); err != nil {
		t.Fatal(err)
	}
	folder := model.NewGuestPath(dir)
	f, err := h.Open(t.Context(), folder, "app.log")
	if err == nil {
		t.Fatal("a log with two links was opened")
	}
	if err = os.Remove(filepath.Join(dir, "hard.log")); err != nil {
		t.Fatal(err)
	}
	if f, err = h.Open(t.Context(), folder, "app.log"); err != nil {
		t.Fatal(err)
	}
	defer func() { _ = f.Close() }()
	buf := make([]byte, 16)
	if n, readErr := f.ReadAt(buf, 0); n != 8 || !errors.Is(readErr, io.EOF) || string(buf[:n]) != "one\ntwo\n" || f.Size() != 8 {
		t.Fatalf("read %q (%d), %v, size %d", buf[:n], n, readErr, f.Size())
	}
	for _, name := range []string{"link.log", "../app.log", "sub/app.log"} {
		if g, openErr := h.Open(t.Context(), folder, name); openErr == nil {
			_ = g.Close()
			t.Errorf("opened %q", name)
		}
	}
	if _, openErr := h.Open(t.Context(), folder, "absent.log"); !errors.Is(openErr, os.ErrNotExist) {
		t.Errorf("a log that is not there: %v", openErr)
	}
	if _, openErr := h.Open(t.Context(), model.NewGuestPath(filepath.Join(t.TempDir(), "outside")), "app.log"); openErr == nil {
		t.Error("opened a folder outside the state folder")
	}
}

func TestLogReadsEntriesListAFolderAndNameWhatIsNotThere(t *testing.T) {
	t.Parallel()
	h, state := newLogReads(t)
	dir := filepath.Join(state, "frames")
	put(t, filepath.Join(dir, "a.stderr"), "x")
	if err := os.MkdirAll(filepath.Join(dir, "sub"), 0o700); err != nil {
		t.Fatal(err)
	}
	got, err := h.Entries(t.Context(), model.NewGuestPath(dir))
	if err != nil || len(got) != 2 || got[0].Name != "a.stderr" || !got[0].Regular || got[1].Name != "sub" || got[1].Regular {
		t.Fatalf("entries %+v, %v", got, err)
	}
	if _, err = h.Entries(t.Context(), model.NewGuestPath(filepath.Join(state, "nope"))); !errors.Is(err, os.ErrNotExist) {
		t.Fatalf("a folder that is not there: %v", err)
	}
}

func TestLogReadsLaunchAliasIsTheLinkToTheRunnersFolder(t *testing.T) {
	t.Parallel()
	h, state := newLogReads(t)
	if h.LaunchAlias(t.Context()) {
		t.Fatal("an alias with no folder")
	}
	if err := os.MkdirAll(filepath.Join(state, "demoapp-launch"), 0o700); err != nil {
		t.Fatal(err)
	}
	if err := os.Symlink("demoapp-launch", filepath.Join(state, "launch")); err != nil {
		t.Fatal(err)
	}
	if !h.LaunchAlias(t.Context()) {
		t.Fatal("the link was not seen")
	}
	if err := os.Remove(filepath.Join(state, "launch")); err != nil {
		t.Fatal(err)
	}
	if err := os.Symlink("elsewhere", filepath.Join(state, "launch")); err != nil {
		t.Fatal(err)
	}
	if h.LaunchAlias(t.Context()) {
		t.Fatal("a link to another folder is no alias")
	}
}

func TestLogReadsSessionsOwnersAndSecrets(t *testing.T) {
	t.Parallel()
	h, state := newLogReads(t)
	if _, err := h.Session(t.Context(), "nope"); !errors.Is(err, os.ErrNotExist) {
		t.Fatalf("a device with no record: %v", err)
	}
	if raw, err := h.Session(t.Context(), "dev"); err != nil || string(raw) != `{"id":"s"}` {
		t.Fatalf("session %q, %v", raw, err)
	}
	if all, err := h.Sessions(t.Context()); err != nil || len(all) != 1 {
		t.Fatalf("sessions %v, %v", all, err)
	}
	if owner, err := h.RunOwner(t.Context(), "r1"); err != nil || owner != "alice" {
		t.Fatalf("owner %q, %v", owner, err)
	}
	if owner, err := h.RunOwner(t.Context(), "r9"); err != nil || owner != "" {
		t.Fatalf("a run with no owner: %q, %v", owner, err)
	}
	put(t, filepath.Join(h.Kit, "stack", "scoreboard", "fixtures", "app", "secrets.json"), `{"a":"hunter2","b":"","c":3}`)
	put(t, filepath.Join(h.Kit, "stack", "scoreboard", "fixtures", "bad", "secrets.json"), `[1]`)
	if got := h.Secrets(); len(got) != 1 || string(got[0]) != "hunter2" {
		t.Fatalf("secrets %q", got)
	}
	if h.StateDir() != state {
		t.Fatal(h.StateDir())
	}
}
