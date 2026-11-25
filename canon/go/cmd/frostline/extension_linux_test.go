package main

import (
	"errors"
	"os"
	"path/filepath"
	"slices"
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
	resolved, file := resolveExtension(kit, name, bin)
	if file == nil || resolved != path {
		t.Fatal("ordinary caller PATH extension was refused")
	}
	_ = file.Close()
	if err := os.Chmod(path, 0o700|os.ModeSetuid); err != nil {
		t.Fatal(err)
	}
	if _, file := resolveExtension(kit, name, bin); file != nil {
		_ = file.Close()
		t.Fatal("set-ID extension was accepted")
	}
}

func TestExtensionUsesInstalledWrapperInsteadOfCallerPath(t *testing.T) {
	const callerPath = "/tmp/competing:/usr/bin"
	t.Setenv("PATH", callerPath)
	t.Setenv("FROSTLINE_WRAPPER", "/tmp/competing/frostline")
	t.Setenv("FROSTLINE_BIN", "/tmp/competing/frostline")
	for _, wrapper := range []string{"/usr/local/bin/frostline", "/usr/local/sbin/frostline"} {
		env := extensionEnv(wrapper, "", false)
		if !slices.Contains(env, "PATH="+callerPath) || !slices.Contains(env, "FROSTLINE_BIN="+wrapper) ||
			slices.Contains(env, "FROSTLINE_WRAPPER=/tmp/competing/frostline") || slices.Contains(env, "FROSTLINE_BIN=/tmp/competing/frostline") {
			t.Errorf("incorrect extension environment for %q", wrapper)
		}
	}
}

func TestExtensionRefusesFileCapabilities(t *testing.T) {
	read := func(path, attribute string, _ []byte) (int, error) {
		if path != "/proc/self/fd/8" || attribute != "security.capability" {
			t.Fatalf("unexpected capability lookup %q %q", path, attribute)
		}
		return 1, nil
	}
	if err := checkExtensionMode("/proc/self/fd/8", 0o755, read); !errors.Is(err, errUnsafeExtension) {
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
	for _, name := range []string{"test-owner", "push", "context"} {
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
		{name: "push", manifest: `{"public":true}`},
		{name: "context", manifest: `{"public":true}`},
		{name: "test-owner", manifest: `{"public":true,"description":"owner extension"}`, allowed: true},
	} {
		if test.manifest != "" {
			if err := os.WriteFile(filepath.Join(bin, test.name+".ext.json"), []byte(test.manifest), 0o600); err != nil {
				t.Fatal(err)
			}
		}
		_, file := resolveExtension(kit, "frostline-"+test.name, bin)
		if file != nil {
			_ = file.Close()
		}
		if (file != nil) != test.allowed {
			t.Errorf("%s with %s resolved = %t", test.name, test.manifest, file != nil)
		}
	}
}

func TestExtensionCallerRejectsRootElevatedAndRestrictedOrigins(t *testing.T) {
	plain := func(string) (string, bool) { return "", false }
	mcp := func(key string) (string, bool) { return "", key == "FROSTLINE_MCP_CHILD" }
	if extensionCallerAllowed(0, 0, plain) || extensionCallerAllowed(1000, 0, plain) ||
		extensionCallerAllowed(1000, 1000, mcp) || !extensionCallerAllowed(1000, 1000, plain) {
		t.Fatal("extension caller privilege or origin was misclassified")
	}
}

func TestAMemberExtensionGetsTheMemberContract(t *testing.T) {
	if extensionSearchPath(true, "/home/m/bin:/usr/bin") != "" || extensionSearchPath(false, "/home/m/bin") != "/home/m/bin" {
		t.Fatal("a member must get shipped extensions only")
	}
	env := memberEnvironment([]string{"HOME=/home/m", "PATH=/home/m/bin", "LD_PRELOAD=/x.so", "PYTHONPATH=/x", "ENV=/x",
		"BASH_ENV=/x", "FROSTLINE_BIN=/home/m/frostline", "FROSTLINE_DEVICE=d2", "LANG=C.UTF-8"})
	want := []string{"HOME=/home/m", "FROSTLINE_DEVICE=d2", "LANG=C.UTF-8", "PATH=/usr/bin:/bin", "FROSTLINE_BIN=" + memberWrapper}
	if !slices.Equal(env, want) {
		t.Fatalf("member environment %q, want %q", env, want)
	}
}

// Root's #1624 review: a kit extension runs only with a public manifest (ruling 37); one whose manifest is missing or says
// public:false is refused by both the dispatcher (resolveExtension) and the gated-origin check (shippedExtension).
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
			if got := shippedExtension(kit, "demo"); got != test.want {
				t.Fatalf("shippedExtension = %v, want %v", got, test.want)
			}
			path, file := resolveExtension(kit, "frostline-demo", "")
			if file != nil {
				_ = file.Close()
			}
			if (file != nil) != test.want || (test.want && path != filepath.Join(shipped, "frostline-demo")) {
				t.Fatalf("resolveExtension = %q, %v; want found %v", path, file != nil, test.want)
			}
		})
	}
}

