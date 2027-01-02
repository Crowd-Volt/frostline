// Command frostline-core is the user's core: `frostline-core serve` runs as the installing account (a systemd user service),
// admits that account's processes on $XDG_RUNTIME_DIR/frostline/core.sock by kernel credentials, and runs each verb.
package main

import (
	"context"
	"errors"
	"flag"
	"fmt"
	"frostline/adapters/workspace"
	"log/slog"
	"maps"
	"net"
	"os"
	"os/signal"
	"path/filepath"
	"strings"
	"syscall"
	"time"

	"frostline/adapters/appstore"
	"frostline/adapters/conditions"
	"frostline/adapters/ctrlchan"
	"frostline/adapters/hostfacts"
	"frostline/adapters/pyruntime"
	"frostline/adapters/saveddata"
	"frostline/adapters/slots"
	"frostline/adapters/sqlite"
	"frostline/api/local"
	"frostline/api/signedmanifest"
	"frostline/api/wire"
	"frostline/cli/labstop"
	"frostline/domain/model"
	"frostline/domain/observe"
	"frostline/domain/principal"
	"frostline/internal/lastwords"
	"frostline/private"
	"frostline/schema"
	"frostline/service"
	"frostline/service/calllog"
	"frostline/service/services"
	lv "frostline/service/verbs/lifecycle"
	observeverbs "frostline/service/verbs/observe"
	"frostline/service/webgl"
	"frostline/session"
)

func main() {
	if len(os.Args) == 4 && os.Args[1] == "flush-prefs" {
		os.Exit(hostfacts.TeardownFlush(os.Stdout, os.Args[2], os.Args[3]))
	}
	if len(os.Args) == 4 && os.Args[1] == "conditions" {
		os.Exit(conditions.Main(os.Args[2], os.Args[3]))
	}
	if len(os.Args) > 1 && os.Args[1] == "stop" {
		os.Exit(labstop.Main(context.Background(), os.Args[2:], os.Stdout, treeDown))
	}
	if len(os.Args) < 2 || os.Args[1] != "serve" {
		fmt.Fprintln(os.Stderr, "usage: frostline-core serve [--home DIR] [--state DIR]")
		os.Exit(2)
	}
	if err := workspace.ProtectProcess(); err != nil {
		lastwords.Leave(os.Stderr, err)
		os.Exit(1)
	}
	if err := serve(os.Args[2:]); err != nil {
		lastwords.Leave(os.Stderr, err)
		os.Exit(1)
	}
}

var SwitchLock = "/etc/frostline/core-switch.lock"

// legacyBridge turns a service call into the adapter's request.
type legacyBridge struct {
	pause    service.PauseGate
	owners   hostfacts.LiveBook
	r        *pyruntime.Runner
	tasks    *service.Tasks
	blobs    *blobStore
	hidden   workspace.HiddenThreads // device threads hidepid hides from the core (nil: refused)
	procRoot string
	pages    service.Lent // find --scroll's swipe, set when the core serves one
	archives archiveBudget
}

var errLaunchSecretStdin = errors.New("launch secrets are only taken by up")
var errArchiveInput = errors.New("archive input missing or too large")

