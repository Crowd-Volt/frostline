// Package service is the box service: lifecycle, the per-call machine, admission, scheduling and dispatch. Handlers get
// everything through a *Request; the package holds no mutable package-level state (only immutable tables).
package service

import "fmt"

// Table is a transition table: state → event → next state. A pair that is not in the table is illegal.
type Table[S, E comparable] map[S]map[E]S

// IllegalTransition is returned for an event the current state does not accept.
type IllegalTransition struct {
	From, Event string
}

func (e *IllegalTransition) Error() string {
	return fmt.Sprintf("illegal transition: %s on %s", e.From, e.Event)
}

// Next looks up the transition. It never panics and never changes anything.
func (t Table[S, E]) Next(from S, ev E) (S, error) {
	if to, ok := t[from][ev]; ok {
		return to, nil
	}
	return from, &IllegalTransition{fmt.Sprint(from), fmt.Sprint(ev)}
}

// Transition is one row of a table.
type Transition[S, E comparable] struct {
	From S
	On   E
	To   S
}

// NewTable builds a table from its rows. A repeated (From, On) pair is a programming error the tests catch.
func NewTable[S, E comparable](rows ...Transition[S, E]) Table[S, E] {
	t := Table[S, E]{}
	for _, r := range rows {
		if t[r.From] == nil {
			t[r.From] = map[E]S{}
		}
		t[r.From][r.On] = r.To
	}
	return t
}
