package hostfacts

import (
	"context"
	"fmt"
	"log/slog"
	"syscall"
	"testing"
	"time"

	"frostline/adapters/ctrlchan"
)

// A session's supervisor is reached while the core holds its control channel. One that a step has just started is looked for until
// the step has returned it; one whose channel went with a stopped core is not reached, and neither is a record that names none.
func TestASupervisorIsReachedWhileTheCoreHoldsItsChannel(t *testing.T) {
	record := func(pid, ino int) []byte {
		return fmt.Appendf(nil, `{"id":"s1","supervisor_pid":%d,"supervisor_ino":%d}`, pid, ino)
	}
	if ctrlchan.Core() == nil && !SupervisorReached(t.Context(), record(7, 8)) {
		t.Fatal("a process that keeps no channels cannot say that a supervisor is lost")
	}
	channels := ctrlchan.ForCore(slog.Default())
	pair := func() [2]int {
		fds, err := syscall.Socketpair(syscall.AF_UNIX, syscall.SOCK_SEQPACKET|syscall.SOCK_CLOEXEC, 0)
		if err != nil {
			t.Fatal(err)
		}
		return fds
	}
	held := pair()
	t.Cleanup(func() { _ = syscall.Close(held[1]) })
	if err := channels.Bind(ctrlchan.ID{PID: 7, Ino: 8}, held[0]); err != nil {
		t.Fatal(err)
	}
	if begin := time.Now(); !SupervisorReached(t.Context(), record(7, 8)) || time.Since(begin) > time.Second {
		t.Fatalf("a held channel was not seen at once (%s)", time.Since(begin))
	}
	ended, end := context.WithCancel(t.Context())
	end()
	if !SupervisorReached(ended, record(7, 8)) {
		t.Fatal("a call that ended was taken for a lost supervisor: its living phone would be cleared away")
	}
	late := pair()
	t.Cleanup(func() { _ = syscall.Close(late[1]) })
	time.AfterFunc(200*time.Millisecond, func() { _ = channels.Bind(ctrlchan.ID{PID: 9, Ino: 10}, late[0]) })
	if !SupervisorReached(t.Context(), record(9, 10)) {
		t.Fatal("a channel that its step returned a moment later was not waited for")
	}
	for name, doc := range map[string][]byte{"lost": record(11, 12), "a reused pid": record(7, 9), "names none": []byte(`{"id":"s1"}`), "no record": nil} {
		if SupervisorReached(t.Context(), doc) {
			t.Errorf("%s: reached", name)
		}
	}
}
