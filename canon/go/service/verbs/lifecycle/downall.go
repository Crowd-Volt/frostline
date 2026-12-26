package lifecycleverbs

import (
	"context"
	"encoding/json"
	"fmt"
	"math"
	"slices"
	"sync"
	"time"

	"frostline/domain/lifecycle"
	"frostline/ports"
	"frostline/service"
)

// allEndIn is what `down --all` checks after its devices were stopped: the prefixes of their launches and the (device, session)
// pairs it meant, for up to timeout seconds when wait is set.
type allEndIn struct {
	prefixes map[string]bool
	meant    map[[2]string]bool
	timeout  float64
	wait     bool
}

// allEnded is the check's answer: the processes left on those prefixes, the meant devices still live, what anyone else left
// over (as `_ps` lists it), the stable roots released, how long it waited, and whether nothing was left.
type allEnded struct {
	freed   json.RawMessage
	left    []map[string]any
	live    []string
	others  []map[string]any
	waited  float64
	settled bool
}

// allEndNow is one read of the check: the device processes in `_ps`'s scope and the live session records.
type allEndNow struct {
	left    []lifecycle.DeviceProc
	live    []*stored // meant, not internal
	others  []map[string]any
	devices []string
}

// hostEnd is `down --all`'s check after the stops (the deleted lifecycle._down_all_end and _wait_gone, which read the same
// `_ps`): until no process runs on one of the prefixes and none of the meant devices is live (when asked to wait, up to the
// timeout), else what is there now. The wait is each left process's exit (its pidfd) and each live record's supervisor exit or
// record change, never a timer; a process listed again after its exit was seen ends the wait, as the single stop's does, and
// so does a wait that saw nothing change (after one more read). Then the shared stable roots no launch uses are released.
func (h *Down) hostEnd(ctx context.Context, c *service.Request, tgt ports.RunAs, in allEndIn) (allEnded, error) {
	t0 := h.now()
	end := t0.Add(time.Duration(in.timeout * float64(time.Second)))
	exited := map[int]bool{}
	var now allEndNow
	settled, last := false, false
	for {
		changed := map[string]<-chan struct{}{} // subscribed before the read, so a change right after it is not missed
		for m := range in.meant {
			key := m[0]
			if key == "" {
				key = soloKey
			}
			changed[key] = h.Sessions.Changed(key)
		}
		var err error
		if now, err = h.allEndRead(ctx, c, in); err != nil {
			return allEnded{}, err
		}
		if len(now.left) == 0 && len(now.devices) == 0 {
			settled = true
			break
		}
		again := false
		for _, p := range now.left {
			again = again || exited[p.PID]
		}
		if last || !in.wait || again || !h.now().Before(end) {
			break
		}
		moved, err := h.allEndWait(ctx, &now, end, exited, changed)
		if err != nil {
			return allEnded{}, err
		}
		last = !moved
	}
	out := allEnded{settled: settled, live: now.devices, others: now.others, left: []map[string]any{}}
	if in.wait {
		out.waited = math.Round(h.now().Sub(t0).Seconds()*100) / 100
	}
	for _, p := range now.left {
		out.left = append(out.left, map[string]any{"pid": p.PID, "comm": p.Comm, "prefix": p.Folder, "age_s": p.AgeS})
	}
	out.freed = h.Stopper.ReleaseStable(ctx, tgt)
	return out, nil
}

// allEndRead reads the check once: the processes on the prefixes, the meant devices still live (sorted by name, the solo device
// as Python named it), and the leftover of processes no live session names.
func (h *Down) allEndRead(ctx context.Context, c *service.Request, in allEndIn) (allEndNow, error) {
	ps := &Ps{Reads: h.Reads}
	all, err := h.load(ctx)
	if err != nil {
		return allEndNow{}, fmt.Errorf("the session records: %w", err)
	}
	var live []*stored
	for _, s := range all {
		if !terminal(str(s.doc, "state")) && s.alive {
			live = append(live, s)
		}
	}
	qctx, cancel := context.WithTimeout(ctx, psDeadline)
	defer cancel()
	procs, err := h.Procs(qctx, ps.scope())
	if err != nil {
		return allEndNow{}, fmt.Errorf("the device processes: %w", err)
	}
	var now allEndNow
	for _, p := range procs {
		if in.prefixes[p.Folder] {
			now.left = append(now.left, p)
		}
	}
	for _, s := range live {
		// Python's live(include_internal=False); a record with no id is no meant session, as Python's ps row with session None
		// equalled no pair
		if d, id := s.device(), str(s.doc, "id"); d != bgDevice && d != lsDevice && id != "" && in.meant[[2]string{d, id}] {
			now.live = append(now.live, s)
			name := s.device()
			if name == "" {
				name = "None" // Python's str() of the solo device's name
			}
			now.devices = append(now.devices, name)
		}
	}
	slices.Sort(now.devices)
	_, now.others = ps.table(live, procs, float64(h.now().UnixNano())/1e9)
	hideProcs(c, all, &now)
	if c.RunOwnerOnly {
		now.others = []map[string]any{} // as `_ps`: no provenance for a path with no authorized session
	}
	return now, nil
}

// allEndWait waits until something the check reads may have changed: the left processes' exits (each one's pidfd, recorded in
// exited), else the first of the live records' supervisor exits or record changes (changed: subscribed before the read), or
// end. It answers whether anything did, and returns only after every wait it started has ended. An exit wait that fails while
// the call goes on (no pidfd to be had) is a wait that saw nothing: the check answers what is there, as the single stop does.
func (h *Down) allEndWait(ctx context.Context, now *allEndNow, end time.Time, exited map[int]bool, changed map[string]<-chan struct{}) (bool, error) {
	if len(now.left) > 0 {
		moved := false
		for _, p := range now.left {
			gone, err := h.Exit(ctx, p.PID, max(0, end.Sub(h.now())))
			if err != nil {
				if ctx.Err() != nil {
					return false, fmt.Errorf("wait for the device processes: %w", err)
				}
				continue // this one cannot be waited on; the others still are
			}
			exited[p.PID] = gone
			moved = moved || gone
		}
		return moved, nil
	}
	wctx, cancel := context.WithTimeout(ctx, max(0, end.Sub(h.now())))
	var waits sync.WaitGroup
	defer waits.Wait()
	defer cancel()
	woke := make(chan struct{}, len(now.live)*2)
	for _, s := range now.live {
		changed, subscribed := changed[s.key]
		if !subscribed {
			changed = h.Sessions.Changed(s.key)
		}
		waits.Go(func() {
			select {
			case <-changed:
				woke <- struct{}{}
			case <-wctx.Done():
			}
		})
		if pid := s.rec.SupervisorPID; pid > 0 {
			waits.Go(func() {
				if gone, _ := h.Exit(wctx, pid, max(0, end.Sub(h.now()))); gone {
					woke <- struct{}{}
				}
			})
		}
	}
	select {
	case <-woke:
		return true, nil
	case <-wctx.Done():
		return false, nil
	}
}
