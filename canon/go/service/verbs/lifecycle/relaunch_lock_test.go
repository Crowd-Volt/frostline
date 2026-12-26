package lifecycleverbs

import (
	"context"
	"encoding/json"
	"errors"
	"strings"
	"testing"
	"testing/synctest"
	"time"

	"frostline/api/wire"
	"frostline/schema"
	"frostline/service"
)

// A wait for a named lock ends before the caller's deadline (lockReserve, a quarter of what is left for a short one) and names
// the call that holds it; another name never waits, and the lock is free again once let go. It runs in a synctest bubble, whose
// clock moves only while every goroutine in it waits: the wait is timed against the deadline it was given to the nanosecond, not
// against how soon a loaded host runs the waiter. On the loaded check runner (12-10) a stall past the 0.5 s reserve read as an
// answer after the deadline (2.08 s).
func TestANamedLockWaitEndsBeforeTheDeadlineAndNamesTheHolder(t *testing.T) {
	t.Parallel()
	synctest.Test(t, func(t *testing.T) {
		var locks namedLocks
		unlock, err := locks.lock(t.Context(), "d1", "device d1", "relaunch call first")
		if err != nil {
			t.Fatal(err)
		}
		for _, c := range []struct{ deadline, waits time.Duration }{
			{2 * time.Second, 1500 * time.Millisecond}, // a short call keeps a quarter of what is left
			{10 * time.Second, 9 * time.Second},        // a long one keeps lockReserve
		} {
			ctx, cancel := context.WithTimeout(t.Context(), c.deadline)
			began := time.Now()
			_, err = locks.lock(ctx, "d1", "device d1", "relaunch call second")
			waited := time.Since(began)
			var held *HeldError
			if !errors.As(err, &held) || held.Holder != "relaunch call first" || !errors.Is(err, context.DeadlineExceeded) {
				t.Fatalf("%v after %v", err, waited)
			}
			if ctx.Err() != nil || waited != c.waits { // it waited, and answered that long before the deadline
				t.Fatalf("a %v call answered after %v, the call's context: %v", c.deadline, waited, ctx.Err())
			}
			cancel()
			if !strings.HasPrefix(err.Error(), "device d1 is held by relaunch call first (for ") ||
				!strings.HasSuffix(err.Error(), " s); this call's deadline was near, so it stopped waiting") {
				t.Fatal(err)
			}
		}
		again, otherErr := locks.lock(t.Context(), "d2", "device d2", "other")
		if otherErr != nil {
			t.Fatal(otherErr)
		}
		again()
		unlock()
		next, err := locks.lock(t.Context(), "d1", "device d1", "relaunch call second")
		if err != nil {
			t.Fatal(err)
		}
		next()
		if len(locks.locks) != 0 { // fork tries up to 64 names a call: a lock nobody holds or waits for is forgotten
			t.Fatalf("locks left: %v", locks.locks)
		}
	})
}

// A cancelled wait says it was cancelled, not that a deadline passed.
func TestACancelledNamedLockWaitSaysItWasCancelled(t *testing.T) {
	t.Parallel()
	var locks namedLocks
	unlock, err := locks.lock(t.Context(), "d1", "device d1", "fork call first")
	if err != nil {
		t.Fatal(err)
	}
	defer unlock()
	ctx, cancel := context.WithCancel(t.Context())
	time.AfterFunc(50*time.Millisecond, cancel)
	_, err = locks.lock(ctx, "d1", "device d1", "fork call second")
	if !errors.Is(err, context.Canceled) ||
		!strings.HasSuffix(err.Error(), "; this call was cancelled while it waited") || strings.Contains(err.Error(), "deadline") {
		t.Fatal(err)
	}
}

