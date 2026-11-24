package wire

import (
	"errors"
	"io"
	"os"
	"syscall"
)

const oPath = 0x200000 // O_PATH on linux/arm64 and linux/amd64

// CheckFD verifies that a received descriptor may be read as an input of its declared kind: opened read-only (never
// O_PATH, never writable, so the core cannot write through a caller's descriptor) and a regular file for every kind (an
// in-dir is a regular tar file). A pipe, socket, device or directory is refused: reading one could wait forever or
// never end. The type check does not freeze the contents: read the input only through Quarantine.
func CheckFD(kind FDKind, f *os.File) error {
	fl, err := fcntlGetfl(f)
	if err != nil {
		return refuse("descriptor status unavailable")
	}
	if fl&oPath != 0 || fl&syscall.O_ACCMODE != syscall.O_RDONLY {
		return refuse("descriptor must be opened read-only")
	}
	var st syscall.Stat_t
	if err := syscall.Fstat(int(f.Fd()), &st); err != nil {
		return refuse("descriptor stat unavailable")
	}
	switch kind {
	case FDInFile, FDEnvFile, FDInDir:
	default:
		return refuse("unknown descriptor kind")
	}
	if st.Mode&syscall.S_IFMT != syscall.S_IFREG {
		return refuse("descriptor for " + string(kind) + " is not a regular file")
	}
	return nil
}

// Quarantine copies a checked input once into dst, a private file of the service's: at most limit bytes, read at offsets
// (the caller's file position is untouched), and refused when the file's size or modification time changed during the
// copy. Validate and use only the copy; never re-read or map the caller's descriptor.
func Quarantine(dst io.Writer, src *os.File, limit int64) (int64, error) {
	var before, after syscall.Stat_t
	if err := syscall.Fstat(int(src.Fd()), &before); err != nil {
		return 0, refuse("descriptor stat unavailable")
	}
	if before.Mode&syscall.S_IFMT != syscall.S_IFREG {
		return 0, refuse("input is not a regular file")
	}
	if before.Size > limit {
		return 0, refuse("input exceeds its size limit")
	}
	n, err := io.Copy(dst, io.NewSectionReader(src, 0, before.Size+1))
	if err != nil {
		return n, errors.Join(refuse("input copy failed"), err)
	}
	if err := syscall.Fstat(int(src.Fd()), &after); err != nil {
		return n, refuse("descriptor stat unavailable")
	}
	if n != before.Size || after.Size != before.Size || after.Mtim != before.Mtim {
		return n, refuse("input changed while it was copied")
	}
	return n, nil
}

func fcntlGetfl(f *os.File) (int, error) {
	r, _, e := syscall.Syscall(syscall.SYS_FCNTL, f.Fd(), syscall.F_GETFL, 0)
	if e != 0 {
		return 0, e
	}
	return int(r), nil
}
