package service

import (
	"context"
	"errors"
	"log/slog"
	"slices"
	"sync"
	"time"

	"frostline/api/wire"
	"frostline/domain/model"
	"frostline/domain/nextstep"
	"frostline/ports"
	"frostline/schema"
)

// Sleeper puts a device to sleep while nobody calls it and wakes it for the next call (`up --sleep-idle S`). An agent thinks for
// seconds between two calls; a device whose app animates takes CPU all that time, for nobody. Every call that needs the device awake
// is on it from before its device is woken until its last step is over, its settle watch included (Enter), and a device sleeps once
// none has been on it for its idle time and nothing else keeps it awake (KeptAwake: a script between two of its steps, a
// recording, a person who holds it). A device nobody asked this of has no timer and never sleeps.
type Sleeper struct {
	Host ports.DeviceSleeper
	// Held says a person drives the device (Holds.Held); nil: nobody does.
	Held func(device string) bool
	// Clock is the timers' (a test's); nil is the wall clock.
	Clock  Clock
	Log    *slog.Logger
	phones map[string]*sleepPhone // the devices with a call on them, and those that may sleep
	unread string                 // why the last Start could not read every device, "" when it could
	again  time.Duration          // how long that Start waited before it looked once more
	mu     sync.Mutex
	closed bool
}

// sleepPhone is one device. Its fields but turn, and unslept which turn guards, are guarded by Sleeper.mu.
type sleepPhone struct {
	woken   time.Time          // when a call last ended its sleep
	stop    func() bool        // the timer that ends its idle time
	giveUp  context.CancelFunc // ends a sleep that is being made
	unslept string             // why it was last not put to sleep, told once
	idle    time.Duration      // 0: it never sleeps
	calls   int
	turn    sync.Mutex // held while it is put to sleep or woken: one at a time
}

func (s *Sleeper) clock() Clock {
	if s.Clock != nil {
		return s.Clock
	}
	return wallClock{}
}

func (s *Sleeper) log() *slog.Logger {
	if s.Log != nil {
		return s.Log
	}
	return slog.New(slog.DiscardHandler)
}

// phone is device's entry, made if there is none. The caller holds mu.
func (s *Sleeper) phone(device string) *sleepPhone {
	p := s.phones[device]
	if p == nil {
		if s.phones == nil {
			s.phones = map[string]*sleepPhone{}
		}
		p = &sleepPhone{}
		s.phones[device] = p
	}
	return p
}

// startAgain is when a start that could not read every device looks again; each time in vain it waits twice as long, startAgainMax at
// most: a store that is busy is read soon, a damaged record is not.
const (
	startAgain    = 30 * time.Second
	startAgainMax = 16 * time.Minute
)

// Start takes up the devices an earlier core left: one that is awake gets its idle time again, one that sleeps sleeps on. What cannot be
// read now is looked at again; a device asleep is woken by a call meanwhile all the same (Enter).
func (s *Sleeper) Start(ctx context.Context) {
	if s == nil || s.Host == nil || ctx.Err() != nil {
		return
	}
	devices, err := s.Host.Sleepers(ctx)
	for _, device := range devices {
		s.mu.Lock()
		p := s.phones[string(device)]
		known := p != nil && p.idle > 0
		s.mu.Unlock()
		if known { // an earlier look's, or an up's since: its idle time runs
			continue
		}
		state, ok, stateErr := s.Host.State(ctx, device)
		err = errors.Join(err, stateErr)
		if ok {
			s.Set(string(device), state.Idle) //nolint:contextcheck // the sleep outlives the call that armed its timer
		}
	}
	why := ""
	if err != nil {
		why = err.Error()
	}
	s.mu.Lock()
	told := s.unread == why
	s.unread, s.again = why, min(max(startAgain, 2*s.again), startAgainMax)
	wait := s.again
	s.mu.Unlock()
	if err == nil {
		return
	}
	level := slog.LevelWarn
	if told { // once for as long as the reason stays
		level = slog.LevelDebug
	}
	s.log().Log(ctx, level, "the devices that sleep between calls could not all be read", "why", why)
	s.clock().AfterFunc(wait, func() { s.Start(ctx) })
}

// Set makes device sleep after idle without a call (0: never again), from its last call on.
func (s *Sleeper) Set(device string, idle time.Duration) {
	if s == nil {
		return
	}
	s.mu.Lock()
	defer s.mu.Unlock()
	p := s.phone(device)
	p.idle = idle
	s.settle(device, p)
}

// settle arms or stops p's timer for what it is now, and drops an entry that means nothing. The caller holds mu.
func (s *Sleeper) settle(device string, p *sleepPhone) {
	if p.stop != nil {
		p.stop()
		p.stop = nil
	}
	switch {
	case p.calls > 0 || s.closed:
	case p.idle <= 0:
		if s.phones[device] == p {
			delete(s.phones, device)
		}
	default:
		p.stop = s.clock().AfterFunc(p.idle, func() { s.rest(device, p) })
	}
}

