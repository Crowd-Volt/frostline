package inputverbs

import (
	"context"
	"errors"
	"fmt"
	"os"
	"sync"
	"syscall"
)

const (
	maxGestureCopies       = 32
	maxGestureCopiesPerUID = 24 // below the whole, so one account's stuck reads leave others room
)

var errGestureCopies = errors.New("gesture copy capacity is busy")

// gestureCopies bounds reads that might remain in the kernel after a call ends.
type gestureCopies struct {
	byUID map[uint32]int
	mu    sync.Mutex
	total int
}

func (g *gestureCopies) take(uid uint32) bool {
	g.mu.Lock()
	defer g.mu.Unlock()
	if g.total >= maxGestureCopies || g.byUID[uid] >= maxGestureCopiesPerUID {
		return false
	}
	if g.byUID == nil {
		g.byUID = make(map[uint32]int)
	}
	g.total++
	g.byUID[uid]++
	return true
}

func (g *gestureCopies) release(uid uint32) {
	g.mu.Lock()
	defer g.mu.Unlock()
	g.total--
	g.byUID[uid]--
	if g.byUID[uid] == 0 {
		delete(g.byUID, uid)
	}
}

func (g *gestureCopies) run(ctx context.Context, uid uint32, source *os.File, copyInput func(context.Context, *os.File) error) error {
	if !g.take(uid) {
		return errGestureCopies
	}
	fd, _, errno := syscall.Syscall(syscall.SYS_FCNTL, source.Fd(), syscall.F_DUPFD_CLOEXEC, 0)
	if errno != 0 {
		g.release(uid)
		return fmt.Errorf("duplicate gesture descriptor: %w", errno)
	}
	// The receiver can close its own descriptor without joining a blocked
	// syscall on this duplicate. The worker retains its separate copy permit.
	input := os.NewFile(fd, "gesture-copy")
	if input == nil {
		g.release(uid)
		return errGestureCopies
	}
	done := make(chan error, 1)
	go func() {
		defer g.release(uid)
		defer func() { _ = input.Close() }()
		done <- copyInput(ctx, input)
	}()
	select {
	case err := <-done:
		return err
	case <-ctx.Done():
		return fmt.Errorf("gesture copy cancelled: %w", ctx.Err())
	}
}
