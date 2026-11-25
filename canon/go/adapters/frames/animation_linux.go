package frames

import (
	"bytes"
	"context"
	"errors"
	"io"

	"frostline/adapters/guest"
)

// StatusRows is how many display rows the status bar and the top inset take: a change that lies wholly inside them is not the
// content changing (Python's STATUS_ROWS).
const StatusRows = statusRows

const (
	animationFile  = "animation-pending"
	animationLimit = 8
)

// ReadAnimationPending says whether QuartzCore reported a running animation (frames/animation-pending, written by DisplayHost):
// the guest-writable file holding "1\n". A missing file is none. Anything the host cannot read as a lone regular file, or that
// is not a byte-exact answer it can trust, is "unknown", which is never "no animation" (the settle does not end early on it); a
// file with other content is "no". This is Python's animation_pending.
func ReadAnimationPending(ctx context.Context, dir *guest.Directory) bool {
	snapshot, err := dir.ReadFile(ctx, animationFile, animationLimit)
	switch {
	case guest.IsMissing(err):
		return false
	case errors.Is(err, guest.ErrTooLarge):
		return false // more than 8 bytes: not "1\n"
	case err != nil:
		return true
	}
	data, readErr := io.ReadAll(snapshot.Reader())
	if readErr != nil {
		return true
	}
	return bytes.Equal(data, []byte("1\n"))
}
