package callerio_test

import (
	"os"
	"path/filepath"
	"syscall"
	"testing"

	"golang.org/x/sys/unix"

	"frostline/cli/callerio"
)

func TestWriteFileUsesCallerUmaskAndCapsSize(t *testing.T) {
	old := syscall.Umask(0o027)
	defer syscall.Umask(old)
	folder, err := filepath.EvalSymlinks(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	fd, err := os.CreateTemp(folder, "artifact")
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = fd.Close() }()
	path := filepath.Join(folder, "result")
	if writeErr := callerio.WriteFile(t.Context(), path, fd, 0, 0o100); writeErr != nil {
		t.Fatal(writeErr)
	}
	info, err := os.Stat(path)
	if err != nil {
		t.Fatal(err)
	}
	if info.Mode().Perm() != 0o750 {
		t.Fatalf("got mode %o, want 750", info.Mode().Perm())
	}
	// An anonymous file: one of 4 GiB in a test folder counts at its full size against pr_check's 2 GB scratch cap, sparse or not.
	memory, err := unix.MemfdCreate("oversize", unix.MFD_CLOEXEC)
	if err != nil {
		t.Fatal(err)
	}
	oversize := os.NewFile(uintptr(memory), "oversize") //nolint:gosec // a successful create returns a nonnegative descriptor
	defer func() { _ = oversize.Close() }()
	const tooBig = 4<<30 + 1
	if truncateErr := oversize.Truncate(tooBig); truncateErr != nil {
		t.Fatal(truncateErr)
	}
	if writeErr := callerio.WriteFile(t.Context(), path, oversize, tooBig, 0o777); writeErr == nil {
		t.Fatal("accepted an oversized artifact")
	}
}
