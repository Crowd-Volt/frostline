package scenetap

import (
	"context"
	"encoding/binary"
	"errors"
	"sync/atomic"
	"testing"
	"time"
)

// A guest that keeps moving the ring's head on by more than the ring holds keeps the reader resyncing; Next still returns
// once its context ends.
func TestNextReturnsWhileTheGuestOutrunsTheRing(t *testing.T) {
	dir, d := openDir(t)
	w := newRing(t, dir, 4096, 1)
	s, err := Open(t.Context(), d, nil, nil)
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = s.Close() }()
	var stop atomic.Bool
	done := make(chan struct{})
	go func() {
		defer close(done)
		b := make([]byte, 40)
		for !stop.Load() {
			w.head += 3 * w.cap
			binary.LittleEndian.PutUint64(b[0:], ringMagic|1<<32)
			binary.LittleEndian.PutUint64(b[8:], w.epoch)
			binary.LittleEndian.PutUint64(b[16:], w.head)
			binary.LittleEndian.PutUint64(b[24:], w.cap)
			binary.LittleEndian.PutUint64(b[32:], ringCheck(header{w.epoch, w.head, w.cap}))
			_, _ = w.f.WriteAt(b, 0)
		}
	}()
	defer func() { stop.Store(true); <-done }()
	ctx, cancel := context.WithTimeout(t.Context(), 200*time.Millisecond)
	defer cancel()
	start := time.Now()
	_, err = s.Next(ctx)
	if took := time.Since(start); took > 3*time.Second || !errors.Is(err, context.DeadlineExceeded) {
		t.Fatalf("Next returned after %v with %v (deadline 200 ms)", took, err)
	}
}
