package service

import (
	"sync"
	"testing"
	"time"
)

func TestTheStuckProbeWaitsForEveryLockACallTakes(t *testing.T) {
	s, err := NewServer(&Config{})
	if err != nil {
		t.Fatal(err)
	}
	s.turn() // nothing is held: it returns
	for name, lock := range map[string]*sync.Mutex{"server": &s.mu, "devices": &s.devices.mu, "box": &s.box.mu} {
		lock.Lock()
		turned := make(chan struct{})
		go func() { s.turn(); close(turned) }()
		select {
		case <-turned:
			t.Errorf("turn returned while the %s lock was held", name)
		case <-time.After(50 * time.Millisecond):
		}
		lock.Unlock()
		<-turned
	}
}
