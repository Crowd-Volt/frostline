package hostfacts

import (
	"errors"
	"os"
	"path/filepath"
	"testing"
	"time"
)

// The app registry is walked once while it does not change: an install (a new name), a replaced app (renamed over its old copy,
// in a member's folder) and the cache's age each walk it again, and the answer follows the files.
func TestUsageCacheWalksTheRegistryOnlyWhenItChanged(t *testing.T) {
	t.Parallel()
	apps := t.TempDir()
	check := func(err error) {
		t.Helper()
		if err != nil {
			t.Fatal(err)
		}
	}
	app := func(rel string, size int64) {
		t.Helper()
		check(os.MkdirAll(filepath.Join(apps, rel), 0o700))
		path := filepath.Join(apps, rel, "binary")
		check(os.WriteFile(path, nil, 0o600))
		check(os.Truncate(path, size))
	}
	app("Shared.app", 1<<20)
	app("alice/Mine.app", 1<<20)
	now := time.Unix(1_800_000_000, 0)
	c := &UsageCache{now: func() time.Time { return now }}
	over, limit := errors.New("over"), TreeUsage{Bytes: 8 << 20, Inodes: 1000}
	same := func(want int, why string) {
		t.Helper()
		owner, total, err := c.Walk(t.Context(), apps, "alice", 4096, limit, over, filepath.WalkDir)
		check(err)
		wantOwner, wantTotal, err := WalkUsage(t.Context(), apps, "alice", 4096, limit, over, filepath.WalkDir)
		check(err)
		if c.walks != want || owner != wantOwner || total != wantTotal {
			t.Fatalf("%s: %d walks, want %d; %v %v, want %v %v", why, c.walks, want, owner, total, wantOwner, wantTotal)
		}
	}
	same(1, "the first call")
	same(1, "an unchanged registry")
	app("alice/Two.app", 1<<20)
	same(2, "an install in a member's folder")
	app("Zed.app", 1<<20)
	same(3, "an install of a shared app")
	app("alice/Big.app", 8<<20)
	for range 2 {
		if _, _, err := c.Walk(t.Context(), apps, "alice", 4096, limit, over, filepath.WalkDir); !errors.Is(err, over) {
			t.Fatalf("over the limit: %v", err)
		}
	}
	check(os.RemoveAll(filepath.Join(apps, "alice", "Big.app")))
	same(6, "an over-limit walk is never reused, and a removal")
	staged := filepath.Join(apps, "alice", "Mine.app.new")
	check(os.MkdirAll(staged, 0o700))
	check(os.RemoveAll(filepath.Join(apps, "alice", "Mine.app")))
	check(os.Rename(staged, filepath.Join(apps, "alice", "Mine.app")))
	same(7, "a replaced app")
	same(7, "the replaced registry again")
	now = now.Add(usageRescanEvery)
	same(8, "the cache's age")
	var none *UsageCache
	if _, total, err := none.Walk(t.Context(), apps, "alice", 4096, limit, over, filepath.WalkDir); err != nil || total.Bytes == 0 {
		t.Fatalf("no cache: %v %v", total, err)
	}
}
