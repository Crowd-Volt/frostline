// Package sampler is the one place the Go core looks again later. Everything else waits on an event (a pidfd, an inotify watch, a
// blocking flock, a channel, a reply on a pipe); a loop that sleeps or ticks anywhere else fails archtest
// (ENGINE-DESIGN, addendum 12-01: events, not polls).
//
// Three things live here, and each makes its caller say what it is:
//
//   - Until samples a condition that has no event. The caller names one of the Reasons below, which is the written reason it is
//     allowed to sample; a new reason is a change to this file and is reviewed as one.
//   - Heartbeat is a keepalive or a flush on a fixed period: the thing waited for is the time itself.
//   - Backoff and Pause are retry delays and one-shot waits.
package sampler

import (
	"context"
	"errors"
	"reflect"
	"time"
)

// Reason is why a condition is sampled instead of waited for. Its fields are unexported, so every reason is declared in this
// file: the list below is the complete list of things the core polls, with the reason each has no event.
type Reason struct{ name, why string }

// String is the reason's short name.
func (r Reason) String() string { return r.name }

// Why is the sentence that says why there is no event.
func (r Reason) Why() string { return r.why }

// The complete list.
var (
	// PixelStill: "the screen is still" is a duration of no events. The display's present count keeps counting for about two
	// seconds after a touch that drew nothing (MEASURED, taplat r1), so only the pixels say whether anything moved; the
	// sampler is woken by each present, and the quiet window is what is sampled.
	PixelStill = Reason{"pixel-still", "stillness is a duration of no events; the present count over-counts after a touch that drew nothing"}
	// ValueStill: a typed field's value has stopped changing. The app publishes no notification for a field's text settling.
	ValueStill = Reason{"value-still", "the app announces no event when a field's text stops changing"}
	// CPURate: "below X percent of a core" has no event; the kernel exposes counters, not thresholds.
	CPURate = Reason{"cpu-rate", "the kernel has no event for a CPU rate falling under a threshold"}
	// ForeignServer: a server we did not start (Metro) is asked whether it answers; there is nothing to wait on.
	ForeignServer = Reason{"foreign-server", "a server we did not start has no event for being healthy"}
	// Keepalive: a ping that keeps an idle connection open and finds a dead one: the period is the point, nothing is polled.
	Keepalive = Reason{"keepalive", "a keepalive's period is the time itself: the peer announces nothing when it is merely idle"}
	// ConditionsKept: what a device's conditions keeper looks at each second: the device's own connections, whether its cgroup and its
	// DNS socket are still there, and what its app's log says. Nothing announces the first three to an account without rights over the
	// network, and a watch on the log's folder would wake for every frame the device draws there.
	ConditionsKept = Reason{"conditions-kept", "a device's connections, its cgroup's end and its DNS daemon's new socket have no event here"}
	// Descriptors: accept failed for want of a descriptor or memory; the kernel does not say when one is free again.
	Descriptors = Reason{"descriptors", "nothing announces that a descriptor is free again"}
	// WriteBehind: state written to a file at most every period, so that a burst of changes is one write.
	WriteBehind = Reason{"write-behind", "changes are coalesced into one write per period; nothing waits for anything"}
	// Watchdog: systemd's liveness ping while the process runs.
	Watchdog = Reason{"watchdog", "systemd's watchdog wants a ping every period while the process lives"}
	// Stalled: a lock that is never given back raises no event; only asking for it, and getting no answer, shows it.
	Stalled = Reason{"stalled", "a deadlock announces nothing: it shows only as a question the process itself never answers"}
	// Retry: a failed try is repeated later; the failure (no descriptors, a box that is not answering) has no event for "now it works".
	Retry = Reason{"retry", "a failed try has no event for the failure having passed: it is tried again after a growing delay"}
	// NoInotify: the user has no inotify instance left (or the platform has none), so a watch that would have woken the wait is replaced by looking again.
	NoInotify = Reason{"no-inotify", "no inotify instance could be had for this wait; it looks again after a short pause instead"}
	// RevokeCheck: a token revoked by another process (a file replaced) must cut live streams within the promised five seconds;
	// the file watch makes that instant, and this sampler is the net under it for a lost or overflowed watch.
	RevokeCheck = Reason{"revoke-check", "a lost or overflowed file watch must not stretch the promise that a revoke cuts streams within five seconds"}
	// AXTree: the app's accessibility tree can change with no draw and the in-app hook does not push changes yet.
	AXTree = Reason{"ax-tree", "the in-app observer does not push tree changes: a forced re-read stands in until it does"}
	// Descendants: processes forked by a process set that is not in a cgroup have no exit event until they are known.
	Descendants = Reason{"descendants", "a forked descendant has no event until it is found; a cgroup would give one"}
	// NoDisplay: a device with no display record has no present count to wait for, so the wait is the period itself.
	NoDisplay = Reason{"no-display", "no display record exists, so there is no present count to wake on"}
	// BootThreads: a booting device's new threads are moved onto the host CPUs while its launch boost holds (the share launch boost,
	// adapters/hostfacts ShareBoost); the kernel announces no thread's birth, so each is found on the next look.
	BootThreads = Reason{"boot-threads", "the kernel announces no new thread of a unit: the boost finds each on its next look and widens it"}
	// ForeignFile: a file another tool writes in place on a filesystem without change notification (NFS, some overlays).
	ForeignFile = Reason{"foreign-file", "the file system does not report changes (inotify unavailable); the fallback samples"}
	// CostSample: a device's cost is a rate over a minute (CPU used and waited, its memory); the kernel announces neither.
	CostSample = Reason{"cost-sample", "a device's cost is a rate over a minute: the kernel announces no event for CPU used or waited"}
	// Progress: a person's progress line counts the seconds of a step that reports nothing until it ends (app add's first
	// launch): the time is what is shown, and nothing is polled.
	Progress = Reason{"progress", "a progress line shows the seconds a step has taken: the period is the point, nothing is polled"}
	// GuestRing: the guest's scene tap appends to its ring file through a shared mapping, which raises no file event (inotify
	// reports write(2), not stores into a mapping), and the guest cannot signal a host process; the reader looks again every poll,
	// and only while a viewer holds the lease (the tap is idle otherwise).
	GuestRing = Reason{"guest-ring", "the guest appends to its scene ring through a shared mapping, which raises no file event"}
)