func (b *legacyBridge) Run(ctx context.Context, c *service.Request) service.Reply {
	if len(c.LaunchSecrets) > 0 { // only `up` takes them, served natively (service/verbs/lifecycle/up.go)
		return artifactFailure(c, false, errLaunchSecretStdin)
	}
	argv := []string{}
	if c.RunOwnerOnly {
		argv = append(argv, "--run-owner-only") // the CLI's own Code Mode custody recheck
	}
	if c.Device != "" {
		argv = append(argv, "--device", string(c.Device))
	}
	argv = append(argv, strings.Fields(string(c.Verb))...) // a path verb is its words (`device rotate`)
	argv = append(argv, c.Args.Argv()...)
	cols := 0
	if c.TTY.Stdout {
		cols = c.TTY.Cols
	}
	res, err := b.r.Run(ctx, &pyruntime.Request{Stdin: c.Stdin, Stdout: c.Stdout, Stderr: c.Stderr, Env: c.Env, Argv: argv,
		Output: string(c.Output), Cols: cols, Commit: c.Commit})
	switch {
	case errors.Is(err, pyruntime.ErrNotCommitted):
		// The sender or its authorization changed since admission: nothing started.
		return service.RefusedFailure().Outcome()
	case err != nil && !res.Started:
		if ctx.Err() != nil {
			return service.Interrupted() // the call ended before the CLI started: settle reports it
		}
		return service.NotStarted(err)
	case err != nil && res.Code == 0:
		// The CLI said success but its output did not all arrive (or leave): not a success.
		cut := service.Fail(service.ClassInternal, "the command's output was cut off: "+err.Error())
		cut.Started, cut.Effect = true, wire.EffectUnknown
		return cut.Outcome()
	}
	return service.Reply{Code: res.Code, Started: res.Started}
}

