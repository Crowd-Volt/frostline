// Command frostline-core is the box service. `frostline-core serve` is the only dispatcher on the box: it admits callers on
// /run/frostline/core.sock by their kernel credentials and runs each verb (through the legacy Python CLI until it is ported).
package main

import (
	"context"
	"errors"
	"flag"
	"fmt"
	"log/slog"
	"maps"
	"net"
	"os"
	"os/signal"
	"path/filepath"
	"slices"
	"strconv"
	"syscall"
	"time"

	"frostline/adapters/appstore"
	"frostline/adapters/hostfacts"
	"frostline/adapters/pyruntime"
	"frostline/adapters/sqlite"
	"frostline/api/local"
	"frostline/api/signedmanifest"
	"frostline/api/wire"
	"frostline/domain/model"
	"frostline/domain/principal"
	"frostline/schema"
	"frostline/service"
	"frostline/service/calllog"
	lifecycleverbs "frostline/service/verbs/lifecycle"
	observeverbs "frostline/service/verbs/observe"
)

func main() {
	if len(os.Args) >= 2 && os.Args[1] == "owners" {
		if err := ownersCommand(os.Args[2:]); err != nil {
			fmt.Fprintln(os.Stderr, "frostline-core:", err)
			os.Exit(1)
		}
		return
	}
	if len(os.Args) < 2 || os.Args[1] != "serve" {
		fmt.Fprintln(os.Stderr, "usage: frostline-core serve [--home DIR] [--state DIR] [--callers FILE]\n       frostline-core owners export [--state DIR]")
		os.Exit(2)
	}
	if err := protectCoreProcess(); err != nil {
		fmt.Fprintln(os.Stderr, "frostline-core:", err)
		os.Exit(1)
	}
	if err := serve(os.Args[2:]); err != nil {
		fmt.Fprintln(os.Stderr, "frostline-core:", err)
		os.Exit(1)
	}
}

// SwitchLock exists while install.sh replaces the kit (made before the units stop, removed once the new ones are written); root owns its parent.
var SwitchLock = "/etc/frostline/core-switch.lock"

// errSwitching: the kit is being replaced.
var errSwitching = errors.New("a kit switch is in progress (" + SwitchLock + "): the core starts when install.sh finishes")

// switching refuses while the lock exists, and when its presence cannot be decided.
func switching(lock string) error {
	_, err := os.Lstat(lock)
	switch {
	case err == nil:
		return fmt.Errorf("%w: %s", errSwitching, lock)
	case errors.Is(err, os.ErrNotExist):
		return nil
	default:
		return fmt.Errorf("%w: %s: %w", errSwitching, lock, err)
	}
}

// legacyBridge turns a service call into the adapter's request.
type legacyBridge struct {
	owners   hostfacts.StateBook
	r        *pyruntime.Runner
	blobs    *blobStore
	procRoot string
	pages    service.PageSlot // find --scroll's swipe, set when the core serves one
	archives archiveBudget
}

var errLaunchSecretStdin = errors.New("launch secrets are only taken by up")
var errArchiveInput = errors.New("archive input missing or caller archive quota is busy")

