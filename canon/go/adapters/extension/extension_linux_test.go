package extension

import (
	"errors"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"testing"
)

func TestCallerPathExtensionRejectsSetID(t *testing.T) {
	bin := t.TempDir()
	kit := t.TempDir()
	const name = "frostline-test-extension"
	path := filepath.Join(bin, name)
	if err := os.WriteFile(path, []byte("#!/bin/sh\nexit 0\n"), 0o600); err != nil {
		t.Fatal(err)
	}
	chmodErr := os.Chmod(path, 0o700) // #nosec G302 -- executable fixture.
	if chmodErr != nil {
		t.Fatal(chmodErr)
	}
	if err := os.WriteFile(filepath.Join(bin, "test-extension.ext.json"), []byte(`{"public":true}`), 0o600); err != nil {
		t.Fatal(err)
	}
	resolved, file, _ := Resolve(kit, strings.TrimPrefix(name, "frostline-"), bin)
	if file == nil || resolved != path {
		t.Fatal("ordinary caller PATH extension was refused")
	}
	_ = file.Close()
	if err := os.Chmod(path, 0o700|os.ModeSetuid); err != nil {
		t.Fatal(err)
	}
	if _, file, _ := Resolve(kit, strings.TrimPrefix(name, "frostline-"), bin); file != nil {
		_ = file.Close()
		t.Fatal("set-ID extension was accepted")
	}
}

func TestExtensionRefusesFileCapabilities(t *testing.T) {
	read := func(path, attribute string, _ []byte) (int, error) {
		if path != "/proc/self/fd/8" || attribute != "security.capability" {
			t.Fatalf("unexpected capability lookup %q %q", path, attribute)
		}
		return 1, nil
	}
	if err := CheckMode("/proc/self/fd/8", 0o755, read); !errors.Is(err, errUnsafeExtension) {
		t.Fatalf("capability-bearing extension returned %v", err)
	}
}

func TestShippedExtensionRefusesWritableAncestors(t *testing.T) {
	if os.Geteuid() != 0 {
		t.Skip("requires root to create the root-owned fixture under /opt")
	}
	dir, err := os.MkdirTemp("/opt", "frostline-extension-test-") //nolint:usetesting // Requires a protected ancestor.
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = os.RemoveAll(dir) })
	path := filepath.Join(dir, "frostline-test")
	if err := os.WriteFile(path, []byte("fixture"), 0o600); err != nil {
		t.Fatal(err)
	}
	fileModeErr := os.Chmod(path, 0o700) // #nosec G302 -- executable fixture.
	if fileModeErr != nil {
		t.Fatal(fileModeErr)
	}
	file := openExtension(path, true, true)
	if file == nil {
		t.Fatal("protected shipped extension did not open")
	}
	_ = file.Close()
	dirModeErr := os.Chmod(dir, 0o777) // #nosec G302 -- deliberately untrusted fixture.
	if dirModeErr != nil {
		t.Fatal(dirModeErr)
	}
	if file := openExtension(path, true, true); file != nil {
		_ = file.Close()
		t.Fatal("shipped extension opened through a writable directory")
	}
}

func TestOwnerExtensionRequiresPublicManifest(t *testing.T) {
	bin := t.TempDir()
	kit := t.TempDir()
	for _, name := range []string{"test-owner"} {
		path := filepath.Join(bin, "frostline-"+name)
		if err := os.WriteFile(path, []byte("fixture"), 0o600); err != nil {
			t.Fatal(err)
		}
		modeErr := os.Chmod(path, 0o700) // #nosec G302 -- executable fixture.
		if modeErr != nil {
			t.Fatal(modeErr)
		}
	}
	for _, test := range []struct {
		name, manifest string
		allowed        bool
	}{
		{name: "test-owner"},
		{name: "test-owner", manifest: `{"public":false}`},
		{name: "test-owner", manifest: `{"public":true,"public":true}`},
		{name: "test-owner", manifest: `{"public":true,"description":null}`},
		{name: "test-owner", manifest: `{"public":true,"description":"owner extension"}`, allowed: true},
	} {
		if test.manifest != "" {
			if err := os.WriteFile(filepath.Join(bin, test.name+".ext.json"), []byte(test.manifest), 0o600); err != nil {
				t.Fatal(err)
			}
		}
		_, file, _ := Resolve(kit, test.name, bin)
		if file != nil {
			_ = file.Close()
		}
		if (file != nil) != test.allowed {
			t.Errorf("%s with %s resolved = %t", test.name, test.manifest, file != nil)
		}
	}
}

// Root's #1624 review: a kit extension runs only with a public manifest (ruling 37); one whose manifest is missing or says
// public:false is refused by both the dispatcher (Resolve), with the reason: never silently.
func TestKitExtensionNeedsAPublicManifest(t *testing.T) {
	trusted := trustedExtensionComponent
	trustedExtensionComponent = func(int) bool { return true } // the temporary kit stands in for a root-owned /opt
	t.Cleanup(func() { trustedExtensionComponent = trusted })
	for _, test := range []struct {
		name     string
		manifest string
		want     bool
	}{
		{"missing", "", false},
		{"private", `{"public":false}`, false},
		{"public", `{"public":true}`, true},
	} {
		t.Run(test.name, func(t *testing.T) {
			kit := t.TempDir()
			shipped := filepath.Join(kit, "libexec", "frostline")
			if err := os.MkdirAll(shipped, 0o750); err != nil {
				t.Fatal(err)
			}
			if err := os.WriteFile(filepath.Join(shipped, "frostline-demo"), []byte("#!/bin/sh\nexit 0\n"), 0o700); err != nil { //nolint:gosec // an executable fixture needs its execute bit
				t.Fatal(err)
			}
			if test.manifest != "" {
				if err := os.WriteFile(filepath.Join(shipped, "demo.ext.json"), []byte(test.manifest), 0o600); err != nil {
					t.Fatal(err)
				}
			}
			path, file, why := Resolve(kit, "demo", "")
			if (why == "") != test.want {
				t.Fatalf("why = %q; want a reason exactly when it is refused", why)
			}
			if file != nil {
				_ = file.Close()
			}
			if (file != nil) != test.want || (test.want && path != filepath.Join(shipped, "frostline-demo")) {
				t.Fatalf("resolveExtension = %q, %v; want found %v", path, file != nil, test.want)
			}
		})
	}
}

