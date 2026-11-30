//go:build linux

package appstore

import (
	"archive/tar"
	"bytes"
	"context"
	"errors"
	"io"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"golang.org/x/sys/unix"

	"frostline/ports"
)

// pushBox is a state folder with a pusher over it, and the app's two homes: the saved one and a running session's.
type pushBox struct {
	state  string
	pusher Pusher
	store  string
	live   string
}

func newPushBox(t *testing.T) *pushBox {
	t.Helper()
	state := t.TempDir()
	if err := os.Mkdir(filepath.Join(state, "core-io"), 0o700); err != nil {
		t.Fatal(err)
	}
	b := &pushBox{state: state}
	b.pusher = NewPusher(state, func(pattern string) (string, error) {
		return os.MkdirTemp(filepath.Join(state, "core-io"), pattern)
	})
	b.store = b.pusher.Store("@alice", "dev.test.app")
	return b
}

// withLive makes a running session's home at <state>/run/p/Users/runner and answers its prefix.
func (b *pushBox) withLive(t *testing.T) string {
	t.Helper()
	prefix := filepath.Join(b.state, "run", "p")
	if err := os.MkdirAll(filepath.Join(prefix, "Users", "runner"), 0o750); err != nil {
		t.Fatal(err)
	}
	b.live = prefix
	return prefix
}

func (b *pushBox) homes() ports.PushHomes { return ports.PushHomes{Store: b.store, Live: b.live} }

func fileInput(content, name string) ports.PushInput {
	return ports.PushInput{Name: name, Copy: func(dst io.Writer, limit int64) (int64, error) {
		if int64(len(content)) > limit {
			return 0, errors.New("input exceeds its size limit")
		}
		n, err := io.WriteString(dst, content)
		return int64(n), err
	}}
}

type pushEntry struct { //nolint:govet // a test double
	name    string
	body    string
	typ     byte
	link    string
	records map[string]string
}

func tarOfEntries(t *testing.T, entries ...pushEntry) []byte {
	t.Helper()
	var buf bytes.Buffer
	w := tar.NewWriter(&buf)
	for _, e := range entries {
		typ := e.typ
		if typ == 0 {
			typ = tar.TypeReg
		}
		h := &tar.Header{Name: e.name, Typeflag: typ, Mode: 0o644, Linkname: e.link, PAXRecords: e.records, Format: tar.FormatPAX}
		if typ == tar.TypeXGlobalHeader {
			h = &tar.Header{Typeflag: typ, PAXRecords: e.records, Format: tar.FormatPAX}
		}
		if typ == tar.TypeReg {
			h.Size = int64(len(e.body))
		}
		if typ == tar.TypeDir {
			h.Mode = 0o755
		}
		if err := w.WriteHeader(h); err != nil {
			t.Fatal(err)
		}
		if typ == tar.TypeReg {
			if _, err := w.Write([]byte(e.body)); err != nil {
				t.Fatal(err)
			}
		}
	}
	if err := w.Close(); err != nil {
		t.Fatal(err)
	}
	return buf.Bytes()
}

func tarInput(body []byte, name string) ports.PushInput {
	return ports.PushInput{Name: name, Tree: true, Copy: func(dst io.Writer, limit int64) (int64, error) {
		if int64(len(body)) > limit {
			return 0, errors.New("input exceeds its size limit")
		}
		n, err := dst.Write(body)
		return int64(n), err
	}}
}

func pushStage(t *testing.T, b *pushBox, in ports.PushInput) ports.PushStaged {
	t.Helper()
	st, err := b.pusher.Stage(t.Context(), in)
	if err != nil {
		t.Fatalf("stage: %v", err)
	}
	t.Cleanup(func() { _ = st.Close() })
	return st
}

func readPush(t *testing.T, path string) string {
	t.Helper()
	data, err := os.ReadFile(path) //nolint:gosec // a test fixture
	if err != nil {
		t.Fatal(err)
	}
	return string(data)
}

func modePush(t *testing.T, path string) os.FileMode {
	t.Helper()
	st, err := os.Lstat(path)
	if err != nil {
		t.Fatal(err)
	}
	return st.Mode().Perm()
}

func (b *pushBox) saved(rel string) string { return filepath.Join(b.store, "home", rel) }

