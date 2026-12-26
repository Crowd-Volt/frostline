package pyruntime

import (
	"context"
	"os"
	"os/exec"
	"path/filepath"
	"syscall"
	"testing"
	"time"

	"frostline/adapters/ctrlchan"
)

// returningStep is a step that starts a "phone" in a session of its own, returns the phone's control channel as
// frostline_guard.return_channel does, and goes on until the file end is there. The phone lives until the file gone is there.
const returningStep = `exec python3 -I -c '
import os, socket, sys, time

def until(path):
    limit = time.monotonic() + 30
    while not os.path.exists(path) and time.monotonic() < limit:
        time.sleep(0.02)

end, gone = sys.argv[1:]
core, phone = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
back = socket.socket(fileno=int(os.environ["FROSTLINE_STEP_RETURN_FD"]))
ready, up = os.pipe()
pid = os.fork()
if pid == 0:
    os.setsid()
    core.close()
    back.close()
    os.write(up, b"1")
    until(gone)
    os._exit(0)
os.read(ready, 1)
phone.close()
socket.send_fds(back, [b"{\"pid\":%d,\"ino\":7}" % pid], [core.fileno()])
core.close()
until(end)
' `

// returningRunner is a runner of returningStep, and the two files that end the step and its phone.
func returningRunner(t *testing.T) (r *Runner, end, gone string) {
	t.Helper()
	if _, err := exec.LookPath("python3"); err != nil {
		t.Skip("no python3")
	}
	dir := t.TempDir()
	end, gone = filepath.Join(dir, "end"), filepath.Join(dir, "gone")
	r = wrapper(t, returningStep+end+" "+gone)
	r.Channels = ctrlchan.New("", nil)
	return r, end, gone
}

func say(t *testing.T, path string) {
	t.Helper()
	if err := os.WriteFile(path, nil, 0o600); err != nil {
		t.Fatal(err)
	}
}

func holds(t *testing.T, r *Runner, want int, when string) {
	t.Helper()
	for deadline := time.Now().Add(20 * time.Second); r.Channels.Len() != want; time.Sleep(10 * time.Millisecond) {
		if time.Now().After(deadline) {
			t.Fatalf("%d channels %s, want %d", r.Channels.Len(), when, want)
		}
	}
}

// A test's step runs as long as its phone does: the core holds the phone's channel while the step still runs.
func TestAPhonesChannelIsHeldWhileItsStepStillRuns(t *testing.T) {
	r, end, gone := returningRunner(t)
	defer say(t, gone)
	done := make(chan error, 1)
	go func() {
		_, err := r.Run(context.Background(), &Request{Output: "json"})
		done <- err
	}()
	holds(t, r, 1, "while the step runs")
	select {
	case err := <-done:
		t.Fatalf("the step had already ended: %v", err)
	default:
	}
	say(t, end)
	if err := <-done; err != nil {
		t.Fatal(err)
	}
	if n := r.Channels.Len(); n != 1 {
		t.Fatalf("%d channels after the step, want 1: its phone still runs", n)
	}
	say(t, gone)
	holds(t, r, 0, "after the phone's end")
}

// An up returns its channel and ends at once: the channel is there when Run answers.
func TestAChannelReturnedAtTheVeryEndIsThereWhenRunAnswers(t *testing.T) {
	for range 10 {
		r, end, gone := returningRunner(t)
		say(t, end)
		if _, err := r.Run(context.Background(), &Request{Output: "json"}); err != nil {
			t.Fatal(err)
		}
		n := r.Channels.Len()
		say(t, gone)
		if n != 1 {
			t.Fatalf("%d channels when Run answered, want 1", n)
		}
	}
}

// What a process returns as it ends can arrive after receive has stopped: collect reads the socket once more.
func TestCollectTakesWhatArrivedAfterReceiveStopped(t *testing.T) {
	r := &Runner{Channels: ctrlchan.New("", nil)}
	rs, err := r.returnSocket(&exec.Cmd{})
	if err != nil || rs == nil {
		t.Fatalf("return socket %v, %v", rs, err)
	}
	close(rs.read) // receive has stopped
	channel, err := syscall.Socketpair(syscall.AF_UNIX, syscall.SOCK_SEQPACKET|syscall.SOCK_CLOEXEC, 0)
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = syscall.Close(channel[1]) }() // the phone's end: while it is open, the channel stays
	err = syscall.Sendmsg(int(rs.step.Fd()), []byte(`{"pid":1,"ino":7}`), syscall.UnixRights(channel[0]), nil, 0)
	_ = syscall.Close(channel[0])
	if err != nil {
		t.Fatal(err)
	}
	rs.started()
	r.collect(rs)
	if n := r.Channels.Len(); n != 1 {
		t.Fatalf("%d channels after collect, want 1", n)
	}
}