// ErrNoReason is returned when Until is given the zero Reason.
var ErrNoReason = errors.New("sampler: a sampled condition needs a Reason")

// Pause waits d, or until ctx ends (then ctx's error). It is the one sleep: a retry delay or a one-shot wait, not a loop.
func Pause(ctx context.Context, d time.Duration) error {
	if d <= 0 {
		return ctx.Err()
	}
	timer := time.NewTimer(d)
	defer timer.Stop()
	select {
	case <-timer.C:
		return nil
	case <-ctx.Done():
		return ctx.Err()
	}
}

// PauseOrWake waits d, or until one of wakes yields (an event that says "look now"; a nil channel never does), or until ctx ends
// (then ctx's error). It is the one-shot form of Wake, for a wait that is part of a larger state machine.
func PauseOrWake(ctx context.Context, d time.Duration, wakes ...<-chan struct{}) error {
	if d <= 0 {
		return ctx.Err()
	}
	timer := time.NewTimer(d)
	defer timer.Stop()
	switch len(wakes) {
	case 0:
		select {
		case <-timer.C:
			return nil
		case <-ctx.Done():
			return ctx.Err()
		}
	case 1:
		select {
		case <-timer.C:
		case <-wakes[0]:
		case <-ctx.Done():
			return ctx.Err()
		}
		return nil
	}
	cases := []reflect.SelectCase{
		{Dir: reflect.SelectRecv, Chan: reflect.ValueOf(timer.C)},
		{Dir: reflect.SelectRecv, Chan: reflect.ValueOf(ctx.Done())},
	}
	for _, w := range wakes {
		cases = append(cases, reflect.SelectCase{Dir: reflect.SelectRecv, Chan: reflect.ValueOf(w)})
	}
	if chosen, _, _ := reflect.Select(cases); chosen == 1 {
		return ctx.Err()
	}
	return nil
}

// Until calls probe at once, then every period, until it reports done, fails, or ctx ends (then ctx's error). Bound the wait
// with context.WithTimeout. A probe that can be woken by something should be woken by it: use Wake for that.
func Until(ctx context.Context, why Reason, period time.Duration, probe func(context.Context) (done bool, err error)) error {
	return Wake(ctx, why, period, nil, probe)
}

// Wake is Until that also probes when an event says "look now": wake returns the channel to wait on before each wait (a
// broadcast channel that is closed and replaced when it fires works), and the period is then only the longest the sampler goes
// without looking. A nil wake, or one that returns nil, never fires.
func Wake(ctx context.Context, why Reason, period time.Duration, wake func() <-chan struct{}, probe func(context.Context) (bool, error)) error {
	if why == (Reason{}) {
		return ErrNoReason
	}
	for {
		if err := ctx.Err(); err != nil {
			return err
		}
		var woken <-chan struct{} // taken before the look: an event that lands during it is not lost
		if wake != nil {
			woken = wake()
		}
		done, err := probe(ctx)
		if err != nil || done {
			return err
		}
		timer := time.NewTimer(period)
		select {
		case <-timer.C:
		case <-woken:
			timer.Stop()
		case <-ctx.Done():
			timer.Stop()
			return ctx.Err()
		}
	}
}

