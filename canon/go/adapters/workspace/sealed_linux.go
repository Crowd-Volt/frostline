package workspace

import (
	"errors"
	"fmt"
	"io"
	"os"

	"golang.org/x/sys/unix"
)

// ErrSealedSize refuses a source that does not hold the size it was announced with.
var ErrSealedSize = errors.New("sealed output is not the announced size")

// Sealed holds exactly size bytes of src in an anonymous memory file that nothing can change afterwards, ready to be read from
// its start: what the core hands a caller as a descriptor. It can never be executed. It has no name in any filesystem and the core is not dumpable, so only
// who is handed the descriptor reads it. Unlike a file staged in the private root it therefore needs no proof (CheckNamespaces,
// every device thread's mount table) that no device process sees that root: MEASURED 12-04, that proof took most of a screenshot,
// 85 ms with one idle device and about 900 ms with eight.
func Sealed(label string, src io.Reader, size int64) (file *os.File, err error) {
	fd, err := unix.MemfdCreate(label, unix.MFD_CLOEXEC|unix.MFD_ALLOW_SEALING|unix.MFD_NOEXEC_SEAL)
	if err != nil {
		return nil, fmt.Errorf("make sealed output: %w", err)
	}
	file = os.NewFile(uintptr(fd), label) //nolint:gosec // G115: a valid descriptor is non-negative
	defer func() {
		if err != nil {
			_ = file.Close()
			file = nil
		}
	}()
	written, err := io.Copy(file, io.LimitReader(src, size+1))
	if err != nil {
		return file, fmt.Errorf("fill sealed output: %w", err)
	}
	if written != size {
		return file, ErrSealedSize
	}
	if _, err = unix.FcntlInt(file.Fd(), unix.F_ADD_SEALS, unix.F_SEAL_SEAL|unix.F_SEAL_SHRINK|unix.F_SEAL_GROW|unix.F_SEAL_WRITE); err != nil {
		return file, fmt.Errorf("seal output: %w", err)
	}
	if _, err = file.Seek(0, io.SeekStart); err != nil {
		return file, fmt.Errorf("rewind sealed output: %w", err)
	}
	return file, nil
}
