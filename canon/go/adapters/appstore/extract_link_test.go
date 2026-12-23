//go:build linux

package appstore

import (
	"archive/tar"
	"os"
	"strings"
	"testing"

	"frostline/ports"
)

// A link of an app archive is a path inside the app. An absolute one, or one to nothing, is refused where the entry is read, in
// words that name the link and what it points at, and nothing of the archive is kept.
func TestAnAbsoluteOrEmptyLinkIsRefusedByItsName(t *testing.T) {
	for _, to := range []string{"/etc", "/", "//etc/passwd", ""} {
		s, victim := bobState(t)
		before := stateTree(t, s.State)
		archive := tarOf(t, append(goodApp(), entry{name: "esc", typeflag: tar.TypeSymlink, link: to}))
		_, err := s.Stage(t.Context(), ports.AppStage{Copy: copyOf(archive), Shown: "evil.tar"})
		if err == nil {
			t.Fatalf("a link to %q was staged", to)
		}
		if e := refusal(t, err); e.Class != "usage" || !strings.Contains(e.What, `esc is a link to "`+to+`", which is not a path inside the app`) {
			t.Errorf("a link to %q: %+v", to, e)
		}
		if after := stateTree(t, s.State); strings.Join(before, "\n") != strings.Join(after, "\n") || victimBytes(t, victim) != victimBody {
			t.Errorf("a link to %q changed the state:\nbefore %q\nafter  %q", to, before, after)
		}
	}
}

// Every other way a tree comes in (an app folder's stream, a test product) has this one check of a link's target.
func TestTheBundlesPathsRefuseALinkThatIsNotRelative(t *testing.T) {
	for target, ok := range map[string]bool{"/etc": false, "/": false, "": false, "a\x00b": false, `a\b`: false, "Res/a.txt": true, "../Demo": true} {
		if _, err := newBundlePaths(treeDepth).add("Frameworks/l", false, target, true); (err == nil) != ok {
			t.Errorf("a link to %q: %v, want accepted=%v", target, err, ok)
		}
	}
}

// The signature check reads what is there: an app folder that went away meanwhile has no finding, and stops nothing.
func TestTheSignatureCheckOfAFolderThatWentAwayFindsNothing(t *testing.T) {
	gone := t.TempDir()
	if err := os.Remove(gone); err != nil {
		t.Fatal(err)
	}
	if err := checkSignatures(gone); err != nil {
		t.Fatal(err)
	}
}
