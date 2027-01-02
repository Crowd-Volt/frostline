package lifecycleverbs

import (
	"context"
	"sync"
	"time"

	"frostline/domain/lifecycle"
	"frostline/domain/load"
	"frostline/domain/model"
	"frostline/domain/status"
	"frostline/ports"
	"frostline/render"
	"frostline/schema"
	"frostline/service"
	agentsession "frostline/session"
)

// ReadsOf is the read verbs' view of one host: its store, kit, state folder and cgroups.
func ReadsOf(host ports.LifecycleHost, serviceUID uint32) *Reads {
	seen, _ := host.(ports.AppSeen) // a host on the core's store keeps when each app was launched and shown unused
	var atStart func(ctx context.Context, each func(ctx context.Context))
	if s, ok := host.(ports.HostWork); ok {
		atStart = s.Start
	}
	var price func(ctx context.Context, key load.Key) load.Prediction
	if p, ok := host.(ports.AppPricer); ok { // a host that keeps the per-app cost model prices a device before it starts
		price = p.Price
	}
	var sample, now func(ctx context.Context, units []load.Unit) (load.Sample, error)
	if l, ok := host.(ports.LoadSampler); ok { // a host that can read its cgroups samples the load
		sample, now = l.LoadSample, l.LoadNow
	}
	var most func() load.Most
	if m, ok := host.(ports.DeviceCounter); ok { // a host that knows its memory and the administrator's setting counts devices
		most = m.MostDevices
	}
	var runtimes func() ([]lifecycle.Runtime, error)
	if r, ok := host.(interface {
		Runtimes() ([]lifecycle.Runtime, error)
	}); ok { // a host that reads the kit's runtime descriptors admits `up --runtime`
		runtimes = r.Runtimes
	}
	var serveWarning func() string
	if s, ok := host.(interface{ ServeWarning() string }); ok { // a host that reads where this account's serve listens
		serveWarning = s.ServeWarning
	}
	var age func(pid int32) time.Duration
	if a, ok := host.(interface{ ProcessAge(pid int32) time.Duration }); ok { // a host that knows since when a command runs
		age = a.ProcessAge
	}
	var cutInstall func() (saw, fix string)
	if i, ok := host.(interface{ CutInstall() (saw, fix string) }); ok { // a host that reads the installer's mark
		cutInstall = i.CutInstall
	}
	var posture func(ctx context.Context, frames model.GuestPath) string
	if p, ok := host.(interface { // a host that reads how a phone is folded
		Posture(ctx context.Context, frames model.GuestPath) string
	}); ok {
		posture = p.Posture
	}
	return &Reads{
		ProcessAge:   age,
		Posture:      posture,
		Born:         time.Now(),
		Price:        price,
		Load:         sample,
		LoadNow:      now,
		Most:         most,
		ServeWarning: serveWarning,
		CutInstall:   cutInstall,
		atStart:      atStart,
		AppSeen:      seen,
		Sessions:     host.Sessions,
		Live:         host.LiveSessions,
		Profiles:     host.Profiles,
		Types:        host.DeviceTypes,
		Runtimes:     runtimes,
		Apps:         host.Apps,
		AppsDir:      host.AppsDir(),
		Procs:        host.DeviceProcs,
		HostCPUs:     host.HostCPUs,
		Forwards:     host.Forwards,
		BgFrozen:     host.BgFrozen,
		Usage:        host.DeviceUsage,
		Box:          host.BoxFacts,
		Judge: func() service.Judge {
			return service.Judge{BootID: service.HostBootID(), Now: time.Now()}
		},
		Marks: func(c *service.Request) status.Marks {
			locale := ""
			for _, k := range []string{"LC_ALL", "LC_CTYPE", "LANG"} {
				if v := c.Env[k]; v != "" {
					locale = v
					break
				}
			}
			return status.MarksFor(locale, host.LocaleInstalled)
		},
		ServiceUID: serviceUID,
		Now:        time.Now,
	}
}

// TestHost is what `test` needs of the host: the XCTest runner, the extractor of the caller's archives and the core's private folder
// for what it stages.
type TestHost struct {
	Runner  ports.TestRunner
	Extract ports.TreeExtractor
	Work    ports.Workspace
}

// RuntimeReads is what the read verbs that ask the device runtime take beyond the stored records: its state, its steps, the host
// facts status reads, and the kit's files.
type RuntimeReads struct {
	State  ports.Reader
	Files  ports.FileWatch
	Status ports.StatusHost
	Kit    render.KitFiles
}

