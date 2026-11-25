// Package guest snapshots files from guest-writable directories into host memory.
package guest

import (
	"bytes"
	"context"
	"errors"
	"fmt"
	"io"
	"io/fs"
	"os"
	"strings"
	"syscall"
	"time"
	"unicode"
	"unicode/utf8"
	"unsafe"

	"frostline/adapters/guest/validated"
)

const (
	oPath               = 0x200000
	sysOpenat2          = 437 // Linux amd64 and arm64.
	resolveNoXdev       = 0x01
	resolveNoMagicLinks = 0x02
	resolveNoSymlinks   = 0x04
	resolveBeneath      = 0x08
	resolveGuest        = resolveNoXdev | resolveNoMagicLinks | resolveNoSymlinks | resolveBeneath
	maxSnapshotBytes    = 32 << 20
	maxDirectoryEntries = 16_384
	maxNameBytes        = 255
)

var (
	// ErrEscape means a path escaped or violated the anchored lookup policy.
	ErrEscape = errors.New("guest path rejected")
	// ErrNotRegular means a leaf is not a regular file.
	ErrNotRegular = errors.New("guest inode is not regular")
	// ErrLink means lookup found a symbolic link or a file with multiple links.
	ErrLink = errors.New("guest link rejected")
	// ErrOwner means the directory or file is owned by an unexpected UID.
	ErrOwner = errors.New("guest owner rejected")
	// ErrTooLarge means a snapshot or directory listing exceeded its bound.
	ErrTooLarge = errors.New("guest snapshot exceeds limit")
	// ErrBusy means the kernel refused a nonblocking open.
	ErrBusy = errors.New("guest inode busy")
	// ErrChanged means a file changed between inspection and the end of the copy.
	ErrChanged = errors.New("guest file changed during read")
)

// Inode identifies a pinned filesystem object.
type Inode = validated.Inode

// Source records the provenance of a snapshot.
type Source = validated.Source

// Snapshot is a bounded, immutable copy of guest input.
type Snapshot struct {
	data   []byte
	source Source
}

// Source returns the provenance of the copy.
func (s *Snapshot) Source() Source { return s.source }

// Len returns the number of bytes in the copy.
func (s *Snapshot) Len() int { return len(s.data) }

// Reader returns an independent read cursor over the immutable copy.
func (s *Snapshot) Reader() io.Reader { return snapshotReader{bytes.NewReader(s.data)} }

type snapshotReader struct{ reader *bytes.Reader }

func (r snapshotReader) Read(p []byte) (int, error) {
	return r.reader.Read(p) //nolint:wrapcheck // preserve io.EOF unchanged
}

// Directory pins a guest directory while the host reads it.
type Directory struct {
	file  *os.File
	inode Inode
	uid   uint32
	mode  uint32 // permission bits when pinned
	gid   uint32
}

// Exclusive says whether only its owner could have changed the folder when it was pinned: not writable by others, and
// writable by its group only when that is the reader's own group (a store the host writes, such as frostline-apps).
func (d *Directory) Exclusive() bool {
	return d.mode&0o002 == 0 && (d.mode&0o020 == 0 || int64(d.gid) == int64(os.Getegid()))
}

type openHow struct {
	flags   uint64
	mode    uint64
	resolve uint64
}

func openBeneath(dir int, name string, flags uint64) (int, error) {
	path, err := syscall.BytePtrFromString(name)
	if err != nil {
		return -1, ErrEscape
	}
	return openat2(dir, path, openHow{flags: flags | syscall.O_CLOEXEC, resolve: resolveGuest})
}

// openat2 is the raw call; every open of a guest path goes through it, never following a controlling terminal.
func openat2(dir int, path *byte, how openHow) (int, error) {
	if how.flags&oPath == 0 {
		how.flags |= syscall.O_NOCTTY
	}
	fd, _, errno := syscall.Syscall6(sysOpenat2, uintptr(dir), uintptr(unsafe.Pointer(path)), uintptr(unsafe.Pointer(&how)), unsafe.Sizeof(how), 0, 0) //nolint:gosec // Linux openat2 ABI
	if errno == 0 {
		return int(fd), nil
	}
	return -1, classifyOpenError(errno)
}

// IsMissing reports whether err says the guest file does not exist. Callers outside this package must not import the filesystem
// packages to ask.
func IsMissing(err error) bool { return errors.Is(err, fs.ErrNotExist) }

func classifyOpenError(err error) error {
	if errors.Is(err, syscall.ELOOP) {
		return fmt.Errorf("%w: %w", ErrEscape, ErrLink)
	}
	if errors.Is(err, syscall.EXDEV) || errors.Is(err, syscall.ENOTDIR) {
		return fmt.Errorf("%w: %w", ErrEscape, err)
	}
	if errors.Is(err, syscall.EAGAIN) {
		return fmt.Errorf("%w: %w", ErrBusy, err)
	}
	return fmt.Errorf("open beneath guest anchor: %w", err)
}

