package scenetap

import (
	"context"
	"encoding/binary"
	"errors"
	"sync/atomic"
	"testing"
	"time"

	"frostline/adapters/guest"
)

// A guest that keeps moving the ring's head on by more than the ring holds keeps the reader resyncing; Next still returns
// once its context ends.
func TestNextReturnsWhileTheGuestOutrunsTheRing(t *testing.T) {
	dir, d := openDir(t)
	w := newRing(t, dir, 4096, 1)
	s, err := Open(t.Context(), d, 1, nil, nil)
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

// hostileFrames is a guest that changes the ring at every page write the reader makes, up to a bound (a reader that never
// waits would otherwise hang the test).
type hostileFrames struct {
	Frames
	move         func()
	opens, pages int
}

const hostileMoves = 50

func (h *hostileFrames) OpenRanges(ctx context.Context, name string, limit int64) (*guest.Ranges, error) {
	h.opens++
	return h.Frames.OpenRanges(ctx, name, limit) //nolint:wrapcheck // the fake passes it on
}

func (h *hostileFrames) EditPage(ctx context.Context, name string, size int, wait time.Duration, create bool, edit func([]byte)) error {
	if h.pages++; h.pages < hostileMoves {
		h.move()
	}
	return h.Frames.EditPage(ctx, name, size, wait, create, edit) //nolint:wrapcheck // the fake passes it on
}

// A guest that flips the epoch, or moves the head past the ring, each time the reader asks costs it one reopen and one page
// write per poll, never a loop without a wait.
func TestAHostileRingCostsOneReopenPerPoll(t *testing.T) {
	for name, change := range map[string]func(w *ringWriter){
		"the epoch flips":           func(w *ringWriter) { w.epoch++ },
		"the head outruns the ring": func(w *ringWriter) { w.head += 3 * w.cap },
	} {
		t.Run(name, func(t *testing.T) {
			dir, d := openDir(t)
			w := newRing(t, dir, 4096, 1)
			h := &hostileFrames{Frames: d, move: func() { change(w); w.header(t) }}
			s := &Stream{frames: h}
			if err := s.open(t.Context()); err != nil {
				t.Fatal(err)
			}
			defer func() {
				if s.ring != nil {
					_ = s.ring.Close()
				}
			}()
			h.move()
			h.opens, h.pages = 0, 0
			const looks = 5
			for range looks {
				var at time.Time
				if f, err := s.step(t.Context(), &at); f != nil || err != nil {
					t.Fatalf("step: %x, %v", f, err)
				}
			}
			if h.opens > looks || h.pages > looks {
				t.Fatalf("%d looks: %d reopens and %d page writes", looks, h.opens, h.pages)
			}
		})
	}
}
