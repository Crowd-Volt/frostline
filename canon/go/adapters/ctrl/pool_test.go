package ctrl

import (
	"encoding/json"
	"errors"
	"fmt"
	"testing"

	"frostline/domain/model"
)

// Lab 6 12-16: with more busy devices than the pool kept, a new device's first call retired the least recently used client
// while that device's call still ran on it, and the call failed stale-session (20 devices: 199 of 800 taps).
func TestPoolBoundNeverFailsACallThatStillUsesItsClient(t *testing.T) {
	var pool Pool[string]
	t.Cleanup(pool.Close)
	r := &resident{generation: steady}
	first := pool.Client("d0", "e0", r.dial)
	identity, err := first.ConnectedIdentity(t.Context())
	if err != nil {
		t.Fatal(err)
	}
	bound := first.Bind(identity)
	for i := 1; i <= maxPooled; i++ { // the last one is over the bound and takes d0's place
		device := fmt.Sprint("d", i)
		pool.Client(model.DeviceID(device), "e"+device[1:], r.dial)
	}
	for range 2 {
		if _, err := bound.Call(t.Context(), "tap", json.RawMessage(`{}`)); err != nil {
			t.Fatalf("a call whose client the pool let go failed: %v", err)
		}
	}
	if _, _, dials := r.snapshot(); dials != 3 {
		t.Fatalf("a client the pool let go kept its socket or never dialed again: %d dials", dials)
	}
	if again := pool.Client("d0", "e0", r.dial); again.persistent == first.persistent {
		t.Fatal("the pool still holds the client it let go")
	}
}

func TestPoolRetiresTheClientOfAReplacedEndpoint(t *testing.T) {
	var pool Pool[string]
	t.Cleanup(pool.Close)
	r := &resident{generation: steady}
	old := pool.Client("d0", "e0", r.dial)
	if _, err := old.ConnectedIdentity(t.Context()); err != nil {
		t.Fatal(err)
	}
	pool.Client("d0", "e1", r.dial)
	if _, err := old.Call(t.Context(), "tap", json.RawMessage(`{}`)); !errors.Is(err, ErrStale) {
		t.Fatalf("a call on a replaced endpoint went on: %v", err)
	}
}

func TestDropClosesTheConnectionWhenTheUnitHoldingItEnds(t *testing.T) {
	r := &resident{generation: steady}
	client := NewPersistent(r.dial)
	t.Cleanup(client.Retire)
	if _, err := client.ConnectedIdentity(t.Context()); err != nil {
		t.Fatal(err)
	}
	p := client.persistent
	if err := p.acquire(t.Context()); err != nil {
		t.Fatal(err)
	}
	client.Drop() // a unit holds the permit: Drop must not wait for it or close under it
	if p.conn == nil {
		t.Fatal("Drop closed a connection a unit held")
	}
	p.release()
	if p.conn != nil {
		t.Fatal("the connection outlived the unit that held it")
	}
}
