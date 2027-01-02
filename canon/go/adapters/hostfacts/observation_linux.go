package hostfacts

import (
	"context"
	"errors"
	"fmt"
	"strconv"

	"frostline/adapters/ctrl"
	"frostline/adapters/ctrlchan"
	"frostline/adapters/guest"
	"frostline/adapters/guest/validated"
	"frostline/domain/model"
	"frostline/domain/observe"
	"frostline/ports"
)

// ObservationSession pins trusted host and resident identities for a read.
type ObservationSession struct {
	cut       *observe.TreeCut
	completed observe.Report
	owners    StateBook
	state     string
	device    model.DeviceID
	identity  ctrl.Identity
	control   ctrl.Client // to the session's control server, knowing what it takes
	session   ControlSession
	uid       uint32
	// displayPoints reads the display unrotated (WithDisplayPoints).
	displayPoints bool
}

// ErrNoControlSocket means the session is ready but the core cannot reach its resident control server: the core holds no
// control channel to its supervisor (a supervisor no core step started, one that ended, a core that lost its fd store), or
// the supervisor's server is not running (a supervisor that does not park, the moment between a relaunch and the new
// server). A relaunch starts a supervisor with a new channel.
var ErrNoControlSocket = errors.New("the device has no resident control socket")

// OpenObservation resolves a running session and verifies its native endpoint.
func OpenObservation(ctx context.Context, state string, uid uint32, device model.DeviceID, owners StateBook) (*ObservationSession, error) {
	session, err := ReadControlSession(ctx, state, uid, device, owners)
	if err != nil {
		return nil, err
	}
	identity, client, err := ctrl.Client{Dial: session.Endpoint.Dial, Facts: SessionFacts(owners, device, session.ID)}.Identify(ctx)
	if errors.Is(err, ctrlchan.ErrNoChannel) || errors.Is(err, ctrlchan.ErrNotServing) {
		return nil, fmt.Errorf("%w: %w", ErrNoControlSocket, err)
	}
	if err != nil {
		return nil, fmt.Errorf("identify resident observer: %w", err)
	}
	if identity.Session != session.Endpoint.Key {
		return nil, ctrl.ErrStale
	}
	return &ObservationSession{state: state, device: device, session: session, identity: identity, control: client, uid: uid, owners: owners}, nil
}

// life is the life of the app the session was opened on.
func (s *ObservationSession) life(book LiveBook) *AppLife {
	return &AppLife{Book: book, State: s.state, UID: s.uid, Device: s.device, Session: s.session}
}

// LookHistoryKey fences caller-side image history to the resident generation.
func (s *ObservationSession) LookHistoryKey() string {
	return fmt.Sprintf("%s:%s:%d", s.session.ID, s.identity.Epoch, s.identity.Generation)
}

// Owner is the session run's owner in the ownership store.

// AppScale is the host-configured application scale.
func (s *ObservationSession) AppScale() uint8 { return s.session.AppScale }

// TimeScale is the host-configured ratio of wall time to app time.
func (s *ObservationSession) TimeScale() model.TimeScale { return s.session.TimeScale }

// Geometry is the display profile in the host-issued session record.
func (s *ObservationSession) Geometry() model.Geometry { return s.session.Geometry }

// Check verifies that the trusted session and owner stayed the same.
func (s *ObservationSession) Check(ctx context.Context) error {
	if err := s.checkHost(ctx); err != nil {
		return err
	}
	identity, err := s.control.Ping(ctx)
	if err != nil {
		return fmt.Errorf("recheck resident observation session: %w", err)
	}
	if identity != s.identity {
		return ctrl.ErrStale
	}
	return nil
}

func (s *ObservationSession) checkHost(ctx context.Context) error {
	current, err := ReadControlSession(ctx, s.state, s.uid, s.device, s.owners)
	if err != nil {
		return fmt.Errorf("recheck host observation session: %w", err)
	}
	if current == s.session {
		return nil
	}
	// The supervisor writes how an app ended when it has found out, and that can be after `relaunch` has put the next app in its
	// place and said ready (MEASURED 2026-12-23: in the same second, and the tap that was reading the screen ended with
	// "the device session changed"). Only the exit of the app on the screen changes what is read here; when nobody can say which app
	// that is, the read does not go on either.
	if !sameLaunch(&current, &s.session) || !current.SameScreen(&s.session) {
		return ctrl.ErrStale
	}
	if _, app := readAppExit(ctx, &current); app != appRuns {
		return ctrl.ErrStale
	}
	return nil
}