func serve(args []string) error {
	fs := flag.NewFlagSet("serve", flag.ContinueOnError)
	home := fs.String("home", os.Getenv("FROSTLINE_HOME"), "the kit (FROSTLINE_HOME)")
	state := fs.String("state", os.Getenv("FROSTLINE_STATE"), "the account's state folder (FROSTLINE_STATE)")
	wrapper := fs.String("wrapper", "", "the Python CLI the core runs (default HOME/bin/frostline)")
	if err := fs.Parse(args); err != nil {
		return fmt.Errorf("serve: %w", err)
	}
	if *home == "" || *state == "" {
		return errors.New("serve: the kit and the state folder are named by --home and --state (or FROSTLINE_HOME and FROSTLINE_STATE)")
	}
	*state = filepath.Clean(*state) // a configured state folder may end in a slash (REVIEW-1605 N11)
	// The installer holds the core for a kit switch with this lock (install.sh CORE_HOLD_SH), as do the units:
	// a start by any route ends here, before the socket or the kit is used.
	if err := workspace.Switching(SwitchLock); err != nil {
		return err
	}
	log := slog.New(slog.NewTextHandler(os.Stderr, nil))
	cat, err := schema.Commands()
	if err != nil {
		return fmt.Errorf("schema: %w", err)
	}
	verbs, err := service.ManifestFromSchema(&cat)
	if err != nil {
		return err
	}
	keep, err := service.EnvKeepFromSchema(cat.EnvKeep)
	if err != nil {
		return err
	}
	if *wrapper == "" {
		*wrapper = filepath.Join(*home, "bin", "frostline")
	}
	runner, err := pyruntime.NewRunner(*wrapper, *home, *state)
	if err != nil {
		return err
	}
	runner.Channels = ctrlchan.ForCore(log)             // the steps return the supervisors' control channels; adopted again below
	uid, account := uint32(os.Getuid()), runner.Account //nolint:gosec // a uid
	openCtx, openCancel := context.WithTimeout(context.Background(), 30*time.Second)
	store, err := openStateStore(openCtx, *state, uid)
	openCancel()
	if err != nil {
		return err
	}
	defer func() { _ = store.Close() }()
	facts := hostfacts.NewFactsLink() // the core's one facts connection to the namespace service: admission and the device-thread check
	defer facts.Close()
	bridge := &legacyBridge{r: runner, owners: store, hidden: facts.View, tasks: &service.Tasks{}}
	bridge.archives.sessions = store
	decoders := service.SchemaDecoders(&cat)
	maps.Copy(decoders, service.NativeDecoders(&cat)) // _blob and later Go verbs
	blobs := newBlobStore(*state, &bridge.archives)   // uploads, assemblies, parked outputs: one archive reservation
	bridge.blobs = blobs
	cfg := service.Config{
		Admission: local.NewAdmission(uid, account).WithHidden(facts.Facts), Verbs: verbs, Decoders: decoders, AgentSessions: session.AccountBook(),
		ShellOf:  session.AccountBook().ShellOf,
		Private:  private.Open(*state),
		Sessions: &hostfacts.DeviceScope{Book: store}, Reads: newStatusDeps(*home, *state, store),
		Legacy: bridge, EnvKeep: keep, Log: log, Notify: workspace.Notifier(os.Getenv("NOTIFY_SOCKET")),
		CallLog: calllog.New(hostfacts.RunCalls{Sessions: store, State: *state, UID: uid}),
		Park: func(ctx context.Context, p principal.Principal, size int64, src *os.File) (string, error) {
			return blobs.parkArtifact(ctx, p.Account, p.UID, size, src)
		},
		Release: func(p principal.Principal, shas []string) { blobs.releaseParked(p.UID, shas) }, SettleHold: hostfacts.SettleHolder(*state),
		Pause: &bridge.pause, MemoryKill: &service.MemoryKillGate{Killed: hostfacts.MemoryKills{Book: store, State: *state, UID: uid}.Killed},
		Tasks: bridge.tasks,
	}
	ctx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
	families, closeNatives, err := coreFamilies(ctx, bridge, store, &cat, ownAccount(account, uid),
		&signedmanifest.Signer{State: *state, Kit: *home}, blobs, *home, *state, uid, model.Owner(account))
	cancel()
	if err != nil {
		return err
	}
	defer func() { _ = closeNatives() }()
	if cfg.Natives, err = service.NewFamilies(families...); err != nil {
		return err
	}
	srv, err := service.NewServer(&cfg)
	if err != nil {
		return err
	}
	l, stored, err := local.SystemdListener()
	if err != nil {
		return fmt.Errorf("socket: %w", err)
	}
	runner.Channels.Adopt(stored)
	defer func() { _ = l.Close() }()
	if err := sweepPrivateIO(*state, store); err != nil {
		return err
	}
	sigs := make(chan os.Signal, 1)
	signal.Notify(sigs, syscall.SIGTERM, syscall.SIGINT)
	if err := srv.Step(service.EvOpened); err != nil {
		return err
	}
	ev := service.EvProbed
	judge := service.Judge{BootID: service.HostBootID(), Now: time.Now()}
	if n, ended, err := service.Reconcile(context.Background(), store, store, judge, 10*time.Second); err != nil {
		log.Warn("reconcile", "err", err)
		ev = service.EvProbeDeadline
	} else {
		log.Info("reconcile", "live_devices", n, "orphaned", ended)
	}
	if err := srv.Step(ev); err != nil {
		return err
	}
	h, stop := context.WithCancel(context.Background())
	defer stop()
	cfg.Natives.Start(h)
	notify := workspace.Notifier(os.Getenv("NOTIFY_SOCKET"))
	if notify != nil {
		notify("READY=1")
	}
	served := make(chan error, 1)
	go func() { served <- srv.Serve(l) }()
	if notify != nil {
		go workspace.KeepAlive(h, notify)
		go srv.EndWhenStuck(h)
	}
	select {
	case <-sigs:
		srv.Stop()
		return nil
	case err := <-served:
		if err != nil && !errors.Is(err, net.ErrClosed) {
			return err
		}
		return nil
	}
}

// recordTakes is the record verb's custody of recordings (lv.Takes) in the core's private tree.
type recordTakes struct{ b *legacyBridge }
type recordTake struct {
	*recordDirectory
	b     *legacyBridge
	check func() error
}

// Send holds the take's tar while it is made and handed over; a refused hold keeps the take (#3010).
func (t recordTake) Send(ctx context.Context, c *service.Request) error {
	hold, err := t.b.archives.reserveTar(ctx, t.b.r.State, c.Principal, t.recordDirectory)
	if err != nil {
		return err
	}
	defer t.b.archives.release(hold)
	return t.recordDirectory.Send(ctx, c)
}