// Deps is what the lifecycle family is built from: each verb's own dependencies by name, none positional.
type Deps struct {
	Reads  *Reads
	Store  ports.AppStore
	Warm   Warmer
	Budget Budget
	Down   *Down
	// Runtime boots and relaunches (up, relaunch).
	Runtime ports.Booter
	// Wake brings back a device's parked runner before a relaunch (nil: the relaunch's own request does).
	Wake func(ctx context.Context, device string)
	// Slots is the team box's slot precheck for `up` (nil: none).
	Slots ports.SlotGate
	// Boost is the share launch boost for `up` (nil: none).
	Boost ports.LaunchBoost
	Tests TestHost
	Files ports.AppFiles
	// Saved is the saved app data and the snapshots of it (data, snapshot).
	Saved ports.SavedData
	// AfterUp is what follows a launch's answer (nil: nothing).
	AfterUp ports.AfterLaunch
	Push    PushBudget
	// Lent is where up and down are made available to the verbs that run them as part of their own work.
	Lent   *service.Lent
	Host   *RuntimeReads
	Record *Record
	Flow   *Flow
	// Save answers `test save` (nil: this core cannot).
	Save service.Handler
	// Fork is the running device a fork holds and copies: nil leaves the verb unregistered.
	Fork ports.ForkSource
	// Pause pauses and resumes a device: nil leaves device pause and device resume unregistered. PauseGate is the server's
	// pause gate (service.Config.Pause): it asks Pause whether a device is paused, and both verbs make it forget the device.
	Pause     ports.DevicePauser
	PauseGate *service.PauseGate
	// sleeps is the host side of devices that sleep between calls (up --sleep-idle), nil when Pause has none or no PauseGate asks.
	sleeps ports.DeviceSleeper
	// Sessions is the `_session` verb that serves the prepared devices (Session.Prepared): with Pause and a Fork that has a host
	// share of them (Preparing), Family gives Sessions its prepared devices; without, they are refused.
	Sessions *Session
	stats    *Stats
	// WaitScreen is the share of `wait` that reads the screen (the observe family's); see Wait.Screen.
	WaitScreen service.Part
	// Observe reads a device's screen: up --state checks the state it reached with it (nil: up --state is refused).
	Observe ports.ObserverOpener
}

// pausedByCaller says that `device pause` stopped device. One that sleeps between calls stands still too, and is not paused: the next
// call wakes it. Whether a device stands still and who did it are two reads, and a sleep can end between them: a device is called paused
// only when both say so twice. When nobody can tell who did it, that is an error and not a pause.
func (d *Deps) pausedByCaller(ctx context.Context, device string) (bool, error) {
	id := model.DeviceID(device)
	for range 2 {
		paused, err := d.Pause.Paused(ctx, id)
		if err != nil || !paused || d.sleeps == nil {
			return paused, err
		}
		if slept, err := d.sleeps.PutToSleep(ctx, id); err != nil || slept {
			return false, err
		}
	}
	return true, nil
}

