package lifecycleverbs

import (
	"bytes"
	"context"
	"encoding/json"
	"os"
	"strings"
	"sync"
	"testing"
	"time"

	"frostline/api/wire"
	"frostline/service"
)

func at(s float64) time.Time { return time.Unix(1000, 0).Add(time.Duration(s * float64(time.Second))) }

func TestAQuickAddSaysNothing(t *testing.T) {
	var w bytes.Buffer
	p := newAddProgress(&w, false, "Probe", func() time.Time { return at(0) })
	p.at(stepCopy)
	p.look(at(1.9))
	p.done()
	if w.Len() != 0 {
		t.Fatalf("a quick add printed %q", w.String())
	}
}

func TestOffATerminalTheStepIsSaidWhenItChangesAndEveryTenSeconds(t *testing.T) {
	var w bytes.Buffer
	p := newAddProgress(&w, false, "Probe", func() time.Time { return at(0) })
	p.at(stepCopy)
	p.look(at(2.5))
	p.look(at(3))
	p.at(stepFile)
	p.look(at(4))
	p.at(stepWarm)
	p.look(at(5))
	p.look(at(14))
	p.look(at(15))
	p.done()
	want := []string{
		"frostline app add: copying the app in, 2 s so far",
		"frostline app add: checking the app and filing it, 4 s so far",
		"frostline app add: first launch of this build (done once), 5 s so far",
		"frostline app add: first launch of this build (done once), 15 s so far",
	}
	if got := strings.Split(strings.TrimSuffix(w.String(), "\n"), "\n"); strings.Join(got, "|") != strings.Join(want, "|") {
		t.Fatalf("lines\n%s\nwant\n%s", strings.Join(got, "\n"), strings.Join(want, "\n"))
	}
}

func TestOnATerminalOneLineIsRedrawnAndClearedBeforeTheAnswer(t *testing.T) {
	var w bytes.Buffer
	p := newAddProgress(&w, true, "Probe", func() time.Time { return at(0) })
	p.at(stepWarm)
	p.look(at(3))
	p.look(at(4))
	p.done()
	s := w.String()
	if strings.Count(s, "\r\x1b[K") != 3 || !strings.Contains(s, "Adding Probe  First launch of this build (done once) · 4 s") ||
		strings.Contains(s, "\n") || !strings.HasSuffix(s, "\r\x1b[K") {
		t.Fatalf("terminal output %q", s)
	}
}

func TestNoWriterNoProgress(t *testing.T) {
	p := newAddProgress(nil, false, "Probe", time.Now).start(t.Context())
	p.at(stepCopy)
	p.done()
}

// syncBuffer is a buffer the ticker's goroutine and the test both use.
type syncBuffer struct {
	b  bytes.Buffer
	mu sync.Mutex
}

func (s *syncBuffer) Write(p []byte) (int, error) {
	s.mu.Lock()
	defer s.mu.Unlock()
	return s.b.Write(p)
}

func (s *syncBuffer) String() string {
	s.mu.Lock()
	defer s.mu.Unlock()
	return s.b.String()
}

// TestASlowAddSaysItsStepWhileItWorks: the ticker runs during the call itself. The clock moves 3 s a reading, so the warm-up
// waits until the ticker has said it is on the first launch.
func TestASlowAddSaysItsStepWhileItWorks(t *testing.T) {
	h := &addHarness{store: &fakeStore{}}
	var mu sync.Mutex
	clock := at(0)
	h.reads.Now = func() time.Time {
		mu.Lock()
		defer mu.Unlock()
		clock = clock.Add(3 * time.Second)
		return clock
	}
	var errOut syncBuffer
	add := h.handler()
	inner := add.Warm
	add.Warm = func(ctx context.Context, c *service.Request, in WarmApp) (map[string]json.RawMessage, error) {
		for end := time.Now().Add(5 * time.Second); time.Now().Before(end) && !strings.Contains(errOut.String(), "first launch"); {
			time.Sleep(10 * time.Millisecond)
		}
		return inner(ctx, c, in)
	}
	input, err := os.Create(t.TempDir() + "/in")
	if err != nil {
		t.Fatal(err)
	}
	var out bytes.Buffer
	c := &service.Request{Caller: service.Caller{Principal: admin}, Stdout: &out, Stderr: &errOut, Output: wire.OutputJSON,
		Args: addArgs(t, `{"source":"/x/Probe.app"}`), InputFile: input, InputKind: wire.FDInDir}
	if reply, err := add.Handle(t.Context(), c); err != nil || reply.Code != 0 {
		t.Fatalf("exit %d err %v", reply.Code, err)
	}
	got := errOut.String()
	if !strings.Contains(got, "frostline app add: first launch of this build (done once), ") {
		t.Fatalf("stderr %q", got)
	}
	if decode(t, out.String())["ok"] != true {
		t.Fatalf("stdout %q", out.String())
	}
}
