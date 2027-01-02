package service

import (
	"context"
	"encoding/json"
	"errors"
	"log/slog"
	"slices"
	"strings"
	"sync"
	"sync/atomic"
	"testing"
	"testing/synctest"
	"time"

	"frostline/api/wire"
	"frostline/domain/model"
	"frostline/ports"
	"frostline/schema"
)

// sleepHost is one host's devices: which were asked to sleep, which sleep now, and every freeze and thaw in order.
type sleepHost struct {
	wakeErr  error
	stateErr error // no record can be read
	sleepErr error
	idle     map[model.DeviceID]time.Duration
	asleep   map[model.DeviceID]bool
	awake    map[model.DeviceID]string // why it must run on
	did      []string
	mu       sync.Mutex
	slow     atomic.Bool // a freeze takes until it is given up
}

func (h *sleepHost) Sleepers(context.Context) ([]model.DeviceID, error) {
	h.mu.Lock()
	defer h.mu.Unlock()
	var out []model.DeviceID
	for d := range h.idle {
		out = append(out, d)
	}
	return out, h.stateErr
}

func (h *sleepHost) State(_ context.Context, d model.DeviceID) (ports.SleepState, bool, error) {
	h.mu.Lock()
	defer h.mu.Unlock()
	if h.stateErr != nil {
		return ports.SleepState{}, false, h.stateErr
	}
	return ports.SleepState{Idle: h.idle[d], Asleep: h.asleep[d]}, h.idle[d] > 0, nil
}

func (h *sleepHost) PutToSleep(_ context.Context, d model.DeviceID) (bool, error) {
	h.mu.Lock()
	defer h.mu.Unlock()
	return h.asleep[d], h.stateErr
}

// fail makes every read of a record fail with err, nil for none.
func (h *sleepHost) fail(err error) {
	h.mu.Lock()
	defer h.mu.Unlock()
	h.stateErr = err
}

func (h *sleepHost) KeptAwake(_ context.Context, d model.DeviceID) string {
	h.mu.Lock()
	defer h.mu.Unlock()
	return h.awake[d]
}

func (h *sleepHost) Sleep(ctx context.Context, d model.DeviceID) error {
	if h.slow.Load() {
		<-ctx.Done()
		return ctx.Err()
	}
	h.mu.Lock()
	defer h.mu.Unlock()
	if h.sleepErr != nil {
		return h.sleepErr
	}
	h.asleep[d], h.did = true, append(h.did, "sleep "+string(d))
	return nil
}

func (h *sleepHost) Wake(_ context.Context, d model.DeviceID) (bool, error) {
	h.mu.Lock()
	defer h.mu.Unlock()
	if !h.asleep[d] {
		return false, nil
	}
	if h.wakeErr != nil {
		return false, h.wakeErr
	}
	h.asleep[d], h.did = false, append(h.did, "wake "+string(d))
	return true, nil
}

func (h *sleepHost) Keep(_ context.Context, d model.DeviceID) error {
	h.mu.Lock()
	defer h.mu.Unlock()
	h.asleep[d] = false
	return nil
}

func (h *sleepHost) log() []string {
	h.mu.Lock()
	defer h.mu.Unlock()
	return slices.Clone(h.did)
}

func sleeperOf(devices ...model.DeviceID) (*Sleeper, *sleepHost) {
	h := &sleepHost{idle: map[model.DeviceID]time.Duration{}, asleep: map[model.DeviceID]bool{}, awake: map[model.DeviceID]string{}}
	s := &Sleeper{Host: h}
	for _, d := range devices {
		h.idle[d] = 3 * time.Second
		s.Set(string(d), 3*time.Second)
	}
	return s, h
}

func enter(t *testing.T, s *Sleeper, device string) func() {
	t.Helper()
	leave, err := s.Enter(t.Context(), device)
	if err != nil {
		t.Fatal(err)
	}
	return leave
}

// after lets d pass and every goroutine come to rest.
func after(d time.Duration) {
	time.Sleep(d)
	synctest.Wait()
}

func did(t *testing.T, h *sleepHost, want ...string) {
	t.Helper()
	if got := h.log(); !slices.Equal(got, want) {
		t.Fatalf("the host did %v, want %v", got, want)
	}
}