func TestAFilePushLandsInTheSavedHomeAsAPrivateTreeWithAReadableFile(t *testing.T) {
	b := newPushBox(t)
	st := pushStage(t, b, fileInput("hello", "a.txt"))
	wrote, err := st.Publish(t.Context(), b.homes(), []ports.PushTarget{{Entry: "a.txt", Rel: "Documents/sub/a.txt"}})
	if err != nil || len(wrote) != 1 || wrote[0].Files != 1 || wrote[0].Bytes != 5 || !wrote[0].Saved || wrote[0].Running {
		t.Fatalf("wrote %+v, %v", wrote, err)
	}
	if got := readPush(t, b.saved("Documents/sub/a.txt")); got != "hello" {
		t.Fatalf("file holds %q", got)
	}
	if m := modePush(t, b.saved("Documents/sub/a.txt")); m != 0o644 {
		t.Fatalf("file mode %o, want 644", m)
	}
	for _, dir := range []string{b.saved("Documents"), b.saved("Documents/sub"), b.store, filepath.Join(b.state, "appdata", "@alice"), filepath.Join(b.state, "appdata")} {
		if m := modePush(t, dir); m != 0o700 {
			t.Errorf("%s mode %o, want 700", dir, m)
		}
	}
	entries, _ := os.ReadDir(b.saved("Documents/sub"))
	if len(entries) != 1 {
		t.Fatalf("temporaries left beside the file: %v", entries)
	}
}

func TestARepeatedPushReplacesTheFileWholeAndLeavesNoTemporary(t *testing.T) {
	b := newPushBox(t)
	target := []ports.PushTarget{{Entry: "a", Rel: "Documents/a"}}
	for _, body := range []string{"one", "two, longer"} {
		st := pushStage(t, b, fileInput(body, "a"))
		if _, err := st.Publish(t.Context(), b.homes(), target); err != nil {
			t.Fatal(err)
		}
		if got := readPush(t, b.saved("Documents/a")); got != body {
			t.Fatalf("file holds %q, want %q", got, body)
		}
	}
	entries, _ := os.ReadDir(b.saved("Documents"))
	if len(entries) != 1 {
		t.Fatalf("temporaries left: %v", entries)
	}
}

func TestAPushToARunningAppWritesBothHomes(t *testing.T) {
	b := newPushBox(t)
	prefix := b.withLive(t)
	st := pushStage(t, b, fileInput("both", "a"))
	wrote, err := st.Publish(t.Context(), b.homes(), []ports.PushTarget{{Entry: "a", Rel: "Documents/a"}})
	if err != nil || !wrote[0].Saved || !wrote[0].Running {
		t.Fatalf("wrote %+v, %v", wrote, err)
	}
	if readPush(t, b.saved("Documents/a")) != "both" || readPush(t, filepath.Join(prefix, "Users", "runner", "Documents", "a")) != "both" {
		t.Fatal("a home did not get the file")
	}
}

func TestAFolderPushSwapsTheWholeTreeInAndTheOldOneOut(t *testing.T) {
	b := newPushBox(t)
	b.withLive(t)
	old := b.saved("Documents/photos")
	if err := os.MkdirAll(filepath.Join(old, "stale"), 0o700); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(old, "stale", "gone.txt"), []byte("old"), 0o600); err != nil {
		t.Fatal(err)
	}
	body := tarOfEntries(t, pushEntry{name: "one.jpg", body: "1"}, pushEntry{name: "d/", typ: tar.TypeDir}, pushEntry{name: "d/two.jpg", body: "22"})
	st := pushStage(t, b, tarInput(body, "photos"))
	if got := st.Entries(); len(got) != 1 || got[0].Name != "photos" || !got[0].Dir {
		t.Fatalf("entries %+v", got)
	}
	wrote, err := st.Publish(t.Context(), b.homes(), []ports.PushTarget{{Entry: "photos", Rel: "Documents/photos", Dir: true}})
	if err != nil || wrote[0].Files != 2 || wrote[0].Bytes != 3 {
		t.Fatalf("wrote %+v, %v", wrote, err)
	}
	for _, root := range []string{b.saved("Documents/photos"), filepath.Join(b.live, "Users", "runner", "Documents", "photos")} {
		if readPush(t, filepath.Join(root, "d", "two.jpg")) != "22" || readPush(t, filepath.Join(root, "one.jpg")) != "1" {
			t.Fatalf("%s has not the new tree", root)
		}
		if _, err := os.Stat(filepath.Join(root, "stale")); !errors.Is(err, os.ErrNotExist) {
			t.Fatalf("%s kept the old tree: %v", root, err)
		}
		if m := modePush(t, filepath.Join(root, "one.jpg")); m != 0o644 {
			t.Fatalf("pushed file mode %o", m)
		}
	}
	entries, _ := os.ReadDir(b.saved("Documents"))
	if len(entries) != 1 {
		t.Fatalf("the swap left a temporary: %v", entries)
	}
}

