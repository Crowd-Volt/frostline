package main

import (
	"bytes"
	"os"
	"path/filepath"
	"testing"
	"time"
)

func TestANewerReleaseIsSaidOnceADay(t *testing.T) {
	now := time.Date(2027, 1, 2, 10, 0, 0, 0, time.UTC)
	const found = `{"have": "4.40.1", "kit": "4.41.0", "tag": "v0.6.0"}`
	const said = "frostline: release v0.6.0 (kit 4.41.0) is out, and this machine has kit 4.40.1. When no phone is in use: frostline update\n"
	for _, c := range []struct{ name, release, found, want string }{
		{"newer", "canon4.40.1", found, said},
		{"updated after the look", "canon4.41.0", found, ""},
		{"a kit that is no release", "my own", found, ""},
		{"nothing found", "canon4.40.1", "", ""},
		{"ten is later than nine", "canon4.9.0", `{"kit": "4.10.0", "tag": "-"}`, "frostline: kit 4.10.0 is out, and this machine has kit 4.9.0. When no phone is in use: frostline update\n"},
		{"a tag that is no tag", "canon4.40.1", `{"kit": "4.41.0", "tag": "\u001b[2J"}`, "frostline: kit 4.41.0 is out, and this machine has kit 4.40.1. When no phone is in use: frostline update\n"},
		{"damaged", "canon4.40.1", `{"kit": "4.41`, ""},
	} {
		t.Run(c.name, func(t *testing.T) {
			kit, state := t.TempDir(), t.TempDir()
			writeNewer(t, filepath.Join(kit, "stack", "KIT-FILES.json"), `{"release": "`+c.release+`"}`)
			if c.found != "" {
				writeNewer(t, filepath.Join(state, newerFile), c.found)
			}
			say := func(at time.Time) string {
				var out bytes.Buffer
				sayNewerRelease(&out, state, kit, at)
				return out.String()
			}
			if got := say(now); got != c.want {
				t.Fatalf("said %q, want %q", got, c.want)
			}
			if got := say(now.Add(time.Hour)); got != "" {
				t.Fatalf("an hour later it said %q again", got)
			}
			if got := say(now.Add(25 * time.Hour)); got != c.want {
				t.Fatalf("a day later it said %q, want %q", got, c.want)
			}
		})
	}
}

func writeNewer(t *testing.T, path, text string) {
	t.Helper()
	if err := os.MkdirAll(filepath.Dir(path), 0o750); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(path, []byte(text), 0o600); err != nil {
		t.Fatal(err)
	}
}