func (t recordTake) Path() string     { return t.path }
func (t recordTake) Check() error     { return t.check() }
func (t recordTake) Exported() bool   { exported, _ := finishedRecording(t.path); return exported }
func (t recordTake) Instance() string { return t.instance }
func (t recordTake) Foreground() bool {
	waited, _ := workspace.TakeMarked(t.path, workspace.TakeForeground, errRecordDirectory)
	return waited
}
func (t recordTake) Discard(ctx context.Context) error {
	t.b.archives.mu.Lock()
	defer t.b.archives.mu.Unlock()
	return t.discard(ctx)
}

func (t recordTakes) Take(ctx context.Context, c *service.Request, fresh bool) (lv.Take, error) {
	args, yes, device := *service.RecordArguments(c.Args), true, c.Device
	if device == "" {
		device = "solo"
	}
	background, within := args.Background != nil && *args.Background, takeWait
	if args.Stop != nil && *args.Stop {
		within = takeStopWait
	}
	args.Background, args.Stop, args.Status = nil, nil, nil
	args.Background, args.Stop = map[bool]*bool{true: &yes}[fresh], map[bool]*bool{false: &yes}[fresh]
	scope, err := readRecordScope(ctx, t.b.owners, device, 0, fresh)
	if err != nil {
		return nil, lv.ErrTakeSession
	}
	if _, checkErr := t.b.work().Check(); checkErr != nil { //nolint:contextcheck // no context: ms rereads
		return nil, checkErr
	}
	var d *recordDirectory
	if fresh {
		d, err = t.b.archives.beginRecording(ctx, t.b.r.State, c.Principal, device, scope, &args)
	} else {
		d, err = openWithin(ctx, within, func() (*recordDirectory, error) {
			return openRecordDirectory(t.b.r.State, c.Principal, device, scope, &args)
		})
	}
	switch {
	case errors.Is(err, errArchiveSpace):
		return nil, fmt.Errorf("%w: %w", lv.ErrTakeSpace, err)
	case errors.Is(err, errRecordDirectory) && fresh:
		return nil, t.b.archives.takeExists(ctx, t.b.r.State, c.Principal.UID, &args)
	case errors.Is(err, errRecordBusy):
		return nil, lv.ErrTakeBusy
	case errors.Is(err, errRecordDirectory):
		return nil, lv.ErrTakeNone
	case err != nil:
		return nil, err
	}
	d.blobs = t.b.blobs
	if fresh {
		workspace.NameTake(d.take, *args.Out, !background)
	}
	return recordTake{recordDirectory: d, b: t.b, check: func() error {
		if latest, scopeErr := readRecordScope(ctx, t.b.owners, device, 0, fresh); scopeErr != nil || latest != scope {
			return errRecordSession
		}
		return nil
	}}, nil
}

func lookNative(verbs *observeverbs.Verbs, bridge *legacyBridge, state string, uid uint32, asked *webgl.Watch) service.Native {
	missed := &services.Watch{Logs: verbs.Logs}
	history, diffs, trees := &lookHistory{}, &observe.LabelMemory{}, &treeHistory{}
	routes := observeverbs.LookRoutes{
		Out: func(x context.Context, c *service.Request, p string, n bool) service.Reply {
			return bridge.screenshotToCaller(x, c, uid, p, n)
		},
		Raw: func(x context.Context, c *service.Request, d bool) service.Reply {
			return uiTreeRead(x, c, state, uid, bridge.owners, trees, d)
		},
		Labels: func(x context.Context, c *service.Request) service.Reply {
			return lookLabels(x, c, state, uid, bridge.owners, history, diffs, asked, missed)
		},
	}
	return verbs.ScreenRead("look", func(ctx context.Context, call *service.Request) service.Reply {
		return observeverbs.Look(ctx, call, routes)
	}, renderObservationFailure)
}

