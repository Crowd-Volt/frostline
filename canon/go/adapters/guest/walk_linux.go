package guest

import (
	"context"
	"encoding/binary"
	"errors"
	"fmt"
	"io/fs"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"syscall"
	"time"

	"frostline/domain/model"
)

const (
	direntBuffer = 32 << 10 // getdents64 bytes per call
	followBlock  = 256 << 10
	// MaxKeep is the most a Follow chunk may keep for the next block (a record not yet whole).
	MaxKeep             = 64 << 10
	resolveBeneathNoLnk = resolveNoMagicLinks | resolveNoSymlinks | resolveBeneath
)

// Entry is one folder entry: its name and its type as the folder reports it (fs.ModeIrregular when the filesystem
// does not say). A type is a hint for choosing what to open: every open still checks the inode it gets.
type Entry struct {
	Name string
	Type fs.FileMode
}

// OpenPath pins the guest folder a host record names, beneath the host's pinned state folder (stateDir is its path):
// no link on the way and no magic link. The folder may be a mount of its own (a device prefix); lookups below it then
// stay on that mount. It must be owned by uid.
func OpenPath(ctx context.Context, state *os.File, stateDir model.HostPath, p model.GuestPath, uid uint32) (*Directory, error) {
	raw, dir := p.UnsafeGuestPath(), stateDir.Path()
	if !filepath.IsAbs(dir) || !filepath.IsAbs(raw) || filepath.Clean(raw) != raw {
		return nil, ErrEscape
	}
	rel, ok := strings.CutPrefix(raw, strings.TrimSuffix(dir, "/")+"/")
	if !ok || rel == "" {
		return nil, ErrEscape
	}
	for part := range strings.SplitSeq(rel, "/") {
		if !validName(part) {
			return nil, ErrEscape
		}
	}
	if err := ctx.Err(); err != nil {
		return nil, fmt.Errorf("pin guest folder: %w", err)
	}
	conn, err := state.SyscallConn()
	if err != nil {
		return nil, fmt.Errorf("access state descriptor: %w", err)
	}
	fd, openErr := -1, error(nil)
	if err := conn.Control(func(dir uintptr) {
		fd, openErr = openHowAt(int(dir), rel, oPath|syscall.O_DIRECTORY, resolveBeneathNoLnk)
	}); err != nil {
		return nil, fmt.Errorf("access state descriptor: %w", err)
	}
	if openErr != nil {
		return nil, fmt.Errorf("pin guest folder: %w", openErr)
	}
	anchor := os.NewFile(uintptr(fd), "guest folder")
	defer func() { _ = anchor.Close() }()
	return pinGuestDirectory(ctx, anchor, ".", uid)
}

// OpenPathIn pins a folder a host record names that must be a direct child of folder, itself directly beneath the
// pinned state folder (an installed app in frostline-apps), with no link on the way. The folder and the child must be
// owned by uid and Exclusive: their bytes were authored by a member or a guest, but only the host may have put them
// there.
func OpenPathIn(ctx context.Context, state *os.File, stateDir model.HostPath, folder string, p model.GuestPath, uid uint32,
) (*Directory, error) {
	raw := p.UnsafeGuestPath()
	if !validName(folder) || !filepath.IsAbs(raw) || filepath.Clean(raw) != raw ||
		filepath.Dir(raw) != filepath.Join(stateDir.Path(), folder) || !validName(filepath.Base(raw)) {
		return nil, ErrEscape
	}
	parent, err := OpenPath(ctx, state, stateDir, model.NewGuestPath(filepath.Join(stateDir.Path(), folder)), uid)
	if err != nil {
		return nil, err
	}
	defer func() { _ = parent.Close() }()
	if !parent.Exclusive() {
		return nil, ErrOwner
	}
	child, err := pinGuestDirectory(ctx, parent.file, filepath.Base(raw), uid)
	if err != nil {
		return nil, err
	}
	if !child.Exclusive() {
		_ = child.Close()
		return nil, ErrOwner
	}
	return child, nil
}

// Sub pins a subfolder of d (same owner, same mount, no link), spending one level of Depth.
func (d *Directory) Sub(ctx context.Context, b *Budget, name string) (*Directory, error) {
	if !validName(name) {
		return nil, ErrEscape
	}
	if err := ctx.Err(); err != nil {
		b.Cut()
		return nil, fmt.Errorf("pin guest subfolder: %w", err)
	}
	if !b.spend(&b.Depth) {
		return nil, ErrSpent
	}
	return pinGuestDirectory(ctx, d.file, name, d.uid)
}

