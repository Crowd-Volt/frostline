package service

import "sync"

// Tasks is the core's own work that outlives the call that asked for it but not the core's stop (the start of the job that
// follows a stop, hostfacts.Stopper.Background): Stop refuses new tasks and waits for the running ones within its drain, as it
// does for calls. A task bounds itself; what it starts and leaves running (a detached job) is not a task.
type Tasks struct {
	wg     sync.WaitGroup
	mu     sync.Mutex
	closed bool
}

// Go runs task in a goroutine of its own and answers true, or answers false and runs nothing once the core is stopping.
func (t *Tasks) Go(task func()) bool {
	t.mu.Lock()
	defer t.mu.Unlock()
	if t.closed {
		return false
	}
	t.wg.Add(1) // under the lock, before close: every Add happens before the drain's Wait
	go func() {
		defer t.wg.Done()
		task()
	}()
	return true
}

func (t *Tasks) close() {
	if t == nil {
		return
	}
	t.mu.Lock()
	t.closed = true
	t.mu.Unlock()
}

func (t *Tasks) wait() {
	if t != nil {
		t.wg.Wait()
	}
}
