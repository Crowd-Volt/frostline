package main

import (
	"context"
	"crypto/sha256"
	"encoding/binary"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"math"
	"path/filepath"
	"strconv"
	"sync"
	"time"

	"frostline/adapters/ctrl"
	"frostline/adapters/frames"
	"frostline/adapters/guest"
	"frostline/adapters/guest/validated"
	"frostline/adapters/hostfacts"
	"frostline/adapters/sqlite"
	"frostline/api/local"
	"frostline/domain/budget"
	"frostline/domain/model"
	"frostline/ports"
	"frostline/schema"
	"frostline/service"
	"frostline/service/journal"
	"frostline/service/tap"
	inputverbs "frostline/service/verbs/input"
	observeverbs "frostline/service/verbs/observe"
)

const soloTapDevice model.DeviceID = "@solo"

type nativeTap struct {
	inputs      sync.Map // device -> model.MonotonicNS of its last tap's injection, for the pixel watch
	connections ctrl.Pool[hostfacts.ControlEndpoint]
	store       *sqlite.Store
	state       string
	owner       model.Owner
	clock       hostfacts.Monotonic
	uid         uint32
}

// configureNativeTap composes the journal and handlers when the installed schema declares them.
func configureNativeTap(ctx context.Context, cfg *service.Config, catalog *schema.Catalog, store *sqlite.Store, home, state string,
	uid uint32, owner model.Owner, pages *service.PageSlot) (func() error, error) {
	tapVerb, hasTap := catalog.Verbs["tap"]
	_, hasReceipt := catalog.Verbs["receipt"]
	tapEnabled := hasTap && tapVerb.Impl == string(service.ImplGo)
	inputs := inputverbs.Native(catalog)
	if !hasReceipt && !tapEnabled && len(inputs) == 0 {
		return func() error { return nil }, nil
	}
	clock, err := hostfacts.NewMonotonic()
	if err != nil {
		return nil, err
	}
	native := &nativeTap{store: store, clock: clock, state: state, owner: owner, uid: uid}
	log := journal.New(store, clock)
	// Reconcile on the boot-fenced database before serving any new input.
	if _, err := log.Reconcile(ctx, native.openRequestLog); err != nil {
		return nil, err
	}
	if cfg.Handlers == nil {
		cfg.Handlers = make(map[string]service.Handler)
	}
	if cfg.Decoders == nil {
		cfg.Decoders = make(map[string]service.ArgsDecoder)
	}
	if tapEnabled {
		cfg.Handlers["tap"] = service.TapHandler(tap.New(log, clock), native.target, service.TapFallback(cfg.Legacy, cfg.Log))
		if cfg.Routes == nil {
			cfg.Routes = make(map[string]func(service.Args, bool, map[string]string) (service.Impl, error))
		}
		cfg.Routes["tap"] = service.TapRoute
		cfg.Decoders["tap"] = service.SchemaDecoder(catalog, "tap")
	}
	inputverbs.New(tap.New(log, clock), native.inputTarget, hostfacts.OpenObserver(state, uid, store), &observeverbs.Verbs{Open: hostfacts.OpenObserver(state, uid, store), Clock: observeverbs.RealClock()}, cfg.Log).WithTyping(inputverbs.Typing{Open: hostfacts.OpenTypist(state, uid, store), Controlled: hostfacts.ControlledFieldClasses(home)}).Register(cfg, catalog, inputs, pages)
	if hasReceipt {
		cfg.Handlers["receipt"] = service.ReceiptHandler(log)
		cfg.Decoders["receipt"] = service.SchemaDecoder(catalog, "receipt")
	}
	return native.close, nil
}

func (n *nativeTap) openRequestLog(ctx context.Context, owner model.Owner, scope ports.Scope) (ports.RequestLog, error) {
	device := scope.Session.DeviceID
	if device == soloTapDevice {
		device = ""
	}
	session, err := hostfacts.ReadControlSession(ctx, n.state, n.uid, device, n.store)
	if err != nil {
		return nil, fmt.Errorf("read request log session: %w", err)
	}
	return &ctrl.TapDevice{Client: ctrl.Client{Dial: session.Endpoint.Dial}, Scope: scope, Owner: owner}, nil
}

