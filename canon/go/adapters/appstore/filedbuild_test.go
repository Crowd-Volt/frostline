//go:build linux

package appstore

import (
	"testing"

	"frostline/ports"
)

// Two launches file their folders under one name. The first is told which build it filed, and what lies there after the second
// is not that one, though the path, the names and the sizes are the same.
func TestABuildFiledOverAnotherIsNotTheOneTheLaunchFiled(t *testing.T) {
	s := testStore(t)
	file := func(body string) *ports.AppAdded {
		t.Helper()
		entries := goodApp()
		entries[1].body = body
		st := mustStage(t, s, tarOf(t, entries))
		defer func() { _ = st.Close() }()
		if same := s.SameBuild("Demo", st); same != nil {
			return same
		}
		added, err := s.Install(st, &ports.AppPlan{Via: "upload"})
		if err != nil {
			t.Fatal(err)
		}
		return added
	}
	first := file("binary")
	if first.Build == "" || buildOf(first.Path) != first.Build {
		t.Fatalf("filed %q, and %q lies there", first.Build, buildOf(first.Path))
	}
	if again := file("binary"); again.Build != first.Build || again.Path != first.Path || deref(again.Info.BundleID) != deref(first.Info.BundleID) {
		t.Fatalf("the same build is another one: %+v, was %+v", again, first)
	}
	second := file("BINARY")
	if second.Path != first.Path || second.Build == first.Build || buildOf(first.Path) == first.Build {
		t.Fatalf("the first launch would take the second's build: %q and %q at %s", first.Build, second.Build, second.Path)
	}
	// The folder of the first is gone and its inode is free for a later one: the name must not come back with it.
	seen := map[string]bool{first.Build: true, second.Build: true}
	for i := range 40 {
		build := file([]string{"binarx", "binary"}[i%2]).Build
		if seen[build] {
			t.Fatalf("a build was given the name of an earlier one: %s", build)
		}
		seen[build] = true
	}
	if buildOf(s.Path("Nobody")) != "" {
		t.Fatal("a build is named where none is filed")
	}
}

func deref(s *string) string {
	if s == nil {
		return ""
	}
	return *s
}