func (b *legacyBridge) Run(ctx context.Context, c *service.Request) service.Reply {
	stdin := c.Stdin
	if len(c.LaunchSecrets) > 0 { // `up` is the only verb that takes them and it is served natively (service/verbs/lifecycle/up.go)
		return artifactFailure(c, false, errLaunchSecretStdin)
	}
	var archiveLimit int64
	clean, hold := true, uint64(0) // hold is the archive budget's handle for this call
	if c.Verb == "add" {
		if c.InputFile == nil {
			return artifactFailure(c, false, errArchiveInput)
		}
		st, err := c.InputFile.Stat()
		if err != nil {
			return artifactFailure(c, false, err)
		}
		archiveLimit = st.Size()
		hold, err = b.archives.reserve(ctx, b.r.State, c.Principal.Account, c.Principal.UID, archiveLimit)
		if err != nil {
			return artifactFailure(c, false, err)
		}
		defer func() {
			if clean {
				b.archives.release(hold)
			}
		}()
	}
	iodir, err := b.privateIO(ctx, c, archiveLimit)
	if iodir != "" {
		defer func() { clean = os.RemoveAll(iodir) == nil }()
	}
	if err != nil {
		return artifactFailure(c, false, err)
	}
	argv := []string{}
	if c.RunOwnerOnly {
		argv = append(argv, "--run-owner-only") // the CLI's own Code Mode custody recheck
	}
	if c.Device != "" {
		argv = append(argv, "--device", string(c.Device))
	}
	argv = append(argv, string(c.Verb))
	argv = append(argv, c.Args.Argv()...)
	account := c.Principal.Account
	if c.Principal.Role == principal.RoleService {
		account = ""
	}
	cols := 0
	if c.TTY.Stdout {
		cols = c.TTY.Cols
	}
	res, err := b.r.Run(ctx, &pyruntime.Request{Stdin: stdin, Stdout: c.Stdout, Stderr: c.Stderr, Env: c.Env, Argv: argv,
		Account: account, IODir: iodir, Output: string(c.Output), Cols: cols, Commit: c.Commit})
	switch {
	case errors.Is(err, pyruntime.ErrNotCommitted):
		// The sender or its authorization changed between admission and the CLI's start: nothing started.
		return service.Reply{Code: principal.RefusedExit, Err: &wire.Error{Code: wire.CodeDenied, Message: principal.RefusedMessage,
			Effect: wire.EffectNone}}
	case err != nil && !res.Started:
		if ctx.Err() != nil {
			return service.Reply{Code: 130} // the call ended before the CLI started: settle reports it
		}
		_, _ = fmt.Fprintf(c.Stderr, "frostline: could not start the command: %v\n", err)
		return service.Reply{Code: 22}
	case err != nil && res.Code == 0:
		// The CLI said success but its output did not all arrive (or did not all leave): not a success.
		return service.Reply{Code: 22, Started: true, Err: &wire.Error{Code: wire.CodeDeviceFailure,
			Message: "the command's output was cut off: " + err.Error(), Effect: wire.EffectUnknown}}
	}
	return service.Reply{Code: res.Code, Started: res.Started}
}

func notifier() func(string) {
	addr := os.Getenv("NOTIFY_SOCKET")
	if addr == "" {
		return nil
	}
	return func(state string) {
		c, err := net.DialUnix("unixgram", nil, &net.UnixAddr{Name: addr, Net: "unixgram"})
		if err != nil {
			return
		}
		_, _ = c.Write([]byte(state))
		_ = c.Close()
	}
}

func readFirstLine(path, fallback string) string {
	b, err := os.ReadFile(path) //nolint:gosec // installer-written configuration
	if err != nil {
		return fallback
	}
	for i, c := range b {
		if c == '\n' {
			return string(b[:i])
		}
	}
	return string(b)
}

