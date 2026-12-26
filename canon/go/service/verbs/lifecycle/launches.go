package lifecycleverbs

import (
	"context"
	"encoding/json"
	"log/slog"
	"slices"
	"sync"
	"time"

	"frostline/domain/lifecycle"
	"frostline/internal/sampler"
	agentsession "frostline/session"
)

// launches are the ups the core has taken whose launch step has not returned. Until it has, the device's record may not exist
// yet or name no supervisor, and a down that only read the record answered `no-session` while the launch went on and booted the
// device (lab 10, 4.38.12: a down 1.5 s into up). A down cancels the ones it covers and waits for them. The zero value is ready;
// a nil one (a handler built alone) tracks nothing.
type launches struct {
	pending []*launch
	// restarts are the relaunches running now: a down that arrives while one does calls it off (restart).
	restarts []*restart
	mu       sync.Mutex
}

// restart is a relaunch that may stop its device and start it again. `down` waits for no relaunch, and between that restart's
// own down and its new launch there is nothing for a down to cancel, so each down says here that it came: the restart then
// starts nothing, or stops what it started.
type restart struct {
	device  string
	pins    []string  // the sessions the downs that came named
	befores []float64 // the --started-before times of those that named a time
	since   float64   // when the launch being restarted began (set once it is read)
	any     bool      // a down that named neither came
}

// covers says whether a down that came means the restart of the launch whose lineage (its id, then the ids it took the
// place of) is given: a down that names any of them stops it, as DownMismatch says.
func (r *restart) covers(lineage []string) bool {
	return r.any || slices.ContainsFunc(r.pins, func(pin string) bool { return slices.Contains(lineage, pin) }) ||
		slices.ContainsFunc(r.befores, func(t float64) bool { return r.since <= t })
}

// restartsOwn marks the context of a restart's own down, which calls nothing off.
type restartsOwn struct{}

// restarting notes that a relaunch of device runs from now.
func (l *launches) restarting(device string) *restart {
	r := &restart{device: device}
	if l != nil {
		l.mu.Lock()
		defer l.mu.Unlock()
		l.restarts = append(l.restarts, r)
	}
	return r
}

// continuing notes when the launch r is about to restart began.
func (l *launches) continuing(r *restart, since float64) {
	if l == nil || r == nil {
		return
	}
	l.mu.Lock()
	defer l.mu.Unlock()
	r.since = since
}

// callOff tells the running relaunches of the devices covers picks that a down came, with ask's words.
func (l *launches) callOff(ask lifecycle.DownAsk, covers func(device string) bool) {
	if l == nil {
		return
	}
	l.mu.Lock()
	defer l.mu.Unlock()
	for _, r := range l.restarts {
		switch {
		case !covers(r.device):
		case ask.Session != "":
			r.pins = append(r.pins, ask.Session)
		case ask.StartedBefore != nil:
			r.befores = append(r.befores, *ask.StartedBefore)
		default:
			r.any = true
		}
	}
}

// calledOff says whether a down that means the restart of the launch with lineage came since r began.
func (l *launches) calledOff(r *restart, lineage []string) bool {
	if l == nil || r == nil {
		return false
	}
	l.mu.Lock()
	defer l.mu.Unlock()
	return r.covers(lineage)
}

// restarted is calledOff as the relaunch's last word: in the same step it stops listening, so a down that comes after is an
// ordinary down of the device's new record.
func (l *launches) restarted(r *restart, lineage []string) bool {
	if l == nil || r == nil {
		return false
	}
	l.mu.Lock()
	defer l.mu.Unlock()
	l.restarts = slices.DeleteFunc(l.restarts, func(o *restart) bool { return o == r })
	return r.covers(lineage)
}

type launch struct {
	began     time.Time
	done      chan struct{}
	off       chan struct{} // closed when a down cancels it
	device    string
	end       sync.Once
	cancelled bool // under launches.mu
	started   bool // the launch step started a session; written before done is closed
}

func (l *launches) begin(device string, now time.Time) *launch {
	p := &launch{device: device, began: now, done: make(chan struct{}), off: make(chan struct{})}
	if l != nil {
		l.mu.Lock()
		defer l.mu.Unlock()
		l.pending = append(l.pending, p)
	}
	return p
}