// Family is the verbs of the lifecycle family for the core's registry. ps, devices and apps answer from the stored session records
// and the host's own facts, and change nothing (apps but the record that a person was shown an unused app, unused.go, which a
// repeat leaves as it is). add files a caller's app in the registry: an add of the same name converges on one registry
// entry (one atomic exchange under the install lock), so a repeat is safe. remove takes an app out by one rename under the
// same lock; removing what is gone answers not-found as the first time did, so a repeat is safe too. down stops a caller's device or devices.
// push-file puts a caller's files in an app's home: one rename or swap per source, so a repeat leaves the same files. up starts an app on a device and waits for it (a second up of the same app answers busy or already, so a repeat is safe), and relaunch
// restarts the app of the live session; both decide their device check late and share their device with the calls that stop them.
// test stages the caller's products and runs them on a device through the host's XCTest runner; it too decides its device check late.
func (d *Deps) Family() service.Family {
	store, warm, budget, down, rt, tests, files, push, lend, host, record := d.Store, d.Warm, d.Budget, d.Down, d.Runtime, d.Tests, d.Files, d.Push, d.Lent, d.Host, d.Record
	var sleep *service.Sleeper
	if p, ok := d.Pause.(ports.SleepingPauser); ok && d.PauseGate != nil {
		d.sleeps = p.Sleeper(d.Reads.Sessions)
		sleep = &service.Sleeper{Host: d.sleeps}
		d.PauseGate.Sleep = sleep
	}
	reads := *d.Reads // the verbs share one copy that knows the device runtime's steps
	if d.Pause != nil {
		reads.Paused = func(ctx context.Context, device string) bool {
			paused, err := d.pausedByCaller(ctx, device)
			return err == nil && paused
		}
	}
	if d.sleeps != nil {
		reads.Sleeping = func(ctx context.Context, device string) (ports.SleepState, bool, error) {
			return d.sleeps.State(ctx, model.DeviceID(device))
		}
		reads.Slept = func(ctx context.Context, device string) bool { return sleep.Slept(ctx, device, sleptLately) }
	}
	reads.State, reads.StatusHost = host.State, host.Status
	if p, ok := down.Stopper.(interface { // the stop tail's own decider (hostfacts Stopper.PoolDecision), for doctor
		PoolDecision(env map[string]string) lifecycle.PoolDecision
	}); ok {
		reads.Pool = p.PoolDecision
	}
	if down.Sessions != nil {
		reads.Changed = down.Sessions.Changed
	}
	add := &Add{Reads: reads, Store: store, Warm: warm, Budget: budget}
	remove := &Remove{Reads: reads, Store: store}
	pushFile := &Push{Reads: reads, Files: files, Budget: push}
	read := func(name string, handle service.Handler) service.Native { // the rows are judged one by one
		return service.Native{Name: name, Handle: handle, Repeat: service.ReadOnly}
	}
	down.Reads = reads
	d.stats = &Stats{Reads: reads}
	down.ups = &launches{}
	steps := newAhead(rt)
	if s, ok := down.Sessions.(*Session); ok && s != nil {
		s.ahead = steps
	}
	if d.Sessions != nil { // the runtime's own writes: a warm phone is ready, claimed or over by one of them
		d.Sessions.ahead = steps
	}
	line := &Line{}
	up := &Up{Line: line, Runtime: rt, Sessions: down.Sessions, Add: add, Slots: d.Slots, Boost: d.Boost, Sleep: sleep.Set, ups: down.ups, ahead: steps, Saved: d.Saved, Stopper: down.Stopper, After: d.AfterUp, Reads: reads}
	relaunch := &Relaunch{Runtime: rt, Add: add, Down: down, Up: up.Handle, Stop: down.Handle, Wake: d.Wake, Reads: reads}
	if cat, err := schema.Commands(); err == nil {
		relaunch.DecodeUp, relaunch.DecodeDown = service.SchemaDecoder(&cat, "up"), service.SchemaDecoder(&cat, "down")
		up.Stop, up.DecodeDown = down.Handle, relaunch.DecodeDown
	}
	record.Reads, record.Sessions = reads, down.Sessions
	lend.LendLaunch(up.Handle, down.Handle)
	test := &Test{Flow: d.Flow, Save: d.Save, Store: store, Budget: budget, Runner: tests.Runner, Sessions: down.Sessions, Extract: tests.Extract, Work: tests.Work, Reads: reads}
	devices := &Devices{Line: line, Reads: reads}
	wait := &Wait{Reads: reads, Files: host.Files, Screen: d.WaitScreen}
	if jobs, ok := rt.(ports.RuntimeJobs); ok { // the runtime that boots also starts its jobs (pyruntime.Runtime)
		wait.Jobs = jobs
	}
	verbs := []service.Native{(&Claim{Reads: reads}).Native(), up.Native(), relaunch.Native(), record.Native(), test.Native(), Spawn{test}.Native(), Keyboard{test}.Native(), Accessibility{test}.Native(), pushFile.Native(), {Name: "app add", Handle: add.Handle, Repeat: service.Converges},
		{Name: "app remove", Handle: remove.Handle, Repeat: service.Converges}, down.Native(),
		read("app list", (&Apps{Reads: reads}).Handle), read("_ps", (&Ps{Reads: reads}).Handle), read("_admit", (&Admit{Line: line, Reads: reads}).Handle), read("device list", devices.Handle), read("device types", devices.ListTypes),
		(&Status{Slots: d.Slots, Reads: reads}).Native(), wait.Native(), (&Version{Kit: host.Kit}).Native(),
		(&Doctor{Reads: reads, Kit: host.Kit}).Native()}
	state := &State{Reads: reads, Saved: d.Saved, Stop: down.Handle, DecodeDown: relaunch.DecodeDown}
	if d.Sessions != nil && d.Sessions.Store != nil {
		state.Forget = d.Sessions.Store.ForgetSession
	}
	verbs = append(verbs, state.Natives()...)
	verbs = append(verbs, (&Hold{Reads: reads}).Natives()...)
	if device, ok := host.State.(ports.DeviceSettings); ok { // the runtime that reads a device also sets its appearance and orientation
		verbs = append(verbs, (&Settings{Reads: reads, Device: device}).Natives()...)
	}
	if d.Pause != nil {
		pause := &Pause{Reads: reads, Pauser: d.Pause, Keep: sleep.Keep}
		if d.PauseGate != nil {
			pause.Forget = d.PauseGate.Forget
			forgetOnDown(verbs, d.PauseGate.Forget)
			d.PauseGate.Paused = func(ctx context.Context, device string) (bool, error) {
				return d.pausedByCaller(ctx, device)
			}
		}
		verbs = append(verbs, pause.Natives()...)
	}
	start := func(ctx context.Context) { settleClaims(ctx, agentsession.AccountBook(), down.Sessions) }
	if d.Flow != nil && d.Flow.Kept != nil && d.Pause != nil && d.Sessions != nil && d.Observe != nil {
		up.State = newUpState(d, down)
		up.State.Relaunch = relaunch.Handle
		d.Flow.Record = d.Sessions.Get
	}
	if d.Fork != nil {
		fork := newFork(d.Fork, d.Saved, up.Handle, down.Handle, lend, down.Sessions, &reads)
		fork.FirstUp, fork.Copies = firstUp(verbs), store
		relaunch.Owners = fork.Owners
		verbs = append(verbs, fork.Native())
		if host, ok := d.Fork.(Preparing); ok && d.Pause != nil && d.Sessions != nil {
			var forget func(string)
			if d.PauseGate != nil {
				forget = d.PauseGate.Forget
			}
			d.Sessions.Prepared = newPrepared(host.Prepared(), d.Pause, d.Saved, d.Sessions, fork.Handle, down.Handle, forget)
			down.Prepared = d.Sessions.Prepared
		}
		start = func(ctx context.Context) {
			settleClaims(ctx, agentsession.AccountBook(), down.Sessions)
			fork.AtStart(ctx)
			down.Prepared.AtStart(ctx)
		}
	}
	if reads.atStart != nil { // the host's own work beside the family (the per-app cost tracker), on the core's context
		family := start
		var due func(ctx context.Context) // the recordings that are due, on the same tick
		if s, ok := down.Stopper.(ports.DueStarter); ok {
			due = s.StartDue
		}
		start = func(ctx context.Context) {
			family(ctx)
			reads.atStart(ctx, due)
		}
	}
	if sleep != nil { // after a fork's hold that a core left is over
		family := start
		start = func(ctx context.Context) {
			family(ctx)
			sleep.Start(ctx)
		}
	}
	return service.Family{Name: "lifecycle", Verbs: verbs, Start: start}
}