func serve(args []string) error {
	fs := flag.NewFlagSet("serve", flag.ContinueOnError)
	home := fs.String("home", readFirstLine("/etc/frostline/home", "/opt/frostline"), "the kit (FROSTLINE_HOME)")
	state := fs.String("state", readFirstLine("/etc/frostline/state", "/var/lib/frostline"), "FROSTLINE_STATE")
	callers := fs.String("callers", local.PolicyPath, "the caller policy")
	wrapper := fs.String("wrapper", "", "the service-side CLI (default HOME/bin/frostline)")
	if err := fs.Parse(args); err != nil {
		return fmt.Errorf("serve: %w", err)
	}
	*state = filepath.Clean(*state) // a configured state folder may end in a slash (REVIEW-1605 N11)
	// The installer holds the core for the whole kit switch with this root-owned lock (install.sh CORE_HOLD_SH); the units
	// carry the same condition. A start during the switch, by any route, ends here before the socket or the kit is used.
	if err := switching(SwitchLock); err != nil {
		return err
	}
	log := slog.New(slog.NewTextHandler(os.Stderr, nil))
	policies := local.NewPolicyFile(*callers)
	if _, err := policies.Current(); err != nil {
		return fmt.Errorf("caller policy: %w", err)
	}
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
	svcName, err := hostfacts.Lookup(uint32(os.Getuid())) //nolint:gosec // a uid
	if err != nil {
		return fmt.Errorf("service account: %w", err)
	}
	svcHome, _ := os.UserHomeDir()
	runner := &pyruntime.Runner{Wrapper: *wrapper, Home: *home, State: *state, SvcName: svcName, SvcHome: svcHome,
		RuntimeDir: "/run/user/" + strconv.Itoa(os.Getuid()), Knobs: pyruntime.Knobs(os.Environ())}
	uid := uint32(os.Getuid()) //nolint:gosec // a uid
	openCtx, openCancel := context.WithTimeout(context.Background(), 30*time.Second)
	store, err := openStateStore(openCtx, *state, *home, uid)
	openCancel()
	if err != nil {
		return err
	}
	defer func() { _ = store.Close() }()
	bridge := &legacyBridge{r: runner, owners: store}
	bridge.archives.sessions = store
	decoders := service.SchemaDecoders(&cat)
	maps.Copy(decoders, service.NativeDecoders(&cat)) // _blob and later Go verbs
	facts := hostfacts.Host{State: *state, GroupFile: "/etc/group", PasswdFile: "/etc/passwd", Owners: store}
	blobs := newBlobStore(*state, &bridge.archives) // uploads, assemblies and parked outputs share one archive reservation
	bridge.blobs = blobs
	cfg := service.Config{
		Admission: local.NewAdmission(policies, local.SystemAccounts()), Verbs: verbs, Decoders: decoders,
		Facts: facts, Sessions: &hostfacts.DeviceScope{Book: store, State: *state},
		Legacy: bridge, EnvKeep: keep, Log: log, Notify: notifier(),
		CallLog: calllog.New(hostfacts.RunCalls{Sessions: store, State: *state, UID: uid}),
		Park: func(ctx context.Context, p principal.Principal, size int64, src *os.File) (string, error) {
			return blobs.parkArtifact(ctx, p.Account, p.UID, size, src)
		},
		Release: func(p principal.Principal, shas []string) { blobs.releaseParked(p.UID, shas) }, SettleHold: hostfacts.SettleHolder(*state),
	}
	ctx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
	natives, closeNatives, err := coreNatives(ctx, bridge, store, &cat, facts, boxMember(policies, local.SystemAccounts()),
		&signedmanifest.Signer{State: *state, Kit: *home}, blobs, *home, *state, uid, model.Owner(svcName))
	cancel()
	if err != nil {
		return err
	}
	defer func() { _ = closeNatives() }()
	if cfg.Natives, err = service.NewNatives(natives...); err != nil {
		return err
	}
	srv, err := service.NewServer(&cfg)
	if err != nil {
		return err
	}
	l, err := local.SystemdListener()
	if err != nil {
		return fmt.Errorf("socket: %w", err)
	}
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
	judge := service.Judge{Procfs: "/proc", BootID: service.HostBootID(), Now: time.Now()}
	if n, ended, err := service.Reconcile(context.Background(), store, store, judge, 10*time.Second); err != nil {
		log.Warn("reconcile", "err", err)
		ev = service.EvProbeDeadline
	} else {
		log.Info("reconcile", "live_devices", n, "orphaned", ended)
	}
	if err := srv.Step(ev); err != nil {
		return err
	}
	notify := notifier()
	if notify != nil {
		notify("READY=1")
	}
	served := make(chan error, 1)
	go func() { served <- srv.Serve(l) }()
	watchdog := time.NewTicker(10 * time.Second)
	defer watchdog.Stop()
	for {
		select {
		case <-sigs:
			srv.Stop()
			return nil
		case err := <-served:
			if err != nil && !errors.Is(err, net.ErrClosed) {
				return err
			}
			return nil
		case <-watchdog.C:
			if notify != nil {
				notify("WATCHDOG=1") // the main loop only: one stuck call never restarts the box
			}
		}
	}
}

// recordTakes is the record verb's custody of recordings (lifecycleverbs.Takes) in the core's private tree; recordTake is one of them.
type recordTakes struct{ b *legacyBridge }
type recordTake struct {
	*recordDirectory
	b     *legacyBridge
	check func() error
}

func (t recordTake) Path() string   { return t.path }
func (t recordTake) Check() error   { return t.check() }
func (t recordTake) Exported() bool { exported, _ := finishedRecording(t.path); return exported }
func (t recordTake) Discard(ctx context.Context) error {
	t.b.archives.mu.Lock()
	defer t.b.archives.mu.Unlock()
	return t.discard(ctx)
}

func (t recordTakes) Begin(ctx context.Context, c *service.Request) (lifecycleverbs.Take, error) { return t.take(ctx, c, true) }
func (t recordTakes) Open(ctx context.Context, c *service.Request) (lifecycleverbs.Take, error)  { return t.take(ctx, c, false) }

