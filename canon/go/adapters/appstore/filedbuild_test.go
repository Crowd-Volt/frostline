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
		added, err := s.Install(st, &ports.AppPlan{Sig: "tree:upload", Via: "upload"})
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

// One new build on several devices at once: each launch looked before any had filed it, and each then files the same bytes. They
// share the build that was filed first, so none takes it from another. An `app add` still files its own.
func TestOneBuildFiledByTwoLaunchesIsOneBuild(t *testing.T) {
	s := testStore(t)
	older := goodApp()
	older[1].body = "older"
	st := mustStage(t, s, tarOf(t, older))
	if _, err := s.Install(st, &ports.AppPlan{Sig: "tree:upload", Via: "upload"}); err != nil {
		t.Fatal(err)
	}
	_ = st.Close()
	one, two := mustStage(t, s, tarOf(t, goodApp())), mustStage(t, s, tarOf(t, goodApp()))
	defer func() { _, _ = one.Close(), two.Close() }()
	if s.SameBuild("Demo", one) != nil || s.SameBuild("Demo", two) != nil {
		t.Fatal("the older build is not theirs")
	}
	first, err := s.Install(one, &ports.AppPlan{Sig: "tree:upload", Via: "upload"})
	if err != nil {
		t.Fatal(err)
	}
	second, err := s.Install(two, &ports.AppPlan{Sig: "tree:upload", Via: "upload"})
	if err != nil {
		t.Fatal(err)
	}
	if second.Build != first.Build || second.Path != first.Path || second.Name != first.Name || deref(second.Info.BundleID) != deref(first.Info.BundleID) {
		t.Fatalf("the second launch took the first one's build away: %+v, then %+v", first, second)
	}
	three := mustStage(t, s, tarOf(t, goodApp()))
	defer func() { _ = three.Close() }()
	if added, err := s.Install(three, &ports.AppPlan{}); err != nil || added.Build == first.Build {
		t.Fatalf("an add files its own: %+v, %v", added, err)
	}
}

func deref(s *string) string {
	if s == nil {
		return ""
	}
	return *s
}