// A device falls asleep once its idle time has passed since its LAST call ended, not since one began and not while another is still on
// it, and the next call finds it awake.
func TestADeviceSleepsBetweenItsCalls(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		s, h := sleeperOf("d1")
		look, wait := enter(t, s, "d1"), enter(t, s, "d1")
		after(10 * time.Second)
		look()
		after(10 * time.Second)
		did(t, h) // the wait is on it still
		wait()
		wait() // a second leave counts nothing
		after(2900 * time.Millisecond)
		did(t, h)
		after(200 * time.Millisecond)
		did(t, h, "sleep d1")
		tap := enter(t, s, "d1")
		did(t, h, "sleep d1", "wake d1")
		after(time.Minute)
		did(t, h, "sleep d1", "wake d1")
		tap()
		after(4 * time.Second)
		did(t, h, "sleep d1", "wake d1", "sleep d1")
	})
}

// A call that comes while its device is being put to sleep ends that at once: it never waits the freeze out.
func TestACallEndsASleepThatIsBeingMade(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		s, h := sleeperOf("d1")
		h.slow.Store(true)
		after(5 * time.Second) // the freeze runs since second 3
		began := time.Now()
		leave := enter(t, s, "d1")
		if waited := time.Since(began); waited != 0 {
			t.Fatalf("the call waited %v", waited)
		}
		after(time.Minute)
		did(t, h)
		h.slow.Store(false)
		leave()
		after(4 * time.Second)
		did(t, h, "sleep d1")
	})
}

// What keeps a device awake is asked again after each idle time, a person's hold too; without a call it falls asleep once it is over.
func TestADeviceThatIsNeededStaysAwake(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		s, h := sleeperOf()
		var held atomic.Bool
		held.Store(true)
		s.Held = func(device string) bool { return device == "d2" && held.Load() }
		h.awake["d1"], h.idle["d1"], h.idle["d2"] = "a recording runs", 3*time.Second, 3*time.Second
		s.Start(t.Context())
		after(20 * time.Second)
		did(t, h)
		h.mu.Lock()
		h.awake["d1"] = ""
		h.mu.Unlock()
		after(4 * time.Second)
		did(t, h, "sleep d1")
		held.Store(false)
		after(4 * time.Second)
		did(t, h, "sleep d1", "sleep d2")
	})
}

// A device nobody asked this of is never touched, one told 0 no longer, and a device that is down is forgotten.
func TestOnlyADeviceThatWasAskedToSleeps(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		s, h := sleeperOf("d1", "gone")
		enter(t, s, "plain")()
		s.Set("d1", 0)
		h.mu.Lock()
		delete(h.idle, "gone") // it went down
		h.mu.Unlock()
		after(time.Hour)
		did(t, h)
		if len(s.phones) != 0 {
			t.Fatalf("%d devices are kept in mind for nothing", len(s.phones))
		}
	})
}

// A timer that ran out as a call came is too late to be stopped. Its device stays awake for as long as the call runs, and falls asleep
// one idle time after it.
func TestATimerThatRanOutAsACallCameFreezesNothingUnderIt(t *testing.T) {
	clock := newFakeClock()
	h := &sleepHost{idle: map[model.DeviceID]time.Duration{"d1": 3 * time.Second}, asleep: map[model.DeviceID]bool{}}
	s := &Sleeper{Host: h, Clock: clock}
	s.Set("d1", 3*time.Second)
	ranOut := clock.timers[0].f
	leave := enter(t, s, "d1")
	ranOut()
	did(t, h)
	leave()
	clock.Advance(3 * time.Second)
	did(t, h, "sleep d1")
}

// An up that asks for it is itself a call on the device: the idle time begins when it has answered.
func TestTheIdleTimeBeginsWhenTheUpHasAnswered(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		s, h := sleeperOf()
		leave := enter(t, s, "d1")
		h.mu.Lock()
		h.idle["d1"] = 3 * time.Second
		h.mu.Unlock()
		s.Set("d1", 3*time.Second)
		after(10 * time.Second)
		did(t, h)
		leave()
		after(4 * time.Second)
		did(t, h, "sleep d1")
	})
}

