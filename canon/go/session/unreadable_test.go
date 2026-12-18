package session

import (
	"errors"
	"io/fs"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"syscall"
	"testing"
)

// failing is a folder or record read that fails the way fd pressure does (EMFILE), for paths that match.
func failing(match func(string) bool) func(string) error {
	return func(path string) error {
		if match(path) {
			return &fs.PathError{Op: "open", Path: path, Err: syscall.EMFILE}
		}
		return nil
	}
}

// SEC-3415 FU-4: a record folder that cannot be listed (the base, the scopes folder or one scope's) makes who owns a device
// unknown: every device not an a-ID is the unreadableID session's, from the store and from a book, so a session's own or
// another's device is never read as ownerless; claims, names and marks of it are ErrUnreadable. An a-ID stays its session's.
func TestAFolderThatCannotBeListedOwnsEveryDevice(t *testing.T) {
	for _, tc := range []struct {
		fail func(string) bool
		name string
	}{
		{func(dir string) bool { return filepath.Base(dir) == "sessions" }, "the base"},
		{func(dir string) bool { return filepath.Base(dir) == "scopes" }, "the scopes folder"},
		{func(dir string) bool { return filepath.Base(dir) == "tok-a" }, "a scope"},
	} {
		t.Run(tc.name, func(t *testing.T) {
			core, _ := bookFixture(t)
			fail := failing(tc.fail)
			core.readDir = func(dir string) ([]os.DirEntry, error) {
				if err := fail(dir); err != nil {
					return nil, err
				}
				return os.ReadDir(dir)
			}
			assertUnreadable(t, core)
		})
	}
}

// SEC-3415 FU-4: a listed record that cannot be opened (EMFILE, EACCES) is the same unknown: not a record that owns nothing.
// One that is gone since the listing, or a link (O_NOFOLLOW), owns nothing as before.
func TestARecordThatCannotBeOpenedOwnsEveryDevice(t *testing.T) {
	core, _ := bookFixture(t)
	fail := failing(func(path string) bool { return filepath.Base(path) == "sesst.json" })
	core.openFile = func(path string) (recordFile, error) {
		if err := fail(path); err != nil {
			return nil, err
		}
		return openRecord(path)
	}
	assertUnreadable(t, core)

	for _, gone := range []error{fs.ErrNotExist, syscall.ELOOP} {
		core, _ := bookFixture(t)
		core.openFile = func(path string) (recordFile, error) {
			if filepath.Base(path) == "sesst.json" {
				return nil, &fs.PathError{Op: "open", Path: path, Err: gone}
			}
			return openRecord(path)
		}
		if got := core.Owners("s1"); !slices.Equal(got, []ID{"sessc"}) {
			t.Errorf("%v: Owners(s1) = %v, want the session that names it, sesst's record being no record", gone, got)
		}
	}
}

// A scope gone between the scopes listing and its own (fs.ErrNotExist) holds no record: that is not an unreadable folder.
func TestAFolderGoneSinceItsListingHoldsNoRecord(t *testing.T) {
	core, _ := bookFixture(t)
	core.readDir = func(dir string) ([]os.DirEntry, error) {
		if filepath.Base(dir) == "tok-a" {
			return nil, &fs.PathError{Op: "open", Path: dir, Err: fs.ErrNotExist}
		}
		return os.ReadDir(dir)
	}
	if got := core.Owners("s1"); !slices.Equal(got, []ID{"sessc"}) {
		t.Errorf("Owners(s1) = %v, want the base's sessc alone: the token's scope is gone", got)
	}
	if got := core.Owners("free"); got != nil {
		t.Errorf("Owners(free) = %v", got)
	}
}

func assertUnreadable(t *testing.T, core *Store) {
	t.Helper()
	for _, device := range []string{"d1", "d2", "s1", "free"} {
		if got := core.Owners(device); !slices.Equal(got, []ID{unreadableID}) {
			t.Errorf("Owners(%s) = %v, want the unreadableID owner alone", device, got)
		}
		if got := core.Book().Owners(device); !slices.Equal(got, []ID{unreadableID}) {
			t.Errorf("Book().Owners(%s) = %v, want the unreadableID owner alone", device, got)
		}
		for _, own := range []ID{"sessa", "sesst"} {
			if !core.ForeignTo(own)(device) {
				t.Errorf("ForeignTo(%s)(%s) is false: an unread device reads as the session's own or no one's", own, device)
			}
		}
		if role, _ := core.Book().Holding("sesst", device); role != "" {
			t.Errorf("Book().Holding(sesst, %s) = %q from a read that failed", device, role)
		}
	}
	if got := core.Owners("a-sessa"); !slices.Equal(got, []ID{"sessa"}) {
		t.Errorf("Owners(a-sessa) = %v: an a-ID is its session's by name, no folder read", got)
	}
	if err := core.ClaimStarted("sessa", &Started{Name: "free", Ends: EndsSession}); !errors.Is(err, ErrUnreadable) {
		t.Errorf("ClaimStarted(sessa, free) = %v, want ErrUnreadable", err)
	}
	if err := core.ClaimStarted("sessa", &Started{Name: "d1", Owned: true}); !errors.Is(err, ErrUnreadable) {
		t.Errorf("ClaimStarted(sessa, d1 owned) = %v, want ErrUnreadable", err)
	}
	if err := core.MarkUsed("d1", ""); !errors.Is(err, ErrUnreadable) {
		t.Errorf("MarkUsed(d1) = %v, want ErrUnreadable", err)
	}
	if err := core.namedRefusal("sessa", "free"); !errors.Is(err, ErrUnreadable) {
		t.Errorf("namedRefusal(sessa, free) = %v, want ErrUnreadable", err)
	}
	if c := core.Client("d1"); c != nil {
		t.Errorf("Client(d1) = %+v from a read that failed", c)
	}
}

