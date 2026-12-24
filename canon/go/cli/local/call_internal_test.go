package local

import "testing"

// TestWhoseCoreALockStops holds the two that do not say: an older installer's lock is root's, and a client without an account waits for every
// lock.
func TestWhoseCoreALockStops(t *testing.T) {
	const me, colleague = 1000, 1001
	for _, c := range []struct {
		client, lock int
		another      bool
	}{{me, me, false}, {me, colleague, true}, {me, 0, false}, {0, colleague, false}} {
		if got := (&Client{Account: c.client}).another(c.lock); got != c.another {
			t.Errorf("the lock of %d is another account's for %d: %v, want %v", c.lock, c.client, got, c.another)
		}
	}
}
