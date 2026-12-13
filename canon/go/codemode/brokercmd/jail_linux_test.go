//go:build linux

package brokercmd

import (
	"bytes"
	"context"
	"errors"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"testing"
)

const jailChild = "FROSTLINE_TEST_BROKER_JAIL"

// The test binary is the front here: with jailChild set it answers its own arguments as the front does (Run), so a jail
// that ran what it was given would print from this process.
func TestMain(m *testing.M) {
	if kit := os.Getenv(jailChild); kit != "" {
		code, _ := Run(context.Background(), os.Args[1:], strings.NewReader(""), os.Stdout, os.Stderr, kit)
		os.Exit(code)
	}
	os.Exit(m.Run())
}

// `_tsc-jail` is reachable by anyone who may run the front, a forced-command key whose gate admits `frostline ARGS`
// included: naming the root folder and a shell must not run the shell.
func TestJailRunsNoProgramItIsNamed(t *testing.T) {
	kit := t.TempDir()
	child := exec.CommandContext(t.Context(), os.Args[0], JailCommand, "/", "/", "/bin/sh", "-c", "echo escaped") // #nosec G204 -- the test binary
	var out, errs bytes.Buffer
	child.Stdout, child.Stderr = &out, &errs
	child.Env = append(os.Environ(), jailChild+"="+kit)
	err := child.Run()
	var exit *exec.ExitError
	if strings.Contains(out.String(), "escaped") || !errors.As(err, &exit) || exit.ExitCode() != 125 ||
		!strings.Contains(errs.String(), errJailArguments.Error()) {
		t.Fatalf("the jail ran what it was named: err %v, out %q, errs %q", err, out.String(), errs.String())
	}
}

// Only the shape the type check starts passes: the kit's compiler folder, a check folder directly in the runtime folder, and
// the compiler on descriptor 3.
func TestJailArgumentsAreTheChecksOwn(t *testing.T) {
	kit, runtime := "/opt/kit", "/run/user/1000"
	check := filepath.Join(runtime, "frostline-tc-123")
	if err := jailArguments([]string{CompilerFolder(kit), check, "/proc/self/fd/3", "-p", "."}, kit, runtime); err != nil {
		t.Fatalf("the check's own jail was refused: %v", err)
	}
	for name, args := range map[string][]string{
		"short":          {CompilerFolder(kit), check},
		"compiler":       {"/", check, "/proc/self/fd/3"},
		"other kit":      {CompilerFolder("/tmp/kit"), check, "/proc/self/fd/3"},
		"program":        {CompilerFolder(kit), check, "/bin/sh"},
		"check folder":   {CompilerFolder(kit), "/home/me/.ssh", "/proc/self/fd/3"},
		"check name":     {CompilerFolder(kit), filepath.Join(runtime, "frostline"), "/proc/self/fd/3"},
		"check deeper":   {CompilerFolder(kit), filepath.Join(check, "frostline-tc-x"), "/proc/self/fd/3"},
		"check climbing": {CompilerFolder(kit), filepath.Join(runtime, "frostline-tc-1", ".."), "/proc/self/fd/3"},
	} {
		if err := jailArguments(args, kit, runtime); !errors.Is(err, errJailArguments) {
			t.Errorf("%s: %q admitted", name, args)
		}
	}
}
