package wire

import (
	"bytes"
	"errors"
	"os"
	"path/filepath"
	"testing"
)

// The descriptor checks build and behave on every front target (Linux and Darwin).
func TestCheckFDAndQuarantineArePortable(t *testing.T) {
	path := filepath.Join(t.TempDir(), "in")
	if err := os.WriteFile(path, []byte("abc"), 0o600); err != nil {
		t.Fatal(err)
	}
	f, err := os.Open(path) //nolint:gosec // a test fixture
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = f.Close() })
	if cerr := CheckFD(FDInFile, f); cerr != nil {
		t.Fatal(cerr)
	}
	var dst bytes.Buffer
	if n, qerr := Quarantine(&dst, f, 3); qerr != nil || n != 3 || dst.String() != "abc" {
		t.Fatal(n, qerr)
	}
	d, err := os.Open(filepath.Dir(path)) //nolint:gosec // a test fixture
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = d.Close() })
	if err := CheckFD(FDInDir, d); !errors.Is(err, ErrProtocol) {
		t.Fatal("a directory passed")
	}
}
