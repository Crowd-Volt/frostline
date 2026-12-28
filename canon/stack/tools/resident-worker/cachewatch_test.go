package main

import (
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

func cacheHome(t *testing.T) (home, folder string) {
	t.Helper()
	home = filepath.Join(t.TempDir(), "runner")
	folder = filepath.Join(home, "Library", "Caches", "geod")
	if err := os.MkdirAll(filepath.Join(folder, "MapTiles"), 0o700); err != nil {
		t.Fatal(err)
	}
	return home, folder
}

func put(t *testing.T, path, text string) {
	t.Helper()
	if err := os.WriteFile(path, []byte(text), 0o600); err != nil {
		t.Fatal(err)
	}
}

// A change wakes run.py once it has stood still from one look to the next, never before the first look, and nothing wakes it when
// the folders hold what run.py saved as it parked.
func TestCachesAreSavedOnceTheyStandStill(t *testing.T) {
	home, folder := cacheHome(t)
	c := newCacheWatch(map[string]any{"home": home, "folders": []any{"Library/Caches/geod", "Library/Caches/none"},
		"look_monotonic": 10.0, "look_s": 5.0})
	tiles := filepath.Join(folder, "MapTiles", "tiles")
	steps := []struct {
		now  float64
		text string // written before the look
		want bool
	}{{9, "", false}, {10, "", false}, {15, "a", false}, {20, "ab", false}, {24, "", false}, {25, "", true}}
	for _, s := range steps {
		if s.text != "" {
			put(t, tiles, s.text)
		}
		if got := c.changed(s.now); got != s.want {
			t.Fatalf("at %v: changed = %v, want %v", s.now, got, s.want)
		}
	}
	if (*cacheWatch)(nil).changed(99) {
		t.Fatal("no caches to watch: nothing changes")
	}
}

// What run.py's save at the park did not take is already in the folders when the helper first looks at them, so no look ever differs
// from it: a file younger than 2 s then was lost without a word. Such a file is saved at the first look it stands still at.
func TestWhatTheLastSaveLeftIsSavedAtTheFirstLook(t *testing.T) {
	for name, tc := range map[string]struct {
		saved func(now float64) float64 // run.py's saved_unix
		grows bool                      // the file still changes at the first look
		want  []bool                    // woken at the first, the second and the third look
	}{
		"all saved":                             {saved: func(now float64) float64 { return now + 1 }, want: []bool{false, false, false}},
		"something left behind":                 {saved: func(float64) float64 { return 0 }, want: []bool{true}},
		"a file came while run.py was going":    {saved: func(now float64) float64 { return now - 1 }, want: []bool{true}},
		"a file came and is still being filled": {saved: func(now float64) float64 { return now - 1 }, grows: true, want: []bool{false, true}},
	} {
		home, folder := cacheHome(t)
		put(t, filepath.Join(folder, "late"), "a tile of this second")
		now := float64(time.Now().UnixNano()) / 1e9
		c := newCacheWatch(map[string]any{"home": home, "folders": []any{"Library/Caches/geod"}, "look_monotonic": 10.0, "look_s": 15.0,
			"saved_unix": tc.saved(now)})
		if tc.grows {
			put(t, filepath.Join(folder, "late"), "a tile of this second and more")
		}
		for i, want := range tc.want {
			if got := c.changed(10 + 15*float64(i)); got != want {
				t.Errorf("%s: look %d: woken %v, want %v", name, i+1, got, want)
			}
		}
	}
}

// The guest owns the folders: a link in the way is not followed, and a folder it filled is looked at up to the cap.
func TestCacheSignatureFollowsNoLinkAndIsBounded(t *testing.T) {
	home, folder := cacheHome(t)
	outside := t.TempDir()
	put(t, filepath.Join(outside, "secret"), "x")
	if err := os.Symlink(outside, filepath.Join(home, "Library", "Caches", "linked")); err != nil {
		t.Fatal(err)
	}
	if err := os.Symlink(outside, filepath.Join(folder, "in")); err != nil {
		t.Fatal(err)
	}
	c := &cacheWatch{home: home, folders: []string{"Library/Caches/linked", "Library/Caches/geod"}}
	if got, _ := c.signature(); strings.Contains(got, "secret") || strings.Contains(got, "linked") {
		t.Fatalf("read through a link: %q", got)
	}
	for i := range cacheEntries + 50 {
		put(t, filepath.Join(folder, "f"+string(rune('a'+i%26))+string(rune('a'+i/26))), "")
	}
	got, _ := c.signature()
	if n := strings.Count(got, ";"); n == 0 || n > cacheEntries {
		t.Fatalf("%d entries looked at, cap %d", n, cacheEntries)
	}
}

func TestRequestsWakeOnlyWhoAnswersThem(t *testing.T) {
	for _, tc := range []struct {
		name string
		page bool
		want string
	}{
		{"frostline-relaunch-1.req", false, "relaunch"}, {"frostline-relaunch-1.req.tmp", true, ""}, {"frostline-time-scale-1.req", true, "time-page"},
		{"frostline-time-scale-1.req", false, ""}, {"frostline-time-scale-1.taken", true, ""}, {"frostline-time-scale-1.json", true, ""},
		{"frostline-wake-relaunch.req", false, "wake"}, {".frostline-wake-relaunch.req.tmp", false, ""}, {"frostline-wake-relaunch", false, ""},
	} {
		if got := (&runnerPark{timePage: tc.page}).request(tc.name); got != tc.want {
			t.Errorf("%s (page %v): %q, want %q", tc.name, tc.page, got, tc.want)
		}
	}
	dir := t.TempDir()
	put(t, filepath.Join(dir, "frostline-time-scale-1.req"), "{}")
	p := &runnerPark{control: dir, timePage: true}
	if got := p.requestPending(); got != "time-page" {
		t.Fatalf("pending %q", got)
	}
	put(t, filepath.Join(dir, "frostline-relaunch-1.req"), "{}")
	if got := p.requestPending(); got != "relaunch" {
		t.Fatalf("both pending: %q, want the relaunch", got)
	}
}

// A cache the device writes in the store itself has nothing to copy: a change in it wakes nobody, only its size does, and a link in it
// or in its place counts for nothing.
func TestHeldCachesWakeOnlyWhenTheyAreTooBig(t *testing.T) {
	home, _ := cacheHome(t)
	store := t.TempDir()
	list, maps := filepath.Join(store, "trustd"), filepath.Join(store, "GeoServices", "Resources")
	for _, d := range []string{filepath.Join(list, "private"), maps} {
		if err := os.MkdirAll(d, 0o700); err != nil {
			t.Fatal(err)
		}
	}
	c := newCacheWatch(map[string]any{"home": home, "folders": []any{"Library/Caches/geod"}, "look_monotonic": 10.0, "look_s": 5.0,
		"held": []any{list, maps, filepath.Join(store, "gone")}, "held_max": 1000.0})
	put(t, filepath.Join(list, "valid.sqlite3"), strings.Repeat("a", 600))
	if c.changed(10) || c.changed(15) || c.changed(20) {
		t.Fatal("a held cache within its bound woke run.py")
	}
	outside := t.TempDir()
	put(t, filepath.Join(outside, "big"), strings.Repeat("a", 5000))
	if err := os.Symlink(filepath.Join(outside, "big"), filepath.Join(maps, "link")); err != nil {
		t.Fatal(err)
	}
	if err := os.Symlink(outside, filepath.Join(store, "gone")); err != nil {
		t.Fatal(err)
	}
	if c.changed(25) {
		t.Fatal("what a link names was counted")
	}
	put(t, filepath.Join(maps, "tiles"), strings.Repeat("a", 401))
	if !c.changed(30) {
		t.Fatal("two held caches over their bound together did not wake run.py")
	}
}

// A device can close a folder of a cache it holds, and what is in it is not seen: run.py is woken to empty it.
func TestAHeldFolderThatIsClosedWakes(t *testing.T) {
	if os.Getuid() == 0 {
		t.Skip("root enters a closed folder")
	}
	home, _ := cacheHome(t)
	store := t.TempDir()
	list := filepath.Join(store, "trustd")
	inner := filepath.Join(list, "more")
	if err := os.MkdirAll(inner, 0o700); err != nil {
		t.Fatal(err)
	}
	c := newCacheWatch(map[string]any{"home": home, "folders": []any{"Library/Caches/geod"}, "look_monotonic": 10.0, "look_s": 5.0,
		"held": []any{list}, "held_max": 1000.0})
	now := 10.0
	for _, folder := range []string{inner, list} {
		if c.changed(now) {
			t.Fatal("woke with nothing closed")
		}
		chmod(t, folder, 0)
		if !c.changed(now + 5) {
			t.Fatalf("%s is closed and nobody was woken", filepath.Base(folder))
		}
		chmod(t, folder, 0o700)
		now += 10
	}
}

func chmod(t *testing.T, path string, mode os.FileMode) {
	t.Helper()
	if err := os.Chmod(path, mode); err != nil {
		t.Fatal(err)
	}
}