func TestAStdinTarListsItsFilesThenItsFoldersAndRefusesNothingElse(t *testing.T) {
	b := newPushBox(t)
	body := tarOfEntries(t, pushEntry{name: "z.txt", body: "z"}, pushEntry{name: "b/", typ: tar.TypeDir}, pushEntry{name: "b/in.txt", body: "i"}, pushEntry{name: "a/", typ: tar.TypeDir}, pushEntry{name: "m.txt", body: "m"})
	st := pushStage(t, b, tarInput(body, ""))
	var got []string
	for _, e := range st.Entries() {
		got = append(got, e.Name)
		if e.Dir != (e.Name == "a" || e.Name == "b") {
			t.Fatalf("entry %+v", e)
		}
	}
	if strings.Join(got, ",") != "z.txt,m.txt,a,b" {
		t.Fatalf("entries %v", got)
	}
}

func TestAnArchiveThatIsNotPlainFilesAndFoldersIsRefused(t *testing.T) {
	deep := strings.Repeat("d/", 33) + "f"
	for name, body := range map[string][]byte{
		"a link":             tarOfEntries(t, pushEntry{name: "l", typ: tar.TypeSymlink, link: "/etc/passwd"}),
		"a hard link":        tarOfEntries(t, pushEntry{name: "f", body: "x"}, pushEntry{name: "h", typ: tar.TypeLink, link: "f"}),
		"a device":           tarOfEntries(t, pushEntry{name: "dev", typ: tar.TypeChar}),
		"a pipe":             tarOfEntries(t, pushEntry{name: "fifo", typ: tar.TypeFifo}),
		"a parent":           tarOfEntries(t, pushEntry{name: "../escape", body: "x"}),
		"an inner parent":    tarOfEntries(t, pushEntry{name: "a/../../escape", body: "x"}),
		"an absolute name":   tarOfEntries(t, pushEntry{name: "/abs", body: "x"}),
		"a dot":              tarOfEntries(t, pushEntry{name: "./x", body: "x"}),
		"too deep":           tarOfEntries(t, pushEntry{name: deep, body: "x"}),
		"a repeat":           tarOfEntries(t, pushEntry{name: "f", body: "x"}, pushEntry{name: "f", body: "y"}),
		"a file and folder":  tarOfEntries(t, pushEntry{name: "f", body: "x"}, pushEntry{name: "f/", typ: tar.TypeDir}),
		"names that fold":    tarOfEntries(t, pushEntry{name: "File", body: "x"}, pushEntry{name: "file", body: "y"}),
		"a global header":    tarOfEntries(t, pushEntry{name: "g", typ: tar.TypeXGlobalHeader, records: map[string]string{"k": "v"}}),
		"data after the end": append(tarOfEntries(t, pushEntry{name: "f", body: "x"}), []byte("trailing")...),
		"no end marker":      tarOfEntries(t, pushEntry{name: "f", body: "x"})[:1024],
		"empty":              nil,
	} {
		t.Run(name, func(t *testing.T) {
			b := newPushBox(t)
			if _, err := b.pusher.Stage(t.Context(), tarInput(body, "")); err == nil {
				t.Fatal("the archive was staged")
			}
			entries, _ := os.ReadDir(filepath.Join(b.state, "core-io"))
			if len(entries) != 0 {
				t.Fatalf("a refused archive left staging behind: %v", entries)
			}
		})
	}
}

