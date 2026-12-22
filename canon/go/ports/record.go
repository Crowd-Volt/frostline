package ports

import (
	"context"
	"errors"
	"io"
	"time"
)

// RecordIn is one `record` take as the capture step is asked for it: the call's words without the action flags, the take's
// private work folder (the step's FROSTLINE_CORE_IO_DIR, bound to the take by the identity file the core wrote there) and where
// a foreground take's progress lines go.
type RecordIn struct {
	Stderr io.Writer
	// Commit is the last check before the step starts (the call is still authorized, the take's session is still the source).
	Commit       func() error
	Work         string
	Argv         []string
	RunOwnerOnly bool // the call came from a Code Mode run: the step answers as one (IN_RUN); the core checked its device (service/custody.go)
}

// RecordSteps is the host's part of `record`: the capture itself, which is the device runtime (the present record, the frame
// writers, the encoder) and stays the Python CLI's until the runtime is Go. The verb checks the call, owns the take's custody
// and answers; each call is one step, run as the caller. A step that fails answers *StopFailure.
type RecordSteps interface {
	// Start checks the take's sizing and space, starts the recorder detached from the call and returns once it is writing.
	Start(ctx context.Context, t RunAs, in *RecordIn) (StopAnswer, error)
	// Run is a take run to its end inside the call.
	Run(ctx context.Context, t RunAs, in *RecordIn) (StopAnswer, error)
}

// ErrNoLive says a folder has no live.json: it is no take, or its recorder has not started.
var ErrNoLive = errors.New("no live.json")

// OwnershipError is a stop that could not be proved to end the take's own recorder: nothing was signalled that was not verified,
// and the take is retained with whatever it wrote. Message is what the answer says.
type OwnershipError struct{ Message string }

func (e *OwnershipError) Error() string { return e.Message }

// ErrNotCommitted is a call whose last admission or authorization check failed before a step started: nothing started.
var ErrNotCommitted = errors.New("the call's last check failed; nothing was started")

// RecordFolders is the host's reading and ending of one take's output folder, the folder its recorder writes (a private folder of
// the core's own: the verb has already bound it to the caller, the device and the session).
type RecordFolders interface {
	// Live is DIR/live.json as the recorder last wrote it, with the session DIR/session.json names ("" when it names none).
	Live(dir string) (live StopAnswer, session string, err error)
	// Alive says whether the recorder process of DIR/recorder.pid still runs; known is false when the folder does not say.
	Alive(dir string) (alive, known bool)
	// Stop asks the recorder to end and returns its summary: a take that had already ended answers its own summary (already).
	// A recorder that died without one answers what is on disk (recovered). A stop that cannot be proved to be of the take's
	// own recorder, or that times out after SIGTERM through a verified pidfd, is an *OwnershipError.
	Stop(ctx context.Context, dir string, wait time.Duration) (summary StopAnswer, already bool, err error)
	// Complete says the take has ended: its completion marker commits the summary and the recorder's identity.
	Complete(dir string) bool
	// Kept says the folder holds something recorded, a frame or a video, whatever ended the take, or cannot be read: false is certain.
	Kept(dir string) bool
}