// StatsHandle answers `frame stats`, whose verb is the observe family's: it is ready once Family has been called.
func (d *Deps) StatsHandle() service.Handler {
	return func(ctx context.Context, c *service.Request) (service.Reply, error) {
		return d.stats.Handle(ctx, c)
	}
}

// firstUp is closed when the first up of verbs has answered with a device. A refused up answers without an error too: its reply
// has an exit code.
func firstUp(verbs []service.Native) <-chan struct{} {
	up := make(chan struct{})
	var once sync.Once
	for i := range verbs {
		if verbs[i].Name != "up" {
			continue
		}
		handle := verbs[i].Handle
		verbs[i].Handle = func(ctx context.Context, c *service.Request) (service.Reply, error) {
			reply, err := handle(ctx, c)
			if err == nil && reply.Code == 0 {
				once.Do(func() { close(up) })
			}
			return reply, err
		}
	}
	return up
}

// forgetOnDown makes down forget what the pause gate knew of its device: a down then an up of the same name within the gate's
// 2 s would otherwise find the stopped device's answer.
func forgetOnDown(verbs []service.Native, forget func(device string)) {
	for i := range verbs {
		if verbs[i].Name != "down" {
			continue
		}
		handle := verbs[i].Handle
		verbs[i].Handle = func(ctx context.Context, c *service.Request) (service.Reply, error) {
			defer forget(string(c.Device))
			return handle(ctx, c)
		}
	}
}

// Preparing is a fork source with the host's share of the prepared devices (hostfacts ForkSource).
type Preparing interface {
	Prepared() ports.PreparedHost
}

// newUpState is up's --state, from the family's own parts: the flow runs and the engine the flow verb has, pause, the session
// store, the screen and down.
func newUpState(d *Deps, down *Down) *UpState {
	u := &UpState{Runs: d.Flow.Kept, Flows: d.Flow.Runs, Pauser: d.Pause, Observe: d.Observe, Sessions: d.Sessions, Down: down.Handle}
	if d.PauseGate != nil {
		u.Forget = d.PauseGate.Forget
	}
	if cat, err := schema.Commands(); err == nil {
		u.DecodeDown, u.DecodeTest, u.DecodeUp = service.SchemaDecoder(&cat, "down"), service.SchemaDecoder(&cat, "test"), service.SchemaDecoder(&cat, "up")
		u.DecodeRelaunch = service.SchemaDecoder(&cat, "relaunch")
	}
	return u
}
