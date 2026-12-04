package workspace

import (
	"errors"
	"io"
	"strings"
	"testing"

	"golang.org/x/sys/unix"
)

func TestSealedIsReadOnlyAndNeverExecutable(t *testing.T) {
	t.Parallel()
	file, err := Sealed("test", strings.NewReader("four"), 4)
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = file.Close() }()
	info, err := file.Stat()
	if err != nil || info.Mode().Perm()&0o111 != 0 {
		t.Fatalf("mode %v, error %v", info, err)
	}
	seals, err := unix.FcntlInt(file.Fd(), unix.F_GET_SEALS, 0)
	if want := unix.F_SEAL_SEAL | unix.F_SEAL_SHRINK | unix.F_SEAL_GROW | unix.F_SEAL_WRITE | unix.F_SEAL_EXEC; err != nil || seals&want != want {
		t.Fatalf("seals %#x, error %v", seals, err)
	}
	if body, err := io.ReadAll(file); err != nil || string(body) != "four" {
		t.Fatalf("read %q, error %v", body, err)
	}
}

func TestSealedRefusesASourceOfAnotherSize(t *testing.T) {
	t.Parallel()
	for _, size := range []int64{3, 5} {
		file, err := Sealed("test", strings.NewReader("four"), size)
		if file != nil || !errors.Is(err, ErrSealedSize) {
			t.Fatalf("size %d: file %v, error %v", size, file, err)
		}
	}
}
