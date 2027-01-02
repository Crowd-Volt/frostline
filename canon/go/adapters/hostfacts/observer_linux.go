package hostfacts

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"time"

	"golang.org/x/sys/unix"

	"frostline/adapters/ctrl"
	"frostline/adapters/frames"
	"frostline/adapters/guest/validated"
	"frostline/adapters/pyruntime"
	"frostline/domain/model"
	"frostline/domain/observe"
	"frostline/ports"
)

// observer is ports.Observer on one device's pinned observation session.
type observer struct {
	session *ObservationSession
	app     *AppLife
	book    StateBook // the record of the session as it is now; nil: as it was when the call began
}

// OpenObserver returns the opener of the observation verbs that wait: the device's session read from the host's records, pinned, and
// its resident identified, for one call.
func OpenObserver(state string, uid uint32, owners LiveBook) ports.ObserverOpener {
	return func(ctx context.Context, device model.DeviceID) (ports.Observer, error) {
		session, err := OpenObservation(ctx, state, uid, device, owners)
		if err != nil {
			return nil, ClassifyRead(err)
		}
		return observer{session: session, app: session.life(owners), book: owners}, nil
	}
}

func (o observer) Geometry() model.Geometry { return o.session.Geometry() }

func (o observer) TimeScale() int64 { return max(1, int64(o.session.TimeScale())) }

func (o observer) Read(ctx context.Context, all bool) (ports.Screen, error) {
	return o.look(ctx, ctrl.Look{All: all})
}

func (o observer) Search(ctx context.Context, reader uint32) (ports.Screen, error) {
	return o.look(ctx, ctrl.Look{Reader: reader})
}

func (o observer) look(ctx context.Context, look ctrl.Look) (ports.Screen, error) {
	orientation, err := o.session.Orientation(ctx)
	if err != nil {
		return ports.Screen{}, ClassifyRead(err)
	}
	tree, app, err := o.session.trees(ctx, look)
	if err != nil {
		return ports.Screen{}, ClassifyRead(err)
	}
	if current, orientErr := o.session.Orientation(ctx); orientErr != nil || current != orientation {
		return ports.Screen{}, ClassifyRead(ctrl.ErrStale)
	}
	geometry := o.session.Geometry()
	geometry.Orientation = orientation
	var reply struct {
		Scrollers json.RawMessage `json:"scrollers"`
		RunMS     float64         `json:"run_ms"`
	}
	_ = json.Unmarshal(tree.Reply(), &reply)
	var scrollers []observe.Scroller
	_ = json.Unmarshal(reply.Scrollers, &scrollers) // a scroll view the observer wrote badly is one the search does not use
	return ports.Screen{Nodes: tree.Nodes(), Scrollers: scrollers, Locator: tree.LocatorNodes(), Cut: tree.Cut(), Sheet: tree.SystemSheet(), App: app, Geometry: geometry,
		Orientation: orientation, RunMS: reply.RunMS}, nil
}

func (o observer) Hits(ctx context.Context, ids []observe.NodeID) (map[observe.NodeID]ports.Hit, error) {
	mailbox, closeMailbox, err := o.session.openMailbox(ctx)
	if err != nil {
		return nil, ClassifyRead(err)
	}
	defer closeMailbox()
	names := make([]string, len(ids))
	for i, id := range ids {
		names[i] = strconv.Itoa(int(id))
	}
	reply, err := mailbox.Command(ctx, "hitnodes", strings.Join(names, ","), 4*time.Second)
	if err != nil {
		return nil, fmt.Errorf("ask the hit test: %w", err)
	}
	return decodeHits(reply)
}