func (n *nativeTap) close() error {
	n.connections.Close()
	return nil
}

// noteInput records that a tap is about to be injected on device.
func (n *nativeTap) noteInput(device model.DeviceID) { n.inputs.Store(device, n.clock.Now()) }

// lastInput is when this core last injected an input on device. One it did not send (Python's type) is not known: the pixel
// watch is then not used.
func (n *nativeTap) lastInput(device model.DeviceID) (model.MonotonicNS, bool) {
	at, ok := n.inputs.Load(device)
	if !ok {
		return 0, false
	}
	return at.(model.MonotonicNS), true //nolint:forcetypeassert // only noteInput stores
}

func (n *nativeTap) target(ctx context.Context, call *service.Call) (tap.Call, error) {
	return n.open(ctx, call, func(hostfacts.FrameStep) error {
		// A take or a freeze holds the device clock: the app cannot answer a tree read until it steps on, so the Python tap
		// queues the plan for the next step at once (lab 3 v181) instead of waiting out the 10 s read.
		return &service.TapFallbackError{Why: "frame-step", Err: errors.New("a frame-step take holds the device clock")}
	})
}

// inputTarget is the target of `swipe` and `key`: the same admitted call, with a held clock queued into rather than refused.
func (n *nativeTap) inputTarget(ctx context.Context, call *service.Call) (inputverbs.Device, error) {
	var held *inputverbs.HeldClock
	admitted, err := n.open(ctx, call, func(step hostfacts.FrameStep) error {
		held = &inputverbs.HeldClock{ID: step.ID, State: step.State, Step: step.Step}
		return nil
	})
	if err != nil {
		return inputverbs.Device{}, err
	}
	backend, isControl := admitted.Device.(*ctrl.TapDevice)
	records, keepsRecords := admitted.Records.(*runRecords)
	if !isControl || !keepsRecords {
		return inputverbs.Device{}, errors.New("input needs the control receiver")
	}
	return inputverbs.Device{Call: admitted, Held: held, Keys: records, Outdated: !backend.Client.TakesPlans(), Send: func(steps []byte, await time.Duration, salt []byte) (ports.Device, string) {
		return &ctrl.GestureDevice{TapDevice: backend, Steps: steps, Await: await, Salt: salt}, ctrl.StepsDigest(steps, salt...)
	}, ExpireRefs: hostfacts.RefsExpirer(&records.session, model.DeviceID(call.Device))}, nil
}

func (r *runRecords) HeldKeys(context.Context) []byte {
	data, err := hostfacts.ReadRunFile(&r.session, hostfacts.HeldKeysRecord)
	if err != nil {
		return nil
	}
	return data
}

func (r *runRecords) KeepHeldKeys(_ context.Context, record []byte) error {
	return hostfacts.WriteRunFile(&r.session, hostfacts.HeldKeysRecord, record)
}