// List lists d, sorted, spending one Entries for every entry the folder returns (names that are not plain names are
// spent and left out). A folder longer than the budget, or a done context, gives the entries read so far and marks the
// call short.
func (d *Directory) List(ctx context.Context, b *Budget) ([]Entry, error) {
	if err := ctx.Err(); err != nil {
		b.Cut()
		return nil, fmt.Errorf("list guest folder: %w", err)
	}
	if b.Entries <= 0 {
		b.Cut()
		return nil, nil
	}
	fd, err := openAtFile(d.file, ".", syscall.O_RDONLY|syscall.O_DIRECTORY|syscall.O_NONBLOCK)
	if err != nil {
		return nil, fmt.Errorf("open pinned guest folder for listing: %w", err)
	}
	defer syscall.Close(fd) //nolint:errcheck // read only
	var out []Entry
	buf := make([]byte, direntBuffer)
	for {
		if ctx.Err() != nil {
			b.Cut()
			break
		}
		n, err := syscall.Getdents(fd, buf)
		if err != nil {
			return nil, fmt.Errorf("list guest folder: %w", err)
		}
		if n <= 0 {
			break
		}
		full := false
		parseDirents(buf[:n], func(e Entry) bool {
			if !b.spend(&b.Entries) {
				full = true
				return false
			}
			if validName(e.Name) {
				out = append(out, e)
			}
			return true
		})
		if full {
			break
		}
	}
	slices.SortFunc(out, func(x, y Entry) int { return strings.Compare(x.Name, y.Name) })
	return out, nil
}

// parseDirents walks getdents64 records (struct linux_dirent64), "." and ".." left out, until each returns false.
func parseDirents(buf []byte, each func(Entry) bool) {
	for len(buf) >= 19 {
		reclen := int(binary.NativeEndian.Uint16(buf[16:18]))
		if reclen < 19 || reclen > len(buf) {
			return
		}
		typ, name := buf[18], buf[19:reclen]
		if i := strings.IndexByte(string(name), 0); i >= 0 {
			name = name[:i]
		}
		buf = buf[reclen:]
		if s := string(name); s != "." && s != ".." && !each(Entry{Name: s, Type: direntType(typ)}) {
			return
		}
	}
}

func direntType(t byte) fs.FileMode {
	switch t {
	case syscall.DT_REG:
		return 0
	case syscall.DT_DIR:
		return fs.ModeDir
	case syscall.DT_LNK:
		return fs.ModeSymlink
	case syscall.DT_FIFO:
		return fs.ModeNamedPipe
	case syscall.DT_SOCK:
		return fs.ModeSocket
	case syscall.DT_CHR:
		return fs.ModeDevice | fs.ModeCharDevice
	case syscall.DT_BLK:
		return fs.ModeDevice
	default:
		return fs.ModeIrregular
	}
}

// markTail is how many bytes before its offset a Mark remembers.
const markTail = 16

// Mark is where a follower stopped in a guest log: the file's identity (device, inode, birth time), the offset of the
// first byte not handed on for good (bytes a chunk kept are handed on again), and the bytes just before that offset, by
// which a log cut and written again past the mark (same file, larger) is told from one that only grew.
type Mark struct {
	Device, Inode, Birth uint64
	Offset               int64
	Tail                 [markTail]byte
	TailLen              uint8
}

func (m Mark) sameFile(o Mark) bool {
	return m.Device == o.Device && m.Inode == o.Inode && m.Birth == o.Birth
}

// SameFile says whether two marks name the same file (their offsets aside).
func (m Mark) SameFile(o Mark) bool { return m.sameFile(o) }

// Followed is where a Follow stopped, and whether the log was cut, cut and written again, or replaced since the mark
// (reading began again at its start, so whatever the caller kept from the old one is stale).
type Followed struct {
	Mark      Mark
	Restarted bool
}

