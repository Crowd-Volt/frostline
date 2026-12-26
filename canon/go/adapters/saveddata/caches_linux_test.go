//go:build linux

//nolint:gosec,gocritic // fixtures of saved homes in a folder of the test's own
package saveddata

import (
	"fmt"
	"io/fs"
	"os"
	"path/filepath"
	"reflect"
	"strconv"
	"testing"
	"time"

	"golang.org/x/sys/unix"

	"frostline/ports"
)

const (
	listHome = "home/private/var/protected/trustd/"
	mapsHome = "home/Library/Caches/GeoServices/Resources/"
)

// files is what a store holds, by name, but for its record and the files every seeded home has.
func (r *rig) files(store string) map[string]string {
	r.t.Helper()
	out := map[string]string{}
	err := filepath.WalkDir(store, func(p string, e fs.DirEntry, err error) error {
		if err != nil || !e.Type().IsRegular() {
			return err
		}
		rel, _ := filepath.Rel(store, p)
		switch rel {
		case "meta.json", "home/Documents/login.json", "home/Library/Keychains/keychain.db":
			return nil
		}
		text, err := os.ReadFile(p)
		if err != nil {
			return fmt.Errorf("read back: %w", err)
		}
		out[rel] = string(text)
		return nil
	})
	if err != nil {
		r.t.Fatal(err)
	}
	return out
}

func same(t *testing.T, what string, got, want map[string]string) {
	t.Helper()
	if !reflect.DeepEqual(got, want) {
		t.Fatalf("%s: %v, want %v", what, got, want)
	}
}

// A snapshot has the app's map and trust caches in their place in its store, whether the home it copies has them (saved by an older
// kit) or the store does, and the roots the user trusts stay the home's.
func TestTheCachesTravelWithACopy(t *testing.T) {
	r := newRig(t)
	store, snapshot := r.store("@bob", bundle), func(n string) string { return filepath.Join(r.state, "appdata-snapshots", "@bob", n) }
	r.write(filepath.Join(store, listHome+"private/TrustStore"), "roots")
	r.write(filepath.Join(store, "geo-cache/trustd/valid.sqlite3"), "list")
	r.write(filepath.Join(store, "geo-cache/GeoServices/Resources/tiles"), "map")
	time.Sleep(50 * time.Millisecond) // a copy that begins as a file is written leaves that cache out
	plain, err := r.save("one", false)
	if err != nil {
		t.Fatal(err)
	}
	want := map[string]string{listHome + "private/TrustStore": "roots", "geo-cache/trustd/valid.sqlite3": "list",
		"geo-cache/GeoServices/Resources/tiles": "map"}
	same(t, "from the store", r.files(snapshot("one")), want)
	if plain.Files != 5+1 { // the home's four (one of them a link) and the two caches
		t.Fatalf("the report counts %d files", plain.Files)
	}
	r.write(filepath.Join(store, listHome+"valid.sqlite3"), "older kit's")
	if _, err = r.save("two", false); err != nil {
		t.Fatal(err)
	}
	want["geo-cache/trustd/valid.sqlite3"] = "older kit's"
	same(t, "from a home that has them", r.files(snapshot("two")), want)
}

// What cannot be copied whole is left out and ends no copy: a link in a cache, one that is being written, one past the limit.
func TestACacheThatCannotBeCopiedIsLeftOut(t *testing.T) {
	r := newRig(t)
	store := r.store("@bob", bundle)
	stage := func(name string) string { return filepath.Join(t.TempDir(), name) }
	r.write(filepath.Join(store, "geo-cache/GeoServices/Resources/tiles"), "map")
	if err := os.MkdirAll(filepath.Join(store, "geo-cache/trustd"), 0o700); err != nil {
		t.Fatal(err)
	}
	if err := os.Symlink("/etc/passwd", filepath.Join(store, "geo-cache/trustd/valid.sqlite3")); err != nil {
		t.Fatal(err)
	}
	time.Sleep(50 * time.Millisecond)
	carried := func(name string, limit int64, bytes int64) map[string]string {
		into := stage(name)
		r.write(filepath.Join(into, "home/note"), "n")
		report := ports.CloneReport{Bytes: bytes}
		carryCaches(t.Context(), store, into, limit, &report)
		return r.files(into)
	}
	same(t, "a link", carried("a", 0, 0), map[string]string{"home/note": "n", "geo-cache/GeoServices/Resources/tiles": "map"})
	same(t, "past the limit", carried("b", 10, 8), map[string]string{"home/note": "n"})
	same(t, "at the limit", carried("c", 10, 10), map[string]string{"home/note": "n"})
	r.write(filepath.Join(store, "geo-cache/GeoServices/Resources/tiles"), "written now")
	same(t, "written meanwhile", carried("d", 0, 0), map[string]string{"home/note": "n"})
}