// decodeHits reads the observer's answer to the hit test (hitnodes, runtime/app-runner/text_input.m).
func decodeHits(reply []byte) (map[observe.NodeID]ports.Hit, error) {
	var answer struct {
		Hits   map[string]json.RawMessage `json:"hits"`
		Status string                     `json:"status"`
	}
	if json.Unmarshal(reply, &answer) != nil || answer.Status != "ok" {
		return nil, errors.New("the observer has no hit test")
	}
	out := make(map[observe.NodeID]ports.Hit, len(answer.Hits))
	for key, raw := range answer.Hits {
		id, convErr := strconv.Atoi(key)
		var hit struct {
			Hit   *bool  `json:"hit"`
			By    *int64 `json:"hit_by"`
			Rest  *bool  `json:"rest"`
			Press *struct {
				X      *float64 `json:"x"`
				Y      *float64 `json:"y"`
				Down   *float64 `json:"down_ms"`
				Why    string   `json:"why"`
				Coming string   `json:"coming"`
				Clear  bool     `json:"clear"`
				Page   bool     `json:"page"`
			} `json:"press"`
			ByCls string `json:"hit_by_cls"`
			Held  int64  `json:"held_ms"`
			Off   bool   `json:"off"`
		}
		if convErr == nil && json.Unmarshal(raw, &hit) == nil {
			answer := ports.Hit{Hit: hit.Hit, By: hit.By, ByCls: hit.ByCls, Rest: hit.Rest, Held: time.Duration(max(hit.Held, 0)) * time.Millisecond, Off: hit.Off}
			if p := hit.Press; p != nil && p.X != nil && p.Y != nil && p.Down != nil {
				answer.Press = &ports.Press{X: *p.X, Y: *p.Y, Down: time.Duration(*p.Down * float64(time.Millisecond)), Why: p.Why, Clear: p.Clear && p.Why == "" && !p.Page, Page: p.Page, Coming: p.Coming}
			}
			out[observe.NodeID(id)] = answer //nolint:gosec // a node index of one tree
		}
	}
	return out, nil
}

func (o observer) Activity(ctx context.Context) (uint64, bool) {
	record, ok := o.ActivityRecord(ctx)
	return record.Count, ok
}

func (o observer) ActivityRecord(ctx context.Context) (observe.ActivityRead, bool) {
	activity, ok := o.activity(ctx)
	if !ok {
		return observe.ActivityRead{}, false
	}
	return observe.ActivityOf(activity.Evidence), true
}

func (o observer) activity(ctx context.Context) (frames.Activity, bool) {
	return readActivity(ctx, o.session.state, o.session.uid, &o.session.session)
}

// ActivityReader reads a device's display activity record (its count and last damage box) for a tap's settle, whose own samples
// are pixel captures: --expect-change looks at the picture when the record says that something was drawn.
func ActivityReader(state string, uid uint32, session *ControlSession) func(context.Context) (model.Activity, bool) {
	return func(ctx context.Context) (model.Activity, bool) {
		activity, ok := readActivity(ctx, state, uid, session)
		return activity.Evidence, ok
	}
}

// readActivity is the display's activity record now; false when it cannot be read.
func readActivity(ctx context.Context, state string, uid uint32, session *ControlSession) (frames.Activity, bool) {
	dir, err := OpenFrames(ctx, state, uid, session)
	if err != nil {
		return frames.Activity{}, false
	}
	defer func() { _ = dir.Close() }()
	activity, err := frames.ReadActivity(ctx, dir, session.Geometry.Width, session.Geometry.Height)
	if err != nil || activity.Evidence.Count < 0 {
		return frames.Activity{}, false
	}
	return activity, true
}

// LastChangeAge maps the record's time onto the host's clock as the tap's quiet wait does: a device that runs at another rate has no
// cheap comparison, and a time in the future is no age.
func (o observer) LastChangeAge(ctx context.Context) (time.Duration, bool) {
	activity, ok := o.activity(ctx)
	if !ok {
		return 0, false
	}
	return o.session.age(activity.At)
}

// Presented is the display's presentation count and how long ago it last presented a changed frame (aged false when that cannot
// be told, as LastChangeAge); ok false when the record cannot be read. `look --now` answers with it.
func (s *ObservationSession) Presented(ctx context.Context) (count uint64, age time.Duration, aged, ok bool) {
	activity, read := readActivity(ctx, s.state, s.uid, &s.session)
	if !read {
		return 0, 0, false, false
	}
	age, aged = s.age(activity.At)
	return uint64(activity.Evidence.Count), age, aged, true //nolint:gosec // checked non-negative by readActivity
}