func TestAnInputOverTheLimitIsRefusedAndTheCopyIsBounded(t *testing.T) {
	b := newPushBox(t)
	var asked int64
	in := ports.PushInput{Name: "big", Copy: func(dst io.Writer, limit int64) (int64, error) {
		asked = limit
		return 0, errors.New("refused: input exceeds its size limit")
	}}
	_, err := b.pusher.Stage(t.Context(), in)
	var refused *ports.AppError
	if !errors.As(err, &refused) || refused.Class != "usage" || !strings.Contains(refused.What, "input exceeds its size limit") || asked != 64<<20 {
		t.Fatalf("got %v (limit %d)", err, asked)
	}
	entries, _ := os.ReadDir(filepath.Join(b.state, "core-io"))
	if len(entries) != 0 {
		t.Fatalf("a refused input left staging behind: %v", entries)
	}
}

// refusedWrite publishes target and answers the refusal the caller reads.
func refusedWrite(t *testing.T, b *pushBox, st ports.PushStaged, targets ...ports.PushTarget) string {
	t.Helper()
	_, err := st.Publish(t.Context(), b.homes(), targets)
	var refused *ports.AppError
	if !errors.As(err, &refused) || refused.Class != "usage" || !strings.HasPrefix(refused.What, "cannot write push-file destination: ") {
		t.Fatalf("got %v, want a refused destination", err)
	}
	return refused.What
}

func TestADestinationOfTheWrongKindIsRefusedBeforeAnythingIsWritten(t *testing.T) {
	b := newPushBox(t)
	b.withLive(t)
	if err := os.MkdirAll(b.saved("Documents/adir"), 0o700); err != nil { // a folder where a file goes
		t.Fatal(err)
	}
	if err := os.MkdirAll(filepath.Join(b.live, "Users", "runner", "Documents"), 0o750); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(b.saved("Documents/afile"), []byte("x"), 0o600); err != nil { // a file where a folder goes
		t.Fatal(err)
	}
	st := pushStage(t, b, tarInput(tarOfEntries(t, pushEntry{name: "ok.txt", body: "fine"}, pushEntry{name: "adir/", typ: tar.TypeDir}, pushEntry{name: "afile/", typ: tar.TypeDir}), ""))
	msg := refusedWrite(t, b, st, ports.PushTarget{Entry: "ok.txt", Rel: "Documents/ok.txt"}, ports.PushTarget{Entry: "x", Rel: "Documents/adir"})
	if !strings.Contains(msg, "push-file destination must be a regular file") {
		t.Fatalf("message %q", msg)
	}
	msg = refusedWrite(t, b, st, ports.PushTarget{Entry: "ok.txt", Rel: "Documents/ok.txt"}, ports.PushTarget{Entry: "afile", Rel: "Documents/afile", Dir: true})
	if !strings.Contains(msg, "push-file destination must be a directory") {
		t.Fatalf("message %q", msg)
	}
	for _, home := range []string{b.saved("Documents/ok.txt"), filepath.Join(b.live, "Users", "runner", "Documents", "ok.txt")} {
		if _, err := os.Stat(home); !errors.Is(err, os.ErrNotExist) {
			t.Fatalf("the push wrote %s before it knew every destination: %v", home, err)
		}
	}
}