// A waiter hears the call that holds the lock when its wait ends, never one that let it go: the holder is set as the lock is
// taken and cleared as it is let go, under the same mutex the waiter reads it with.
func TestANamedLockWaitNamesTheCurrentHolder(t *testing.T) {
	t.Parallel()
	var locks namedLocks
	first, err := locks.lock(t.Context(), "d1", "device d1", "relaunch call A")
	if err != nil {
		t.Fatal(err)
	}
	took := make(chan func())
	go func() {
		second, waitErr := locks.lock(t.Context(), "d1", "device d1", "relaunch call B") // waits for A, with no deadline
		if waitErr != nil {
			t.Error(waitErr)
		}
		took <- second
	}()
	for {
		locks.mu.Lock()
		l, ok := locks.locks["d1"]
		waiting := ok && l != nil && l.waiters == 1
		locks.mu.Unlock()
		if waiting {
			break
		}
		time.Sleep(time.Millisecond)
	}
	first()
	second := <-took
	defer second()
	ctx, cancel := context.WithTimeout(t.Context(), 100*time.Millisecond)
	defer cancel()
	_, err = locks.lock(ctx, "d1", "device d1", "relaunch call C")
	var held *HeldError
	if !errors.As(err, &held) || held.Holder != "relaunch call B" {
		t.Fatal(err)
	}
}

// Letting a lock go twice panics, as a sync.Mutex does: the second let-go must never free it under a later holder.
func TestANamedLockLetGoTwicePanics(t *testing.T) {
	t.Parallel()
	var locks namedLocks
	unlock, err := locks.lock(t.Context(), "d1", "device d1", "relaunch call first")
	if err != nil {
		t.Fatal(err)
	}
	unlock()
	later, err := locks.lock(t.Context(), "d1", "device d1", "relaunch call later")
	if err != nil {
		t.Fatal(err)
	}
	defer later()
	func() {
		defer func() {
			if recover() == nil {
				t.Error("a second let-go did not panic")
			}
		}()
		unlock()
	}()
	ctx, cancel := context.WithTimeout(t.Context(), 100*time.Millisecond)
	defer cancel()
	if _, err := locks.lock(ctx, "d1", "device d1", "relaunch call third"); err == nil { // the later holder still holds it
		t.Fatal("the second let-go freed the later holder's lock")
	}
}

// A second relaunch of a device whose first relaunch still runs answers before its deadline, naming the first call, and starts
// nothing: it never waits out the first one (it waited up to 300 s on a plain mutex). The answer is given while the call's
// context is still live and says Started false, so the pipeline's settle passes it to the caller as it is (settle swaps an
// answer only once the deadline has passed, and a started launch's for "it may have taken effect").
func TestASecondRelaunchFailsBeforeItsDeadlineNamingTheFirst(t *testing.T) {
	t.Parallel()
	box := restartBox(t, restartable)
	unlock, err := box.relaunch.restarts.lock(t.Context(), "d1", "the relaunch of d1", "relaunch call FIRST")
	if err != nil {
		t.Fatal(err)
	}
	defer unlock()
	cat, err := schema.Commands()
	if err != nil {
		t.Fatal(err)
	}
	args, err := service.NativeDecoders(&cat)["relaunch"]([]byte(`{}`))
	if err != nil {
		t.Fatal(err)
	}
	var out strings.Builder
	c := &service.Request{Output: wire.OutputJSON, Stdout: &out, Stderr: &strings.Builder{}, Args: args, Device: "d1", Verb: "relaunch",
		RequestID: "SECOND"}
	ctx, cancel := context.WithDeadline(t.Context(), time.Now().Add(2*time.Second)) // as the server bounds a call (server.go)
	defer cancel()
	reply, err := box.relaunch.Handle(ctx, c)
	if err != nil {
		t.Fatal(err)
	}
	if context.Cause(ctx) != nil || reply.Started || reply.Code != service.ExitFor(service.ClassTimeout) {
		t.Fatalf("answered with the context %v, started %v, exit %d", context.Cause(ctx), reply.Started, reply.Code)
	}
	var answer map[string]any
	if err := json.Unmarshal([]byte(out.String()), &answer); err != nil {
		t.Fatalf("%v: %q", err, out.String())
	}
	message, _ := answer["message"].(string)
	if answer["error"] != "timeout" || !strings.HasPrefix(message, "the relaunch of d1 is held by relaunch call FIRST (for ") ||
		!strings.HasSuffix(message, "; nothing was stopped or started") || len(box.steps) != 0 ||
		answer["next"] != "frostline --device d1 status" {
		t.Fatalf("%v, steps %v", answer, box.steps)
	}
}
