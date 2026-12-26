package sqlite

import (
	"context"
	"io"
	"os"
	"syscall"
)

// readThroughMax is the largest store that is read through before it is opened: 2 to 3 s of an ordinary cloud disk.
const readThroughMax = 256 << 20

// readThrough reads the file at path once from front to back, so that it is in memory when the store is opened. A start reads the
// document of every device that is kept, and they lie all over the file: on a disk nothing has read since the machine started, each few
// of them are a read of their own (MEASURED on a cloud disk, 106 MB, 1,466 documents, twice each way: 2.9 and 3.0 s; front to back
// first, 1.1 s with everything). Only the time of the start depends on it, so what it cannot read is left to the open to say.
//
// Open calls it before anything else (Options.ReadThrough), and this process must not have the store open yet: closing any descriptor
// of a file drops all the locks the process holds on it (fcntl), SQLite's too.
func readThrough(ctx context.Context, path string) {
	file, err := os.OpenFile(path, os.O_RDONLY|syscall.O_NOFOLLOW|syscall.O_NONBLOCK, 0) //nolint:gosec // the store the caller opens next
	if err != nil {
		return
	}
	defer func() { _ = file.Close() }()
	if info, err := file.Stat(); err != nil || !info.Mode().IsRegular() || info.Size() > readThroughMax {
		return
	}
	buf, rest := make([]byte, 1<<20), io.LimitReader(file, readThroughMax) // a file that grows meanwhile ends as well
	for ctx.Err() == nil {
		if _, err := rest.Read(buf); err != nil { // the end of the file (io.EOF), or a disk that fails the open as well
			return
		}
	}
}
