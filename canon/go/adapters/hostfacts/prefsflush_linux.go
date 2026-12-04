package hostfacts

import (
	"context"
	"crypto/rand"
	"encoding/hex"
	"errors"
	"fmt"
	"io"
	"os"
	"time"

	"frostline/adapters/guest"
	"frostline/domain/model"
)

// The device's side is runtime/linux-uikit-mark/cfprefs_flush.h: cfprefsd reads requests from a FIFO in the device's frames
// folder and answers each with a file named for it.
const (
	prefsFlushFIFO   = "frostline-cfprefs-flush"
	prefsFlushedStem = "frostline-cfprefs-flushed-"
	prefsNotStem     = "frostline-cfprefs-unflushed-"
	prefsFlushWait   = 3 * time.Second
)

// ErrNoPrefsFlusher means no cfprefsd of the device is listening: the device runs none, or its runtime has no flush.
var ErrNoPrefsFlusher = errors.New("no preferences flusher in this device")

// ErrPrefsNotWritten means the flusher answered that it wrote nothing: it never saw cfprefsd's synchronizer, or it had no
// memory. On the pinned runtime cfprefsd makes its synchronizer at the first changed preference, so this is the usual answer
// of a device where none has changed since it started (MEASURED: the first seconds of a boot, a relaunch that changed
// nothing); a runtime that made it before the flusher could see it would answer the same, which is why it is not success.
var ErrPrefsNotWritten = errors.New("nothing written: no synchronizer seen (usual when no preference has changed since cfprefsd started)")

// FlushPreferences makes the cfprefsd of the running device at prefix (below the state folder, owned by uid) write every
// preference it holds, and returns when it has. cfprefsd otherwise writes on a 10 s tick, so a copy of the device's data
// taken without this misses what the app set in the last 10 s. It waits at most 3 s, less when ctx ends sooner.
//
// A nil error is best effort, not proof (REVIEW-2034 P3, by design): a process of the device's account can read the request
// off the FIFO and make the answer itself, which costs only that device's own recent preferences. Never gate a security or
// billing decision on it.
func FlushPreferences(ctx context.Context, state string, uid uint32, prefix string) error {
	ctx, cancel := context.WithTimeout(ctx, prefsFlushWait)
	defer cancel()
	frames, err := OpenFrames(ctx, state, uid, &ControlSession{Frames: model.NewGuestPath(prefix).Join("frames")})
	if err != nil {
		return err
	}
	defer func() { _ = frames.Close() }()
	return flushThrough(ctx, frames)
}

// TeardownFlush is `frostline-core flush-prefs STATE PREFIX`, run.sh's step before it ends a device and saves its app data. It
// runs as the device's own account, says what happened in one line of run-sh.log and returns the exit status; the teardown
// goes on either way.
func TeardownFlush(out io.Writer, state, prefix string) int {
	started := time.Now()
	err := FlushPreferences(context.Background(), state, uint32(os.Getuid()), prefix) //nolint:gosec // a uid
	took := time.Since(started).Milliseconds()
	if err != nil {
		_, _ = fmt.Fprintf(out, "cfprefsd flush: not done after %d ms: %v\n", took, err)
		return 1
	}
	_, _ = fmt.Fprintf(out, "cfprefsd flush: written in %d ms\n", took)
	return 0
}

func flushThrough(ctx context.Context, frames *guest.Directory) error {
	watch, err := frames.Watch()
	if err != nil {
		return fmt.Errorf("watch for the flush: %w", err)
	}
	defer func() { _ = watch.Close() }()
	var raw [8]byte
	_, _ = rand.Read(raw[:])
	token := hex.EncodeToString(raw[:])
	if err := frames.WriteFIFO(ctx, prefsFlushFIFO, []byte(token+"\n")); errors.Is(err, guest.ErrNoReader) {
		return fmt.Errorf("%w: %w", ErrNoPrefsFlusher, err)
	} else if err != nil {
		return fmt.Errorf("ask for the flush: %w", err)
	}
	answer, refusal := prefsFlushedStem+token, prefsNotStem+token
	for {
		done, err := frames.Exists(ctx, answer)
		if err != nil {
			return fmt.Errorf("wait for the flush: %w", err)
		}
		if done {
			_ = frames.Remove(ctx, answer)
			return nil
		}
		refused, err := frames.Exists(ctx, refusal)
		if err != nil {
			return fmt.Errorf("wait for the flush: %w", err)
		}
		if refused {
			_ = frames.Remove(ctx, refusal)
			return ErrPrefsNotWritten
		}
		if err := watch.Wait(ctx); err != nil {
			return fmt.Errorf("cfprefsd did not answer the flush: %w", err)
		}
	}
}