// Follow reads an append-only guest log from mark, at most to the size it had when opened (a log still growing goes
// on at the next call). It hands chunk each block after the bytes chunk asked to keep from the one before: at most
// MaxKeep (a record not yet whole; a longer keep is cut to its last MaxKeep bytes, so the next block then starts inside
// a record). data is the call's read buffer, valid only during the callback. A chunk that stops says how many of its
// last bytes it did not take, any number: the mark is then at the first of them.
//
// It spends one Logs and the bytes it reads; a spent budget or a done context stops it short. A log it could not make
// progress on (no more than MaxKeep bytes left in the budget, and more than that ahead) is left for the next call. The
// file must be a regular file with one link, owned by d's owner, on d's mount.
func (d *Directory) Follow(ctx context.Context, b *Budget, name string, from Mark,
	chunk func(data []byte) (keep int, stop bool),
) (Followed, error) {
	if !validName(name) {
		return Followed{Mark: from}, ErrEscape
	}
	if err := ctx.Err(); err != nil {
		b.Cut()
		return Followed{Mark: from}, fmt.Errorf("follow guest log: %w", err)
	}
	if !b.spend(&b.Logs) {
		return Followed{Mark: from}, ErrSpent
	}
	fd, err := openAtFile(d.file, name, oPath)
	if err != nil {
		return Followed{Mark: from}, fmt.Errorf("pin guest log: %w", err)
	}
	defer syscall.Close(fd) //nolint:errcheck // release inode handle
	st, err := statFD(fd)
	if err != nil {
		return Followed{Mark: from}, fmt.Errorf("inspect guest log: %w", err)
	}
	if leafErr := d.checkLeaf(&st); leafErr != nil {
		return Followed{Mark: from}, leafErr
	}
	size := int64(st.Size) //nolint:gosec // a file size
	at := Mark{Device: st.device(), Inode: st.Ino, Birth: st.birth(), Offset: from.Offset, Tail: from.Tail, TailLen: from.TailLen}
	out := Followed{Mark: at}
	readFD, err := reopenReadOnly(fd, syscall.Open)
	if err != nil {
		return Followed{Mark: from}, err
	}
	file := os.NewFile(uintptr(readFD), name)
	defer file.Close() //nolint:errcheck // read only
	if !at.sameFile(from) || size < from.Offset || from.Offset < 0 || !tailHolds(file, &from) {
		out.Restarted = from != (Mark{})
		out.Mark.Offset, out.Mark.TailLen = 0, 0
	}
	pos := out.Mark.Offset
	if size <= pos {
		return out, nil
	}
	if b.Bytes <= MaxKeep && size-pos > b.Bytes { // it could keep all it reads and move nowhere (REVIEW-1605 N1)
		b.Cut()
		return out, nil
	}
	buf := b.buffer(MaxKeep + followBlock)
	keep := 0
	for pos < size {
		if ctx.Err() != nil || b.Bytes <= 0 {
			b.Cut()
			break
		}
		want := min(int64(followBlock), b.Bytes, size-pos)
		n, rerr := file.ReadAt(buf[keep:keep+int(want)], pos)
		if n == 0 {
			break // cut while being read: the next call starts it again
		}
		b.Bytes -= int64(n)
		pos += int64(n)
		data := buf[:keep+n]
		k, stop := chunk(data)
		k = max(0, min(k, len(data)))
		if stop { // the caller stopped inside this block: the next call starts at its first byte not taken
			keep = k
			break
		}
		keep = copy(buf, data[len(data)-min(k, MaxKeep):])
		if rerr != nil {
			break
		}
	}
	out.Mark.Offset = pos - int64(keep)
	out.Mark.TailLen = 0
	if out.Mark.Offset > 0 {
		n := min(out.Mark.Offset, markTail)
		if got, _ := file.ReadAt(out.Mark.Tail[:n], out.Mark.Offset-n); int64(got) == n {
			out.Mark.TailLen = uint8(n) //nolint:gosec // at most markTail
		}
	}
	return out, nil
}

// tailHolds says whether the bytes before a mark's offset are still the ones it remembers (a mark without them holds).
func tailHolds(file *os.File, m *Mark) bool {
	if m.TailLen > markTail { // a mark no Follow made: not trusted, read the log again
		return false
	}
	if m.TailLen == 0 || m.Offset < int64(m.TailLen) {
		return true
	}
	var got [markTail]byte
	n, _ := file.ReadAt(got[:m.TailLen], m.Offset-int64(m.TailLen))
	return n == int(m.TailLen) && got == m.Tail
}