// finish says the launch step is over: the record names what was started, or nothing was.
func (l *launches) finish(p *launch, started bool) {
	p.end.Do(func() {
		if l != nil {
			l.mu.Lock()
			defer l.mu.Unlock()
			l.pending = slices.DeleteFunc(l.pending, func(o *launch) bool { return o == p })
		}
		p.started = started
		close(p.done)
	})
}

func (l *launches) wasCancelled(p *launch) bool {
	if l == nil {
		return false
	}
	l.mu.Lock()
	defer l.mu.Unlock()
	return p.cancelled
}

// cancel marks and returns the pending launches that covers picks.
func (l *launches) cancel(covers func(*launch) bool) []*launch {
	if l == nil {
		return nil
	}
	l.mu.Lock()
	defer l.mu.Unlock()
	var out []*launch
	for _, p := range l.pending {
		if covers(p) {
			if !p.cancelled {
				close(p.off)
			}
			p.cancelled = true
			out = append(out, p)
		}
	}
	return out
}

// coveredBy is the pick of one device's down: one that names a session or only an unclaimed standby means a launch that has a
// record already (an `up` itself ends sessions that way, so waiting for it would wait for itself), and --started-before means
// the launches that began before that time.
func coveredBy(device string, ask lifecycle.DownAsk) func(*launch) bool {
	return func(p *launch) bool {
		return p.device == device && ask.Session == "" && !ask.Unclaimed &&
			(ask.StartedBefore == nil || unixSeconds(p.began) <= *ask.StartedBefore)
	}
}

// settled waits until each launch step is over, for at most within, and reports whether any of them started a session.
func settled(ctx context.Context, pending []*launch, within time.Duration) (started, over bool) {
	timer := time.NewTimer(within)
	defer timer.Stop()
	for _, p := range pending {
		select {
		case <-p.done:
			started = started || p.started
		case <-timer.C:
			return started, false
		case <-ctx.Done():
			return started, false
		}
	}
	return started, true
}

// settleWindow bounds how long a core that started waits for an ended core's launch to write its record before it drops that
// launch's claim: a launch writes its record within seconds of its start.
var settleWindow = 3 * time.Minute //nolint:gochecknoglobals // a test shortens it

// settleClaims settles, as a core starts and before it serves, the agent sessions' claims that a core which ended mid-launch left
// with no run (session.Store.SettleUnbound, REVIEW-2028b N1): each is bound to its device's newest run when that run's record
// carries the claim's launch token (the ended core's own launch, which stays its session's), and dropped when another launch's run
// is newest. A claim whose device has no record yet, or only the one it had as this core started (the ended core's launch is still
// writing its own), is settled again at each change of that record, and dropped after settleWindow. It covers up and fork alike.
func settleClaims(ctx context.Context, book *agentsession.Store, records DownSessions) {
	if book == nil || records == nil {
		return
	}
	read := func(device string) (agentsession.NewestRun, bool) {
		raw, found, getErr := records.Get(ctx, device)
		if getErr != nil || !found {
			return agentsession.NewestRun{}, false
		}
		var doc struct {
			ID     string `json:"id"`
			Launch string `json:"launch"`
		}
		if json.Unmarshal(raw, &doc) != nil || doc.ID == "" {
			return agentsession.NewestRun{}, false
		}
		return agentsession.NewestRun{ID: doc.ID, Launch: doc.Launch}, true
	}
	before := map[string]string{} // the run each device's record named as this core started; written only in this first pass
	asStarted := func(device string) (agentsession.NewestRun, bool) {
		run, ok := read(device)
		before[device], run.Before = run.ID, true
		return run, ok
	}
	bound, dropped, waiting, err := book.SettleUnbound("", false, asStarted)
	if bound+dropped+len(waiting) > 0 || err != nil {
		slog.Warn("agent sessions: settled the claims an ended core's launches left", "bound", bound, "dropped", dropped, "waiting", waiting, "err", err)
	}
	var watching sync.Map // the devices a watcher settles: one each, however many passes leave one waiting
	watch := func(waiting []string) {
		for _, device := range slices.Compact(slices.Sorted(slices.Values(waiting))) {
			if _, on := watching.LoadOrStore(device, true); on {
				continue
			}
			started := before[device]
			since := func(device string) (agentsession.NewestRun, bool) {
				run, ok := read(device)
				run.Before = ok && run.ID == started
				return run, ok
			}
			go func() {
				defer watching.Delete(device) // a device marked waiting again later gets a watcher again
				settleWhenWritten(ctx, book, records, device, since)
			}()
		}
	}
	watch(waiting)
	if err == nil {
		return
	}
	// a record that could not be read or written: its claims hold until a pass settles them all (session's endedUnsettled), which
	// is tried again, sooner first. A device first read now is taken as it was at the start: its claim waits, not drops.
	again := func(device string) (agentsession.NewestRun, bool) {
		run, ok := read(device)
		started, seen := before[device]
		if !seen {
			before[device] = run.ID
		}
		run.Before = !seen || ok && run.ID == started
		return run, ok
	}
	go settleAgain(ctx, func() ([]string, error) {
		bound, dropped, waiting, err := book.SettleUnbound("", false, again)
		if bound+dropped+len(waiting) > 0 || err != nil {
			slog.Warn("agent sessions: settled again the claims an ended core's launches left", "bound", bound, "dropped", dropped, "waiting", waiting, "err", err)
		}
		return waiting, err
	}, watch, settleRetry)
}