// Enter puts a call on device: it does not fall asleep until leave is called, and when it sleeps it is awake once Enter returns. An
// error is a sleeping device that could not be woken; leave is to be called then too. The host is asked of every device, one that this
// core knows no setting of too: the mark of a sleep is what says that a device sleeps, and one that nobody woke would stand still for good.
func (s *Sleeper) Enter(ctx context.Context, device string) (leave func(), err error) {
	if s == nil || s.Host == nil {
		return func() {}, nil
	}
	p, leave := s.on(device) //nolint:contextcheck // the sleep outlives the call that armed its timer
	p.turn.Lock()
	defer p.turn.Unlock()
	began := time.Now()
	woke, err := s.Host.Wake(context.WithoutCancel(ctx), model.DeviceID(device)) // a caller gone in the middle would leave it half woken
	if err != nil {
		s.log().Warn("device not woken", "device", device, "why", err)
		return leave, err //nolint:wrapcheck // the host's own words
	}
	if woke {
		s.log().Info("device woken", "device", device, "ms", time.Since(began).Milliseconds())
		s.mu.Lock()
		p.woken = s.clock().Now()
		s.mu.Unlock()
		s.learn(ctx, device, p)
	}
	return leave, nil
}

// on counts a call on device until leave: its timer stops and a sleep that is being made ends.
func (s *Sleeper) on(device string) (p *sleepPhone, leave func()) {
	s.mu.Lock()
	defer s.mu.Unlock()
	p = s.phone(device)
	p.calls++
	if p.stop != nil {
		p.stop()
		p.stop = nil
	}
	if p.giveUp != nil {
		p.giveUp()
	}
	var once sync.Once
	return p, func() {
		once.Do(func() {
			s.mu.Lock()
			defer s.mu.Unlock()
			p.calls--
			s.settle(device, p)
		})
	}
}

// Slept says that device sleeps now, or slept at some time within the last span: as far as this core saw it, so one that an earlier core
// woke did not.
func (s *Sleeper) Slept(ctx context.Context, device string, span time.Duration) bool {
	if s == nil || s.Host == nil {
		return false
	}
	s.mu.Lock()
	p := s.phones[device]
	woken := p != nil && !p.woken.IsZero() && s.clock().Now().Sub(p.woken) < span
	s.mu.Unlock()
	if woken {
		return true
	}
	state, _, err := s.Host.State(ctx, model.DeviceID(device))
	return err == nil && state.Asleep
}

// learn takes the setting of a device that slept though this core did not know it (Start could not read it).
func (s *Sleeper) learn(ctx context.Context, device string, p *sleepPhone) {
	s.mu.Lock()
	known := p.idle > 0
	s.mu.Unlock()
	if known {
		return
	}
	if state, ok, err := s.Host.State(ctx, model.DeviceID(device)); err == nil && ok {
		s.mu.Lock()
		p.idle = state.Idle // the call on it arms the timer when it leaves
		s.mu.Unlock()
	}
}

// Keep is `device pause`: it runs pause, and from then on the device is paused as a person asked and no call wakes it, one that slept
// too. All of it is one turn: a sleep being made ends first, and a call that comes meanwhile wakes the device before the pause or finds
// it paused, never between the pause and the mark that goes. already: it was paused before, which a sleep is not.
func (s *Sleeper) Keep(ctx context.Context, device string, pause func(ctx context.Context) (already bool, err error)) (already bool, err error) {
	if s == nil || s.Host == nil {
		return pause(ctx)
	}
	p, leave := s.on(device) //nolint:contextcheck // the sleep outlives the call that armed its timer
	defer leave()
	p.turn.Lock()
	defer p.turn.Unlock()
	state, _, err := s.Host.State(ctx, model.DeviceID(device))
	slept := err == nil && state.Asleep
	if already, err = pause(ctx); err != nil {
		return already, err
	}
	return already && !slept, s.Host.Keep(ctx, model.DeviceID(device)) //nolint:wrapcheck // the host's own words
}

// rest is the end of device's idle time: it falls asleep, or is looked at again after another idle time when something keeps it awake.
func (s *Sleeper) rest(device string, p *sleepPhone) {
	p.turn.Lock()
	defer p.turn.Unlock()
	ctx, giveUp := context.WithCancel(context.Background())
	defer giveUp()
	s.mu.Lock()
	if p.calls > 0 || p.idle <= 0 || s.closed {
		s.mu.Unlock()
		return
	}
	p.stop, p.giveUp = nil, giveUp
	s.mu.Unlock()
	again := s.sleep(ctx, device, p)
	s.mu.Lock()
	defer s.mu.Unlock()
	p.giveUp = nil
	switch {
	case p.calls > 0: // the call that ended it arms the timer when it leaves
	case again:
		s.settle(device, p)
	}
}

