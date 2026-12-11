package lforward

import (
	"context"
	"testing"
	"time"
)

// A daemon that is stopping waits for the state write it has going: Run used to return while its flusher was still writing,
// which could put the removed state file back and left files appearing in the store after the daemon had ended.
func TestRunReturnsOnlyAfterTheLastStateWrite(t *testing.T) {
	store := Store{Root: privateRoot(t)}
	target := echoTarget(t)
	f := newFakeChan("")
	serve := newFakeServe(once(f))
	spec := Spec{ID: "8081", Port: 8081, To: target}
	daemon := NewDaemon(&Config{Dial: serve.Dial, Store: store, Context: "c", Device: "d", Spec: spec, Timing: fastTiming()})
	held, release := make(chan struct{}), make(chan struct{})
	daemon.save = func(path string, st *State) error {
		if st.Refused == 1 && st.EndedAt == 0 { // only the flusher writes what a notice changed
			select {
			case <-held:
			default:
				close(held)
				<-release
			}
		}
		return store.Save(path, st)
	}
	ctx, cancel := context.WithCancel(t.Context())
	done := make(chan int, 1)
	go func() { done <- daemon.Run(ctx) }()
	f.hello(t, "s1")
	if err := f.box.Send(FrameEvent, 0, []byte(`{"event":"refused","why":"w","uid":1}`)); err != nil {
		t.Fatal(err)
	}
	select {
	case <-held:
	case <-time.After(wait):
		t.Fatal("the notice was never written")
	}
	cancel()
	select {
	case <-done:
		t.Error("Run returned while a state write was still going")
		close(release)
	case <-time.After(fastTiming().Grace + 200*time.Millisecond): // time to return in, were the write not waited for
		close(release)
		select {
		case <-done:
		case <-time.After(wait):
			select { // looked at once more, as harness.ended does: a stall of this whole process past wait leaves both ready
			case <-done:
			default:
				t.Fatal("the daemon did not stop" + stacks())
			}
		}
	}
	if live := store.List("c", "d"); len(live) != 0 {
		t.Fatalf("a state file after the end: %+v", live)
	}
}
