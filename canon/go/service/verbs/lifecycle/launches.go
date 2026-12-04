package lifecycleverbs

import (
	"context"
	"encoding/json"
	"log/slog"
	"slices"
	"sync"
	"time"

	"frostline/domain/lifecycle"
	agentsession "frostline/session"
)

// launches are the ups the core has taken whose launch step has not returned. Until it has, the device's record may not exist
// yet or name no supervisor, and a down that only read the record answered `no-session` while the launch went on and booted the
// device (lab 10, 4.38.12: a down 1.5 s into up). A down cancels the ones it covers and waits for them. The zero value is ready;
// a nil one (a handler built alone) tracks nothing.
type launches struct {
	pending []*launch
	mu      sync.Mutex
}

type launch struct {
	began     time.Time
	done      chan struct{}
	device    string
	end       sync.Once
	cancelled bool // under launches.mu
	started   bool // the launch step started a session; written before done is closed
}

func (l *launches) begin(device string, now time.Time) *launch {
	p := &launch{device: device, began: now, done: make(chan struct{})}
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
const settleWindow = 3 * time.Minute

// settleClaims settles, as a core starts and before it serves, the agent sessions' claims that a core which ended mid-launch left
// with no run (session.Store.SettleUnbound, REVIEW-2028b N1): each is bound to its device's newest run when that run's launch
// began before this core did (born), so the ended core's own launch stays its session's, and dropped otherwise. A claim whose
// device has no launch record yet (the ended core's launch is still writing it) is settled again at each change of that record,
// and dropped after settleWindow. It covers up and fork alike. A run's start is its record's t_up.
func settleClaims(ctx context.Context, book *agentsession.Store, records DownSessions, born time.Time) {
	if book == nil || records == nil {
		return
	}
	newest := func(device string) (string, time.Time, bool) {
		raw, found, getErr := records.Get(ctx, device)
		if getErr != nil || !found {
			return "", time.Time{}, false
		}
		var doc struct {
			ID  string  `json:"id"`
			TUp float64 `json:"t_up"`
		}
		if json.Unmarshal(raw, &doc) != nil || doc.TUp <= 0 {
			return "", time.Time{}, false
		}
		return doc.ID, time.Unix(0, int64(doc.TUp*1e9)), true
	}
	bound, dropped, waiting, err := book.SettleUnbound(born, "", false, newest)
	if bound+dropped+len(waiting) > 0 || err != nil {
		slog.Warn("agent sessions: settled the claims an ended core's launches left", "bound", bound, "dropped", dropped, "waiting", waiting, "err", err)
	}
	for _, device := range waiting {
		go settleWhenWritten(ctx, book, records, born, device, newest)
	}
}

// settleWhenWritten settles device's claim again at each change of its record, until it is settled, and at settleWindow for good.
func settleWhenWritten(ctx context.Context, book *agentsession.Store, records DownSessions, born time.Time, device string, newest agentsession.Newest) {
	window := time.NewTimer(settleWindow)
	defer window.Stop()
	for {
		changed := records.Changed(device) // taken before the read, so a write between the two is not missed
		bound, dropped, waiting, err := book.SettleUnbound(born, device, false, newest)
		if len(waiting) == 0 {
			if bound+dropped > 0 || err != nil {
				slog.Warn("agent sessions: settled a claim an ended core's launch left", "device", device, "bound", bound, "dropped", dropped, "err", err)
			}
			return
		}
		select {
		case <-changed:
		case <-window.C:
			_, dropped, _, err = book.SettleUnbound(born, device, true, newest)
			slog.Warn("agent sessions: an ended core's launch wrote no record: its claim is dropped", "device", device, "dropped", dropped, "err", err)
			return
		case <-ctx.Done():
			return
		}
	}
}