func (t recordTakes) take(ctx context.Context, c *service.Request, fresh bool) (lifecycleverbs.Take, error) {
	args, yes := *service.RecordArguments(c.Args), true
	args.Background, args.Stop, args.Status = nil, nil, nil
	args.Background, args.Stop = map[bool]*bool{true: &yes}[fresh], map[bool]*bool{false: &yes}[fresh]
	scope, err := readRecordScope(ctx, t.b.owners, c.Device, c.Gen, fresh)
	if err != nil {
		return nil, lifecycleverbs.ErrTakeSession
	}
	if root, rootErr := privateRoot(t.b.r.State); rootErr != nil || t.b.checkPrivateNamespaces(root) != nil {
		return nil, errRecordDirectory
	}
	var d *recordDirectory
	if fresh {
		d, err = t.b.archives.beginRecording(ctx, t.b.r.State, c.Principal, c.Device, scope, &args)
	} else {
		d, err = openRecordDirectory(t.b.r.State, c.Principal, c.Device, scope, &args)
	}
	switch {
	case errors.Is(err, errArchiveSpace):
		return nil, lifecycleverbs.ErrTakeSpace
	case errors.Is(err, errRecordDirectory):
		return nil, map[bool]error{true: lifecycleverbs.ErrTakeExists, false: lifecycleverbs.ErrTakeNone}[fresh]
	case err != nil:
		return nil, err
	}
	d.blobs = t.b.blobs
	return recordTake{recordDirectory: d, b: t.b, check: func() error {
		if latest, scopeErr := readRecordScope(ctx, t.b.owners, c.Device, c.Gen, fresh); scopeErr != nil || latest != scope {
			return errRecordSession
		}
		return nil
	}}, nil
}

// observations are the late-gated reads before their read gate: the waits, find, expect, look, screenshot, ui-tree and logs.
func observations(bridge *legacyBridge, facts hostfacts.Host, home, state string, uid uint32) []service.Native {
	history, trees := &lookHistory{}, &treeHistory{}
	read := func(name string, run func(context.Context, *service.Request) service.Reply) service.Native {
		return service.Native{Name: name, Repeat: service.ReadOnly, Gate: service.LateRead, OnLiveDevice: true,
			Handle: func(ctx context.Context, call *service.Request) (service.Reply, error) {
				return renderObservationFailure(call, run(ctx, call)), nil
			}}
	}
	verbs := &observeverbs.Verbs{
		Open:    hostfacts.OpenObserver(state, uid, bridge.owners),
		Text:    hostfacts.NewOCR(state),
		Clock:   observeverbs.RealClock(),
		Pages:   &bridge.pages,
		Logs:    &hostfacts.LogReads{Book: bridge.owners, State: state, Kit: home, UID: uid},
		Facts:   facts,
		Report:  &hostfacts.ReportFacts{Kit: home, State: state},
		Autopsy: &pyruntime.AutopsyTool{Kit: home},
		Media:   hostfacts.OpenMedia(state, uid, bridge.owners),
		Frame:   hostfacts.OpenClock(state, uid, bridge.owners),
		URL:     hostfacts.OpenURLDevice(state, uid, bridge.owners),
		Probe:   hostfacts.NewProbeFiles(),
		Browser: &observeverbs.Safari{Pages: &bridge.pages, Has: hostfacts.SafariProvided(state)},
	}
	return append(verbs.Natives(),
		read("look", func(ctx context.Context, c *service.Request) service.Reply { return lookLabels(ctx, c, state, uid, bridge.owners, history) }),
		read("screenshot", func(ctx context.Context, c *service.Request) service.Reply { return bridge.screenshotToCaller(ctx, c, uid) }),
		read("ui-tree", func(ctx context.Context, c *service.Request) service.Reply { return uiTreeRead(ctx, c, state, uid, bridge.owners, trees) }))
}

// gatedObservations are the observations behind readGated; logs, report and autopsy apply their own gate.
func gatedObservations(bridge *legacyBridge, facts hostfacts.Host, home, state string, uid uint32) []service.Native {
	gate := newStatusDeps(home, state, facts, bridge.owners)
	natives := observations(bridge, facts, home, state, uid)
	for i := range natives {
		if name := natives[i].Name; name != "logs" && name != "open-url" && name != "net" && name != "report" && name != "autopsy" {
			natives[i].Handle = readGated(gate, natives[i].Name, natives[i].Handle)
		}
	}
	return natives
}

