//go:build linux

package appstore

import (
	"os"
	"path/filepath"
	"strings"
	"syscall"
	"testing"

	"frostline/ports"
)

func ino(t *testing.T, path string) (uint64, uint64) {
	t.Helper()
	var st syscall.Stat_t
	if err := syscall.Lstat(path, &st); err != nil {
		t.Fatal(err)
	}
	return st.Ino, uint64(st.Nlink)
}

func addAs(t *testing.T, s Store, alias string, entries []entry) *ports.AppAdded {
	t.Helper()
	st := mustStage(t, s, tarOf(t, entries))
	defer func() { _ = st.Close() }()
	added, err := s.Install(st, &ports.AppPlan{Alias: ptr(alias), Owner: "alice"})
	if err != nil {
		t.Fatal(err)
	}
	return added
}

// A second copy of one build under another name shares every file the first holds byte for byte (one inode, two names); a file
// that changed between the builds is its own; removing one copy leaves the other whole.
func TestACopyOfAnAddedBuildSharesItsUnchangedFiles(t *testing.T) {
	s := testStore(t)
	big := strings.Repeat("native code ", 4096)
	build := func(js string) []entry {
		return []entry{{name: "Info.plist", body: plistXML}, {name: "Demo", body: big, mode: 0o755}, {name: "Res", typeflag: '5', mode: 0o755},
			{name: "Res/a.txt", body: "a"}, {name: "main.jsbundle", body: js}}
	}
	first := addAs(t, s, "demo-r1", build("bundle one"))
	if first.Shared != 0 {
		t.Fatalf("the first copy shared %d bytes with nothing", first.Shared)
	}
	second := addAs(t, s, "demo-r2", build("bundle two"))
	want := int64(len(plistXML) + len(big) + 1)
	if second.Shared != want {
		t.Fatalf("shared %d bytes, want %d (all but main.jsbundle)", second.Shared, want)
	}
	for _, rel := range []string{"Demo", "Info.plist", "Res/a.txt"} {
		a, links := ino(t, filepath.Join(first.Path, rel))
		b, _ := ino(t, filepath.Join(second.Path, rel))
		if a != b || links != 2 {
			t.Fatalf("%s: inodes %d and %d, %d links: not shared", rel, a, b, links)
		}
	}
	a, _ := ino(t, filepath.Join(first.Path, "main.jsbundle"))
	b, _ := ino(t, filepath.Join(second.Path, "main.jsbundle"))
	if a == b {
		t.Fatal("a file that changed between the builds was shared")
	}
	if got, _ := os.ReadFile(filepath.Join(second.Path, "main.jsbundle")); string(got) != "bundle two" {
		t.Fatalf("the second copy's own file reads %q", got)
	}
	if tmp, _ := filepath.Glob(filepath.Join(s.State, "tmp", "*")); len(tmp) != 0 {
		t.Fatalf("staging left %v", tmp)
	}
	if _, err := s.Remove(&ports.AppRemoval{Pick: func() (string, bool) { return "alice/demo-r1", true }}); err != nil {
		t.Fatal(err)
	}
	if got, err := os.ReadFile(filepath.Join(second.Path, "Demo")); err != nil || string(got) != big {
		t.Fatalf("the other copy after a remove: %v", err)
	}
	if _, links := ino(t, filepath.Join(second.Path, "Demo")); links != 1 {
		t.Fatalf("the remaining copy's file has %d links", links)
	}
}

// Only the same bytes with the same permission bits are shared: another mode is a different file to an app.
func TestAFileOfAnotherModeIsNotShared(t *testing.T) {
	s := testStore(t)
	first := addAs(t, s, "one", []entry{{name: "Info.plist", body: plistXML}, {name: "Demo", body: "binary", mode: 0o755}, {name: "tool", body: "same", mode: 0o755}})
	second := addAs(t, s, "two", []entry{{name: "Info.plist", body: plistXML}, {name: "Demo", body: "binary", mode: 0o755}, {name: "tool", body: "same", mode: 0o644}})
	a, _ := ino(t, filepath.Join(first.Path, "tool"))
	b, _ := ino(t, filepath.Join(second.Path, "tool"))
	if a == b {
		t.Fatal("files of different modes were shared")
	}
	if second.Shared != int64(len(plistXML)+len("binary")) {
		t.Fatalf("shared %d", second.Shared)
	}
}

// A source is read through no link: an app whose path to a file goes through a link (here a folder link pointing out of the app)
// is not a source, and nothing out of the registry is ever linked in.
func TestASourceIsNeverReadThroughALink(t *testing.T) {
	s := testStore(t)
	first := addAs(t, s, "one", goodApp())
	outside := t.TempDir()
	if err := os.WriteFile(filepath.Join(outside, "a.txt"), []byte("a"), 0o600); err != nil {
		t.Fatal(err)
	}
	if err := os.RemoveAll(filepath.Join(first.Path, "Res")); err != nil {
		t.Fatal(err)
	}
	if err := os.Symlink(outside, filepath.Join(first.Path, "Res")); err != nil {
		t.Fatal(err)
	}
	second := addAs(t, s, "two", goodApp())
	a, _ := ino(t, filepath.Join(outside, "a.txt"))
	b, _ := ino(t, filepath.Join(second.Path, "Res", "a.txt"))
	if a == b {
		t.Fatal("a file reached through a link was linked into the registry")
	}
	if second.Shared != int64(len(plistXML)+len("binary")) {
		t.Fatalf("shared %d", second.Shared)
	}
}

// A re-add under the same name shares the unchanged files of the copy it replaces, which then goes with the staging folder.
func TestAReAddSharesWithTheCopyItReplaces(t *testing.T) {
	s := testStore(t)
	addAs(t, s, "demo", goodApp())
	again := addAs(t, s, "demo", append(goodApp()[:3], entry{name: "Res/a.txt", body: "b"}))
	if again.Shared != int64(len(plistXML)+len("binary")) {
		t.Fatalf("shared %d", again.Shared)
	}
	if _, links := ino(t, filepath.Join(again.Path, "Demo")); links != 1 {
		t.Fatalf("the replaced copy's names were left: %d links", links)
	}
}

// Sharing changes no recorded copy: both copies of one build added with a signature are still kept (untouched since) afterwards.
func TestSharedCopiesAreStillKept(t *testing.T) {
	s := testStore(t)
	for _, alias := range []string{"one", "two"} {
		st := mustStage(t, s, tarOf(t, goodApp()))
		if _, err := s.Install(st, &ports.AppPlan{Alias: ptr(alias), Owner: "alice", Sig: "tree:abc"}); err != nil {
			t.Fatal(err)
		}
		_ = st.Close()
	}
	a, links := ino(t, filepath.Join(s.State, "apps", "alice", "one.app", "Demo"))
	b, _ := ino(t, filepath.Join(s.State, "apps", "alice", "two.app", "Demo"))
	if a != b || links != 2 {
		t.Fatal("the copies share nothing")
	}
	for _, rel := range []string{"alice/one", "alice/two"} {
		if s.Kept(rel, "tree:abc") == nil {
			t.Fatalf("%s is not kept after sharing", rel)
		}
	}
}