// observations is the observe family and the screen reads.
func observations(bridge *legacyBridge, home, state string, uid uint32, lifecycle *lv.Deps) service.Family {
	verbs := &observeverbs.Verbs{
		Open: hostfacts.OpenObserver(state, uid, bridge.owners), Text: hostfacts.NewOCR(state), Clock: observeverbs.RealClock(),
		Pages: &bridge.pages, Logs: &hostfacts.LogReads{Book: bridge.owners, State: state, Kit: home, UID: uid},
		Refused: hostfacts.RefusedPorts(""),
		Report:  &hostfacts.ReportFacts{Kit: home, State: state},
		Autopsy: hostfacts.NewAutopsy(), Threads: pyruntime.Runtime{CLI: bridge.r},
		Media: hostfacts.OpenMedia(state, uid, bridge.owners), Frame: hostfacts.OpenClock(state, uid, bridge.owners),
		URL: hostfacts.OpenURLDevice(state, uid, bridge.owners), Probe: hostfacts.NewProbeFiles(), Forwards: hostfacts.NewForwards(state, bridge.owners),
		Leased:     hostfacts.FramesLeased(state, uid, bridge.owners),
		Recorded:   hostfacts.Recorded(state, uid),
		Browser:    &observeverbs.Safari{Pages: &bridge.pages, Has: hostfacts.SafariProvided(state)},
		Claims:     hostfacts.AppLinkRows{State: state, UID: uid, Apps: lifecycle.Reads.Apps},
		Waiting:    observeverbs.WaitingFakes(hostfacts.NetWaitingRows{State: state, UID: uid}),
		Conditions: &conditions.Host{State: state, Kit: home, UID: uid, Owners: bridge.owners},
	}
	lifecycle.WaitScreen, lifecycle.Reads.Capture, lifecycle.Reads.Locked, lifecycle.Reads.Logs = verbs.WaitScreen(), verbs.CaptureState, verbs.Locked, verbs.Logs
	lifecycle.Reads.AppEnded, lifecycle.Reads.DisplayHeld = verbs.AppEnded, hostfacts.DisplayHeld(state, uid, bridge.owners)
	verbs.Stats, lifecycle.Save = lifecycle.StatsHandle(), verbs.TestSave
	family := verbs.Family()
	asked := &webgl.Watch{Logs: verbs.Logs, Apps: hostfacts.WebGLApps{State: state, UID: uid}} // an app that asked for WebGL: `look` and `down`
	if lifecycle.Down != nil {
		lifecycle.Down.WebGL, lifecycle.Down.InUse = asked, verbs.InUse
		lifecycle.Down.FinalSave = hostfacts.FinalSave(state, uid)
	}
	family.Verbs = append(family.Verbs, lookNative(verbs, bridge, state, uid, asked))
	observeverbs.GiveUsage(family.Verbs)
	return family
}

func archiveReservation(bridge *legacyBridge, state string) lv.Budget {
	return lv.Budget{
		Reserve: func(ctx context.Context, account string, uid uint32, size int64, entries int) (uint64, error) {
			return bridge.archives.reserve(ctx, state, account, uid, size, entries)
		},
		Resize: func(ctx context.Context, account string, hold uint64, size int64) error {
			return bridge.archives.resize(ctx, state, account, hold, size)
		},
		Fit: func(ctx context.Context, account string, hold uint64, size int64, entries int) error {
			return bridge.archives.fit(ctx, state, account, hold, size, entries)
		},
		Release: bridge.archives.release,
	}
}

