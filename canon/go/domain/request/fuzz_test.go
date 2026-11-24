package request_test

import (
	"errors"
	"testing"

	"frostline/domain/machine"
	"frostline/domain/request"
)

// FuzzTransition checks, for arbitrary event streams, that at most one Inject effect is ever emitted, every result
// follows a table row, and a terminal or unknown outcome accepts nothing.
func FuzzTransition(f *testing.F) {
	f.Add([]byte{0, 1, 3})
	f.Add([]byte{0, 1, 5, 1, 1})
	f.Add([]byte{0, 1, 2, 3, 5})
	f.Fuzz(func(t *testing.T, script []byte) {
		var state request.State = request.AdmittedState{Op: op()}
		injections := 0
		for _, b := range script {
			event := events()[int(b)%len(events())]
			next, effects, err := request.Transition(state, event)
			var illegal *machine.IllegalTransition
			if errors.As(err, &illegal) {
				continue
			}
			if err != nil {
				t.Fatal(err)
			}
			if !request.Table().Allows(state.Phase(), next.Phase()) {
				t.Fatalf("%s -> %s is not a row", state.Phase(), next.Phase())
			}
			for _, e := range effects {
				if _, ok := e.(request.Inject); ok {
					injections++
				}
			}
			if injections > 1 {
				t.Fatal("second injection")
			}
			state = next
		}
	})
}
