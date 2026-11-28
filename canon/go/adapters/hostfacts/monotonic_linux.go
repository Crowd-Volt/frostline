package hostfacts

import (
	"context"
	"fmt"
	"syscall"
	"time"
	"unsafe"

	"frostline/domain/budget"
	"frostline/domain/model"
)

// Monotonic is the host's CLOCK_MONOTONIC as the input verbs read it: the clock receipts and settle deadlines are on.
type Monotonic struct {
	anchor time.Time
	base   model.MonotonicNS
}

// MonotonicAt is a clock that reads base at anchor.
func MonotonicAt(anchor time.Time, base model.MonotonicNS) Monotonic {
	return Monotonic{anchor: anchor, base: base}
}

// NewMonotonic reads the kernel's clock once and follows it with the process's monotonic time.
func NewMonotonic() (Monotonic, error) {
	var instant syscall.Timespec
	_, _, errno := syscall.Syscall(syscall.SYS_CLOCK_GETTIME, 1, uintptr(unsafe.Pointer(&instant)), 0) //nolint:gosec // Linux CLOCK_MONOTONIC
	if errno != 0 {
		return Monotonic{}, fmt.Errorf("read monotonic clock: %w", errno)
	}
	return MonotonicAt(time.Now(), model.MonotonicNS(instant.Nano())), nil
}

// Now is the clock's instant.
func (clock Monotonic) Now() model.MonotonicNS {
	return budget.Add(clock.base, model.HostDurationNS(time.Since(clock.anchor)))
}

// WaitUntil returns at the instant, or when ctx ends.
func (clock Monotonic) WaitUntil(ctx context.Context, at model.MonotonicNS) error {
	timer := time.NewTimer(time.Duration(at - clock.Now()))
	defer timer.Stop()
	select {
	case <-ctx.Done():
		return fmt.Errorf("wait for the clock: %w", ctx.Err())
	case <-timer.C:
		return nil
	}
}