func TestALinkInTheHomeNeverLeadsAPushOutOfIt(t *testing.T) {
	b := newPushBox(t)
	prefix := b.withLive(t)
	outside := t.TempDir()
	secret := filepath.Join(outside, "secret")
	if err := os.WriteFile(secret, []byte("untouched"), 0o600); err != nil {
		t.Fatal(err)
	}
	home := filepath.Join(prefix, "Users", "runner")
	// a folder that is a link out of the home, a file name that is a link to a file outside, and a link the whole home hangs from
	if err := os.Symlink(outside, filepath.Join(home, "Documents")); err != nil {
		t.Fatal(err)
	}
	if err := os.MkdirAll(b.saved("Library"), 0o700); err != nil {
		t.Fatal(err)
	}
	if err := os.Symlink(secret, b.saved("Library/link.txt")); err != nil {
		t.Fatal(err)
	}
	st := pushStage(t, b, fileInput("overwritten", "a"))
	refusedWrite(t, b, st, ports.PushTarget{Entry: "a", Rel: "Documents/a"})
	refusedWrite(t, b, st, ports.PushTarget{Entry: "a", Rel: "Library/link.txt"})
	if err := os.Remove(filepath.Join(home, "Documents")); err != nil {
		t.Fatal(err)
	}
	refusedWrite(t, b, st, ports.PushTarget{Entry: "a", Rel: "Library/link.txt"})
	if got := readPush(t, secret); got != "untouched" {
		t.Fatalf("a push followed a link and wrote %q", got)
	}
	if entries, _ := os.ReadDir(outside); len(entries) != 1 {
		t.Fatalf("a push left a file outside the home: %v", entries)
	}
	// the running home itself behind a link
	if err := os.RemoveAll(filepath.Join(prefix, "Users")); err != nil {
		t.Fatal(err)
	}
	if err := os.Symlink(outside, filepath.Join(prefix, "Users")); err != nil {
		t.Fatal(err)
	}
	b2 := newPushBox(t)
	b2.live = prefix
	st2 := pushStage(t, b2, fileInput("overwritten", "a"))
	refusedWrite(t, b2, st2, ports.PushTarget{Entry: "a", Rel: "Documents/a"})
	if entries, _ := os.ReadDir(outside); len(entries) != 1 {
		t.Fatalf("a push went through the linked home: %v", entries)
	}
}

func TestASavedStoreThatIsALinkOrAFileIsRefused(t *testing.T) {
	for name, make := range map[string]func(t *testing.T, b *pushBox, outside string){
		"the store is a link": func(t *testing.T, b *pushBox, outside string) {
			mustPush(t, os.MkdirAll(filepath.Dir(b.store), 0o700))
			mustPush(t, os.Symlink(outside, b.store))
		},
		"the home is a file": func(t *testing.T, b *pushBox, _ string) {
			mustPush(t, os.MkdirAll(b.store, 0o700))
			mustPush(t, os.WriteFile(filepath.Join(b.store, "home"), []byte("x"), 0o600))
		},
		"the home is a link": func(t *testing.T, b *pushBox, outside string) {
			mustPush(t, os.MkdirAll(b.store, 0o700))
			mustPush(t, os.Symlink(outside, filepath.Join(b.store, "home")))
		},
		"the key folder is a link": func(t *testing.T, b *pushBox, outside string) {
			mustPush(t, os.MkdirAll(filepath.Join(b.state, "appdata"), 0o700))
			mustPush(t, os.Symlink(outside, filepath.Join(b.state, "appdata", "@alice")))
		},
	} {
		t.Run(name, func(t *testing.T) {
			b := newPushBox(t)
			outside := t.TempDir()
			make(t, b, outside)
			st := pushStage(t, b, fileInput("x", "a"))
			if _, err := st.Publish(t.Context(), b.homes(), []ports.PushTarget{{Entry: "a", Rel: "Documents/a"}}); err == nil {
				t.Fatal("the push went on")
			}
			if entries, _ := os.ReadDir(outside); len(entries) != 0 {
				t.Fatalf("a push wrote through a link: %v", entries)
			}
		})
	}
}

func mustPush(t *testing.T, err error) {
	t.Helper()
	if err != nil {
		t.Fatal(err)
	}
}

func TestAPushReapsWhatAKilledPushLeftAndNothingElse(t *testing.T) {
	b := newPushBox(t)
	dir := b.saved("Documents")
	mustPush(t, os.MkdirAll(filepath.Join(dir, ".frostline-push-"+strings.Repeat("a", 32), "inner"), 0o700))
	mustPush(t, os.WriteFile(filepath.Join(dir, ".frostline-push-"+strings.Repeat("b", 32)), []byte("x"), 0o600))
	mustPush(t, os.WriteFile(filepath.Join(dir, ".frostline-push-short"), []byte("mine"), 0o600))
	mustPush(t, os.WriteFile(filepath.Join(dir, ".hidden"), []byte("mine"), 0o600))
	st := pushStage(t, b, fileInput("x", "a"))
	if _, err := st.Publish(t.Context(), b.homes(), []ports.PushTarget{{Entry: "a", Rel: "Documents/a"}}); err != nil {
		t.Fatal(err)
	}
	var left []string
	entries, _ := os.ReadDir(dir)
	for _, e := range entries {
		left = append(left, e.Name())
	}
	if strings.Join(left, ",") != ".frostline-push-short,.hidden,a" {
		t.Fatalf("left %v", left)
	}
}

