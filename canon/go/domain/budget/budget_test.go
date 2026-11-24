package budget_test

import (
	"math"
	"testing"

	"frostline/domain/budget"
	"frostline/domain/domaintest"
	"frostline/domain/model"
	"frostline/domain/settle"
)

// TestBudgetNeverExtendsThroughNestedRequests ports test_budget_never_extends_through_nested_requests: a property
// test of deadline monotonicity. Every nested bound is the minimum of the parent and the converted duration.
func TestBudgetNeverExtendsThroughNestedRequests(t *testing.T) {
	rng := domaintest.Rand(830)
	for range 128 {
		now := rng.Int64N(1e12)
		b := model.Budget{Deadline: model.MonotonicNS(now + rng.Int64N(1e11))}
		for range 32 {
			now += rng.Int64N(1e9)
			scale := model.TimeScale(rng.Int64N(1000) + 1)
			snap := domaintest.Snapshot()
			snap.TimeScale = scale
			duration := model.AppMilliseconds(rng.Uint32N(1000))
			reduced, err := budget.Bound(b, model.MonotonicNS(now), duration, &snap)
			if err != nil {
				t.Fatal(err)
			}
			want := min(b.Deadline, model.MonotonicNS(now+int64(duration)*int64(scale)*1_000_000))
			if reduced.Deadline != want || reduced.Deadline > b.Deadline {
				t.Fatalf("bound(%d, %d, %d, %d) = %d, want %d", b.Deadline, now, duration, scale, reduced.Deadline, want)
			}
			if budget.Exhausted(reduced, model.MonotonicNS(now)) != (now >= int64(reduced.Deadline)) {
				t.Fatal("exhausted disagrees with the deadline")
			}
			b = reduced
		}
	}
	w, err := settle.WindowsFromApp(domaintest.Snapshot(), 50, 100, 200)
	if err != nil || w.Quiet != 800_000_000 {
		t.Fatalf("windows %+v, %v", w, err)
	}
}

func TestBoundRefusesInvalidInputsAndSaturates(t *testing.T) {
	snap := domaintest.Snapshot()
	if _, err := budget.Bound(model.Budget{Deadline: 5}, -1, 1, &snap); err == nil {
		t.Error("negative now accepted")
	}
	snap.TimeScale = 0
	if _, err := budget.Bound(model.Budget{Deadline: 5}, 1, 1, &snap); err == nil {
		t.Error("zero time scale accepted")
	}
	if got := budget.Add(math.MaxInt64-5, 10); got != math.MaxInt64 {
		t.Errorf("Add did not saturate: %d", got)
	}
	if got, err := budget.WallDuration(model.MaxAppMS, 1000); err != nil || got <= 0 {
		t.Errorf("largest wall duration %d, %v", got, err)
	}
}
