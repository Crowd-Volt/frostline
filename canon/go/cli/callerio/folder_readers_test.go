package callerio_test

import (
	"encoding/json"
	"errors"
	"os"
	"path/filepath"
	"sort"
	"strings"
	"syscall"
	"testing"

	"frostline/api/wire"
	"frostline/cli/callerio"
	"frostline/schema"
)

// Agent eval 12-01 (task 36): `d.motion.stop()` then `d.motion.analyze()` answered "no motion export in out/..." for a folder that held
// the export. A Code Mode run's umask is 077, so `motion stop` leaves every file owner-only, and a call over a context (strict tree
// rules, a bundle) left owner-only files out. A motion reader gets the files it opens, whoever may read them, and no others.

// anExport writes a motion export the way a Code Mode run's `motion stop` does: with umask 077, so every file is mode 0600.
func anExport(t *testing.T, nested bool) string {
	t.Helper()
	old := syscall.Umask(0o077)
	defer syscall.Umask(old)
	dir := t.TempDir()
	base := dir
	if nested {
		base = filepath.Join(dir, "motion")
		if err := os.Mkdir(base, 0o700); err != nil {
			t.Fatal(err)
		}
	}
	for name, body := range map[string]string{"motion.jsonl": `{"t":1}` + "\n", "tree-start.json": "{}", "tree-stop.json": "{}", "motion-window.json": `{"window_s":4}`} {
		if err := os.WriteFile(filepath.Join(base, name), []byte(body), 0o600); err != nil {
			t.Fatal(err)
		}
	}
	for _, name := range []string{"summary.json", "notes.txt", "frames.raw"} { // what no motion reader opens
		if err := os.WriteFile(filepath.Join(dir, name), []byte("x"), 0o600); err != nil {
			t.Fatal(err)
		}
	}
	return dir
}

func motionArgs(t *testing.T, action, dir string) schema.RawArgs {
	t.Helper()
	return schema.RawArgs{"action": quote(t, action), "dir": quote(t, dir), "element": quote(t, "Box")}
}

func prepared(t *testing.T, verb string, args schema.RawArgs, home string, remote bool) *callerio.Transfer {
	t.Helper()
	cat, err := schema.Commands()
	if err != nil {
		t.Fatal(err)
	}
	var transfer *callerio.Transfer
	switch {
	case remote:
		transfer, err = callerio.PrepareRemote(t.Context(), cat.Parser(verb), args, home)
	default:
		transfer, err = callerio.Prepare(t.Context(), cat.Parser(verb), args, home, true)
	}
	if err != nil {
		t.Fatalf("%s: %v", verb, err)
	}
	t.Cleanup(transfer.Close)
	return transfer
}

func bundleNames(t *testing.T, transfer *callerio.Transfer) []string {
	t.Helper()
	if len(transfer.Bundles) != 1 || transfer.Bundles[0] == nil {
		t.Fatalf("want one bundle, got %v", transfer.Bundles)
	}
	return bundleNamesOf(t, transfer.Bundles[0])
}

func bundleNamesOf(t *testing.T, bundle *callerio.Bundle) []string {
	t.Helper()
	var manifest struct {
		Entries []struct {
			Mode *int64 `json:"mode"`
			Path string `json:"path"`
		} `json:"entries"`
	}
	if err := json.Unmarshal(bundle.Manifest, &manifest); err != nil {
		t.Fatal(err)
	}
	var names []string
	for _, entry := range manifest.Entries {
		names = append(names, entry.Path)
	}
	sort.Strings(names)
	return names
}

func TestAnOwnerOnlyMotionExportIsSentToItsReaders(t *testing.T) {
	want := []string{"motion-window.json", "motion.jsonl", "tree-start.json", "tree-stop.json"}
	for _, action := range []string{"analyze", "timeline", "stutter", "list"} {
		dir := anExport(t, false)
		// a call to the front's own core (the snapshot), with the tree rules of a call that leaves the machine
		local := prepared(t, "motion", motionArgs(t, action, dir), t.TempDir(), false)
		if len(local.Files) != 1 || local.Specs[0].Kind != wire.FDInDir {
			t.Fatalf("%s: want one folder descriptor, got %v", action, local.Specs)
		}
		var got []string
		for name := range tarNames(t, local.Files[0]) {
			if !strings.HasSuffix(name, "/") {
				got = append(got, name)
			}
		}
		sort.Strings(got)
		if strings.Join(got, ",") != strings.Join(want, ",") {
			t.Errorf("%s: the folder sent %v, want %v", action, got, want)
		}
		// a call over a context (the bundle)
		remote := prepared(t, "motion", motionArgs(t, action, dir), t.TempDir(), true)
		if got := bundleNames(t, remote); strings.Join(got, ",") != strings.Join(want, ",") {
			t.Errorf("%s over a context: the bundle holds %v, want %v", action, got, want)
		}
	}
}

