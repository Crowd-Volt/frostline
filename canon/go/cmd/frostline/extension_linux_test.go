package main

import (
	"bytes"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"testing"
)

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

// The commands of an extension and of `frostline rn` hold the key of a private device that their caller gave, and no word when none was given.
func TestAnExtensionHasTheKeyItsCallerGave(t *testing.T) {
	for file, want := range map[string][]string{"/the/key": {"FROSTLINE_DEVICE_KEY=/the/key"}, "": {}} {
		t.Setenv("FROSTLINE_DEVICE_KEY", file)
		got := slices.DeleteFunc(extensionEnv("/usr/local/bin/frostline", "", false), func(entry string) bool { return !strings.HasPrefix(entry, "FROSTLINE_DEVICE_KEY") })
		if !slices.Equal(got, want) {
			t.Errorf("given %q, the extension has %q", file, got)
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

// A gated origin is told why an extension it names does not run; a name reserved for a verb is never an extension's.
func TestAGatedCallIsToldWhyAndAReservedNameNeverRuns(t *testing.T) {
	t.Chdir(t.TempDir())
	bin, err := filepath.EvalSymlinks(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	for _, name := range []string{"demo", "push"} {
		if err := os.WriteFile(filepath.Join(bin, "frostline-"+name), []byte("#!/bin/sh\nexit 0\n"), 0o700); err != nil { //nolint:gosec // an executable fixture needs its execute bit
			t.Fatal(err)
		}
		if err := os.WriteFile(filepath.Join(bin, name+".ext.json"), []byte(`{"public":true}`), 0o600); err != nil {
			t.Fatal(err)
		}
	}
	t.Setenv("PATH", bin)
	var stdout, stderr bytes.Buffer
	app := frontend{stdout: &stdout, stderr: &stderr, getenv: func(string) string { return "" },
		lookupEnv: func(key string) (string, bool) { return "", key == "FROSTLINE_RUN_ID" },
		legacy:    func(string, []string) int { t.Error("a Code Mode extension call reached Python"); return 125 }}
	if code := app.run(t.Context(), []string{"demo"}); code != 2 || !strings.Contains(stderr.String(), "direct shell") ||
		!strings.Contains(stderr.String(), "FROSTLINE_RUN_ID") {
		t.Fatalf("from Code Mode: exit %d, stdout %q, stderr %q", code, stdout.String(), stderr.String())
	}
	if code, handled := runExtension(&extensionCall{argv: []string{"push"}, lookup: os.LookupEnv}); handled {
		t.Fatalf("a reserved name ran: %d", code)
	}
}