// Heartbeat calls beat every period until ctx ends. It is for keepalives and write-behind flushes, where the wait is the time
// itself and nothing is being polled; why says which. It returns when ctx ends, and never beats after that: a tick that came
// due while beat ran, or alongside the cancel, loses to ctx.
func Heartbeat(ctx context.Context, why Reason, period time.Duration, beat func()) {
	if why == (Reason{}) {
		return
	}
	ticker := time.NewTicker(period)
	defer ticker.Stop()
	for {
		select {
		case <-ticker.C:
			// select picks at random among ready cases, so a pending tick can win over a ctx that already ended.
			if ctx.Err() != nil {
				return
			}
			beat()
		case <-ctx.Done():
			return
		}
	}
}

// ErrStuck is Stuck's answer: the process ran, and its probe did not come back.
var ErrStuck = errors.New("the process ran and made no progress")

// Stuck asks probe a question every period and returns ErrStuck once one question has stayed unanswered for `patience` ticks that
// the process was there for; it returns ctx's error when ctx ends. A process that gets no CPU (a cgroup's quota, memory
// throttling, a stopped machine) lives through no ticks, or late ones, and those do not count: only a process that had its turns
// and still did not answer is stuck. probe is never run twice at once.
func Stuck(ctx context.Context, why Reason, period time.Duration, patience int, probe func()) error {
	if why == (Reason{}) {
		return ErrNoReason
	}
	answered := make(chan struct{}, 1)
	ticker := time.NewTicker(period)
	defer ticker.Stop()
	asked, wait := false, unanswered{last: time.Now(), period: period}
	for {
		select {
		case <-ctx.Done():
			return ctx.Err()
		case <-answered:
			asked, wait.ticks = false, 0
		case <-ticker.C:
			lived := wait.tick(time.Now())
			if !asked {
				asked, wait.ticks = true, 0
				go func() { probe(); answered <- struct{}{} }()
			} else if lived >= patience {
				return ErrStuck
			}
		}
	}
}

// unanswered counts the ticks a question has waited while the process ran.
type unanswered struct {
	last   time.Time
	period time.Duration
	ticks  int
}

// tick counts one, unless it came more than half a period late: then the process was held back, and the wait says nothing about it.
func (u *unanswered) tick(now time.Time) int {
	if now.Sub(u.last) <= u.period+u.period/2 {
		u.ticks++
	}
	u.last = now
	return u.ticks
}

// Backoff is the delay before the next try of something that failed. Steps are the delays in order; the last repeats. The
// zero Backoff does not wait.
type Backoff struct {
	Steps []time.Duration
	n     int
}

// Doubling is a Backoff that starts at first and doubles up to ceiling. why is what is being retried or rescanned.
func Doubling(why Reason, first, ceiling time.Duration) *Backoff {
	if why == (Reason{}) {
		return &Backoff{}
	}
	steps := []time.Duration{first}
	for next := first * 2; next < ceiling && first > 0; next *= 2 {
		steps = append(steps, next)
	}
	if ceiling > first {
		steps = append(steps, ceiling)
	}
	return &Backoff{Steps: steps}
}

// Steps is a Backoff over the given delays, the last repeating.
func Steps(why Reason, steps ...time.Duration) *Backoff {
	if why == (Reason{}) {
		return &Backoff{}
	}
	return &Backoff{Steps: steps}
}

// Next is the delay of the next try and moves on.
func (b *Backoff) Next() time.Duration {
	if len(b.Steps) == 0 {
		return 0
	}
	d := b.Steps[min(b.n, len(b.Steps)-1)]
	b.n++
	return d
}

// Wait pauses for Next, or until ctx ends.
func (b *Backoff) Wait(ctx context.Context) error { return Pause(ctx, b.Next()) }

// WaitOrWake pauses for Next, or until one of wakes yields (a nil channel never does), or until ctx ends: a retry that an event
// ends early, such as a deadline the retried work must still meet.
func (b *Backoff) WaitOrWake(ctx context.Context, wakes ...<-chan struct{}) error {
	return PauseOrWake(ctx, b.Next(), wakes...)
}

// Reset starts the steps again, after a try that worked.
func (b *Backoff) Reset() { b.n = 0 }
