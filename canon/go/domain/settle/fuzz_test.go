package settle_test

import (
	"errors"
	"testing"

	"frostline/domain/domaintest"
	"frostline/domain/machine"
	"frostline/domain/model"
	"frostline/domain/settle"
)

// FuzzAdvance drives settle with arbitrary event streams and checks the invariants every caller relies on: no panic,
// decisions in (now, deadline], a settlement only on a presentation of the receipt's generation and epoch captured
// after the receipt, and outcomes that accept no further event.
func FuzzAdvance(f *testing.F) {
	f.Add([]byte{3, 10, 1, 12, 2, 7, 0, 30})
	f.Add([]byte{0, 76, 0, 12, 0, 12, 0, 12, 0, 12})
	f.Add([]byte{9, 1, 5, 2, 8, 3, 6, 4, 7, 5, 1, 1})
	f.Fuzz(func(t *testing.T, script []byte) {
		state := domaintest.State()
		if len(script) > 0 && script[0]&1 == 1 {
			state.Loop = &settle.LoopPolicy{MaxShare: 0.12, Hold: 30}
		}
		if len(script) > 0 {
			state.Expectation = model.Expected(script[0]>>1) & model.Expect(model.Expectations()...)
		}
		var current settle.State = state
		now := domaintest.Receipt().At
		d := domaintest.Damage()
		for i := 1; i+1 < len(script); i += 2 {
			now += model.MonotonicNS(script[i] % 16)
			kind, at := script[i+1]%8, now-model.MonotonicNS(script[i+1]>>5)
			o := *domaintest.Observed(at)
			o.Sample.Sequence = model.Sequence(i)
			var event settle.Event = settle.Sample{At: now, Observation: o}
			switch kind {
			case 1:
				o.Evidence = []model.Evidence{domaintest.Moved(d)}
				event = settle.Sample{At: now, Observation: o}
			case 2:
				event = settle.Sample{At: now, Observation: model.Missing{Sample: o.Sample}}
			case 3:
				o.Sample.AppEpoch = 3
				event = settle.Sample{At: now, Observation: o}
			case 4:
				event = settle.SessionChanged{At: now, Session: domaintest.Session(), AppEpoch: 3}
			case 5:
				o.Evidence = []model.Evidence{model.Activity{Count: int64(i), Damage: &d}}
				event = settle.Sample{At: now, Observation: o}
			case 6:
				event = settle.Sample{At: now}
			}
			next, decision, err := settle.Advance(current, event)
			if _, sampling := current.(*settle.SamplingState); !sampling {
				var illegal *machine.IllegalTransition
				if !errors.As(err, &illegal) {
					t.Fatalf("an outcome accepted an event: %v", err)
				}
				return
			}
			var invalid *model.InvalidValue
			if errors.As(err, &invalid) {
				continue // an observation stamped before the receipt epoch or time can be invalid; it is refused
			}
			if err != nil {
				t.Fatal(err)
			}
			switch d := decision.(type) {
			case settle.ObserveAt:
				if d.At <= now || d.At > domaintest.Budget().Deadline {
					t.Fatalf("observe at %d from %d", d.At, now)
				}
			case settle.SettledOutcome:
				s := d.Observation.Sample
				if s.Session != domaintest.Session() || s.AppEpoch != 2 || s.At <= domaintest.Receipt().At {
					t.Fatalf("settled on a foreign or stale sample %+v", s)
				}
			case settle.MovingAtDeadlineOutcome, settle.EvidenceUnavailableOutcome, settle.NotDeliveredOutcome,
				settle.InvalidatedOutcome:
			}
			current = next
		}
	})
}