func (n *nativeTap) open(ctx context.Context, call *service.Call, onHeld func(hostfacts.FrameStep) error) (tap.Call, error) {
	device := model.DeviceID(call.Device)
	session, err := hostfacts.ReadControlSession(ctx, n.state, n.uid, device, n.store)
	if errors.Is(err, hostfacts.ErrNoControlSession) {
		return tap.Call{}, &service.TapNoSession{Device: device}
	}
	if err != nil {
		return tap.Call{}, fmt.Errorf("tap session: %w", err)
	}
	sessionOwner := session.Owner
	role := call.Principal.Role
	if sessionOwner != "" && sessionOwner != model.Owner(call.Principal.Account) && role != local.RoleRoot && role != local.RoleService {
		return tap.Call{}, model.Fail(model.CodeDenied, model.StagePlan, model.EffectNone, "device is private to its owner")
	}
	if sessionOwner == "" {
		sessionOwner = n.owner
	}
	if step, held := hostfacts.FrameStepHeld(&session, n.uid); held {
		if refused := onHeld(step); refused != nil {
			return tap.Call{}, refused
		}
	}
	client := n.connections.Client(device, session.Endpoint, session.Endpoint.Dial)
	id, err := client.ConnectedIdentity(ctx)
	if err != nil || id.Session != session.Endpoint.Key || id.Generation > math.MaxInt64 {
		return tap.Call{}, journal.Stale()
	}
	client = client.Bind(id)
	receiver := model.ReceiverIdentity{Epoch: model.ReceiverEpoch(id.Epoch), Generation: model.Generation(id.Generation)} //nolint:gosec // generation checked above
	key := device
	if key == "" {
		key = soloTapDevice
	}
	snapshot, err := n.admit(ctx, key, sessionOwner, epochOf(id.Session, receiver.Generation), session.TimeScale)
	if err != nil {
		return tap.Call{}, err
	}
	scope := ports.Scope{Session: snapshot.Session, AppEpoch: snapshot.AppEpoch}
	watcher := &tapEvidence{native: n, device: device, session: session, client: client, identity: id,
		tapReady: call.Env["FROSTLINE_TAP_READY"] != "0", ready: &tap.Ready{}, displayPoints: call.Env["FROSTLINE_INTERFACE_COORDS"] == "0"}
	session.Geometry.Orientation = watcher.adoptOrientation(ctx)
	backend := &ctrl.TapDevice{Client: client, Scope: scope, Receiver: receiver,
		Owner: model.Owner(call.Principal.Account), Clock: n.clock, Observer: watcher}
	recheck := func(ctx context.Context) error {
		if err := call.Commit(); err != nil {
			return model.Fail(model.CodeDenied, model.StagePlan, model.EffectNone, "tap authority changed")
		}
		latest, readErr := hostfacts.ReadControlSession(ctx, n.state, n.uid, device, n.store)
		if readErr != nil || latest.Endpoint != session.Endpoint || latest.Owner != session.Owner || latest.Frames != session.Frames || latest.Run != session.Run {
			return journal.Stale()
		}
		live, found, loadErr := n.store.Load(ctx, key)
		if loadErr != nil || !found || live != snapshot {
			return journal.Stale()
		}
		return nil
	}
	limit := time.Minute
	if deadline, ok := ctx.Deadline(); ok {
		limit = max(0, time.Until(deadline))
	}
	// Opt-in (/etc/frostline/cpu-burst): the device may use every host CPU while a verb that waits for the screen runs; the handler
	// starts the hold after the target is resolved and ends it on every path.
	hold := func() func() {
		read := func() ([]byte, bool, error) {
			// the hold ends after the verb: its read outlives the call's context, bounded on its own
			readCtx, cancel := context.WithTimeout(context.WithoutCancel(ctx), 5*time.Second)
			defer cancel()
			return n.store.SessionDoc(readCtx, sessionKey(device))
		}
		burst, _ := hostfacts.BeginCPUBurst(&session, n.uid, read)
		return func() { burst.End(n.uid) }
	}
	return tap.Call{Hold: hold, Ready: watcher.ready, Device: backend, Recheck: recheck, Resolve: watcher.resolveTarget, BeforeInject: watcher.consumeReference,
		Screen: watcher.readScreen, PixelsChanged: watcher.pixelsChanged, Run: filepath.Base(session.Run), Owner: backend.Owner, Snapshot: snapshot,
		Receiver: receiver, Geometry: session.Geometry, Mode: model.ModeControl, Render: ports.RenderOnDemand,
		Budget: model.Budget{Deadline: budget.Add(n.clock.Now(), model.HostDurationNS(limit))}, Records: &runRecords{session: session}}, nil
}

func epochOf(key ctrl.SessionKey, generation model.Generation) model.AppEpoch {
	sum := sha256.Sum256([]byte(string(key) + ":" + strconv.FormatInt(int64(generation), 10)))
	return model.AppEpoch(binary.LittleEndian.Uint64(sum[:]) & math.MaxInt64) //nolint:gosec // sign bit cleared
}

