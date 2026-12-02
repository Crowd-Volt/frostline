//go:build linux

package appstore

import (
	"os"
	"path/filepath"
	"testing"
	"time"

	"frostline/ports"
)

// A launch's upload of the build an `add` installed is that app, whatever times its files got when they were unpacked.
func TestSameBuildComparesTheFilesAndNotTheirTimes(t *testing.T) {
	s := testStore(t)
	first := mustStage(t, s, tarOf(t, goodApp()))
	if _, err := s.Install(first, &ports.AppPlan{Sig: "tree:from-the-folder"}); err != nil {
		t.Fatal(err)
	}
	_ = first.Close()
	installed := filepath.Join(s.State, "apps", "Demo.app")
	if err := os.Chtimes(filepath.Join(installed, "Demo"), time.Unix(1, 0), time.Unix(1, 0)); err != nil {
		t.Fatal(err)
	}
	again := mustStage(t, s, tarOf(t, goodApp()))
	defer func() { _ = again.Close() }()
	if kept := s.SameBuild("Demo", again); kept == nil || kept.Path != installed {
		t.Fatalf("the same build was not recognised: %+v", kept)
	}
	if s.SameBuild("Other", again) != nil {
		t.Fatal("an app that is not installed was kept")
	}
	for name, change := range map[string]func(*[]entry){
		"a byte of a file":   func(e *[]entry) { (*e)[3].body = "b" },
		"a permission bit":   func(e *[]entry) { (*e)[1].mode = 0o644 },
		"an extra file":      func(e *[]entry) { *e = append(*e, entry{name: "Res/new", body: "n"}) },
		"a file turned link": func(e *[]entry) { (*e)[3] = entry{name: "Res/a.txt", typeflag: '2', link: "../Demo"} },
	} {
		entries := goodApp()
		change(&entries)
		other := mustStage(t, s, tarOf(t, entries))
		if s.SameBuild("Demo", other) != nil {
			t.Errorf("%s: a different build was kept", name)
		}
		_ = other.Close()
	}
}
