package workspace

import (
	"fmt"
	"os"
	"strconv"
	"strings"

	"golang.org/x/sys/unix"

	"frostline/domain/room"
)

// TakeSizingFile is the note in a take's private folder that says how big the take was held at when it was made: the megabytes its
// folder may reach, its entries, and the megabytes it may write outside its folder ("MB FRAMES BESIDE"; an older core wrote the first two),
// so a later admission charges the take what it holds and not the artifact's cap.
const TakeSizingFile = "sizing"

// PublishTake gives a staged take its sizing note and moves it to its key in base,
// without replacing a take that is there: the take is found whole or not at all. taken is what a take already at the key answers
// (wrapped, so the caller's own sentinel names it).
func PublishTake(base, staged, key string, take *os.Root, size room.Take, taken error) error {
	if err := take.WriteFile(TakeSizingFile, []byte(fmt.Sprintf("%d %d %d\n", size.MB, size.Frames, size.BesideMB)), 0o600); err != nil {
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
func ReadTakeSizing(take string, most room.Take) (size room.Take, ok bool) {
	raw, read := readNote(take, TakeSizingFile)
	fields := strings.Fields(string(raw))
	if !read || len(fields) < 2 || len(fields) > 3 {
		return size, false
	}
	var said [3]uint64
	for i, field := range fields {
		n, err := strconv.ParseUint(field, 10, 64)
		if err != nil {
			return size, false
		}
		said[i] = n
	}
	size = room.Take{MB: min(said[0], most.MB), Frames: min(said[1], most.Frames), BesideMB: min(said[2], 2*most.MB)} // --native cut to a rect
	return size, size.MB > 0 && size.Frames > 0
}
