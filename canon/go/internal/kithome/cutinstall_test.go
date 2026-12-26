package kithome

import (
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func TestCutInstallReadsTheInstallersMark(t *testing.T) {
	top := t.TempDir()
	kits, prefix, runs := filepath.Join(top, "frostline-kits"), filepath.Join(top, "frostline"), filepath.Join(top, "run")
	for _, d := range []string{filepath.Join(kits, "old"), filepath.Join(kits, "new"), filepath.Join(kits, "third"), runs} {
		if err := os.MkdirAll(d, 0o750); err != nil {
			t.Fatal(err)
		}
	}
	gone := filepath.Join(top, "gone")
	const again, back = "run the same install or update command again", "frostline update --rollback"
	for _, c := range []struct{ name, active, from, to, by, runs, saw, fix string }{
		{name: "after the switch", active: "new", from: "old", to: "new", by: "new", runs: gone, saw: "did not finish: new is in", fix: again},
		{name: "before the switch", active: "old", from: "old", to: "new", by: "new", runs: gone, saw: "nothing was switched, old is still", fix: again},
		{name: "a rollback", active: "old", from: "new", to: "old", by: "new", runs: gone, saw: "did not finish: old is in", fix: back},
		{name: "the same kit once more", active: "new", from: "new", to: "new", by: "new", runs: gone, saw: "did not finish: new is in", fix: again},
		{name: "a first install", active: "new", from: "", to: "new", by: "new", runs: gone, saw: "did not finish: new is in", fix: again},
		{name: "at work", active: "new", from: "old", to: "new", by: "new", runs: runs},
		{name: "another kit since then", active: "third", from: "old", to: "new", by: "new", runs: gone},
		{name: "came to its end", active: "new"},
	} {
		t.Run(c.name, func(t *testing.T) {
			_ = os.Remove(prefix)
			if err := os.Symlink(filepath.Join(kits, c.active), prefix); err != nil {
				t.Fatal(err)
			}
			mark := filepath.Join(kits, unfinishedMark)
			_ = os.Remove(mark)
			if c.to != "" {
				body := fmt.Sprintf(`{"from": %q, "to": %q, "by": %q, "runs": %q}`, c.from, c.to, c.by, c.runs)
				if err := os.WriteFile(mark, []byte(body), 0o600); err != nil {
					t.Fatal(err)
				}
			}
			// the core of the kit before may still run: it says the same
			for _, home := range []string{prefix, filepath.Join(kits, "old")} {
				saw, fix := CutInstall(home)
				if (saw == "") != (c.saw == "") || !strings.Contains(saw, c.saw) || !strings.HasPrefix(fix, c.fix) {
					t.Fatalf("from %s: %q, fix %q", home, saw, fix)
				}
			}
		})
	}
	if err := os.Remove(prefix); err != nil {
		t.Fatal(err)
	}
	if err := os.Symlink(filepath.Join(kits, "new"), prefix); err != nil {
		t.Fatal(err)
	}
	// a mark that does not say who runs, or for which kit, is no answer about this one
	for _, body := range []string{"", "{", "[]", `{"from": "old", "to": "new", "by": "new"}`, `{"from": "new", "by": "new", "runs": "/gone"}`} {
		if err := os.WriteFile(filepath.Join(kits, unfinishedMark), []byte(body), 0o600); err != nil {
			t.Fatal(err)
		}
		if saw, _ := CutInstall(prefix); saw != "" {
			t.Fatalf("%q: %q", body, saw)
		}
	}
	if saw, _ := CutInstall(filepath.Join(top, "none")); saw != "" {
		t.Fatalf("without a kit: %q", saw)
	}
}
