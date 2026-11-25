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
	"os"
	"path/filepath"
	"strconv"
	"sync"
	"syscall"
	"time"
	"unsafe"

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
)

const soloTapDevice model.DeviceID = "@solo"

// The host supports 16 named devices, plus the solo session.
const maxTapConnections = 17

type tapClock struct {
	anchor time.Time
	base   model.MonotonicNS
}

func newTapClock() (tapClock, error) {
	var instant syscall.Timespec
	_, _, errno := syscall.Syscall(syscall.SYS_CLOCK_GETTIME, 1, uintptr(unsafe.Pointer(&instant)), 0) //nolint:gosec // Linux CLOCK_MONOTONIC
	if errno != 0 {
		return tapClock{}, fmt.Errorf("read monotonic clock: %w", errno)
	}
	return tapClock{anchor: time.Now(), base: model.MonotonicNS(instant.Nano())}, nil
}

func (clock tapClock) Now() model.MonotonicNS {
	return budget.Add(clock.base, model.HostDurationNS(time.Since(clock.anchor)))
}

func (clock tapClock) WaitUntil(ctx context.Context, at model.MonotonicNS) error {
	timer := time.NewTimer(time.Duration(at - clock.Now()))
	defer timer.Stop()
	select {
	case <-ctx.Done():
		return ctx.Err()
	case <-timer.C:
		return nil
	}
}

type tapConnection struct {
	used     time.Time
	endpoint hostfacts.ControlEndpoint
	client   ctrl.Client
}

type nativeTap struct {
	connections   map[model.DeviceID]*tapConnection
	store         *sqlite.Store
	state         string
	owner         model.Owner
	clock         tapClock
	connectionsMu sync.Mutex
	uid           uint32
}

// configureNativeTap composes the journal and handlers when the installed schema declares them.
func configureNativeTap(ctx context.Context, cfg *service.Config, catalog *schema.Catalog, state string,
	uid uint32, owner model.Owner) (func() error, error) {
	tapVerb, hasTap := catalog.Verbs["tap"]
	_, hasReceipt := catalog.Verbs["receipt"]
	tapEnabled := hasTap && tapVerb.Impl == string(service.ImplGo)
	if !hasReceipt && !tapEnabled {
		return func() error { return nil }, nil
	}
	clock, err := newTapClock()
	if err != nil {
		return nil, err
	}
	journalPath, err := tapJournalPath(state, uid)
	if err != nil {
		return nil, err
	}
	store, err := sqlite.Open(ctx, journalPath, sqlite.Options{})
	if err != nil {
		return nil, fmt.Errorf("open tap journal: %w", err)
	}
	native := &nativeTap{store: store, clock: clock, state: state, owner: owner, uid: uid}
	log := journal.New(store, clock)
	// Reconcile on the boot-fenced database before serving any new input.
	if _, err := log.Reconcile(ctx, native.openRequestLog); err != nil {
		return nil, errors.Join(err, store.Close())
	}
	if cfg.Handlers == nil {
		cfg.Handlers = make(map[string]service.Handler)
	}
	if cfg.Decoders == nil {
		cfg.Decoders = make(map[string]service.ArgsDecoder)
	}
	if tapEnabled {
		cfg.Handlers["tap"] = service.TapHandler(tap.New(log, clock), native.target)
		cfg.Decoders["tap"] = service.SchemaDecoder(catalog, "tap")
	}
	if hasReceipt {
		cfg.Handlers["receipt"] = service.ReceiptHandler(log)
		cfg.Decoders["receipt"] = service.SchemaDecoder(catalog, "receipt")
	}
	return native.close, nil
}

// Keep persistent request state under the host-only directory nsguard already hides.
func tapJournalPath(state string, uid uint32) (string, error) {
	directory := filepath.Join(state, "control-socket")
	if err := os.Mkdir(directory, 0o700); err != nil && !errors.Is(err, os.ErrExist) {
		return "", fmt.Errorf("create control directory: %w", err)
	}
	info, err := os.Lstat(directory)
	if err != nil {
		return "", fmt.Errorf("inspect control directory: %w", err)
	}
	stat, ok := info.Sys().(*syscall.Stat_t)
	if !ok || stat.Uid != uid || !info.IsDir() || info.Mode().Perm() != 0o700 {
		return "", hostfacts.ErrControlPeer
	}
	return filepath.Join(directory, "tap-state.sqlite"), nil
}

