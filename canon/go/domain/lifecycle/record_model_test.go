package lifecycle_test

import (
	"errors"
	"slices"
	"testing"

	"frostline/domain/lifecycle"
)

// Every change of a session record's state from every state a record can reach, through the rules the store applies to each write (Follow,
// Replace) and the core to a record whose supervisor is gone (Orphan). A session that is over never comes back, a live one is never
// replaced by a new session unless it is gone, and from every live state there is a way to its end: no device is kept by a record that
// nothing may end.
func TestEveryChangeOfASessionRecord(t *testing.T) {
	t.Parallel()
	type record struct {
		state      string
		supervised bool
	}
	facts := func(r record) *lifecycle.LegacyFacts {
		return &lifecycle.LegacyFacts{Device: "d1", State: r.state, HasSupervisor: r.supervised, Revision: 1}
	}
	var illegal *lifecycle.TransitionError
	next, seen := map[record][]record{}, map[record]bool{}
	var queue []record
	for _, state := range lifecycle.DocStates() { // a new session's record, over an empty slot
		if err := lifecycle.Replace(nil, false, state); (err == nil) != lifecycle.Claimable(state) {
			t.Errorf("a new session's record starts as %s: %v", state, err)
		} else if err == nil {
			queue = append(queue, record{state: state})
		}
	}
	changes := 0
	for ; len(queue) > 0; queue = queue[1:] {
		r := queue[0]
		if seen[r] {
			continue
		}
		seen[r] = true
		over := lifecycle.Finished(r.state)
		for _, to := range lifecycle.DocStates() {
			_, err := lifecycle.Follow(facts(r), to)
			changes++
			switch {
			case err != nil && !errors.As(err, &illegal):
				t.Errorf("%+v to %s: refused by another error: %v", r, to, err)
			case err == nil && over && to != r.state:
				t.Errorf("%+v is over and came back as %s", r, to)
			case err == nil:
				for _, supervised := range []bool{r.supervised, true} { // a supervisor names itself once, and stays
					next[r] = append(next[r], record{to, supervised})
				}
			}
		}
		if more, ok := next[r]; ok {
			queue = append(queue, more...)
		}
		for _, gone := range []bool{false, true} {
			if err := lifecycle.Replace(facts(r), gone, lifecycle.StateBooting); (err == nil) != (over || gone) {
				t.Errorf("a new session over %+v (gone: %v): %v", r, gone, err)
			}
		}
		snap, ok, err := lifecycle.SnapshotOf(facts(r))
		if !ok || err != nil {
			t.Errorf("%+v has no phase: %v", r, err)
			continue
		}
		if orphan, err := lifecycle.Orphan(&snap); (err == nil) == over || err == nil && lifecycle.LegacyState(orphan.Phase) != lifecycle.StateFailed {
			t.Errorf("%+v with its supervisor gone: %v %v", r, orphan.Phase, err)
		}
	}
	for r := range seen {
		reach, ends := []record{r}, false
		for i := 0; i < len(reach) && !ends; i++ {
			ends = lifecycle.Finished(reach[i].state)
			for _, n := range next[reach[i]] {
				if !slices.Contains(reach, n) {
					reach = append(reach, n)
				}
			}
		}
		if !ends {
			t.Errorf("nothing ends a record in %+v", r)
		}
	}
	t.Logf("%d records, %d changes", len(seen), changes)
	if len(seen) < len(lifecycle.DocStates())-1 { // every state but standby and its kin is reached with and without a supervisor
		t.Fatalf("%d records: the model stopped early", len(seen))
	}
}