// A running phone uses the caches where they lie in its store: a live copy reads them through its home, and the copy keeps them in the
// new store. A link the phone put in the way is not followed.
func TestALiveCopyKeepsTheCachesInTheStore(t *testing.T) {
	r := newRig(t)
	live := t.TempDir()
	r.write(filepath.Join(live, "private/var/protected/trustd/valid.sqlite3"), "list")
	r.write(filepath.Join(live, "private/var/protected/trustd/private/TrustStore"), "roots")
	fd, err := unix.Open(live, unix.O_PATH|unix.O_DIRECTORY|unix.O_CLOEXEC, 0)
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = unix.Close(fd) }()
	home := "/proc/self/fd/" + strconv.Itoa(fd) + "/."
	if _, err := r.data.CloneLive(t.Context(), &ports.LiveClone{Home: home, From: "parent", Into: ports.StoreRef{Key: "fork1", Bundle: bundle}}); err != nil {
		t.Fatal(err)
	}
	same(t, "the fork's store", r.files(r.store("fork1", bundle)), map[string]string{"geo-cache/trustd/valid.sqlite3": "list", listHome + "private/TrustStore": "roots"})

	stage := filepath.Join(t.TempDir(), "s")
	r.write(filepath.Join(stage, "home/elsewhere/trustd/valid.sqlite3"), "another folder's")
	if err := os.MkdirAll(filepath.Join(stage, "home/private/var"), 0o700); err != nil {
		t.Fatal(err)
	}
	if err := os.Symlink("../../elsewhere", filepath.Join(stage, "home/private/var/protected")); err != nil {
		t.Fatal(err)
	}
	carryCaches(t.Context(), "", stage, 0, &ports.CloneReport{})
	same(t, "a link in the way", r.files(stage), map[string]string{"home/elsewhere/trustd/valid.sqlite3": "another folder's"})
}

// A phone writes its caches in the store itself: a clear takes what it closed or nested very deep there, and leaves nothing beside it.
func TestAClearTakesWhatAPhoneClosedOrNestedVeryDeep(t *testing.T) {
	r := newRig(t)
	list := filepath.Join(r.store("@bob", bundle), "geo-cache/trustd")
	r.write(filepath.Join(list, "closed/more/list"), "list")
	at, err := unix.Open(list, unix.O_RDONLY|unix.O_DIRECTORY|unix.O_CLOEXEC, 0)
	for range 1200 {
		if err == nil {
			err = unix.Mkdirat(at, "d", 0o700)
		}
		above := at
		if err == nil {
			at, err = unix.Openat(above, "d", unix.O_RDONLY|unix.O_DIRECTORY|unix.O_CLOEXEC, 0)
		}
		if err != nil {
			t.Fatal(err)
		}
		_ = unix.Close(above)
	}
	_ = unix.Close(at)
	for _, closed := range []string{"closed/more", "closed", "."} {
		if err = os.Chmod(filepath.Join(list, closed), 0); err != nil {
			t.Fatal(err)
		}
	}
	if got, cerr := r.data.Clear(t.Context(), ports.StoreRef{Key: "@bob", Bundle: bundle}, false, false); cerr != nil || !got.Cleared {
		t.Fatalf("%+v %v", got, cerr)
	}
	left, err := filepath.Glob(filepath.Join(filepath.Dir(r.store("@bob", bundle)), ".*clear*"))
	if err != nil || len(left) != 0 {
		t.Fatalf("left beside the store: %v %v", left, err)
	}
}