// SEC-3415 FU-5: a store that could not be opened (AccountBook's nil) answers every question without a nil dereference, and fails
// closed: every device not an a-ID is the unreadableID session's, claims and marks are ErrUnreadable.
func TestNoStoreFailsClosedWithoutANilDereference(t *testing.T) {
	t.Setenv(ScopeEnv, "!not a scope")
	store := AccountBook()
	if store != nil {
		t.Fatal("AccountBook opened a store for a scope name Open refuses")
	}
	if got := store.Owners("plain"); !slices.Equal(got, []ID{unreadableID}) {
		t.Errorf("Owners(plain) = %v, want the unreadableID owner", got)
	}
	if got := store.Owners("a-sessa"); !slices.Equal(got, []ID{"sessa"}) {
		t.Errorf("Owners(a-sessa) = %v", got)
	}
	if !store.ForeignTo("sessa")("plain") {
		t.Error("ForeignTo(sessa)(plain) is false with no store")
	}
	if role, ends := store.Holding("sessa", "plain"); role != "" || ends != "" {
		t.Errorf("Holding(sessa, plain) = %q %q", role, ends)
	}
	if role, _ := store.Holding("sessa", "a-sessa"); role != "session" {
		t.Errorf("Holding(sessa, a-sessa) = %q: an a-ID is its session's by name", role)
	}
	if store.Client("plain") != nil {
		t.Error("Client(plain) of no store")
	}
	view := store.WithCurrent(func(string) (string, bool) { return "", false }) // the core's view (server.go) of no store
	if got := view.Owners("plain"); !slices.Equal(got, []ID{unreadableID}) {
		t.Errorf("the view of no store: Owners(plain) = %v, want the unreadable owner", got)
	}
	if err := view.ClaimStarted("sessa", &Started{Name: "plain", Ends: EndsSession}); !errors.Is(err, ErrUnreadable) {
		t.Errorf("the view of no store: ClaimStarted = %v, want ErrUnreadable", err)
	}
	if got := view.Book().Owners("plain"); !slices.Equal(got, []ID{unreadableID}) {
		t.Errorf("the view of no store: Book().Owners(plain) = %v", got)
	}
	for name, err := range map[string]error{
		"ClaimStarted": store.ClaimStarted("sessa", &Started{Name: "plain", Ends: EndsSession}),
		"MarkUsed":     store.MarkUsed("plain", "sessa"),
		"Launched":     store.Launched("sessa", "plain", "run-1"),
		"Release":      store.Release("plain"),
	} {
		if !errors.Is(err, ErrUnreadable) {
			t.Errorf("%s = %v, want ErrUnreadable", name, err)
		}
	}
	if !strings.Contains(ErrUnreadable.Error(), "could not be read") {
		t.Errorf("ErrUnreadable says %q", ErrUnreadable)
	}
	if Valid(string(unreadableID)) {
		t.Errorf("%q is a session id: a session could own as it", unreadableID)
	}
}

// openRecord opens a record as Store.open does.
func openRecord(path string) (recordFile, error) {
	file, err := os.OpenFile(path, os.O_RDONLY|syscall.O_NOFOLLOW|syscall.O_NONBLOCK, 0) //nolint:gosec // a record in the test's own folder
	if err != nil {
		return nil, err
	}
	return file, nil
}

// brokenRecord is a record that opened but whose stat or read fails (EIO), as on a failing disk.
type brokenRecord struct {
	*os.File
	stat, read bool
}

func (f brokenRecord) Stat() (fs.FileInfo, error) {
	if f.stat {
		return nil, &fs.PathError{Op: "stat", Path: f.Name(), Err: syscall.EIO}
	}
	return f.File.Stat() //nolint:wrapcheck // the file's own answer
}

func (f brokenRecord) Read(p []byte) (int, error) {
	if f.read {
		return 0, &fs.PathError{Op: "read", Path: f.Name(), Err: syscall.EIO}
	}
	return f.File.Read(p) //nolint:wrapcheck // the file's own answer
}

// SEC-3418 N1: a listed record that opens but cannot be stat'ed or read is unknown too, not a record that owns nothing.
func TestARecordThatOpensButCannotBeReadOwnsEveryDevice(t *testing.T) {
	for _, broken := range []brokenRecord{{stat: true}, {read: true}} {
		core, _ := bookFixture(t)
		core.openFile = func(path string) (recordFile, error) {
			if filepath.Base(path) != "sesst.json" {
				return openRecord(path)
			}
			file, err := os.Open(path) //nolint:gosec // a record in the test's own folder
			if err != nil {
				return nil, err
			}
			t.Cleanup(func() { _ = file.Close() })
			broken.File = file
			return broken, nil
		}
		assertUnreadable(t, core)
	}
}
