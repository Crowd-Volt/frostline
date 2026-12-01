package service

import (
	"context"
	"testing"
	"time"

	"frostline/api/wire"
	"frostline/domain/principal"
)

// A screen verb the Python CLI serves (ocr, motion, stats, frame, appearance, ...) is admitted Shared, next to the tail's
// Exclusive ticket, so it must wait for the settle itself; a verb that never touches the screen does not (REVIEW-1810 B1).
func TestEveryDeviceVerbWaitsForTheSettleUnlessItNeverTouchesTheScreen(t *testing.T) {
	s := &Server{tails: newTails(), sched: NewScheduler(QueueBound)}
	device := wire.DeviceID("d1")
	held, berr := s.sched.Admit(context.Background(), device, 1000, Exclusive) // the tap's turn, held by its tail
	if berr != nil {
		t.Fatal(berr)
	}
	defer held.Release()
	own := s.tails.begin(device, member(1000), func() {})
	defer s.tails.finish(device, own, nil)

	manifest, err := ManifestFromSchema(catalog(t))
	if err != nil {
		t.Fatal(err)
	}
	for name, verb := range manifest.verbs {
		ctx, cancel := context.WithTimeout(context.Background(), 60*time.Millisecond)
		ticket, aerr := s.sched.Admit(ctx, device, 1000, Shared)
		if aerr != nil {
			t.Fatalf("%s: admit %v", name, aerr)
		}
		start := time.Now()
		_, ranOut := s.previousFor(ctx, &Request{Caller: Caller{Principal: principal.Principal{UID: 1000}}}, &verb, device, Shared)
		waited := time.Since(start) >= 50*time.Millisecond
		ticket.Release()
		cancel()
		want := settlesFirst(&verb)
		if screen := verb.Guard.Screen; screen == nil || *screen != want {
			t.Errorf("%s: guard.screen %v", name, screen)
		}
		if waited != want || ranOut != want {
			t.Errorf("%s: waited for the settle = %v, ran out = %v; want %v", name, waited, ranOut, want)
		}
	}
}
