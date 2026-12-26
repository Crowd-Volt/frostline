//go:build linux

package reviewflow

import (
	"errors"
	"fmt"
	"os"
	"path/filepath"

	"golang.org/x/sys/unix"
)

// maxSlots is how many phones the reviews of one account may have at once: more than any machine has room for.
const maxSlots = 64

// slotsFolder lies among the reviews and is none.
const slotsFolder = "phones"

// slot is one of the phones that reviews use again and again, review-1 and on. A phone that starts again lets go of the recordings and the
// data of its last session; one with a new name each time would leave them behind for a day, and Frostline looks at every one of them
// before each recording.
type slot struct {
	file *os.File // locked for as long as a review has the phone; it holds a word while the phone may be up
	name string
}

// takeSlot is the first phone that no other review has.
func takeSlot(dir string) (*slot, error) {
	if err := os.MkdirAll(dir, 0o700); err != nil {
		return nil, fmt.Errorf("make the phones' folder: %w", err)
	}
	for n := 1; n <= maxSlots; n++ {
		name := fmt.Sprintf("review-%d", n)
		file, err := os.OpenFile(filepath.Join(dir, name), os.O_CREATE|os.O_RDWR|unix.O_NOFOLLOW, 0o600) // #nosec G304 -- the account's own state folder
		if err != nil {
			return nil, fmt.Errorf("take a phone: %w", err)
		}
		err = unix.Flock(int(file.Fd()), unix.LOCK_EX|unix.LOCK_NB)
		if err == nil {
			return &slot{name: name, file: file}, nil
		}
		_ = file.Close()
		if !errors.Is(err, unix.EWOULDBLOCK) {
			return nil, fmt.Errorf("take a phone: %w", err)
		}
	}
	return nil, errors.New("every phone for reviews is in use: wait until another review ends")
}

// left is whether the last review with this phone was cut off, so the phone may still be up.
func (s *slot) left() bool {
	info, err := s.file.Stat()
	return err == nil && info != nil && info.Size() > 0
}

// mark notes that the phone may be up now, or that it is down.
func (s *slot) mark(up bool) {
	if !up {
		_ = s.file.Truncate(0)
		return
	}
	_, _ = s.file.WriteAt([]byte("up"), 0)
}

func (s *slot) free() { _ = s.file.Close() }