func TestARecordingsMotionFolderIsSentByTheReadersNames(t *testing.T) {
	dir := anExport(t, true)
	got := bundleNames(t, prepared(t, "motion", motionArgs(t, "list", dir), t.TempDir(), true))
	want := "motion,motion/motion-window.json,motion/motion.jsonl,motion/tree-start.json,motion/tree-stop.json"
	if strings.Join(got, ",") != want {
		t.Errorf("the bundle holds %v, want %s", got, want)
	}
}

func TestAMotionFolderWithNoExportIsRefusedInTheReadersWords(t *testing.T) {
	dir := t.TempDir()
	if err := os.WriteFile(filepath.Join(dir, "notes.txt"), []byte("x"), 0o600); err != nil {
		t.Fatal(err)
	}
	cat, err := schema.Commands()
	if err != nil {
		t.Fatal(err)
	}
	_, err = callerio.PrepareRemote(t.Context(), cat.Parser("motion"), motionArgs(t, "analyze", dir), t.TempDir())
	var refusal *callerio.InputRefusal
	if !errors.As(err, &refusal) || refusal.Message != "no motion export in "+dir+" (frostline motion start, then stop DIR)" {
		t.Fatalf("got %v", err)
	}
}

func TestOnlyTheNamedFilesAreSentWhateverTheFolderHolds(t *testing.T) {
	dir := anExport(t, false)
	elsewhere := filepath.Join(t.TempDir(), "motion.jsonl")
	if err := os.WriteFile(elsewhere, []byte("secret\n"), 0o600); err != nil {
		t.Fatal(err)
	}
	for name, make := range map[string]func() error{
		"link.jsonl":              func() error { return os.Symlink(elsewhere, filepath.Join(dir, "link.jsonl")) },
		"motion":                  func() error { return os.Symlink(filepath.Dir(elsewhere), filepath.Join(dir, "motion")) },
		"sub/motion.jsonl":        func() error { return os.MkdirAll(filepath.Join(dir, "sub"), 0o700) },
		"motion/motion/x":         func() error { return nil },
		"frostline-motion.2.json": func() error { return os.WriteFile(filepath.Join(dir, "frostline-motion.2.json"), []byte("x"), 0o600) },
	} {
		if err := make(); err != nil {
			t.Fatalf("%s: %v", name, err)
		}
	}
	if err := os.WriteFile(filepath.Join(dir, "sub", "motion.jsonl"), []byte("x"), 0o600); err != nil {
		t.Fatal(err)
	}
	want := "motion-window.json,motion.jsonl,tree-start.json,tree-stop.json"
	got := bundleNames(t, prepared(t, "motion", motionArgs(t, "list", dir), t.TempDir(), true))
	if strings.Join(got, ",") != want {
		t.Errorf("the bundle holds %v, want %s", got, want)
	}
}

// The rule is the motion reader's alone: audio --mux takes a folder under the general tree rules, owner-only files stay out.
func TestAnotherVerbStillLeavesOwnerOnlyFilesOut(t *testing.T) {
	dir := t.TempDir()
	if err := os.WriteFile(filepath.Join(dir, "session.json"), []byte("x"), 0o600); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(dir, "shown.txt"), []byte("x"), 0o644); err != nil { //nolint:gosec // G306: a file anyone may read, as the rule is about owner-only ones
		t.Fatal(err)
	}
	got := bundleNames(t, prepared(t, "audio", schema.RawArgs{"mux": quote(t, dir)}, t.TempDir(), true))
	if strings.Join(got, ",") != "shown.txt" {
		t.Errorf("audio --mux sent %v", got)
	}
}
