package service

import (
	"context"
	"slices"
	"time"
)

// ShareWait is how long a call over its account's share waits, first come first served, for one of the account's calls to
// end before it is refused (founder 12-04: wait instead of failing). A call that asks for less time waits that long at most.
// The wait holds the call's connection, so the per-account connection cap and the box's bound it.
const ShareWait = 10 * time.Second

// The share's lanes: a call waits behind the account's earlier calls of its own lane only.
const (
	laneCalls uint8 = iota
	laneStore
	laneDiag
)

// shareLane is one account's line in one lane.
type shareLane struct {
	uid  uint32
	lane uint8
}

// shareWaiter is one call's place in line (not zero-sized, so every place is a distinct pointer).
type shareWaiter struct{ _ byte }

func laneOf(store, diag bool) uint8 {
	switch {
	case store:
		return laneStore
	case diag:
		return laneDiag
	}
	return laneCalls
}

// shareWait is how long a call that asked for deadlineMS (0: none) waits for its share.
func shareWait(deadlineMS int64) time.Duration {
	if deadlineMS > 0 {
		return min(ShareWait, time.Duration(deadlineMS)*time.Millisecond)
	}
	return ShareWait
}

// waitShare waits in key's line (me is the call's place) until the call takes its share, wait ends (refused with the limit and
// how long it waited) or the service stops. changed is the wake taken when the call joined the line, up the devices takeCall read.
// Every waiter judges the share by the last device count it read, never by none (REVIEW-2131 F3); only the head reads it again,
// within what is left of its wait (F5). Not under s.mu.
func (s *Server) waitShare(key shareLane, me *shareWaiter, changed <-chan struct{}, starts bool, up, limit int, wait time.Duration) (func(), *Failure) {
	began := time.Now()
	ctx, cancel := context.WithTimeout(context.Background(), wait)
	defer cancel()
	for {
		select {
		case <-changed:
		case <-ctx.Done():
			s.leaveLine(key, me)
			return nil, callShareRefusal(limit, key.lane == laneStore, key.lane == laneDiag, time.Since(began))
		case <-s.stopped:
			s.leaveLine(key, me)
			return nil, Fail(ClassServiceRestarting, "the Frostline service is restarting; nothing was sent")
		}
		for looked := false; ; looked = true {
			s.mu.Lock()
			head := s.isHead(key, me)
			s.mu.Unlock()
			if head {
				if n, ok := s.shareDevices(ctx, key); ok { // devices may have come up or gone while it waited
					up = n
				}
			}
			s.mu.Lock()
			release, held, ok := s.tryTake(key, up, starts, me)
			if ok {
				s.mu.Unlock()
				return release, nil
			}
			limit = held
			if !head && s.isHead(key, me) && !looked { // it became the head between its look and its try: look again now
				s.mu.Unlock()
				continue
			}
			changed = s.shareChange(key.uid)
			s.mu.Unlock()
			break
		}
	}
}

// isHead says whether me is first in key's line. Under s.mu.
func (s *Server) isHead(key shareLane, me *shareWaiter) bool {
	line := s.shareQ[key]
	return len(line) > 0 && line[0] == me
}

// laneHeld is how many calls key's lane holds now. Under s.mu.
func (s *Server) laneHeld(key shareLane) int {
	switch key.lane {
	case laneStore:
		return s.storesUID[key.uid]
	case laneDiag:
		return s.diagUID[key.uid]
	}
	return s.callsUID[key.uid]
}

// laneCeiling bounds a lane's calls held and waiting together, so the lines of an account never hold more connections than
// MaxConnsPerUID keeps for them beside the other lanes (REVIEW-2131 F1): the calls lane holds its largest share and a line as long
// again; the store and diagnostic lanes, whose calls are short, wait only within their own ceilings.
func laneCeiling(lane uint8) int {
	switch lane {
	case laneStore:
		return MaxStoreConns
	case laneDiag:
		return MaxDiagCalls
	}
	return 2 * MaxCallShare
}

// shareDevices is how many devices count toward the share of key's lane (only the calls lane grows with them), read within ctx;
// false when it could not be read. Not under s.mu.
func (s *Server) shareDevices(ctx context.Context, key shareLane) (int, bool) {
	if key.lane != laneCalls {
		return 0, true
	}
	return s.liveDevices(ctx, key.uid)
}

// shareChange is the channel closed when uid's share may next have room. Under s.mu.
func (s *Server) shareChange(uid uint32) <-chan struct{} {
	ch, ok := s.shareCh[uid]
	if !ok {
		ch = make(chan struct{})
		s.shareCh[uid] = ch
	}
	return ch
}

// shareChanged wakes every call of uid waiting for its share: each looks again, and only the head of its line may take. Under s.mu.
func (s *Server) shareChanged(uid uint32) {
	if ch, ok := s.shareCh[uid]; ok {
		close(ch)
		delete(s.shareCh, uid)
	}
}

// dropWaiter takes me out of key's line and wakes the rest. Under s.mu.
func (s *Server) dropWaiter(key shareLane, me *shareWaiter) {
	line := slices.DeleteFunc(s.shareQ[key], func(w *shareWaiter) bool { return w == me })
	if len(line) == 0 {
		delete(s.shareQ, key)
	} else {
		s.shareQ[key] = line
	}
	s.shareChanged(key.uid)
}

// leaveLine is dropWaiter for a call that gives up its place (its wait ended, or the service stops).
func (s *Server) leaveLine(key shareLane, me *shareWaiter) {
	s.mu.Lock()
	defer s.mu.Unlock()
	s.dropWaiter(key, me)
}

// Waiting is how many of uid's calls wait for its share now (tests wait on it instead of on time).
func (s *Server) Waiting(uid uint32) int {
	s.mu.Lock()
	defer s.mu.Unlock()
	return len(s.shareQ[shareLane{uid: uid, lane: laneCalls}])
}