// Identify pins a file in d and reports its identity and size without reading it, spending one Files whether or not
// it opens (a listing full of entries that fail to open costs the budget, not the call): a regular file with one link,
// d's owner, d's mount.
func (d *Directory) Identify(ctx context.Context, b *Budget, name string) (Mark, int64, error) {
	if !validName(name) {
		return Mark{}, 0, ErrEscape
	}
	if err := ctx.Err(); err != nil {
		b.Cut()
		return Mark{}, 0, fmt.Errorf("identify guest file: %w", err)
	}
	if !b.spend(&b.Files) {
		return Mark{}, 0, ErrSpent
	}
	fd, err := openAtFile(d.file, name, oPath)
	if err != nil {
		return Mark{}, 0, fmt.Errorf("pin guest file: %w", err)
	}
	defer syscall.Close(fd) //nolint:errcheck // release inode handle
	st, err := statFD(fd)
	if err != nil {
		return Mark{}, 0, fmt.Errorf("inspect guest file: %w", err)
	}
	if leafErr := d.checkLeaf(&st); leafErr != nil {
		return Mark{}, 0, leafErr
	}
	return Mark{Device: st.device(), Inode: st.Ino, Birth: st.birth()}, int64(st.Size), nil //nolint:gosec // a file size
}

// ReadFileIn is ReadFile within a budget: one Files, and the file's whole size from Bytes before any byte is copied,
// whether the copy then succeeds or not (REVIEW-1605 B1: a file changing under the copy costs what it read). A file
// larger than what is left is not read, and the call is short.
func (d *Directory) ReadFileIn(ctx context.Context, b *Budget, name string, limit int64) (Snapshot, error) {
	if !b.spend(&b.Files) {
		return Snapshot{}, ErrSpent
	}
	limit = min(limit, maxSnapshotBytes) // a caller's limit past the snapshot bound is the bound, not a short call (N5)
	lim := min(limit, b.Bytes)
	if lim <= 0 {
		b.Cut()
		return Snapshot{}, ErrSpent
	}
	snap, err := d.readFile(ctx, name, lim, func(size int64) bool {
		if size > b.Bytes {
			b.Cut()
			return false
		}
		b.Bytes -= size
		return true
	})
	if errors.Is(err, ErrTooLarge) && lim < limit {
		b.Cut()
		return Snapshot{}, ErrSpent
	}
	if err != nil {
		return Snapshot{}, err
	}
	return snap, nil
}

// checkLeaf is ReadFile's check of a file it is about to read: regular, one link, d's owner, d's mount.
func (d *Directory) checkLeaf(st *statxRecord) error {
	switch {
	case uint32(st.Mode)&syscall.S_IFMT != syscall.S_IFREG:
		return ErrNotRegular
	case st.Nlink != 1:
		return ErrLink
	case st.UID != d.uid:
		return ErrOwner
	case st.device() != d.inode.Device:
		return ErrEscape
	}
	return nil
}

// openHowAt is openat2 beneath dir with the given resolve flags.
func openHowAt(dir int, name string, flags, resolve uint64) (int, error) {
	path, err := syscall.BytePtrFromString(name)
	if err != nil {
		return -1, ErrEscape
	}
	return openat2(dir, path, openHow{flags: flags | syscall.O_CLOEXEC, resolve: resolve})
}

// Born is when the pinned folder was made. known is false where the filesystem keeps no birth time.
func (d *Directory) Born() (born time.Time, known bool, err error) {
	conn, err := d.file.SyscallConn()
	if err != nil {
		return time.Time{}, false, fmt.Errorf("age of guest directory: %w", err)
	}
	var st statxRecord
	var statErr error
	if err = conn.Control(func(fd uintptr) { st, statErr = statFD(int(fd)) }); err != nil || statErr != nil {
		return time.Time{}, false, fmt.Errorf("age of guest directory: %w", errors.Join(err, statErr))
	}
	ns := st.birth()
	return time.Unix(0, int64(ns)), ns != 0, nil //nolint:gosec // a timestamp
}

// Unlink removes one plain name of the pinned folder. It removes the name, never what a link there points at.
func (d *Directory) Unlink(ctx context.Context, name string) error {
	if !validName(name) {
		return ErrEscape
	}
	if err := ctx.Err(); err != nil {
		return fmt.Errorf("remove guest file: %w", err)
	}
	if err := syscall.Unlinkat(int(d.file.Fd()), name); err != nil {
		return fmt.Errorf("remove guest file: %w", err)
	}
	return nil
}