// A core that starts takes over what the last one left: a device asleep is woken by its next call, one awake falls asleep in time. A
// core that stops puts none to sleep any more.
func TestACoreThatStartsTakesTheSleepersOver(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		last, h := sleeperOf("left", "awake")
		last.Close() // its timers would put a device to sleep beside the new one's
		h.asleep["left"] = true
		s := &Sleeper{Host: h}
		s.Start(t.Context())
		after(4 * time.Second)
		did(t, h, "sleep awake")
		enter(t, s, "left")
		did(t, h, "sleep awake", "wake left")
		enter(t, s, "awake")()
		s.Close()
		after(time.Minute)
		did(t, h, "sleep awake", "wake left", "wake awake")
	})
}

// A core that cannot read every record when it starts says so once and looks again, more and more rarely: a busy store is read soon, a
// damaged record never.
func TestAStartThatCannotReadEveryDeviceLooksAgain(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		last, h := sleeperOf("d1")
		last.Close() // what sleeps below is the new core's doing
		h.fail(errors.New("the record of d1 is damaged"))
		said, all := &strings.Builder{}, &strings.Builder{}
		s := &Sleeper{Host: h, Log: slog.New(slog.NewTextHandler(said, nil))}
		s.Start(t.Context())
		after(20 * time.Minute)
		if n := strings.Count(said.String(), "could not all be read"); n != 1 {
			t.Errorf("said %d times:\n%s", n, said)
		}
		s.mu.Lock()
		s.Log = slog.New(slog.NewTextHandler(all, &slog.HandlerOptions{Level: slog.LevelDebug}))
		s.mu.Unlock()
		after(2 * time.Hour)
		if n := strings.Count(all.String(), "could not all be read"); n < 5 || n > 10 {
			t.Errorf("looked %d times in two hours", n)
		}
		h.fail(nil)
		after(20 * time.Minute)
		did(t, h, "sleep d1")
		s.Close()
	})
}

// hurriedHost gives up when its caller has.
type hurriedHost struct{ *sleepHost }

func (h hurriedHost) Wake(ctx context.Context, d model.DeviceID) (bool, error) {
	if err := ctx.Err(); err != nil {
		return false, err
	}
	return h.sleepHost.Wake(ctx, d)
}

// A caller that is gone when its device is woken leaves no device half woken.
func TestAWakeIsNotCutShortByItsCaller(t *testing.T) {
	s, h := sleeperOf("d1")
	s.Host = hurriedHost{h}
	h.asleep["d1"] = true
	ctx, gone := context.WithCancel(t.Context())
	gone()
	leave, err := s.Enter(ctx, "d1")
	if err != nil {
		t.Error(err)
	}
	leave()
	s.Close()
	did(t, h, "wake d1")
}

// A device that cannot be woken answers no call, and says how to go on; down and device resume run all the same.
func TestADeviceThatCannotBeWokenRefusesTheCall(t *testing.T) {
	s, h := sleeperOf("d1")
	h.asleep["d1"], h.wakeErr = true, errors.New("systemd did not answer")
	server := &Server{cfg: Config{Pause: &PauseGate{Sleep: s}}}
	for name, refused := range map[string]bool{"tap": true, "down": false, "device resume": false, "status": false} {
		leave, f := server.enterDevice(t.Context(), &Verb{Name: name, Guard: Guard{DeviceGate: "owner"}}, &wire.Call{Device: "d1"}, nil)
		leave()
		if (f != nil) != refused {
			t.Errorf("%s: %+v", name, f)
		}
		if f != nil && (f.Next != "frostline --device d1 device resume" || f.Class != ClassSession) {
			t.Errorf("%s: %+v", name, f)
		}
	}
}

