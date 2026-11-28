package hostfacts

import (
	"fmt"
	"os"
	"path/filepath"
	"slices"
	"testing"
	"time"
)

func writeForward(t *testing.T, folder, name, body string) {
	t.Helper()
	if err := os.WriteFile(filepath.Join(folder, name), []byte(body), 0o600); err != nil {
		t.Fatal(err)
	}
}

func TestForwardsDownNamesUnreachableAndEndedForwards(t *testing.T) {
	folder := t.TempDir()
	now := time.Unix(1_000_000, 0)
	self := os.Getpid()
	alive := fmt.Sprintf(`"pid": %d, "pid_start": %q`, self, processStart(self))
	if processStart(self) == "" {
		t.Skip("no /proc")
	}
	writeForward(t, folder, "a.json", `{"id": "a", "name": "metro.test", "session": "s1", "target_health": "unreachable", `+alive+`}`)
	writeForward(t, folder, "b.json", `{"id": "b", "session": "s1", "target_health": "ok", `+alive+`}`)
	writeForward(t, folder, "c.json", `{"id": "c", "session": "s1", "target_health": "unreachable", "pid": 1, "pid_start": "nope"}`)
	writeForward(t, folder, "d.ended.json", fmt.Sprintf(`{"id": "d", "name": "api", "session": "s1", "ended_at": %d}`, now.Unix()-60))
	writeForward(t, folder, "e.ended.json", fmt.Sprintf(`{"id": "e", "session": "s1", "ended_at": %d}`, now.Unix()-7200))
	writeForward(t, folder, "f.ended.json", fmt.Sprintf(`{"id": "f", "name": "other", "session": "s2", "ended_at": %d}`, now.Unix()-60))
	writeForward(t, folder, "g.ended.json", `{"id": "a", "name": "metro.test", "session": "s1", "ended_at": 1}`)
	writeForward(t, folder, "h.ended.json", `not json`)
	writeForward(t, folder, "notes.txt", `x`)

	got := ForwardsDown(folder, "s1", now)
	// e ended two hours ago but is the session's own, so it still counts; f is another session's.
	want := []string{"forward-down: api", "forward-down: e", "forward-down: metro.test"}
	if !slices.Equal(got, want) {
		t.Fatalf("got %v, want %v", got, want)
	}
	all := ForwardsDown(folder, "", now)
	if !slices.Contains(all, "forward-down: other") || slices.Contains(all, "forward-down: e") {
		t.Fatalf("without a session every recent forward counts and an old other's does not: %v", all)
	}
	if got := ForwardsDown(filepath.Join(folder, "missing"), "s1", now); got != nil {
		t.Fatalf("no folder, no forwards: %v", got)
	}
}