// Tree reads the selected accessibility tree in the pinned resident generation.
func (s *ObservationSession) Tree(ctx context.Context, look ctrl.Look) (validated.Validated[validated.Tree], error) {
	client := s.control
	client.SingleConnectionFence = true
	result, err := client.Look(ctx, s.identity, look)
	if err != nil {
		return validated.Validated[validated.Tree]{}, fmt.Errorf("read resident tree: %w", err)
	}
	value, err := guest.ValidateTree(result)
	if err != nil {
		return validated.Validated[validated.Tree]{}, fmt.Errorf("validate resident tree: %w", err)
	}
	if checkErr := s.checkHost(ctx); checkErr != nil {
		return validated.Validated[validated.Tree]{}, checkErr
	}
	return value, nil
}

// FullTree is the resident's tree completed the way the app's whole screen is: the trees of the view-service processes that
// draw above it (placed where the app hosts them, marked where the app covers them) and the system alert. It is in display
// points, as the resident read is. all and hit are the resident read's options and also the hosted reads'.
func (s *ObservationSession) FullTree(ctx context.Context, all, hit bool) (validated.Tree, error) {
	full, _, err := s.trees(ctx, ctrl.Look{All: all, Hit: hit})
	return full, err
}

// trees is FullTree, and the resident's own tree it began with.
func (s *ObservationSession) trees(ctx context.Context, look ctrl.Look) (full, app validated.Tree, err error) {
	resident, err := s.Tree(ctx, look)
	if err != nil {
		return validated.Tree{}, validated.Tree{}, err
	}
	checked, ok := resident.Value()
	if !ok {
		return validated.Tree{}, validated.Tree{}, guest.ErrInvalidTree
	}
	mailbox, closeMailbox, err := s.openMailbox(ctx)
	if err != nil {
		return validated.Tree{}, validated.Tree{}, err
	}
	defer closeMailbox()
	full, s.completed = mailbox.Complete(ctx, &checked, hostedLook(look))
	if ctxErr := ctx.Err(); ctxErr != nil {
		return validated.Tree{}, validated.Tree{}, fmt.Errorf("read full tree: %w", ctxErr)
	}
	return full, checked, nil
}

// hostedLook is a look as the hosted processes' observers read it (text_input.m, verb "tree"); the mailbox adds how long it waits.
func hostedLook(look ctrl.Look) string {
	arg := ""
	if look.All {
		arg = "all"
	}
	if look.Hit {
		arg += " hit"
	}
	if look.Reader != 0 {
		arg += " on=" + strconv.FormatUint(uint64(look.Reader), 10)
	}
	return arg
}

// Completed says what the last full read added (hosted processes, placement, occlusion).
func (s *ObservationSession) Completed() observe.Report { return s.completed }

// Labels summarizes the tree in the interface coordinate space.
func (s *ObservationSession) Labels(ctx context.Context, opts observe.LabelOptions) (observe.LabelSummary, model.Geometry, error) {
	tree, geometry, err := s.uprightTree(ctx, !opts.Raw) // the default look drops what a sheet or another view covers: it needs the hit test
	if err != nil {
		return observe.LabelSummary{}, model.Geometry{}, err
	}
	opts.Width, opts.Height = int(geometry.Width), int(geometry.Height)
	opts.Orientation = geometry.Orientation
	return tree.Labels(opts), geometry, nil
}

// MatchLabels reads a current, generation-fenced sample of visible labels.
func (s *ObservationSession) MatchLabels(ctx context.Context, label string, contains bool) ([]observe.LabelMatch, error) {
	tree, geometry, err := s.uprightTree(ctx, false)
	if err != nil {
		return nil, err
	}
	return tree.MatchLabels(label, contains, observe.LabelOptions{
		Width: int(geometry.Width), Height: int(geometry.Height), Orientation: geometry.Orientation,
	}), nil
}

// DisplayGeometry is the display profile in the interface orientation, without
// reading the accessibility tree. A look that skips the tree uses it for the
// screen's size.
func (s *ObservationSession) DisplayGeometry(ctx context.Context) (model.Geometry, error) {
	orientation, err := s.Orientation(ctx)
	if err != nil {
		return model.Geometry{}, err
	}
	geometry := s.Geometry()
	geometry.Orientation = orientation
	return geometry, nil
}

func (s *ObservationSession) uprightTree(ctx context.Context, hit bool) (validated.Tree, model.Geometry, error) {
	orientation, err := s.Orientation(ctx)
	if err != nil {
		return validated.Tree{}, model.Geometry{}, err
	}
	tree, err := s.FullTree(ctx, false, hit)
	if err != nil {
		return validated.Tree{}, model.Geometry{}, err
	}
	current, err := s.Orientation(ctx)
	if err != nil {
		return validated.Tree{}, model.Geometry{}, err
	}
	if orientation != current {
		return validated.Tree{}, model.Geometry{}, ctrl.ErrStale
	}
	geometry := s.Geometry()
	geometry.Orientation = orientation
	s.cut = tree.Cut()
	return tree, geometry, nil
}

