package callerio

import (
	"os"
	"path/filepath"
	"testing"
)

func lockedDirectory(t *testing.T) {
	t.Helper()
	if os.Geteuid() == 0 {
		t.Skip("root searches every directory")
	}
	locked := filepath.Join(t.TempDir(), "home")
	if err := os.Mkdir(locked, 0o700); err != nil {
		t.Fatal(err)
	}
	t.Chdir(locked)
	if err := os.Chmod(locked, 0); err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = os.Chmod(locked, 0o700) }) //nolint:gosec // restore for RemoveAll
	if _, err := os.Stat("."); err == nil {
		t.Skip("this system searches an unsearchable working directory")
	}
}

func TestASearchableWorkingDirectoryStaysWhereItIs(t *testing.T) {
	dir := t.TempDir()
	t.Chdir(dir)
	want, err := os.Getwd()
	if err != nil {
		t.Fatal(err)
	}
	if got := SettleWorkingDirectory(); got != want {
		t.Fatalf("settled to %q, want %q", got, want)
	}
}

// canary 11-30: the service user's working directory was a member's home, in the two ways a process meets one.
func TestAnUnsearchableWorkingDirectoryIsLeftForRoot(t *testing.T) {
	for name, pwd := range map[string]bool{"pwd-named": true, "pwd-unset": false} {
		t.Run(name, func(t *testing.T) {
			lockedDirectory(t)
			if !pwd {
				t.Setenv("PWD", "")
			}
			if got := SettleWorkingDirectory(); got != "/" {
				t.Fatalf("settled to %q", got)
			}
			if wd, err := os.Getwd(); err != nil || wd != "/" {
				t.Fatalf("working directory %q, %v", wd, err)
			}
			if _, err := filepath.Abs("settings"); err != nil {
				t.Fatal(err)
			}
		})
	}
}
