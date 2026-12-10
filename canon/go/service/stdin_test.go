package service

import (
	"io"
	"testing"
	"time"
)

// A push that blocks waits for a reader that never comes, so the minute below only guards against that hang; it is not a
// speed budget. The pushes copy 16 MiB: 2-25 ms without -race on the loaded check runner, but up to 4.4 s with it (12-10,
// load 16-32 on 8 CPUs), where each first write to the race detector's shadow memory is a copy-on-write page fault whose
// TLB flush (ptep_clear_flush) cost 100 times what it costs on an idle VM. A 2 s limit failed main's release gate.
func TestStdinPushNeverBlocksAndIsBounded(t *testing.T) {
	q := newStdinQueue()
	chunk := make([]byte, 1<<20)
	done := make(chan error, 1)
	go func() {
		var err error
		for range 32 { // nobody reads: pushes return at once, and the 17th MiB is refused
			if err = q.push(chunk); err != nil {
				break
			}
		}
		done <- err
	}()
	select {
	case err := <-done:
		if err != errStdinBacklog { //nolint:errorlint // the sentinel itself
			t.Fatalf("got %v", err)
		}
	case <-time.After(time.Minute):
		t.Fatal("push blocked on a reader that does not read")
	}
}

func TestStdinOrderEOFAndClose(t *testing.T) {
	q := newStdinQueue()
	if q.push([]byte("ab")) != nil || q.push([]byte("cd")) != nil {
		t.Fatal("push")
	}
	q.closeWrite()
	if q.push([]byte("late")) == nil {
		t.Fatal("data after stdin_eof accepted")
	}
	b, err := io.ReadAll(q)
	if err != nil || string(b) != "abcd" {
		t.Fatalf("%q %v", b, err)
	}
	q2 := newStdinQueue()
	got := make(chan error, 1)
	go func() { _, err := q2.Read(make([]byte, 1)); got <- err }()
	time.Sleep(20 * time.Millisecond)
	q2.close()
	if err := <-got; err != io.EOF { //nolint:errorlint // io.EOF itself
		t.Fatalf("a reader blocked at call end: %v", err)
	}
}