// lifecycleNatives is the lifecycle family: one argument per line, so a change to one dependency is one changed line.
func lifecycleNatives(bridge *legacyBridge, store *sqlite.Store, facts hostfacts.Host, home, state string, uid uint32) []service.Native {
	budget := lifecycleverbs.Budget{
		Reserve: func(ctx context.Context, account string, uid uint32, size int64) (uint64, error) {
			return bridge.archives.reserve(ctx, state, account, uid, size)
		},
		Resize: func(ctx context.Context, account string, hold uint64, size int64) error {
			return bridge.archives.resize(ctx, state, account, hold, size)
		},
		Fit: func(ctx context.Context, account string, hold uint64, size int64, entries int) error {
			return bridge.archives.fit(ctx, state, account, hold, size, entries)
		},
		Release: bridge.archives.release,
	}
	down := &lifecycleverbs.Down{
		Stopper:  pyruntime.Runtime{CLI: bridge.r},
		Sessions: &lifecycleverbs.Session{Store: store, State: state},
		Claim:    hostfacts.StandbyClaimer(state),
		Exit:     hostfacts.WaitExit,
	}
	tests := lifecycleverbs.TestHost{
		Runner:       pyruntime.Tester{CLI: bridge.r},
		Extract:      appstore.ExtractTree,
		StageRoot:    filepath.Join(state, "core-io"),
		HeadlessRoot: filepath.Join(state, "headless-io"),
	}
	pushBudget := lifecycleverbs.PushBudget{
		Reserve: func(ctx context.Context, account string, uid uint32, size int64, depth int, tree bool) (uint64, error) {
			return bridge.archives.reservePush(ctx, state, account, uid, size, depth, tree)
		},
		Release: bridge.archives.release,
	}
	reads := &lifecycleverbs.RuntimeReads{
		Steps:  pyruntime.HostSteps{CLI: bridge.r},
		Status: newStatusDeps(home, state, facts, store),
		Kit:    hostfacts.KitFiles{Home: home},
	}
	record := &lifecycleverbs.Record{
		Steps:   pyruntime.Recorder{CLI: bridge.r},
		Folders: hostfacts.Recordings{},
		Takes:   recordTakes{bridge},
	}
	return lifecycleverbs.Natives(
		lifecycleverbs.ReadsOf(hostfacts.NewLifecycle(store, home, state), &facts, uid),
		appstore.NewStore(state),
		lifecycleverbs.WarmThrough(pyruntime.Runtime{CLI: bridge.r}),
		budget,
		down,
		pyruntime.Runtime{CLI: bridge.r},
		tests,
		appstore.NewPusher(state, bridge.privateDir),
		pushBudget,
		&bridge.pages,
		reads,
		record,
	)
}

// coreNatives is every Go verb the core serves, for the registry. The closer ends the input verbs' connections.
func coreNatives(ctx context.Context, bridge *legacyBridge, store *sqlite.Store, catalog *schema.Catalog, facts hostfacts.Host,
	member enrollAccount, sign manifestSigner, blobs *blobStore, home, state string, uid uint32, owner model.Owner) ([]service.Native, func() error, error) {
	internal := func(name string, handle service.Handler) service.Native {
		return service.Native{Name: name, Handle: handle, Repeat: service.Converges, Gate: service.GrantRequired}
	}
	// The context check is silenced for forward: the scope stage answers a never-started device without a call context.
	internals := []service.Native{
		internal("_blob", blobHandler(blobs)),
		internal("_owner", ownerHandler(store, facts)),
		internal("_session", sessionHandler(store, facts, state)),
		internal("_enroll", enrollHandler(store, member, sign)),
		(&observeverbs.Forward{Host: hostfacts.NewForwards(state, bridge.owners), Clock: observeverbs.RealClock()}).Native(), //nolint:contextcheck // see above
	}
	natives := slices.Concat(internals, gatedObservations(bridge, facts, home, state, uid), lifecycleNatives(bridge, store, facts, home, state, uid))
	natives = append(natives, (&lifecycleverbs.Flow{Runs: pyruntime.Flows{CLI: bridge.r, Private: bridge.privateDir}, Budget: lifecycleverbs.Budget{
		Reserve: func(ctx context.Context, account string, uid uint32, size int64) (uint64, error) {
			return bridge.archives.reserve(ctx, state, account, uid, size)
		}, Release: bridge.archives.release}}).Native())
	gate := newStatusDeps(home, state, facts, bridge.owners)
	for i := range natives {
		if natives[i].Name == "record" {
			natives[i].Handle = readGated(gate, "record", natives[i].Handle)
		}
	}
	input, closeInput, err := nativeInput(ctx, bridge, catalog, store, home, state, uid, owner, &bridge.pages)
	return append(natives, input...), closeInput, err
}