// age is how long ago the device's monotonic time at was, on the host's clock.
func (s *ObservationSession) age(at model.MonotonicNS) (time.Duration, bool) {
	clock := pyruntime.ClockReads{}.Map(s.session.Control(s.uid))
	if s.session.TimeScale != 1 || clock.Rate() != 1 || at <= 0 {
		return 0, false
	}
	changed, mapped := clock.HostTime(at)
	if !mapped {
		return 0, false
	}
	var now unix.Timespec
	if unix.ClockGettime(unix.CLOCK_MONOTONIC, &now) != nil {
		return 0, false
	}
	host := model.MonotonicNS(now.Nano())
	return time.Duration(host - min(changed, host)), true
}

// AnimationPending reads the display host's animation-pending record. A folder that cannot be opened is "pending": unknown is never
// "no animation".
func (o observer) AnimationPending(ctx context.Context) bool {
	dir, err := OpenFrames(ctx, o.session.state, o.session.uid, &o.session.session)
	if err != nil {
		return true
	}
	defer func() { _ = dir.Close() }()
	return frames.ReadAnimationPending(ctx, dir)
}

// RenderPending reads the app's Metal record (frames.ReadRenderPending): first-frame work started and not shown yet, and the count
// of such episodes. known is false when the folder or the record cannot be read; the caller then judges the pixels alone.
func (o observer) RenderPending(ctx context.Context) (pending bool, seq uint64, known bool) {
	dir, err := OpenFrames(ctx, o.session.state, o.session.uid, &o.session.session)
	if err != nil {
		return false, 0, false
	}
	defer func() { _ = dir.Close() }()
	record, ok := frames.ReadRenderPending(ctx, dir)
	return record.Pending, record.Seq, ok
}

func (o observer) ForwardsDown(ctx context.Context) []string {
	if ctx.Err() != nil {
		return nil
	}
	return ForwardsDown(ForwardFolder(o.session.state, string(o.session.device)), string(o.session.session.ID), time.Now())
}

func (o observer) AwaitPresent(ctx context.Context, after uint64, wait time.Duration) error {
	ms := min(max(wait.Milliseconds(), 1), 1000)
	_, err := o.session.WaitPresent(ctx, validatedCount(after), uint16(ms)) //nolint:gosec // 1..1000
	if err != nil {
		return ClassifyRead(err)
	}
	return nil
}

func (o observer) Tiles(ctx context.Context, whole bool) (observe.Hashes, observe.Grid, error) {
	capture, err := o.session.Capture(ctx, ctrl.CaptureOptions{TimeoutMS: 500})
	if err != nil {
		return observe.Hashes{}, observe.Grid{}, ClassifyRead(err)
	}
	geometry := o.session.Geometry()
	grid := observe.Grid{Width: int(geometry.Width), Height: int(geometry.Height), StartRow: observe.StatusRowsOf(geometry.Width, geometry.Height)}
	if whole {
		grid.StartRow = 0
	}
	tiles, err := frames.ReadStillTiles(&capture.Pixels, geometry, whole)
	if err != nil {
		return observe.Hashes{}, observe.Grid{}, fmt.Errorf("hash the frame: %w", err)
	}
	return observe.Hashes{Tiles: tiles.Hashes(), Cells: tiles.Cells()}, grid, nil
}

func (o observer) Frame(ctx context.Context) (ports.Pixels, error) {
	capture, err := o.session.Capture(ctx, ctrl.CaptureOptions{TimeoutMS: 500})
	if err != nil {
		return ports.Pixels{}, ClassifyRead(err)
	}
	pixels, ok := capture.Pixels.Value()
	if !ok {
		return ports.Pixels{}, errors.New("the frame was not checked")
	}
	raw, err := io.ReadAll(pixels.Reader())
	if err != nil {
		return ports.Pixels{}, fmt.Errorf("read the frame: %w", err)
	}
	size := pixels.Size()
	stands, err := o.session.Orientation(ctx) // after the capture: the display says it before the first picture that is turned so
	if err != nil {
		stands = 0
	}
	return ports.Pixels{RGBA: raw, Width: size.X, Height: size.Y, Media: capture.Receipt.RenderMedia, Orientation: stands}, nil
}

