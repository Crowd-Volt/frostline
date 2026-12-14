package frames

import (
	"bytes"
	"context"
	"errors"
	"io"
	"strconv"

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

const (
	renderFile  = "render-pending"
	renderLimit = 32
)

// RenderPending is the app's Metal record (frames/render-pending, written by the Indium layer in the app's process): whether it
// started first-frame work that no shown frame has answered yet (shader compiles, pipeline builds, command buffers, a drawable),
// and how many such episodes it has started, so a reader that samples between two short ones still sees that work began.
type RenderPending struct {
	Seq     uint64
	Pending bool
}

// ReadRenderPending reads frames/render-pending: "<0|1> <seq>\n". A missing file is no Metal work (most apps); false is a record
// the host cannot read or trust (another file type, too large, other content), which the caller ignores, so a guest cannot hold a
// wait open with it.
func ReadRenderPending(ctx context.Context, dir *guest.Directory) (RenderPending, bool) {
	snapshot, err := dir.ReadFile(ctx, renderFile, renderLimit)
	if guest.IsMissing(err) {
		return RenderPending{}, true
	}
	if err != nil {
		return RenderPending{}, false
	}
	data, err := io.ReadAll(snapshot.Reader())
	if err != nil {
		return RenderPending{}, false
	}
	return parseRenderPending(data)
}

func parseRenderPending(data []byte) (RenderPending, bool) {
	line, ok := bytes.CutSuffix(data, []byte("\n"))
	if !ok {
		return RenderPending{}, false
	}
	flag, count, ok := bytes.Cut(line, []byte(" "))
	if !ok || len(flag) != 1 || (flag[0] != '0' && flag[0] != '1') {
		return RenderPending{}, false
	}
	seq, err := strconv.ParseUint(string(count), 10, 64)
	if err != nil {
		return RenderPending{}, false
	}
	return RenderPending{Pending: flag[0] == '1', Seq: seq}, true
}
