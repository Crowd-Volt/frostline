package devicehub

import (
	"context"
	"strings"
	"testing"
	"time"
)

// stalledList is a device list whose host answers the first call and then never again, until its call's ctx ends.
func stalledList(timeout time.Duration) *deviceList {
	calls := 0
	read := func(ctx context.Context) ([]byte, error) {
		calls++ // one call at a time: the list's pending call
		if calls == 1 {
			return []byte(twoDevices), nil
		}
		<-ctx.Done()
		return nil, ctx.Err()
	}
	return &deviceList{read: read, now: time.Now, timeout: timeout}
}

func TestAStalledDeviceListFailsWithinItsTimeout(t *testing.T) {
	l := stalledList(100 * time.Millisecond)
	if _, err := l.list(context.Background(), false); err != nil {
		t.Fatal(err)
	}
	start := time.Now()
	_, err := l.list(context.Background(), true)
	if err == nil || !strings.Contains(err.Error(), "did not answer") {
		t.Fatalf("err %v", err)
	}
	if took := time.Since(start); took > 5*time.Second {
		t.Fatalf("took %s", took)
	}
}

func TestAStalledDeviceListHoldsNoOtherRoute(t *testing.T) {
	l := stalledList(time.Hour)
	if _, err := l.list(context.Background(), false); err != nil {
		t.Fatal(err)
	}
	stalled, cancel := context.WithCancel(context.Background())
	defer cancel()
	go func() { _, _ = l.list(stalled, true) }() // the host never answers this one
	deadline := time.Now().Add(5 * time.Second)
	for {
		l.mu.Lock()
		pending := l.pending != nil
		l.mu.Unlock()
		if pending {
			break
		}
		if time.Now().After(deadline) {
			t.Fatal("the stalled call never started")
		}
		<-time.After(time.Millisecond)
	}
	done := make(chan error, 2)
	go func() { // the list is still fresh: served from the cache while the other call stalls
		rows, err := l.list(context.Background(), false)
		if err == nil && len(rows) != 2 {
			t.Errorf("%d rows", len(rows))
		}
		done <- err
	}()
	go func() { // a route that needs a fresh list waits for the stalled call only until its own end
		ctx, end := context.WithTimeout(context.Background(), 50*time.Millisecond)
		defer end()
		_, err := l.list(ctx, true)
		if err == nil {
			err = context.Canceled
		} else {
			err = nil
		}
		done <- err
	}()
	for range 2 {
		select {
		case err := <-done:
			if err != nil {
				t.Fatal(err)
			}
		case <-time.After(5 * time.Second):
			t.Fatal("a route waited on the stalled device list")
		}
	}
}
