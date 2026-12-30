package hostfacts

import (
	"os"
	"path/filepath"
	"strings"
	"testing"
)

// The administrator's file opens the count when it holds its word and nobody else could have written it. Any other file is named.
func TestTheDevicesFileOpensTheCount(t *testing.T) {
	proc, dir := t.TempDir(), t.TempDir()
	if err := os.Chmod(dir, 0o755); err != nil { //nolint:gosec // as the installer makes it
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(proc, "meminfo"), []byte("MemTotal:       65536000 kB\nMemAvailable:   1 kB\n"), 0o600); err != nil {
		t.Fatal(err)
	}
	file := filepath.Join(dir, "devices")
	l := &Lifecycle{Roots: ProcRoots{Proc: proc}, DevicesFile: file}
	if m := l.MostDevices(); m.N != 94 || m.Opened || m.Ignored != "" {
		t.Fatalf("no file, 64,000 MiB: %+v", m)
	}
	for _, c := range []struct {
		text, ignored string
		mode          os.FileMode
		opened        bool
	}{
		{"memory\n", "", 0o644, true},
		{"200\n", `another word than "memory"`, 0o644, false},
		{"memory\n", "writable by group or others", 0o666, false},
	} {
		if err := os.WriteFile(file, []byte(c.text), 0o600); err != nil {
			t.Fatal(err)
		}
		if err := os.Chmod(file, c.mode); err != nil { //nolint:gosec // the modes under test
			t.Fatal(err)
		}
		m := l.MostDevices()
		if m.Opened != c.opened || !strings.Contains(m.Ignored, c.ignored) || (c.ignored == "") != (m.Ignored == "") || m.Opened != (m.N == 248) {
			t.Errorf("%q, mode %o: %+v", c.text, c.mode, m)
		}
	}
}