// extensionOnPath writes frostline-demo and its manifest with that mode into a new folder.
func extensionOnPath(t *testing.T, manifestMode os.FileMode) (bin string) {
	t.Helper()
	bin, err := filepath.EvalSymlinks(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(bin, "frostline-demo"), []byte("#!/bin/sh\nexit 0\n"), 0o700); err != nil { //nolint:gosec // an executable fixture needs its execute bit
		t.Fatal(err)
	}
	manifest := filepath.Join(bin, "demo.ext.json")
	if err := os.WriteFile(manifest, []byte(`{"public":true}`), 0o600); err != nil {
		t.Fatal(err)
	}
	if err := os.Chmod(manifest, manifestMode); err != nil {
		t.Fatal(err)
	}
	return bin
}

// From "/" every file is "inside the current folder": an extension on PATH still runs there. Inside a project folder that holds
// the PATH entry it is refused, and the refusal says so (REVIEW-go-arch-1203: both answered "no verb").
func TestAPathExtensionRunsFromRootAndIsRefusedFromAFolderThatHoldsIt(t *testing.T) {
	bin := extensionOnPath(t, 0o644)
	kit := t.TempDir()
	t.Chdir("/")
	path, file, why := Resolve(kit, "demo", bin)
	if file == nil || path != filepath.Join(bin, "frostline-demo") {
		t.Fatalf("from /: %q %q", path, why)
	}
	_ = file.Close()
	t.Chdir(filepath.Dir(bin))
	if _, file, why = Resolve(kit, "demo", bin); file != nil || !strings.Contains(why, "inside the current folder") {
		t.Fatalf("from the folder above: %v %q", file, why)
	}
}

// A manifest its group can write is refused, with the reason and the command that fixes it; nothing of that name stays silent.
func TestARefusedExtensionNamesWhatIsWrong(t *testing.T) {
	t.Chdir(t.TempDir())
	bin := extensionOnPath(t, 0o664)
	_, file, why := Resolve(t.TempDir(), "demo", bin)
	manifest := filepath.Join(bin, "demo.ext.json")
	if file != nil || !strings.Contains(why, "writable by its group") || !strings.Contains(why, "mode 0664") || !strings.Contains(why, "chmod 0644 "+manifest) {
		t.Fatalf("a group-writable manifest: %v %q", file, why)
	}
	if err := os.Remove(manifest); err != nil {
		t.Fatal(err)
	}
	if _, file, why = Resolve(t.TempDir(), "demo", bin); file != nil || !strings.Contains(why, "has no manifest") {
		t.Fatalf("no manifest: %v %q", file, why)
	}
	if _, file, why = Resolve(t.TempDir(), "absent", bin); file != nil || why != "" {
		t.Fatalf("no such extension: %v %q", file, why)
	}
}

// The extension the kit ships runs from the kit as it is packed: its manifest in the repository is accepted.
func TestTheShippedMatrixManifestIsAccepted(t *testing.T) {
	manifest, err := os.ReadFile(filepath.Join("..", "..", "..", "stack", "tools", "matrix.ext.json"))
	if err != nil {
		t.Skipf("an installed kit carries no Go source beside its tools: %v", err)
	}
	if !extensionManifestPublic(manifest) {
		t.Fatalf("the front refuses the shipped manifest %q", manifest)
	}
}

// TestShippedListsThePublicOnes is what `frostline --help` lists: public manifests with a protected program, in name order, with
// a printable description.
func TestShippedListsThePublicOnes(t *testing.T) {
	trusted := trustedExtensionComponent
	trustedExtensionComponent = func(int) bool { return true } // the temporary kit stands in for a root-owned /opt
	t.Cleanup(func() { trustedExtensionComponent = trusted })
	kit := t.TempDir()
	shipped := filepath.Join(kit, "libexec", "frostline")
	if err := os.MkdirAll(shipped, 0o750); err != nil {
		t.Fatal(err)
	}
	for name, manifest := range map[string]string{
		"zeta":    `{"public":true,"description":"last\u0007 one"}`,
		"alpha":   `{"public":true,"description":"the first"}`,
		"private": `{"public":false,"description":"hidden"}`,
		"noexec":  `{"public":true}`,
		"open":    `{"public":true,"description":"group writable"}`,
	} {
		if err := os.WriteFile(filepath.Join(shipped, name+".ext.json"), []byte(manifest), 0o600); err != nil {
			t.Fatal(err)
		}
		if name != "noexec" {
			if err := os.WriteFile(filepath.Join(shipped, "frostline-"+name), []byte("#!/bin/sh\nexit 0\n"), 0o700); err != nil { //nolint:gosec // an executable fixture needs its execute bit
				t.Fatal(err)
			}
		}
	}
	if err := os.Chmod(filepath.Join(shipped, "open.ext.json"), 0o666); err != nil { //nolint:gosec // the refused case
		t.Fatal(err)
	}
	got := Shipped(kit)
	want := []Listed{{"alpha", "the first"}, {"zeta", "last one"}}
	if !slices.Equal(got, want) {
		t.Fatalf("Shipped = %v; want %v", got, want)
	}
}
