// Package machine provides the closed transition table every core state machine uses.
package machine

import "fmt"

// Tag is a state or event discriminant: a comparable enum with a stable name.
type Tag interface {
	comparable
	fmt.Stringer
}

// Row is one allowed transition: in state From, event On moves to state To.
type Row[S, E Tag] struct {
	From S
	On   E
	To   S
}

// R builds a row. Tables read as one row per line: machine.R(From, On, To).
func R[S, E Tag](from S, on E, to S) Row[S, E] { return Row[S, E]{From: from, On: on, To: to} }

type pair[S, E Tag] struct {
	from S
	on   E
}

// Table is an immutable transition table. A (state, event) pair that is not a row is illegal.
type Table[S, E Tag] struct {
	index map[pair[S, E]]S
	err   error
	rows  []Row[S, E]
}

// New builds a table. A duplicate (From, On) pair keeps the first row and is reported by Err; every table has a test
// that Err is nil.
func New[S, E Tag](rows ...Row[S, E]) Table[S, E] {
	t := Table[S, E]{index: make(map[pair[S, E]]S, len(rows)), rows: append([]Row[S, E](nil), rows...)}
	for _, r := range rows {
		key := pair[S, E]{r.From, r.On}
		if _, dup := t.index[key]; dup {
			if t.err == nil {
				t.err = fmt.Errorf("machine: duplicate transition %s on %s", r.From, r.On)
			}
			continue
		}
		t.index[key] = r.To
	}
	return t
}

// Err reports a malformed table.
func (t Table[S, E]) Err() error { return t.err }

// Next returns the target of (from, on), or *IllegalTransition.
func (t Table[S, E]) Next(from S, on E) (S, error) {
	if to, ok := t.index[pair[S, E]{from, on}]; ok {
		return to, nil
	}
	var zero S
	return zero, Illegal(from, on)
}

// Allows reports whether some event moves from to to.
func (t Table[S, E]) Allows(from, to S) bool {
	for _, r := range t.rows {
		if r.From == from && r.To == to {
			return true
		}
	}
	return false
}

// Rows returns a copy of the rows in declaration order.
func (t Table[S, E]) Rows() []Row[S, E] { return append([]Row[S, E](nil), t.rows...) }

// IllegalTransition is returned when a machine receives an event its current state does not accept, including an
// event for another generation, app epoch or request.
type IllegalTransition struct {
	State string
	Event string
}

func (e *IllegalTransition) Error() string { return e.State + " cannot accept " + e.Event }

// Illegal builds an IllegalTransition for a state and an event name.
func Illegal(state, event fmt.Stringer) error {
	return &IllegalTransition{State: state.String(), Event: event.String()}
}