func (n *nativeTap) openRequestLog(ctx context.Context, owner model.Owner, scope ports.Scope) (ports.RequestLog, error) {
	device := scope.Session.DeviceID
	if device == soloTapDevice {
		device = ""
	}
	session, err := hostfacts.ReadControlSession(ctx, n.state, n.uid, device)
	if err != nil {
		return nil, fmt.Errorf("read request log session: %w", err)
	}
	return &ctrl.TapDevice{Client: ctrl.Client{Dial: session.Endpoint.Dial}, Scope: scope, Owner: owner}, nil
}

// client reuses only connections for the endpoint resolved from live host state.
func (n *nativeTap) client(device model.DeviceID, endpoint hostfacts.ControlEndpoint) ctrl.Client {
	n.connectionsMu.Lock()
	now := time.Now()
	prior := n.connections[device]
	if prior != nil && prior.endpoint == endpoint {
		prior.used = now
		n.connectionsMu.Unlock()
		return prior.client
	}
	if n.connections == nil {
		n.connections = make(map[model.DeviceID]*tapConnection, maxTapConnections)
	}
	if prior == nil && len(n.connections) >= maxTapConnections {
		var oldest model.DeviceID
		for key, entry := range n.connections {
			if prior == nil || entry.used.Before(prior.used) {
				prior = entry
				oldest = key
			}
		}
		delete(n.connections, oldest)
	}
	client := ctrl.NewPersistent(endpoint.Dial)
	n.connections[device] = &tapConnection{endpoint: endpoint, client: client, used: now}
	n.connectionsMu.Unlock()
	if prior != nil {
		prior.client.Retire()
	}
	return client
}

func (n *nativeTap) close() error {
	n.connectionsMu.Lock()
	connections := n.connections
	n.connections = nil
	n.connectionsMu.Unlock()
	for _, entry := range connections {
		entry.client.Retire()
	}
	return n.store.Close()
}

func (n *nativeTap) target(ctx context.Context, call *service.Call) (tap.Call, error) {
	device := model.DeviceID(call.Device)
	session, err := hostfacts.ReadControlSession(ctx, n.state, n.uid, device)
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
	client := n.client(device, session.Endpoint)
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
		tapReady: call.Env["FROSTLINE_TAP_READY"] != "0", ready: &tap.Ready{}}
	if capture, openErr := watcher.open(ctx); openErr == nil {
		defer func() { _ = capture.Close() }()
		if call.Env["FROSTLINE_INTERFACE_COORDS"] != "0" {
			if orientation, readErr := hostfacts.ReadOrientation(ctx, capture); readErr == nil {
				session.Geometry.Orientation = orientation
			}
		}
	}
	backend := &ctrl.TapDevice{Client: client, Scope: scope, Receiver: receiver,
		Owner: model.Owner(call.Principal.Account), Clock: n.clock, Observer: watcher}
	recheck := func(ctx context.Context) error {
		if err := call.Commit(); err != nil {
			return model.Fail(model.CodeDenied, model.StagePlan, model.EffectNone, "tap authority changed")
		}
		latest, readErr := hostfacts.ReadControlSession(ctx, n.state, n.uid, device)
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
		burst, _ := hostfacts.BeginCPUBurst(&session, n.uid)
		return func() { burst.End(n.uid) }
	}
	return tap.Call{Hold: hold, Ready: watcher.ready, Device: backend, Recheck: recheck, Resolve: watcher.resolveTarget, BeforeInject: watcher.consumeReference, Verify: watcher.verifySnapshot, Owner: backend.Owner, Snapshot: snapshot,
		Receiver: receiver, Geometry: session.Geometry, Mode: model.ModeControl, Render: ports.RenderOnDemand,
		Budget: model.Budget{Deadline: budget.Add(n.clock.Now(), model.HostDurationNS(limit))}}, nil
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
	device        model.DeviceID
	refGeneration uint64
	ready         *tap.Ready
	treeOf        func(context.Context) (validated.Tree, error)
	quietOf       func(context.Context) (quietResult, error)
	tapReady      bool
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
	if present.Record.At <= scope.After && scope.Channels.Has(ports.ChannelAX) {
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
	return model.Presented{Evidence: evidence, PresentedAt: present.Record.At,
		Sample: model.SampleIdentity{Session: scope.Session, AppEpoch: scope.AppEpoch, At: now, Sequence: model.Sequence(now)}}, nil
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
	diff, err := tiles.Diff(&e.pixels)
	if err != nil {
		return nil, err
	}
	e.pixels = tiles
	now := e.native.clock.Now()
	return model.Presented{Evidence: []model.Evidence{diff}, PresentedAt: capture.Receipt.Monotonic,
		Sample: model.SampleIdentity{Session: scope.Session, AppEpoch: scope.AppEpoch, At: now, Sequence: model.Sequence(now)}}, nil
}