// TreeCut says what the tree of the last read left out (nil for a whole screen).
func (s *ObservationSession) TreeCut() *observe.TreeCut { return s.cut }

// WaitPresent waits for a new presentation in the pinned resident generation.
// An unset result means the resident wait ended without a new presentation.
func (s *ObservationSession) WaitPresent(ctx context.Context, after validated.PresentCount, timeoutMS uint16) (validated.Validated[validated.Presentation], error) {
	client := s.control
	client.SingleConnectionFence = true
	count, err := client.PresentWait(ctx, s.identity, uint64(after), timeoutMS)
	if err != nil {
		return validated.Validated[validated.Presentation]{}, fmt.Errorf("wait for resident presentation: %w", err)
	}
	if checkErr := s.checkHost(ctx); checkErr != nil {
		return validated.Validated[validated.Presentation]{}, checkErr
	}
	value, err := guest.ValidatePresentation(count, after)
	if err != nil {
		return validated.Validated[validated.Presentation]{}, fmt.Errorf("validate resident presentation: %w", err)
	}
	return value, nil
}

// standing says the clock is held and nothing is stepping it, so the screen is the frame on it until the next step.
func standing(hold ports.Hold, held bool) bool {
	return held && (hold.State == "frozen" || hold.State == "paused")
}

// Capture reads a sealed resident frame in the pinned generation. On a device standing still (frozen, or a paused take) it
// is the frame on screen; a native-scale one is rendered from the held moment.
func (s *ObservationSession) Capture(ctx context.Context, opts ctrl.CaptureOptions) (ctrl.Capture, error) {
	take := func(ctx context.Context) (ctrl.Capture, error) {
		return ctrl.CaptureFrame(ctx, s.control.AttachmentExchange(ReceiveControlAttachment), s.identity, model.DeviceID(s.session.ID), opts)
	}
	if standing(HeldClock(&s.session, s.uid)) {
		if opts.Native {
			shot := take
			take = func(ctx context.Context) (ctrl.Capture, error) { return standingShot(ctx, s.renderHeld, shot) }
		} else {
			opts.Held = true
		}
	}
	if s.session.NoWindow && opts.Native { // the native lane draws no screen that never was: ask for the one that is, first
		native := take
		take = func(ctx context.Context) (ctrl.Capture, error) {
			_, err := ctrl.CaptureFrame(ctx, s.control.AttachmentExchange(ReceiveControlAttachment), s.identity, model.DeviceID(s.session.ID), ctrl.CaptureOptions{TimeoutMS: opts.TimeoutMS})
			if neverDrawn(err) {
				return ctrl.Capture{}, err //nolint:wrapcheck // the caller wraps it
			}
			return native(ctx)
		}
	}
	capture, err := take(ctx)
	if s.session.NoWindow && neverDrawn(err) {
		capture, err = s.blackScreen(ctx, opts)
	}
	if err != nil {
		return ctrl.Capture{}, fmt.Errorf("capture resident framebuffer: %w", err)
	}
	if checkErr := s.checkHost(ctx); checkErr != nil {
		return ctrl.Capture{}, checkErr
	}
	return capture, nil
}

// PNGSample binds the encoded screenshot to its host capture receipt.
type PNGSample struct {
	Receipt     ctrl.CaptureReceipt
	Image       validated.Validated[validated.PNG]
	Orientation model.Orientation
}

// CapturePNG captures and encodes a screenshot within the pinned scope.
func (s *ObservationSession) CapturePNG(ctx context.Context, opts ctrl.CaptureOptions, alpha bool) (PNGSample, error) {
	orientation, err := s.Orientation(ctx)
	if err != nil {
		return PNGSample{}, err
	}
	capture, err := s.Capture(ctx, opts)
	if err != nil {
		return PNGSample{}, err
	}
	current, err := s.Orientation(ctx)
	if err != nil {
		return PNGSample{}, err
	}
	if current != orientation {
		return PNGSample{}, ctrl.ErrStale
	}
	if opts.Native && capture.Receipt.Scale == 0 {
		capture.Receipt.Scale = s.session.AppScale // rendered at the app's own scale, which the host record carries
	}
	image, err := guest.EncodeUprightCapturePNG(ctx, &capture.Pixels, capture.Receipt.CapturedAt, alpha, orientation)
	if err != nil {
		return PNGSample{}, fmt.Errorf("encode resident screenshot: %w", err)
	}
	if checkErr := s.Check(ctx); checkErr != nil {
		return PNGSample{}, checkErr
	}
	return PNGSample{Image: image, Receipt: capture.Receipt, Orientation: orientation}, nil
}
