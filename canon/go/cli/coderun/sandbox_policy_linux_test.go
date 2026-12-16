//go:build linux

package coderun

import (
	"os"
	"path/filepath"
	"strings"
	"testing"

	"frostline/codemode/runjson"
)

// The doctor's self-check starts no worker when root's switch says Code Mode is off, or when it runs as root:
// the kit here has no worker, so a check that started one would fail instead.
func TestTheSandboxCheckHonoursRootsSwitchAndRefusesRoot(t *testing.T) {
	off := filepath.Join(t.TempDir(), "run")
	if err := os.WriteFile(off, []byte("off\n"), 0o600); err != nil {
		t.Fatal(err)
	}
	row := sandboxCheck(t.Context(), t.TempDir(), "/nonexistent", off, os.Geteuid())
	if row["status"] != "ok" || !strings.HasPrefix(runjson.Text(row["saw"]), "skipped: Code Mode is off (") {
		t.Fatalf("a check with Code Mode off: %v", row)
	}
	row = sandboxCheck(t.Context(), t.TempDir(), "/nonexistent", filepath.Join(t.TempDir(), "absent"), 0)
	if row["status"] != "warn" || !strings.HasPrefix(runjson.Text(row["saw"]), "not checked as root") {
		t.Fatalf("a check as root: %v", row)
	}
}