// Every verb is judged: a new one wakes its device until somebody decides otherwise here, and what only reads the core's records never
// does.
func TestWhichCallsWakeADevice(t *testing.T) {
	cat, err := schema.Commands()
	if err != nil {
		t.Fatal(err)
	}
	verbs, err := ManifestFromSchema(&cat)
	if err != nil {
		t.Fatal(err)
	}
	for _, name := range []string{"look", "tap", "type", "swipe", "key", "gesture", "wait", "expect", "up", "relaunch", "down", "fork", "record", "live", "scene",
		"frame", "test", "net", "report", "autopsy", "state save", "state push", "state clear", "device conditions", "device hold", "device resume", "device push", "_ocr"} {
		verb, ok := verbs.Lookup(name)
		if !ok || !WakesDevice(&verb, nil) {
			t.Errorf("%s does not wake its device (known %v)", name, ok)
		}
	}
	for _, name := range append(sleepPasses(), "logs", "app list", "app add", "version", "device types", "_session") {
		verb, ok := verbs.Lookup(name)
		if !ok || WakesDevice(&verb, nil) {
			t.Errorf("%s wakes its device (known %v)", name, ok)
		}
	}
	logs, ok := verbs.Lookup("logs")
	if !ok {
		t.Fatal("no logs")
	}
	args, err := SchemaDecoder(&cat, "logs")(json.RawMessage(`{"cursor":12}`))
	if err != nil {
		t.Fatal(err)
	}
	if !WakesDevice(&logs, args) {
		t.Error("somebody follows the log, and the app stands still")
	}
}

// A record that cannot be read when the idle time ends changes nothing: the device sleeps after the next one.
func TestAFailedReadAtTheEndOfTheIdleTimeIsTriedAgain(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		_, h := sleeperOf("d1")
		h.fail(errors.New("database is locked"))
		after(4 * time.Second)
		did(t, h)
		h.fail(nil)
		after(3 * time.Second)
		did(t, h, "sleep d1")
	})
}

// A core that starts and cannot read the records leaves no device frozen: the next call wakes one that sleeps, and it sleeps again
// afterwards; one that is awake sleeps once the records can be read.
func TestACoreThatCannotReadTheSleepersAtItsStartWakesThemAllTheSame(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		s, h := sleeperOf()
		h.idle["left"], h.idle["awake"], h.asleep["left"] = 3*time.Second, 3*time.Second, true
		ctx, cancel := context.WithCancel(t.Context())
		h.fail(errors.New("database is locked"))
		s.Start(ctx)
		after(20 * time.Second)
		did(t, h)
		h.fail(nil)
		leave := enter(t, s, "left")
		did(t, h, "wake left")
		leave()
		after(4 * time.Second)
		did(t, h, "wake left", "sleep left")
		after(10 * time.Second) // the second look, 30 s after the first
		did(t, h, "wake left", "sleep left", "sleep awake")
		cancel() // the core stops
		s.Close()
	})
}

// A device that a person paused is asked again after every idle time, and the log says so once.
func TestWhyADeviceIsNotPutToSleepIsLoggedOnce(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		s, h := sleeperOf()
		var out strings.Builder
		s.Log = slog.New(slog.NewTextHandler(&out, nil))
		h.idle["d1"], h.sleepErr = 3*time.Second, errors.New("the device is paused (device pause)")
		s.Set("d1", 3*time.Second)
		after(time.Hour)
		if n := strings.Count(out.String(), "not put to sleep"); n != 1 {
			t.Errorf("an hour of a paused device: %d lines", n)
		}
		enter(t, s, "d1")()
		h.mu.Lock()
		h.sleepErr = nil
		h.mu.Unlock()
		after(4 * time.Second)
		enter(t, s, "d1")()
		h.mu.Lock()
		h.sleepErr = errors.New("the device is paused (device pause)")
		h.mu.Unlock()
		after(time.Minute)
		if n := strings.Count(out.String(), "not put to sleep"); n != 2 {
			t.Errorf("paused again after a sleep: %d lines", n)
		}
		s.Close()
	})
}

// The server gives its sleeper the book of who drives: a device that a person holds stays awake, and sleeps once it is given back.
func TestADeviceAPersonHoldsStaysAwake(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		s, h := sleeperOf()
		h.idle["d1"] = 3 * time.Second
		server, err := NewServer(&Config{Pause: &PauseGate{Sleep: s}})
		if err != nil {
			t.Fatal(err)
		}
		server.people.Hold("d1", "L1", time.Minute)
		s.Start(t.Context())
		after(50 * time.Second)
		did(t, h)
		server.people.Release("d1", "L1")
		after(4 * time.Second)
		did(t, h, "sleep d1")
		s.Close()
	})
}

