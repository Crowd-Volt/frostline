package ports

import (
	"context"
	"encoding/json"
	"io"
	"time"

	"frostline/domain/locator"
	"frostline/domain/model"
	"frostline/domain/observe"
)

// Screen is one read of the app's whole screen (the resident's nodes, the view services' above them, the system alert), in display
// points as the observer wrote them.
type Screen struct {
	// App is the app's own tree of this read, before the other processes' views were added: what the effect of an input compares.
	App AppTree
	Cut *observe.TreeCut
	// Sheet is the sheet of iOS's own above the app (Face ID's), or nil. It takes every touch, also where the app shows beside it.
	Sheet *observe.SystemSheet
	Nodes []observe.Node
	// Scrollers are the app's scroll views, in display points as the observer wrote them.
	Scrollers []observe.Scroller
	Locator   []locator.Node
	Geometry  model.Geometry
	// RunMS is how long the read took in the observer.
	RunMS       float64
	Orientation model.Orientation
}

// AppTree is what the effect of an input compares of the app's tree, in display points.
type AppTree interface {
	LocatorNodes() []locator.Node
	Named() []locator.Named
	Signature() [32]byte
}

// Hit is what the app's hit test says of one node: whether a touch at its centre reaches it, and the node that gets the touch when
// it is another.
type Hit struct {
	Hit *bool
	By  *int64
	// Rest says whether the node stands still where the screen read put it: nothing that holds it moves. nil: the app cannot tell.
	Rest *bool
	// Press is what the app knows of the last finger on its screen. nil: it keeps no ledger of it.
	Press *Press
	ByCls string
	// Held is how long the node has been at rest, in app time, as far as the app has watched it.
	Held time.Duration
	// Off says that the node stands still and the app takes no touches there now: Rest is false for that reason alone.
	Off bool
}

// Press is the app's word on the last finger it got: whether everything that finger started is done, so that nothing it did can
// still change the screen (runtime/app-runner/press_answer.h).
type Press struct {
	// Why is the first thing that keeps the app from saying so, "" when it says so.
	Why string
	// Coming is what that finger started and what is not there yet: page, request, timer or work. "": nothing that the app knows of.
	Coming string
	// X and Y are where the finger went down, in points of the portrait display; Down is how long before the answer that was.
	X, Y  float64
	Down  time.Duration
	Clear bool
	// Page says that a page is coming or going in one of the app's windows now, whatever Why says.
	Page bool
}

// ReadKind says why a read of the screen did not answer.
type ReadKind uint8

// The kinds of read failure.
const (
	// ReadFailed is any other failure; Cause says what.
	ReadFailed ReadKind = iota
	// ReadNoSession: the device has no current session.
	ReadNoSession
	// ReadStale: the session changed while the read ran.
	ReadStale
	// ReadNoSocket: nothing serves the device's observer socket.
	ReadNoSocket
	// ReadRelaunching: the device is relaunching.
	ReadRelaunching
	// ReadRelaunchLeft: a relaunch of the device ended before it was done, and nothing will finish it.
	ReadRelaunchLeft
	// ReadStalled: the observer did not answer; State says where the read stopped.
	ReadStalled
	// ReadTimedOut: the read took longer than it was given, with no word from the observer.
	ReadTimedOut
	// ReadNoTarget: the command is for the app under a UI test, and the test has none running.
	ReadNoTarget
	// ReadAppEnded: the app's process ended before the answer came, and nobody is left to give it.
	ReadAppEnded
)

// ReadError is a read that did not answer.
type ReadError struct {
	Cause error
	// State is where a stalled read stopped: no-pickup, queued, blocked or walking.
	State    string
	WaitedMS float64
	QueuedMS float64
	// HasQueued says QueuedMS is the observer's word.
	HasQueued bool
	Kind      ReadKind
}

func (e *ReadError) Error() string {
	if e.Cause != nil {
		return "read the screen: " + e.Cause.Error()
	}
	return "read the screen"
}

// Unwrap returns the underlying failure.
func (e *ReadError) Unwrap() error { return e.Cause }

// Pixels is the display's frame, RGBA, in display points (the status bar included).
type Pixels struct {
	RGBA          []byte
	Width, Height int
	// Media is when the device rendered this frame, in seconds of FLS1's media clock (the host's CLOCK_MONOTONIC): the
	// scene a page draws beside the picture is the one committed by then. Guest-reported; 0: not known.
	Media float64
	// Orientation is how the app stands on the panel these pixels show. Guest-reported; 0: not known.
	Orientation model.Orientation
}

