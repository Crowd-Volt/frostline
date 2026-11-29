// Package holdbook is the set of holds a budget has granted, at most one per caller. Every hold has a handle of its own, and
// only its handle ends it or changes it: a caller's hold that was ended, or replaced by a later one, is never touched by a
// handle it was once given. The budget's room arithmetic is its own; the book keeps which hold is whose.
package holdbook

import "math"

// Book is a budget's holds. It is not safe for concurrent use: the budget's own lock guards it.
type Book[T any] struct {
	holds map[uint32]hold[T]
	seq   uint32
}

type hold[T any] struct {
	value  T
	handle uint64
}

// UID is the caller a handle was granted to.
func UID(handle uint64) uint32 { return uint32(handle >> 32) } //nolint:gosec // the upper half of a handle is a uid

// Busy reports whether the caller holds room now.
func (b *Book[T]) Busy(uid uint32) bool { _, held := b.holds[uid]; return held }

// Add grants the caller a hold carrying value and returns its handle, which no earlier or later hold shares. The caller must
// not be Busy.
func (b *Book[T]) Add(uid uint32, value T) uint64 {
	if b.holds == nil {
		b.holds = make(map[uint32]hold[T])
	}
	b.seq++
	if b.seq == 0 || b.seq == math.MaxUint32 {
		b.seq = 1
	}
	handle := uint64(uid)<<32 | uint64(b.seq)
	b.holds[uid] = hold[T]{handle: handle, value: value}
	return handle
}

// Of is the value of the caller's hold, whichever handle it has, and the zero value when it has none.
func (b *Book[T]) Of(uid uint32) T { return b.holds[uid].value }

// Get is the value of the hold the handle names, if that hold is still the caller's.
func (b *Book[T]) Get(handle uint64) (T, bool) {
	h, live := b.holds[UID(handle)]
	return h.value, live && h.handle == handle
}

// Put replaces the value of the hold the handle names and reports whether it was still live: a handle that is not changes nothing.
func (b *Book[T]) Put(handle uint64, value T) bool {
	if _, live := b.Get(handle); !live {
		return false
	}
	b.holds[UID(handle)] = hold[T]{handle: handle, value: value}
	return true
}

// Drop ends the hold the handle names and returns its value; a handle that is not live ends nothing.
func (b *Book[T]) Drop(handle uint64) (T, bool) {
	value, live := b.Get(handle)
	if live {
		delete(b.holds, UID(handle))
	}
	return value, live
}

// Len is how many holds are live.
func (b *Book[T]) Len() int { return len(b.holds) }