// settleRetry is the first wait before settleClaims tries again a pass that could not read every record; each next one doubles, up
// to settleRetryMax.
var settleRetry = 5 * time.Second //nolint:gochecknoglobals // a test shortens it

const settleRetryMax = 2 * time.Minute

// settleAgain runs pass until it reads every record (err nil) or ctx ends, waiting first, then twice as long each time; the devices a
// pass leaves waiting are watched (watch).
func settleAgain(ctx context.Context, pass func() ([]string, error), watch func([]string), wait time.Duration) {
	backoff := sampler.Doubling(sampler.Retry, wait, max(wait, settleRetryMax))
	for backoff.Wait(ctx) == nil {
		waiting, err := pass()
		watch(waiting)
		if err == nil {
			return
		}
	}
}

// settleWhenWritten settles device's claim again at each change of its record, until it is settled, and at settleWindow for good. A
// pass that cannot read or write the claim leaves the device unsettled (its owners unreadable: session's devicesUnsettled), and is
// tried again, sooner first, until one reads and writes it; the window still ends the wait, so the final pass
// comes at settleWindow however the passes before it went, and one that fails is tried again by this watcher alone (SEC-3424-delta2
// F-C).
func settleWhenWritten(ctx context.Context, book *agentsession.Store, records DownSessions, device string, newest agentsession.Newest) {
	windowUp := make(chan struct{})
	window := time.AfterFunc(settleWindow, func() { close(windowUp) })
	defer window.Stop()
	final := false
	var retry *sampler.Backoff
	for {
		changed := records.Changed(device) // taken before the read, so a write between the two is not missed
		bound, dropped, waiting, err := book.SettleUnbound(device, final, newest)
		if err != nil {
			slog.Warn("agent sessions: a claim an ended core's launch left could not be settled; trying again", "device", device, "err", err)
			if retry == nil {
				retry = sampler.Doubling(sampler.Retry, settleRetry, max(settleRetry, settleRetryMax))
			}
			var wake <-chan struct{} // the window, until it has ended: a closed channel would wake every wait at once
			if !final {
				wake = windowUp
			}
			if retry.WaitOrWake(ctx, wake) != nil {
				return
			}
			select {
			case <-windowUp:
				final = true
			default:
			}
			continue
		}
		retry = nil
		if len(waiting) == 0 || final {
			if bound+dropped > 0 {
				msg := "agent sessions: settled a claim an ended core's launch left"
				if final {
					msg = "agent sessions: an ended core's launch wrote no record: its claim is dropped"
				}
				slog.Warn(msg, "device", device, "bound", bound, "dropped", dropped)
			}
			return
		}
		select {
		case <-changed:
		case <-windowUp:
			final = true
		case <-ctx.Done():
			return
		}
	}
}
