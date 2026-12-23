package main

import (
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func cacheHome(t *testing.T) (home, folder string) {
	t.Helper()
	home = filepath.Join(t.TempDir(), "runner")
	folder = filepath.Join(home, "Library/Caches/geod")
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
	tiles := filepath.Join(folder, "MapTiles/tiles")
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

// The guest owns the folders: a link in the way is not followed, and a folder it filled is looked at up to the cap.
func TestCacheSignatureFollowsNoLinkAndIsBounded(t *testing.T) {
	home, folder := cacheHome(t)
	outside := t.TempDir()
	put(t, filepath.Join(outside, "secret"), "x")
	if err := os.Symlink(outside, filepath.Join(home, "Library/Caches/linked")); err != nil {
		t.Fatal(err)
	}
	if err := os.Symlink(outside, filepath.Join(folder, "in")); err != nil {
		t.Fatal(err)
	}
	c := &cacheWatch{home: home, folders: []string{"Library/Caches/linked", "Library/Caches/geod"}}
	if got := c.signature(); strings.Contains(got, "secret") || strings.Contains(got, "linked") {
		t.Fatalf("read through a link: %q", got)
	}
	for i := range cacheEntries + 50 {
		put(t, filepath.Join(folder, "f"+string(rune('a'+i%26))+string(rune('a'+i/26))), "")
	}
	if n := strings.Count(c.signature(), ";"); n == 0 || n > cacheEntries {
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