func validName(name string) bool {
	return fs.ValidPath(name) && name != "." && len(name) <= maxNameBytes &&
		utf8.ValidString(name) && !strings.ContainsRune(name, '/') &&
		strings.IndexFunc(name, unicode.IsControl) < 0
}

func openAtFile(file *os.File, path string, flags uint64) (int, error) {
	conn, err := file.SyscallConn()
	if err != nil {
		return -1, fmt.Errorf("access guest directory descriptor: %w", err)
	}
	var fd int
	var openErr error
	err = conn.Control(func(dir uintptr) { fd, openErr = openBeneath(int(dir), path, flags) })
	if err != nil {
		return -1, fmt.Errorf("access guest directory descriptor: %w", err)
	}
	return fd, openErr
}

func inodeOf(stat *syscall.Stat_t) Inode {
	return Inode{Device: uint64(stat.Dev), Number: stat.Ino}
}

// Open pins a guest directory relative to a host-selected, trusted directory
// descriptor. The caller must obtain anchor and uid from host-owned state.
// Linux openat2 is required. Lookup refuses links and mount crossings.
func Open(ctx context.Context, anchor *os.File, relative string, uid uint32) (*Directory, error) {
	if !fs.ValidPath(relative) || relative == "." {
		return nil, ErrEscape
	}
	for part := range strings.SplitSeq(relative, "/") {
		if !validName(part) {
			return nil, ErrEscape
		}
	}
	return pinGuestDirectory(ctx, anchor, relative, uid)
}

func pinGuestDirectory(ctx context.Context, anchor *os.File, relative string, uid uint32) (*Directory, error) {
	if err := ctx.Err(); err != nil {
		return nil, fmt.Errorf("pin guest directory: %w", err)
	}
	fd, err := openAtFile(anchor, relative, oPath|syscall.O_DIRECTORY)
	if err != nil {
		return nil, fmt.Errorf("pin guest directory: %w", err)
	}
	var stat syscall.Stat_t
	if statErr := syscall.Fstat(fd, &stat); statErr != nil {
		_ = syscall.Close(fd)
		return nil, fmt.Errorf("inspect guest directory: %w", statErr)
	}
	if stat.Uid != uid {
		_ = syscall.Close(fd)
		return nil, ErrOwner
	}
	return &Directory{file: os.NewFile(uintptr(fd), relative), inode: inodeOf(&stat), uid: uid, mode: stat.Mode & 0o7777,
		gid: stat.Gid}, nil
}

// Close releases the pinned directory.
func (d *Directory) Close() error {
	if err := d.file.Close(); err != nil {
		return fmt.Errorf("close guest directory: %w", err)
	}
	return nil
}

// ReadFile copies and verifies a single regular file under the pinned directory.
func (d *Directory) ReadFile(ctx context.Context, name string, limit int64) (Snapshot, error) {
	return d.readFile(ctx, name, limit, nil)
}

// readFile is ReadFile; charge, when set, is told the size about to be copied before any byte is read, and refuses it
// by returning false (a budget that pays for every copy it starts, finished or not).
func (d *Directory) readFile(ctx context.Context, name string, limit int64, charge func(int64) bool) (Snapshot, error) {
	if !validName(name) {
		return Snapshot{}, ErrEscape
	}
	if limit <= 0 || limit > maxSnapshotBytes {
		return Snapshot{}, ErrTooLarge
	}
	if err := ctx.Err(); err != nil {
		return Snapshot{}, fmt.Errorf("read guest file: %w", err)
	}
	fd, err := openAtFile(d.file, name, oPath)
	if err != nil {
		return Snapshot{}, fmt.Errorf("pin guest file: %w", err)
	}
	defer syscall.Close(fd) //nolint:errcheck // release inode handle
	var original syscall.Stat_t
	if statErr := syscall.Fstat(fd, &original); statErr != nil {
		return Snapshot{}, fmt.Errorf("inspect guest file: %w", statErr)
	}
	if original.Mode&syscall.S_IFMT != syscall.S_IFREG {
		return Snapshot{}, ErrNotRegular
	}
	if original.Nlink != 1 {
		return Snapshot{}, ErrLink
	}
	if original.Uid != d.uid {
		return Snapshot{}, ErrOwner
	}
	if uint64(original.Dev) != d.inode.Device {
		return Snapshot{}, ErrEscape
	}
	if original.Size < 0 || original.Size > limit {
		return Snapshot{}, ErrTooLarge
	}
	if charge != nil && !charge(original.Size) {
		return Snapshot{}, ErrSpent
	}

	// Reopen the checked inode, never the guest name. A nonblocking open
	// refuses an inode that cannot be opened immediately.
	readFD, err := reopenReadOnly(fd, syscall.Open)
	if err != nil {
		return Snapshot{}, err
	}
	file := os.NewFile(uintptr(readFD), name)
	defer file.Close() //nolint:errcheck // read only
	data, err := copyExact(ctx, file, original.Size, limit)
	if err != nil {
		return Snapshot{}, err
	}
	var after syscall.Stat_t
	if statErr := syscall.Fstat(readFD, &after); statErr != nil {
		return Snapshot{}, fmt.Errorf("check copied guest file: %w", statErr)
	}
	if changeErr := checkUnchanged(&original, &after, limit); changeErr != nil {
		return Snapshot{}, changeErr
	}
	return Snapshot{data: data, source: Source{
		Captured: time.Now(), Name: name, Directory: d.inode, File: inodeOf(&original), Size: original.Size,
		Modified: original.Mtim, Changed: original.Ctim, UID: original.Uid, Mode: original.Mode & 0o7777,
	}}, nil
}