// sleep puts device to sleep, or says that it is to be looked at again.
func (s *Sleeper) sleep(ctx context.Context, device string, p *sleepPhone) (again bool) {
	id := model.DeviceID(device)
	state, ok, err := s.Host.State(ctx, id)
	switch {
	case ctx.Err() != nil:
		return true
	case err != nil:
		s.notSlept(ctx, device, p, err)
		return true
	case !ok: // it is down, or another session has its name
		s.mu.Lock()
		defer s.mu.Unlock()
		if s.phones[device] == p && p.calls == 0 {
			delete(s.phones, device)
		}
		return false
	case state.Asleep:
		return false
	}
	if s.Held != nil && s.Held(device) {
		return true
	}
	if why := s.Host.KeptAwake(ctx, id); why != "" {
		s.log().Debug("device kept awake", "device", device, "why", why)
		return true
	}
	if err := s.Host.Sleep(ctx, id); err != nil {
		if ctx.Err() == nil {
			s.notSlept(ctx, device, p, err)
		}
		return true
	}
	p.unslept = ""
	s.log().Info("device asleep", "device", device, "idle_s", state.Idle.Seconds())
	return false
}

// notSlept logs why device was not put to sleep: once for as long as the reason stays, since a device that a person paused is asked
// again after every idle time. The caller holds p.turn.
func (s *Sleeper) notSlept(ctx context.Context, device string, p *sleepPhone, why error) {
	level := slog.LevelInfo
	if p.unslept == why.Error() {
		level = slog.LevelDebug
	}
	p.unslept = why.Error()
	s.log().Log(ctx, level, "device not put to sleep", "device", device, "why", why)
}

// Close ends the timers: the core stops. A device that sleeps sleeps on, and the next core wakes it.
func (s *Sleeper) Close() {
	if s == nil {
		return
	}
	s.mu.Lock()
	defer s.mu.Unlock()
	s.closed = true
	for _, p := range s.phones {
		if p.stop != nil {
			p.stop()
			p.stop = nil
		}
		if p.giveUp != nil {
			p.giveUp()
		}
	}
}

// sleepPasses are the device calls that leave a sleeping device asleep: what answers from the core's records and from files. It is not
// pausePasses: a call that a paused device lets through because nothing is lost (a report, an autopsy, a down) is answered better by a
// device that runs, and here nobody asked for it to stand still. A verb that is on neither list wakes the device.
func sleepPasses() []string {
	return []string{"status", "device list", "state list", "state rm", "doctor", "gc", "device trust", "device untrust",
		"device release", "device ask", "device pause",
		"_cache-build", "_cache-kick", "_ls-prep", "_warm-wait", "_evidence", "_forward-agent", "_forward-ended", "_order-check", "_read-run",
		"_runtime", "_scrub", "_supervise", "_views-gc"}
}

// WakesDevice says whether a call of verb needs its device awake. A verb that names no device (its device_gate is exempt and it does
// not use the screen) never does. `logs` reads files, but one that follows them (a cursor) is somebody watching the app run.
func WakesDevice(verb *Verb, args Args) bool {
	if verb.Name == "logs" {
		logs, ok := TypedArguments(args).(*schema.LogsArgs)
		return ok && logs != nil && logs.Cursor != nil
	}
	if slices.Contains(sleepPasses(), verb.Name) {
		return false
	}
	return verb.Guard.DeviceGate != "exempt" || settlesFirst(verb)
}

// sleeper is the core's sleeper, nil for a core whose devices never sleep.
func (s *Server) sleeper() *Sleeper {
	if s.cfg.Pause == nil {
		return nil
	}
	return s.cfg.Pause.Sleep
}

// enterDevice puts the call on its device (Sleeper.Enter), awake; f is a sleeping device that could not be woken. A `down` ends it
// all the same (systemd starts a stopped unit's processes again itself before it ends them), and `device resume` tries once more.
func (s *Server) enterDevice(ctx context.Context, verb *Verb, w *wire.Call, args Args) (leave func(), f *Failure) {
	sleeper := s.sleeper()
	if sleeper == nil || !WakesDevice(verb, args) {
		return func() {}, nil
	}
	leave, err := sleeper.Enter(ctx, string(w.Device))
	if err == nil || verb.Name == "down" || verb.Name == "device resume" {
		return leave, nil
	}
	named := "the device"
	if w.Device != "" {
		named = "device " + string(w.Device)
	}
	f = Fail(ClassSession, named+" sleeps between calls (up --sleep-idle) and could not be woken: "+err.Error()+"; "+verb.Name+" did not run")
	f.Step = nextstep.Frostline("device", "resume").Hint("then repeat the call")
	return leave, f.For(w.Device).WithText("reason", "asleep")
}
