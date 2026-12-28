// Package quietmem gives the unused memory of a process that has gone quiet back to the machine.
//
// The Go runtime keeps what a burst of work freed for the next burst: up to twice what is in use, given back slowly and never whole.
// For a server that starts devices and then waits for hours that is most of what it holds, once in each account on the machine.
package quietmem

import (
	"runtime/debug"
	"runtime/metrics"
)

const (
	// calm is what a quiet process still allocates between two looks (its own timers and pings).
	calm = 1 << 20
	// calmLooks is how many looks in a row must be calm: a call that waits for a device allocates in small steps for a while.
	calmLooks = 3
	// worth is what must have been allocated since the last time for another one to be worth its collection.
	worth = 8 << 20
)

// Keeper decides when a process is quiet. It has no timer of its own: the process's regular beat calls Look.
type Keeper struct {
	allocated func() uint64 // bytes allocated since the process started
	giveBack  func()
	last      uint64 // at the last look
	given     uint64 // when memory was last given back
	calm      int    // looks in a row with little allocated
}

// New is a keeper for this process.
func New() *Keeper {
	sample := []metrics.Sample{{Name: "/gc/heap/allocs:bytes"}}
	return &Keeper{giveBack: debug.FreeOSMemory, allocated: func() uint64 {
		metrics.Read(sample)
		if sample[0].Value.Kind() != metrics.KindUint64 {
			return 0
		}
		return sample[0].Value.Uint64()
	}}
}

// Look is called on each beat: when nothing has happened for some beats and something had before, the memory goes back.
func (k *Keeper) Look() {
	now := k.allocated()
	if now-k.last > calm {
		k.last, k.calm = now, 0
		return
	}
	k.last = now
	k.calm++
	if k.calm < calmLooks || now-k.given < worth {
		return
	}
	k.giveBack()
	k.given = k.allocated()
	k.last, k.calm = k.given, 0
}
