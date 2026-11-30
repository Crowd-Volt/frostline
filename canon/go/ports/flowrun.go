package ports

import (
	"context"
	"errors"
	"io"
	"os"
)

// ErrFlowNotCommitted is a flow whose last admission check failed: the engine did not start.
var ErrFlowNotCommitted = errors.New("the call's last check failed; nothing was started")

// FlowStep is one run of the flow engine, the Python CLI's `flow` as the hidden step it is behind the core's verb: the folder
// of files the caller sent, the words it takes, and what the caller asked back.
type FlowStep struct {
	Env    map[string]string
	Stdin  io.Reader // the flow's environment values, as the engine's env file on standard input; nil for none
	Stdout io.Writer
	Stderr io.Writer
	Commit func() error // the last admission check, made right before the engine starts
	// Tree copies the flow's folder, a tar of plain folders and files, into dst: at most limit bytes, from a descriptor the caller
	// cannot change under the copy.
	Tree func(dst io.Writer, limit int64) (int64, error)
	// Account is the caller the engine runs for; "" is the service's own account.
	Account string
	Output  string // "json" or "human"
	Device  string
	// Args are the flow's own words after the verb: the file, its flags.
	Args []string
	Cols int
	// Output is a folder the caller named: WantOutput brings it back as a tar. WantPicture brings back the failure picture.
	WantOutput   bool
	WantPicture  bool
	RunOwnerOnly bool
}

// FlowRan is how the engine ended and what it left for the caller. Output and Picture are open, read-only and nameless: the run's
// folder is gone when Run returns, and whoever holds them closes them.
type FlowRan struct {
	Output  *os.File
	Picture *os.File
	// OutputSize and PictureSize are their sizes in bytes.
	OutputSize  int64
	PictureSize int64
	// Code is the engine's exit status; Started says the engine ran, so its effects may have happened.
	Code    int
	Started bool
}

// FlowRuns runs the flow engine for the core. An error with Started false means nothing ran.
type FlowRuns interface {
	Run(ctx context.Context, step *FlowStep) (FlowRan, error)
}