// slowThaw is a host whose freeze, once given up, needs a moment until the device runs again.
type slowThaw struct {
	*sleepHost
	freezing chan struct{}
}

func (h slowThaw) Sleep(ctx context.Context, _ model.DeviceID) error {
	close(h.freezing)
	<-ctx.Done()
	time.Sleep(100 * time.Millisecond)
	h.mu.Lock()
	defer h.mu.Unlock()
	h.did = append(h.did, "gave the sleep up")
	return ctx.Err()
}

// A person's pause that comes while its device is being put to sleep ends that first: a freeze still on its way would thaw what the
// person paused.
func TestAPauseWaitsForASleepThatIsBeingMade(t *testing.T) {
	h := slowThaw{&sleepHost{idle: map[model.DeviceID]time.Duration{"d1": time.Hour}, asleep: map[model.DeviceID]bool{}}, make(chan struct{})}
	s := &Sleeper{Host: h}
	s.Set("d1", time.Millisecond)
	<-h.freezing
	s.Set("d1", time.Hour)
	if _, err := s.Keep(t.Context(), "d1", func(context.Context) (bool, error) {
		h.mu.Lock()
		defer h.mu.Unlock()
		h.did = append(h.did, "paused")
		return false, nil
	}); err != nil {
		t.Fatal(err)
	}
	s.Close()
	did(t, h.sleepHost, "gave the sleep up", "paused")
}

// A pause that fails takes nothing over: the device sleeps on, and the next call wakes it.
func TestAPauseThatFailsLeavesTheSleepToTheNextCall(t *testing.T) {
	s, h := sleeperOf("d1")
	h.asleep["d1"] = true
	if _, err := s.Keep(t.Context(), "d1", func(context.Context) (bool, error) { return false, errors.New("systemd did not answer") }); err == nil {
		t.Fatal("the pause failed, and nobody says so")
	}
	enter(t, s, "d1")()
	s.Close()
	did(t, h, "wake d1")
}

// The core that stops ends its timers: no device falls asleep under a core that is gone.
func TestAServerThatStopsPutsNoDeviceToSleep(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		s, h := sleeperOf()
		server, err := NewServer(&Config{Pause: &PauseGate{Sleep: s}})
		if err != nil {
			t.Fatal(err)
		}
		h.idle["d1"] = 3 * time.Second
		s.Start(t.Context())
		after(2 * time.Second)
		server.Stop()
		after(time.Minute)
		did(t, h)
	})
}

// The second look of a start that could not read every device leaves the idle time of one that is known already as it runs.
func TestASecondLookDoesNotBeginAnIdleTimeAgain(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		s, h := sleeperOf()
		h.idle["d1"] = 40 * time.Second
		h.fail(errors.New("database is locked"))
		s.Start(t.Context())
		h.fail(nil)
		s.Set("d1", 40*time.Second) // an up meanwhile
		after(39 * time.Second)     // the second look was at 30
		did(t, h)
		after(2 * time.Second)
		did(t, h, "sleep d1")
		s.Close()
	})
}

// Slept is what admission asks: a device asleep now, and one that a call woke a moment ago; not one that stayed awake, nor one whose
// last sleep is long over.
func TestWhetherADeviceSleptLately(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		s, _ := sleeperOf("d1")
		slept := func(want bool) {
			t.Helper()
			if got := s.Slept(t.Context(), "d1", 2*time.Minute); got != want {
				t.Fatalf("slept lately: %v, want %v", got, want)
			}
		}
		slept(false)
		after(4 * time.Second)
		slept(true)
		after(time.Hour)
		slept(true)
		leave := enter(t, s, "d1")
		after(119 * time.Second)
		slept(true)
		after(2 * time.Second)
		slept(false)
		leave()
		s.Close()
		if (*Sleeper)(nil).Slept(t.Context(), "d1", time.Hour) {
			t.Fatal("no sleeper, and a device slept")
		}
	})
}
