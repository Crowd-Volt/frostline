// Package holdbook is the set of holds a budget has granted. A caller may hold several at once (its calls run side by side), each
// with a handle of its own, and only its handle ends it or changes it: a hold that was ended, or replaced by a later one, is never
// touched by a handle it was once given. The budget's room arithmetic is its own, and so is the cap on how many holds a caller may
// have; the book keeps which hold is whose.
package holdbook

import "math"

// Book is a budget's holds. It is not safe for concurrent use: the budget's own lock guards it.
type Book[T any] struct {
	holds map[uint32]map[uint64]T
	seq   uint32
}

// UID is the caller a handle was granted to.
func UID(handle uint64) uint32 { return uint32(handle >> 32) } //nolint:gosec // the upper half of a handle is a uid

// Count is how many holds the caller has now.
func (b *Book[T]) Count(uid uint32) int { return len(b.holds[uid]) }

// Add grants the caller a hold carrying value and returns its handle, which no live hold shares.
func (b *Book[T]) Add(uid uint32, value T) uint64 {
	if b.holds == nil {
		b.holds = make(map[uint32]map[uint64]T)
	}
	mine := b.holds[uid]
	if mine == nil {
		mine = make(map[uint64]T)
		b.holds[uid] = mine
	}
	for {
		b.seq++
		if b.seq == 0 || b.seq == math.MaxUint32 {
			b.seq = 1
		}
		handle := uint64(uid)<<32 | uint64(b.seq)
		if _, taken := mine[handle]; !taken {
			mine[handle] = value
			return handle
		}
	}
}

// CountIf is how many of the caller's holds are ones keep accepts.
func (b *Book[T]) CountIf(uid uint32, keep func(T) bool) int {
	n := 0
	for _, v := range b.holds[uid] {
		if keep(v) {
			n++
		}
	}
	return n
}

// Sum is the caller's holds folded together by plus, and the zero value when it has none.
func (b *Book[T]) Sum(uid uint32, plus func(T, T) T) T {
	var total T
	for _, v := range b.holds[uid] {
		total = plus(total, v)
	}
	return total
}

// Get is the value of the hold the handle names, if that hold is still live.
func (b *Book[T]) Get(handle uint64) (T, bool) {
	v, live := b.holds[UID(handle)][handle]
	return v, live
}

// Put replaces the value of the hold the handle names and reports whether it was still live: a handle that is not changes nothing.
func (b *Book[T]) Put(handle uint64, value T) bool {
	mine := b.holds[UID(handle)]
	if _, live := mine[handle]; !live || mine == nil {
		return false
	}
	mine[handle] = value
	return true
}

// Drop ends the hold the handle names and returns its value; a handle that is not live ends nothing.
func (b *Book[T]) Drop(handle uint64) (T, bool) {
	value, live := b.Get(handle)
	if live {
		uid := UID(handle)
		delete(b.holds[uid], handle)
		if len(b.holds[uid]) == 0 {
			delete(b.holds, uid)
		}
	}
	return value, live
}

// Len is how many holds are live.
func (b *Book[T]) Len() int {
	n := 0
	for _, mine := range b.holds {
		n += len(mine)
	}
	return n
}
