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