// admit projects host-issued session identity onto the monotonic store generation.
func (n *nativeTap) admit(ctx context.Context, device model.DeviceID, owner model.Owner, epoch model.AppEpoch, scale model.TimeScale) (model.Snapshot, error) {
	for range 5 {
		prior, found, err := n.store.Load(ctx, device)
		if err != nil {
			return model.Snapshot{}, fmt.Errorf("load tap snapshot: %w", err)
		}
		if found && prior.Phase == model.PhaseReady && prior.Owner == owner && prior.AppEpoch == epoch {
			return prior, nil
		}
		next := model.Snapshot{Session: model.SessionKey{DeviceID: device, Generation: 1}, Revision: 1,
			Owner: owner, Phase: model.PhaseReady, AppEpoch: epoch, TimeScale: scale}
		var expected *model.Snapshot
		if found {
			expected = &prior
			next.Revision, next.Session.Generation = prior.Revision+1, prior.Session.Generation
			switch {
			case prior.Phase.Terminal():
				next.Session.Generation++
				next.Phase, next.AppEpoch = model.PhaseClaimed, 0
			case prior.Phase == model.PhaseClaimed && prior.Owner == owner:
				// The prior iteration published this new generation.
			default:
				next = prior
				next.Revision++
				next.Phase = model.PhaseEnded
			}
		}
		swapped, swapErr := n.store.CompareAndSwap(ctx, expected, &next)
		if swapErr != nil {
			return model.Snapshot{}, fmt.Errorf("publish tap snapshot: %w", swapErr)
		}
		if swapped && next.Phase == model.PhaseReady {
			return next, nil
		}
	}
	return model.Snapshot{}, journal.Stale()
}

// tapEvidence is built once per tap call; its field order follows the call, not pointer alignment.
type tapEvidence struct { //nolint:govet // one value per call
	native        *nativeTap
	client        ctrl.Client
	identity      ctrl.Identity
	session       hostfacts.ControlSession
	pixels        frames.Tiles
	before        frames.Tiles
	device        model.DeviceID
	refGeneration uint64
	ready         *tap.Ready
	treeOf        func(context.Context) (validated.Tree, error)
	quietOf       func(context.Context) (quietResult, error)
	tapReady      bool
	displayPoints bool
	fresh         *tap.Screen // the tree the target was picked from, for the effect's "before" (taken once)
}

func (e *tapEvidence) open(ctx context.Context) (*guest.Directory, error) {
	dir, err := hostfacts.OpenFrames(ctx, e.native.state, e.native.uid, &e.session)
	if err != nil {
		return nil, fmt.Errorf("open frame directory: %w", err)
	}
	return dir, nil
}

func (e *tapEvidence) Observe(ctx context.Context, scope ports.EvidenceRequest, limit model.Budget) (model.Observation, error) {
	if scope.Render == ports.RenderOnDemand {
		observation, err := e.capture(ctx, scope, limit)
		if err == nil {
			return observation, nil
		}
		if errors.Is(err, ctrl.ErrStale) {
			return nil, journal.Stale()
		}
	}

	dir, err := e.open(ctx)
	if err != nil {
		return nil, err
	}
	defer func() { _ = dir.Close() }()
	activity, err := frames.ReadActivity(ctx, dir, e.session.Geometry.Width, e.session.Geometry.Height)
	if err != nil {
		return nil, fmt.Errorf("tap activity: %w", err)
	}
	present, err := frames.ReadPresent(ctx, dir)
	if err != nil {
		return nil, fmt.Errorf("tap presentation: %w", err)
	}
	if present.Source.File != activity.Source.File || present.Source.Directory != activity.Source.Directory {
		return nil, frames.ErrInvalidPresent
	}
	evidence := []model.Evidence{activity.Evidence}
	drawn := e.drawnAt(present.Record.At)
	if drawn <= scope.After && scope.Channels.Has(ports.ChannelAX) {
		ax, err := e.sampleAX(ctx)
		if err != nil {
			return nil, err
		}
		evidence = append(evidence, ax)
	} else {
		current, pingErr := e.client.Ping(ctx)
		if pingErr != nil {
			return nil, fmt.Errorf("fence tap presentation: %w", pingErr)
		}
		if current != e.identity {
			return nil, journal.Stale()
		}
	}
	now := e.native.clock.Now()
	return model.Presented{Evidence: evidence, PresentedAt: min(drawn, now),
		Sample: model.SampleIdentity{Session: scope.Session, AppEpoch: scope.AppEpoch, At: now, Sequence: model.Sequence(now)}}, nil
}