// coreFamilies is every Go verb the core serves, by family. The closer ends the input verbs' connections.
func coreFamilies(ctx context.Context, bridge *legacyBridge, store *sqlite.Store, catalog *schema.Catalog,
	member enrollAccount, sign manifestSigner, blobs *blobStore, home, state string, uid uint32, owner model.Owner) ([]service.Family, func() error, error) {
	space := &workspace.Space{State: state, Proc: bridge.procRoot, Hidden: bridge.hidden}
	internal := func(name string, handle service.Handler) service.Native {
		return service.Native{Name: name, Handle: handle, Repeat: service.Converges}
	}
	runtime := pyruntime.Runtime{CLI: bridge.r, Jobs: bridge.r}
	boost := hostfacts.NewShareBoost(store, uid, slots.BoostLease(""))
	pauser := hostfacts.NewPauser(state, uid, bridge.owners)
	freezer := hostfacts.NewStandbyFreezer(pauser, hostfacts.FreeStandbyAt(store))
	deps := &lv.Deps{
		Reads:  lv.ReadsOf(hostfacts.NewLifecycle(store, home, state), uid),
		Store:  appstore.NewStore(ctx, state, store),
		Warm:   lv.WarmThrough(runtime),
		Budget: archiveReservation(bridge, state),
		Down: &lv.Down{
			Sessions: &lv.Session{Store: store, State: state, Freezer: freezer},
			Claim:    hostfacts.StandbyClaimer(state),
			Exit:     hostfacts.WaitExit,
		},
		Runtime: runtime,
		Wake:    hostfacts.WakeRunner(state, uid, bridge.owners),
		Slots:   slots.New(""),
		Boost:   boost,
		Tests:   lv.TestHost{Runner: pyruntime.Tester{CLI: bridge.r}, Extract: appstore.ExtractTree, Work: space},
		Files:   appstore.NewPusher(state, space),
		Saved:   saveddata.Data{State: state},
		Push: lv.PushBudget{
			Reserve: func(ctx context.Context, account string, uid uint32, size int64, depth int, tree bool) (uint64, error) {
				return bridge.archives.reservePush(ctx, state, account, uid, size, depth, tree)
			},
			Release: bridge.archives.release,
		},
		Lent: &bridge.pages,
		Host: &lv.RuntimeReads{
			State:  runtime,
			Files:  hostfacts.FileWatch{State: state},
			Status: newStatusDeps(home, state, store),
			Kit:    hostfacts.KitFiles{Home: home},
		},
		Record: &lv.Record{Steps: pyruntime.Recorder{CLI: bridge.r}, Folders: hostfacts.Recordings{}, Takes: recordTakes{bridge}},
		Flow:   &lv.Flow{Runs: pyruntime.Flows{CLI: bridge.r, Work: space}, Budget: archiveReservation(bridge, state), Kept: store},
	}
	stopper := &hostfacts.Stopper{Jobs: runtime, Background: bridge.tasks.Go, State: state, Records: deps.Down,
		Orphan:  orphaned(nil, service.HostBootID()),
		Stopped: runSessions(store), Kit: pyruntime.StopKit(home, bridge.r)}
	deps.Down.Stopper, deps.AfterUp = stopper, stopper
	deps.Reads.TrustedRoots, deps.Reads.WebGL = hostfacts.TrustedRoots(state), hostfacts.WebGLApps{State: state, UID: uid}
	deps.Fork, deps.Sessions = hostfacts.NewForkSource(state, uid, bridge.owners), sessionVerb(store, state, boost)
	deps.Sessions.Freezer = freezer
	deps.Pause, deps.PauseGate = pauser, &bridge.pause
	deps.Observe = hostfacts.OpenObserver(state, uid, bridge.owners)
	families := []service.Family{
		{Name: "internal", Start: boost.Start, Verbs: []service.Native{internal("_blob", blobHandler(blobs)),
			internal("_session", deps.Sessions.Handle), internal("_enroll", enrollHandler(store, member, sign))}},
		observations(bridge, home, state, uid, deps),
		deps.Family(),
	}
	input, closeInput, err := nativeInput(ctx, bridge, catalog, store, home, state, uid, owner, &bridge.pages)
	return append(families, input), func() error { boost.Stop(2 * time.Second); return closeInput() }, err
}
