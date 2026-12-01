package workspace

import (
	"fmt"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"syscall"

	"golang.org/x/sys/unix"
)

// TakeSizingFile is the note in a take's private folder that says how big the take was held at when it was made: the megabytes its
// folder may reach and its entries ("MB FRAMES"), so a later admission charges the take what it holds and not the artifact's cap.
const TakeSizingFile = "sizing"

// PublishTake gives a staged take its sizing note (the megabytes its folder may reach and its entries) and moves it to its key in base,
// without replacing a take that is there: the take is found whole or not at all. taken is what a take already at the key answers
// (wrapped, so the caller's own sentinel names it).
func PublishTake(base, staged, key string, take *os.Root, mb, frames uint64, taken error) error {
	if err := take.WriteFile(TakeSizingFile, []byte(fmt.Sprintf("%d %d\n", mb, frames)), 0o600); err != nil {
		return fmt.Errorf("write take sizing: %w", err)
	}
	dir, err := take.Open(".")
	if err != nil {
		return fmt.Errorf("open staged recording: %w", err)
	}
	defer func() { _ = dir.Close() }()
	if syncErr := dir.Sync(); syncErr != nil {
		return fmt.Errorf("sync staged recording: %w", syncErr)
	}
	fd, err := unix.Open(base, unix.O_RDONLY|unix.O_DIRECTORY|unix.O_NOFOLLOW|unix.O_CLOEXEC, 0)
	if err != nil {
		return fmt.Errorf("open recording directory: %w", err)
	}
	defer func() { _ = unix.Close(fd) }()
	if err := unix.Renameat2(fd, staged, fd, key, unix.RENAME_NOREPLACE); err != nil {
		return fmt.Errorf("%w: publish take: %w", taken, err)
	}
	if err := unix.Fsync(fd); err != nil {
		// The directory has been published. Its full reservation remains visible until the startup sweep can check it.
		return fmt.Errorf("sync recording directory: %w", err)
	}
	return nil
}

// ReadTakeSizing is a take's sizing note: ok is false when the note is missing, is not the take's own private file or cannot be read,
// and the take is then held at the cap.
func ReadTakeSizing(take string, maxMB, maxFrames uint64) (mb, frames uint64, ok bool) {
	path := filepath.Join(take, TakeSizingFile)
	st, err := os.Lstat(path)
	if err != nil || st.Mode() != 0o600 || st.Size() > 64 {
		return 0, 0, false
	}
	if sys, isStat := st.Sys().(*syscall.Stat_t); !isStat || int(sys.Uid) != os.Geteuid() || sys.Nlink != 1 {
		return 0, 0, false
	}
	raw, err := os.ReadFile(path) //nolint:gosec // the take's own private folder
	if err != nil {
		return 0, 0, false
	}
	fields := strings.Fields(string(raw))
	if len(fields) != 2 {
		return 0, 0, false
	}
	mb, mbErr := strconv.ParseUint(fields[0], 10, 64)
	frames, framesErr := strconv.ParseUint(fields[1], 10, 64)
	return min(mb, maxMB), min(frames, maxFrames), mbErr == nil && framesErr == nil && mb > 0 && frames > 0
}
