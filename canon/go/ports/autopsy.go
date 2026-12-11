package ports

import "context"

// AutopsyRequest is what the autopsy engine is asked about one run the core has already resolved and checked the caller's right to
// read.
type AutopsyRequest struct {
	// RunDir is the run's folder, State the box's state folder and Runs its runs folder.
	RunDir, State, Runs string
	// Device is the device label the answer names ("solo" for the solo session).
	Device string
	// ForwardDir is the device's folder of live forwards, to name the ones that went down; empty when the caller named a run.
	ForwardDir string
	// Active is the device's session record as stored, nil when it has none. Only a run that is this session's own may name its
	// app-run and frames folders as evidence.
	Active []byte
	// Saved is the core's copy of the run's own session record (ports.RunSession), nil when the store has none: a run of an older
	// kit left it as RUN/session.json instead, which the engine reads then.
	Saved []byte
	// AppLog is the app's own log (stderr.log) in the app-run folder of the run's recorded launch, for a run that is not the
	// device's live session: pinned through the guest door (LogHost.Open), the way `frostline logs --native --run` reads it. nil when
	// the record names no launch or the log could not be pinned. The engine only reads it; the caller closes it.
	AppLog LogFile
	// Secrets are the known secret values the answer redacts.
	Secrets [][]byte
	// Human asks for the readable lines too.
	Human bool
}

// AutopsyAnswer is the engine's reply: the analysis as the JSON object it wrote, and its readable lines when asked for. A refusal
// is Error ("permission" or "not-found") and its Message.
type AutopsyAnswer struct {
	Error, Message string
	Result         []byte
	Human          []string
}

// AutopsyEngine reads a retained run, read-only, and says what killed it (adapters/autopsy: domain/autopsy over the run's folder).
type AutopsyEngine interface {
	Analyze(ctx context.Context, req *AutopsyRequest) (AutopsyAnswer, error)
}
