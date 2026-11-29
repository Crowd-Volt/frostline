package guest

import (
	"context"
	"errors"
	"fmt"
	"io"
	"math"
	"os"
	"sync"
	"syscall"
)

// logBlock is the most one ReadAt takes from the budget and the file between two context checks.
const logBlock = 1 << 20

// errNegativeOffset is ReadAt's answer to an offset before the start of the log.
var errNegativeOffset = errors.New("guest log: negative offset")

// Log is one guest log pinned for ranged reads (frostline logs: its last window, blocks read backwards, a window from a
// cursor). It holds the file it opened for its whole life: a log the guest renames, replaces or unlinks afterwards is
// still the one that was checked and pinned, and no path is resolved again. It reads no further than the size the
// file had when it was opened. It satisfies logs.File.
//
// Every byte ReadAt returns is paid from the Budget given to OpenLog, and ReadAt checks the context given to OpenLog
// between blocks, so a caller's loop of reads is bounded by that budget and that context however large the log. ReadAt
// is safe for concurrent use; the budget must not be spent elsewhere while a ReadAt runs.
type Log struct {
	ctx  context.Context //nolint:containedctx // the opening call's own context: io.ReaderAt has no place for one
	err  error           // Close's answer
	file *os.File
	b    *Budget
	id   Mark
	size int64
	mu   sync.Mutex // guards b
	once sync.Once
}

// OpenLog pins name in d for ranged reading, spending one Logs from b for a plain name whether or not it opens (a name
// that is not plain, or a done context, spends nothing). The checks are Follow's:
// a plain name, no link on the way or at the leaf, a regular file with one link, owned by d's owner, on d's mount. The
// file is opened through its pinned inode, never its name again, nonblocking (a FIFO or device is refused before any
// open that could wait). It records the size and identity the open descriptor reports, and later reads see no further
// than that size. A done context or a spent Logs allowance marks b short.
func (d *Directory) OpenLog(ctx context.Context, b *Budget, name string) (*Log, error) {
	if !validName(name) {
		return nil, ErrEscape
	}
	if err := ctx.Err(); err != nil {
		b.Cut()
		return nil, fmt.Errorf("open guest log: %w", err)
	}
	if !b.spend(&b.Logs) {
		return nil, ErrSpent
	}
	fd, err := openAtFile(d.file, name, oPath)
	if err != nil {
		return nil, fmt.Errorf("pin guest log: %w", err)
	}
	defer syscall.Close(fd) //nolint:errcheck // release inode handle
	st, err := statFD(fd)
	if err != nil {
		return nil, fmt.Errorf("inspect guest log: %w", err)
	}
	if leafErr := d.checkLeaf(&st); leafErr != nil {
		return nil, leafErr
	}
	readFD, err := reopenReadOnly(fd, syscall.Open)
	if err != nil {
		return nil, err
	}
	file := os.NewFile(uintptr(readFD), name)
	// The descriptor that will be read is checked again: the same inode, still within the policy. Its size is the bound.
	opened, err := statFD(readFD)
	if err != nil {
		_ = file.Close()
		return nil, fmt.Errorf("inspect opened guest log: %w", err)
	}
	if checkErr := checkOpened(d, &st, &opened); checkErr != nil {
		_ = file.Close()
		return nil, checkErr
	}
	return &Log{
		ctx: ctx, file: file, b: b,
		id:   Mark{Device: opened.device(), Inode: opened.Ino, Birth: opened.birth()},
		size: int64(opened.Size), //nolint:gosec // checkOpened refused a size past MaxInt64
	}, nil
}

// checkOpened is OpenLog's check of the descriptor it opened against the inode it pinned and checked.
func checkOpened(d *Directory, pinned, opened *statxRecord) error {
	switch {
	case opened.device() != pinned.device() || opened.Ino != pinned.Ino:
		return ErrChanged
	case opened.Size > math.MaxInt64:
		return ErrTooLarge
	}
	return d.checkLeaf(opened)
}

// Size is the log's size when it was opened. A log that grew since is not read past it.
func (l *Log) Size() int64 { return l.size }

// Identity is the pinned file's device, inode and birth time (Offset 0, no tail).
func (l *Log) Identity() Mark { return l.id }

// ReadAt reads len(p) bytes from off, as io.ReaderAt, never at or past Size (io.EOF there, and with the bytes read when
// the range runs past it). It reads in blocks of at most 1 MiB, checking OpenLog's context before each and taking the
// block from the budget's Bytes first: what the file did not give back is returned to the budget, so the budget pays
// exactly for the bytes returned. A done context or a spent budget stops it with the bytes read so far and an error
// (the context's, or ErrSpent), and marks the budget short. A log cut shorter since it was opened gives the bytes that
// are still there and io.EOF: n, compared with Size, tells a cut log from the end. A negative offset is refused.
func (l *Log) ReadAt(p []byte, off int64) (int, error) {
	if off < 0 {
		return 0, errNegativeOffset
	}
	if off >= l.size {
		return 0, io.EOF
	}
	want := len(p)
	if rest := l.size - off; int64(want) > rest {
		want = int(rest)
	}
	n := 0
	for n < want {
		if err := l.ctx.Err(); err != nil {
			l.cut()
			return n, fmt.Errorf("read guest log: %w", err)
		}
		take := l.reserve(min(want-n, logBlock))
		if take == 0 {
			return n, ErrSpent
		}
		got, err := l.file.ReadAt(p[n:n+take], off+int64(n))
		got = max(0, min(got, take))
		l.refund(take - got)
		n += got
		switch {
		case errors.Is(err, io.EOF):
			return n, io.EOF // cut since it was opened
		case err != nil:
			return n, fmt.Errorf("read guest log: %w", err)
		case got < take: // os.File.ReadAt does not stop short without an error; never loop on it if it did
			return n, io.ErrUnexpectedEOF
		}
	}
	if want < len(p) {
		return n, io.EOF
	}
	return n, nil
}

// reserve takes up to n bytes from the budget before they are read (concurrent readers cannot overspend it), and 0
// with the budget marked short when none is left.
func (l *Log) reserve(n int) int {
	l.mu.Lock()
	defer l.mu.Unlock()
	if l.b.Bytes <= 0 {
		l.b.Cut()
		return 0
	}
	take := int(min(int64(n), l.b.Bytes))
	l.b.Bytes -= int64(take)
	return take
}

// refund gives back bytes reserved but not read.
func (l *Log) refund(n int) {
	if n <= 0 {
		return
	}
	l.mu.Lock()
	l.b.Bytes += int64(n)
	l.mu.Unlock()
}

func (l *Log) cut() {
	l.mu.Lock()
	l.b.Cut()
	l.mu.Unlock()
}

// Close releases the pinned file. A second Close does nothing and returns the first one's answer.
func (l *Log) Close() error {
	l.once.Do(func() {
		if err := l.file.Close(); err != nil {
			l.err = fmt.Errorf("close guest log: %w", err)
		}
	})
	return l.err
}