func (o observer) PNG(ctx context.Context) ([]byte, error) {
	sample, err := o.session.CapturePNG(ctx, ctrl.CaptureOptions{TimeoutMS: 1500}, false)
	if err != nil {
		return nil, ClassifyRead(err)
	}
	image, ok := sample.Image.Value()
	if !ok {
		return nil, errors.New("the screenshot was not checked")
	}
	body, err := io.ReadAll(image.Reader())
	if err != nil {
		return nil, fmt.Errorf("read the screenshot: %w", err)
	}
	return body, nil
}

func (o observer) LastAction(ctx context.Context) []byte {
	return RunDocs{Book: o.session.owners, Run: filepath.Base(o.session.session.Run)}.LastAction(ctx)
}

// KeepEvidence writes name under the run's expect folder (created when it is missing) and returns its path on the host.
func (o observer) KeepEvidence(name string, body []byte) (string, error) {
	return o.session.SaveEvidence(name, body)
}

func (o observer) App() ports.AppLife { return o.app }

func (o observer) AppExited(ctx context.Context) (exited bool, record []byte) {
	exit, app := readAppExit(ctx, &o.session.session)
	if app == appUnknown && o.book != nil { // its process is gone: it may have ended since this call read the record, and how is in there now
		now, err := ReadControlSession(ctx, o.session.state, o.session.uid, o.session.device, o.book)
		if err == nil && sameLaunch(&now, &o.session.session) {
			exit, app = readAppExit(ctx, &now)
		}
	}
	return app == appGone, []byte(exit.Record)
}

func (o observer) Check(ctx context.Context) error {
	if err := o.session.Check(ctx); err != nil {
		return ClassifyRead(err)
	}
	return nil
}

// stallReport is what the resident adds to a read that timed out.
type stallReport struct {
	QueuedMS  *float64 `json:"queued_ms"`
	ReadState string   `json:"read_state"`
	WaitedMS  float64  `json:"waited_ms"`
}

// ClassifyRead says why a read of the screen did not answer, as a *ports.ReadError.
func ClassifyRead(err error) error {
	if err == nil {
		return nil
	}
	var typed *ports.ReadError
	if errors.As(err, &typed) {
		return err
	}
	var remote *ctrl.RemoteError
	_ = errors.As(err, &remote)
	code := ""
	if remote != nil {
		code = remote.Code
	}
	var relaunch *RelaunchError
	failure := &ports.ReadError{Cause: err}
	switch {
	case errors.Is(err, ErrNoControlSocket):
		failure.Kind = ports.ReadNoSocket
	case errors.As(err, &relaunch) && relaunch.Abandoned:
		failure.Kind = ports.ReadRelaunchLeft
	case errors.As(err, &relaunch):
		failure.Kind = ports.ReadRelaunching
	case errors.Is(err, ErrNoControlSession), code == "no-session":
		failure.Kind = ports.ReadNoSession
	case errors.Is(err, ctrl.ErrStale), code == "stale-session", code == "stale":
		failure.Kind = ports.ReadStale
	case code == "timeout":
		failure.Kind = ports.ReadTimedOut
		var report stallReport
		if remote != nil && json.Unmarshal(remote.Data, &report) == nil {
			switch report.ReadState {
			case "no-pickup", "queued", "blocked", "walking":
				failure.Kind, failure.State, failure.WaitedMS = ports.ReadStalled, report.ReadState, report.WaitedMS
				if report.QueuedMS != nil {
					failure.QueuedMS, failure.HasQueued = *report.QueuedMS, true
				}
			}
		}
	// A deadline that cuts a read off reaches here as what it did to the socket, never as the context's own error: the
	// connection's deadline fired, or the context's end closed the connection under the read.
	case errors.Is(err, context.DeadlineExceeded), errors.Is(err, os.ErrDeadlineExceeded), errors.Is(err, net.ErrClosed):
		failure.Kind = ports.ReadTimedOut
	}
	return failure
}

func validatedCount(count uint64) validated.PresentCount { return validated.PresentCount(count) }