func reopenReadOnly(fd int, open func(string, int, uint32) (int, error)) (int, error) {
	nameInProc := fmt.Sprintf("/proc/self/fd/%d", fd)
	readFD, err := open(nameInProc, syscall.O_RDONLY|syscall.O_NONBLOCK|syscall.O_NOCTTY|syscall.O_CLOEXEC, 0)
	if errors.Is(err, syscall.EAGAIN) {
		return -1, fmt.Errorf("%w: %w", ErrBusy, err)
	}
	if err != nil {
		return -1, fmt.Errorf("open checked guest file: %w", err)
	}
	return readFD, nil
}

func checkUnchanged(original, after *syscall.Stat_t, limit int64) error {
	if after.Size > limit {
		return ErrTooLarge
	}
	if original.Size != after.Size || original.Mtim != after.Mtim || original.Ctim != after.Ctim ||
		original.Uid != after.Uid || original.Nlink != after.Nlink {
		return ErrChanged
	}
	return nil
}

func copyExact(ctx context.Context, from io.Reader, size, limit int64) ([]byte, error) {
	data := make([]byte, size)
	// Check cancellation between fixed-size chunks without growing the buffer.
	for offset := 0; offset < len(data); {
		if err := ctx.Err(); err != nil {
			return nil, fmt.Errorf("copy guest file: %w", err)
		}
		end := min(offset+(64<<10), len(data))
		if _, err := io.ReadFull(from, data[offset:end]); err != nil {
			if errors.Is(err, io.EOF) || errors.Is(err, io.ErrUnexpectedEOF) {
				return nil, ErrChanged
			}
			return nil, fmt.Errorf("copy guest file: %w", err)
		}
		offset = end
	}
	var extra [1]byte
	if _, err := io.ReadFull(from, extra[:]); err == nil {
		if size == limit {
			return nil, ErrTooLarge
		}
		return nil, ErrChanged
	} else if !errors.Is(err, io.EOF) {
		return nil, fmt.Errorf("check guest file length: %w", err)
	}
	if err := ctx.Err(); err != nil {
		return nil, fmt.Errorf("copy guest file: %w", err)
	}
	return data, nil
}

// ReadDir lists names only. It does not follow entries or allow a partial list
// to be used if a bound or name check fails.
func (d *Directory) ReadDir(ctx context.Context, limit int) ([]string, error) {
	if limit <= 0 || limit > maxDirectoryEntries {
		return nil, ErrTooLarge
	}
	if err := ctx.Err(); err != nil {
		return nil, fmt.Errorf("list guest directory: %w", err)
	}
	fd, err := openAtFile(d.file, ".", syscall.O_RDONLY|syscall.O_DIRECTORY|syscall.O_NONBLOCK)
	if err != nil {
		return nil, fmt.Errorf("open pinned guest directory for listing: %w", err)
	}
	file := os.NewFile(uintptr(fd), ".")
	defer file.Close() //nolint:errcheck // read only
	names, err := file.Readdirnames(limit + 1)
	if err != nil && !errors.Is(err, io.EOF) {
		return nil, fmt.Errorf("list guest directory: %w", err)
	}
	if len(names) > limit {
		return nil, ErrTooLarge
	}
	for _, name := range names {
		if !validName(name) {
			return nil, ErrEscape
		}
	}
	if err := ctx.Err(); err != nil {
		return nil, fmt.Errorf("list guest directory: %w", err)
	}
	return names, nil
}