// drawnAt is a present record's device time on the host clock, to compare with the input's receipt. A time that cannot be
// mapped is zero: not proven to be after the input, so the accessibility tree has to corroborate it.
func (e *tapEvidence) drawnAt(at model.MonotonicNS) model.MonotonicNS {
	drawn, mapped := hostfacts.ReadDeviceClock(&e.session, e.native.uid).HostTime(at)
	if !mapped {
		return 0
	}
	return drawn
}

// A new AX reply can corroborate a display that has not presented again since the tap.
func (e *tapEvidence) sampleAX(ctx context.Context) (model.AX, error) {
	raw, err := e.client.Tree(ctx, e.identity, false, false)
	if errors.Is(err, ctrl.ErrStale) {
		return model.AX{}, journal.Stale()
	}
	if err != nil {
		return model.AX{}, fmt.Errorf("tap AX corroboration: %w", err)
	}
	var data struct {
		Nodes json.RawMessage `json:"nodes"`
	}
	if json.Unmarshal(raw, &data) != nil || len(data.Nodes) < 2 || data.Nodes[0] != '[' {
		return model.AX{}, ctrl.ErrProtocol
	}
	hash := sha256.Sum256(data.Nodes)
	return model.AX{ScreenID: model.ScreenID(hex.EncodeToString(hash[:])), StableReads: 1}, nil
}

func (e *tapEvidence) capture(ctx context.Context, scope ports.EvidenceRequest, limit model.Budget) (model.Observation, error) {
	remaining := time.Duration(limit.Deadline - e.native.clock.Now())
	if remaining <= 0 {
		return nil, context.DeadlineExceeded
	}
	subctx, cancel := context.WithTimeout(ctx, min(remaining, 550*time.Millisecond))
	defer cancel()
	timeout := uint16(max(1, min(500, remaining.Milliseconds()))) //nolint:gosec // fixed bounds above
	capture, err := ctrl.CaptureFrame(subctx, e.client.AttachmentExchange(hostfacts.ReceiveControlAttachment), e.identity,
		model.DeviceID(e.session.ID), ctrl.CaptureOptions{TimeoutMS: timeout})
	if err != nil {
		var remote *ctrl.RemoteError
		if errors.As(err, &remote) && (remote.Code == "stale-epoch" || remote.Code == "stale-session") {
			return nil, ctrl.ErrStale
		}
		return nil, err
	}
	if capture.Receipt.Monotonic <= scope.After {
		return nil, ctrl.ErrProtocol
	}
	tiles, err := frames.ReadTiles(&capture.Pixels, e.session.Geometry)
	if err != nil {
		return nil, err
	}
	diff, err := e.keepCapture(&tiles, scope.After)
	if err != nil {
		return nil, err
	}
	now := e.native.clock.Now()
	return model.Presented{Evidence: []model.Evidence{diff}, PresentedAt: capture.Receipt.Monotonic,
		Sample: model.SampleIdentity{Session: scope.Session, AppEpoch: scope.AppEpoch, At: now, Sequence: model.Sequence(now)}}, nil
}

// captureContent is one capture of the screen's content rows, for the tap-ready wait. It keeps nothing.
func (e *tapEvidence) captureContent(ctx context.Context) (frames.Content, error) {
	subctx, cancel := context.WithTimeout(ctx, 550*time.Millisecond)
	defer cancel()
	capture, err := ctrl.CaptureFrame(subctx, e.client.AttachmentExchange(hostfacts.ReceiveControlAttachment), e.identity,
		model.DeviceID(e.session.ID), ctrl.CaptureOptions{TimeoutMS: 500})
	if err != nil {
		return frames.Content{}, err
	}
	content, err := frames.ReadContent(&capture.Pixels, e.session.Geometry)
	if err != nil {
		return frames.Content{}, fmt.Errorf("read watch pixels: %w", err)
	}
	return content, nil
}

// keepCapture is what changed since the previous capture. after is the input's receipt time, zero for the probe read before
// the input, whose pixels the effect compares the last capture with.
func (e *tapEvidence) keepCapture(tiles *frames.Tiles, after model.MonotonicNS) (model.PixelDiff, error) {
	diff, err := tiles.Diff(&e.pixels)
	if err != nil {
		return model.PixelDiff{}, fmt.Errorf("compare settle captures: %w", err)
	}
	e.pixels = *tiles
	if after == 0 {
		e.before = *tiles
	}
	return diff, nil
}
