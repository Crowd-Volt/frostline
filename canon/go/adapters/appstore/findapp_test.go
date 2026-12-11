//go:build linux

package appstore

import (
	"archive/zip"
	"bytes"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"frostline/ports"
)

// #2651: findApp looked for an enclosing ".app" in the whole path of each folder, the state folder above the staging area
// included, so a state (or home) whose path held ".app" refused every archive add with "No .app inside".

func demoIPA(t *testing.T) []byte {
	t.Helper()
	var b bytes.Buffer
	zw := zip.NewWriter(&b)
	zipFile(t, zw, "Payload/Demo.app/Info.plist", plistXML)
	zipFile(t, zw, "Payload/Demo.app/Demo", "binary")
	if err := zw.Close(); err != nil {
		t.Fatal(err)
	}
	return b.Bytes()
}

func TestAnArchiveAddWorksWhenTheStatePathHoldsDotApp(t *testing.T) {
	for _, parent := range []string{"home.app", "x.apps", "My.app.d"} {
		t.Run(strings.ReplaceAll(parent, ".", "_"), func(t *testing.T) {
			s := testStore(t)
			s.State = filepath.Join(t.TempDir(), parent, "state")
			if err := os.MkdirAll(s.State, 0o755); err != nil { //nolint:gosec // a fixture
				t.Fatal(err)
			}
			st, err := s.Stage(t.Context(), ports.AppStage{Copy: copyOf(fileOf(t, demoIPA(t))), Shown: "Demo.ipa"})
			if err != nil {
				t.Fatalf("a state under %q: %v", parent, err)
			}
			defer func() { _ = st.Close() }()
			if _, err := s.Install(st, &ports.AppPlan{}); err != nil {
				t.Fatal(err)
			}
		})
	}
}

// Inside the archive the rule is unchanged: an .app inside a folder whose name holds ".app" is not a top app, so an
// archive whose only Info.plist is in such a nested app still has no app.
func TestFindAppStillSkipsAnAppInsideAnotherApp(t *testing.T) {
	work := filepath.Join(t.TempDir(), "state.app", "tmp", "add-1")
	for _, dir := range []string{filepath.Join(work, "Outer.app", "Inner.app"), filepath.Join(work, "Two.app", "Watch", "W.app")} {
		if err := os.MkdirAll(dir, 0o755); err != nil { //nolint:gosec // a fixture
			t.Fatal(err)
		}
		if err := os.WriteFile(filepath.Join(dir, "Info.plist"), []byte(plistXML), 0o644); err != nil { //nolint:gosec // a fixture
			t.Fatal(err)
		}
	}
	if _, err := findApp(work, "Nested.zip"); err == nil || !strings.Contains(err.Error(), "No .app inside") {
		t.Fatalf("only nested apps hold an Info.plist: %v", err)
	}
	if err := os.WriteFile(filepath.Join(work, "Two.app", "Info.plist"), []byte(plistXML), 0o644); err != nil { //nolint:gosec // a fixture
		t.Fatal(err)
	}
	got, err := findApp(work, "Nested.zip")
	if err != nil || got != filepath.Join(work, "Two.app") {
		t.Fatalf("the one top app: %q %v", got, err)
	}
}