func TestPushesOfOneAppWaitForEachOtherAndAStoppedWaitEndsWithTheCall(t *testing.T) {
	b := newPushBox(t)
	mustPush(t, os.MkdirAll(b.store, 0o700))
	lock, err := os.OpenFile(filepath.Join(filepath.Dir(b.store), ".dev.test.app.lock"), os.O_RDWR|os.O_CREATE, 0o600) //nolint:gosec // a test fixture
	mustPush(t, err)
	defer func() { _ = lock.Close() }()
	mustPush(t, unix.Flock(int(lock.Fd()), unix.LOCK_EX)) //nolint:gosec // a descriptor
	st := pushStage(t, b, fileInput("x", "a"))
	ctx, cancel := context.WithTimeout(t.Context(), 300*time.Millisecond)
	defer cancel()
	started := time.Now()
	if _, err := st.Publish(ctx, b.homes(), []ports.PushTarget{{Entry: "a", Rel: "Documents/a"}}); !errors.Is(err, context.DeadlineExceeded) || time.Since(started) < 250*time.Millisecond {
		t.Fatalf("a push under another's lock: %v after %v", err, time.Since(started))
	}
	if _, err := os.Stat(b.saved("Documents/a")); !errors.Is(err, os.ErrNotExist) {
		t.Fatalf("the push wrote without the lock: %v", err)
	}
	released := make(chan error, 1)
	go func() {
		time.Sleep(150 * time.Millisecond)
		released <- unix.Flock(int(lock.Fd()), unix.LOCK_UN) //nolint:gosec // a descriptor
	}()
	if _, err := st.Publish(t.Context(), b.homes(), []ports.PushTarget{{Entry: "a", Rel: "Documents/a"}}); err != nil {
		t.Fatal(err)
	}
	mustPush(t, <-released)
	if readPush(t, b.saved("Documents/a")) != "x" {
		t.Fatal("the push did not land once the lock was free")
	}
}

func TestADestinationErrorIsInThePythonsWords(t *testing.T) {
	b := newPushBox(t)
	mustPush(t, os.MkdirAll(b.saved("Documents"), 0o700))
	mustPush(t, os.WriteFile(b.saved("Documents/notadir"), []byte("x"), 0o600))
	st := pushStage(t, b, fileInput("x", "a"))
	if msg := refusedWrite(t, b, st, ports.PushTarget{Entry: "a", Rel: "Documents/notadir/a"}); msg != "cannot write push-file destination: Not a directory" {
		t.Fatalf("message %q", msg)
	}
}

func TestStoreNamesOnlyWhatABundleIDAndAKeyCanName(t *testing.T) {
	p := NewPusher("/state", nil)
	for _, c := range []struct{ key, bundle, want string }{
		{"@alice", "dev.test.app", "/state/appdata/@alice/dev.test.app"},
		{"default", "a", "/state/appdata/default/a"},
		{"@a@b", "A-b_c.d", "/state/appdata/@a@b/A-b_c.d"},
		{"@alice", "", ""}, {"@alice", ".hidden", ""}, {"@alice", "a/b", ""}, {"@alice", "a..b", ""}, {"@alice", "a b", ""},
		{"@alice", strings.Repeat("a", 256), ""},
		{"", "a", ""}, {"..", "a", ""}, {"a/b", "a", ""},
	} {
		if got := p.Store(c.key, c.bundle); got != c.want {
			t.Errorf("Store(%q, %q) = %q, want %q", c.key, c.bundle, got, c.want)
		}
	}
}

// A folder push never writes into, nor removes, a folder across a mount (the old tree's cleanup and the child folders it fills).
func TestPushTreeOpensRefuseAMountPoint(t *testing.T) {
	if resolveTree&unix.RESOLVE_NO_XDEV == 0 || resolveBeyond&unix.RESOLVE_NO_XDEV != 0 {
		t.Fatalf("tree opens %#x, plain opens %#x", uint64(resolveTree), uint64(resolveBeyond))
	}
}