// Observer is one device's screen, as the observation verbs that wait read it. It is opened for one call.
type Observer interface {
	// Geometry is the display's size.
	Geometry() model.Geometry
	// TimeScale is how many times longer than the app's own time a host second lasts (1: real time).
	TimeScale() int64
	// Read reads the whole screen, from the top.
	Read(ctx context.Context, all bool) (Screen, error)
	// Search reads the screen for a reader that looks for something that is there. reader is a number of its own: when there was no time
	// for all of the screen, its next Search goes on where that one stopped and holds only the rest (Screen.Cut.IsRest). Whoever
	// compares two reads, counts what is in one or wants to know that something is not there uses Read.
	Search(ctx context.Context, reader uint32) (Screen, error)
	// Hits asks the app's hit test about nodes.
	Hits(ctx context.Context, ids []observe.NodeID) (map[observe.NodeID]Hit, error)
	// Activity is the display's activity count, false when there is no record yet.
	Activity(ctx context.Context) (count uint64, known bool)
	// ActivityRecord is the display's activity record, the last update's damage box with it; false when there is none.
	ActivityRecord(ctx context.Context) (observe.ActivityRead, bool)
	// LastChangeAge is how long ago the display last changed by its own record's time; false when it cannot be told (no record, or a
	// device whose clock does not run at the host's rate).
	LastChangeAge(ctx context.Context) (time.Duration, bool)
	// AnimationPending says QuartzCore reports a running animation (the display host's own record). A record that cannot be read as
	// "none" is pending: a settle never ends early on it.
	AnimationPending(ctx context.Context) bool
	// ForwardsDown names the session's forwards that are down, as "forward-down: NAME" (nothing when none is).
	ForwardsDown(ctx context.Context) []string
	// AwaitPresent returns when the display presented after count, or when wait has passed (a timeout is not an error).
	AwaitPresent(ctx context.Context, after uint64, wait time.Duration) error
	// Tiles captures one frame and returns its hashes (the content grid, or the whole frame).
	Tiles(ctx context.Context, whole bool) (observe.Hashes, observe.Grid, error)
	// Frame captures one frame.
	Frame(ctx context.Context) (Pixels, error)
	// PNG captures one frame upright, as a PNG.
	PNG(ctx context.Context) ([]byte, error)
	// LastAction is the run's last-action record (what the screen showed before its last input), nil when it has none or the
	// store cannot say: a read that wants it treats both as no baseline.
	LastAction(ctx context.Context) []byte
	// KeepEvidence writes a file under the run's expect folder and returns the path it has on the host.
	KeepEvidence(name string, body []byte) (string, error)
	// AppExited says the app of the session has exited, with the supervisor's record of it (empty when there is none):
	// observe.ReadAppEnd says who ended it.
	AppExited(ctx context.Context) (exited bool, record []byte)
	// App is the life of the app the observer was opened on.
	App() AppLife
	// Check says the session is still the one the observer was opened on.
	Check(ctx context.Context) error
	// Ask sends one text command to the app's observer and returns its answer; forget removes the command and its answer once
	// read. A command that goes unanswered is a *ReadError.
	Ask(ctx context.Context, verb, argument string, wait time.Duration, forget bool) (json.RawMessage, error)
	// SetForeground asks the display host to send the app to the background (false: `device home`) or bring it back (true), and
	// returns what the host did. A host that does not answer within wait is a *ReadError.
	SetForeground(ctx context.Context, foreground bool, wait time.Duration) (SceneState, error)
	// Scene says what holds the app's scene out of sight: `device home` (its last request was the background one and the host
	// carried it out), `device lock` (the same, and the core's lock record names that request), or nothing. Anything it cannot
	// read is SceneShown.
	Scene(ctx context.Context) SceneHold
	// SceneStream opens a reader of the device's scene stream. The device's tap works only while a reader is open.
	SceneStream(ctx context.Context, form int) (SceneSource, error)
}

// SceneHold is what keeps the app's scene from the screen.
type SceneHold int

const (
	// SceneShown says the app is in the foreground (or the scene's state cannot be read).
	SceneShown SceneHold = iota
	// SceneHome says `device home` sent the app to the background.
	SceneHome
	// SceneLocked says `device lock` locked the device; the app is in the background until `device unlock`.
	SceneLocked
)

// SceneState is the display host's answer to a SetForeground request.
type SceneState struct {
	Foreground bool
	// Errno is what the host's scene update returned: 0 sent, ENOSYS a kit without the path, EAGAIN no scene yet.
	Errno int
}

// TextReader reads the text drawn on a frame: Python's OCR, Tesseract on the host.
type TextReader interface {
	// ReadText reads the frame's lines of text. fetch lets it fetch the engine on first use when the host has none; note gets that
	// progress line (nil: none).
	ReadText(ctx context.Context, frame Pixels, fetch bool, note io.Writer) ([]observe.OCRLine, error)
}

// ObserverOpener opens the observer of a device (empty: the caller's default).
type ObserverOpener func(ctx context.Context, device model.DeviceID) (Observer, error)
