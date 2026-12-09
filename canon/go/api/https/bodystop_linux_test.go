package https

import (
	"bytes"
	"context"
	"errors"
	"io"
	"net/http"
	"net/http/httptest"
	"sync/atomic"
	"testing"
	"time"
)

// inFlight wraps the request body and counts reads in progress on it. The count drops inside bodyReader.Read, before
// that Read returns, so it observes exactly what stop must join: a read of the request.
type inFlight struct {
	r       io.Reader
	reading atomic.Int32
}

func (f *inFlight) Read(p []byte) (int, error) {
	f.reading.Add(1)
	defer f.reading.Add(-1)
	return f.r.Read(p) //nolint:wrapcheck // passes the body's errors through
}

// REVIEW-1599-r1 S1: stop wakes a read blocked on a stalled request body and returns only after it ended, later reads
// fail at once without touching the request, and the read stop woke is not reported as the client's body error. So no
// goroutine of the store reads the request or moves its deadline after the handler returns.
//
// The test waits until the pump's read is in progress on the request body before it calls stop, and judges the join by
// reads in progress on the body when stop returns. (It used to check that the pump goroutine had closed a channel by
// then; the goroutine closes it only after Read returned, which stop does not and need not wait for, so that check
// failed about 1 run in 70 under -race.)
func TestBodyReaderStopJoinsReads(t *testing.T) {
	type outcome struct {
		readAfterStop error
		stopErr       error
		started       bool
		joined        bool
		quick         bool
	}
	results := make(chan outcome, 1)
	srv := httptest.NewUnstartedServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		rc := http.NewResponseController(w)
		now := time.Now()
		tracked := &inFlight{r: r.Body}
		body := &bodyReader{ctx: r.Context(), r: tracked, rc: rc, idle: time.Minute, extended: now, cap: now.Add(time.Hour)}
		got := make([]byte, 4)
		if _, err := io.ReadFull(body, got); err != nil { // the first bytes arrive
			t.Errorf("first read: %v", err)
		}
		ended := make(chan struct{})
		go func() { // the store's unjoined pump, now blocked: the client sends nothing more
			defer close(ended)
			_, _ = body.Read(make([]byte, 16))
		}()
		var o outcome
		for wait := time.Now().Add(5 * time.Second); time.Now().Before(wait); time.Sleep(time.Millisecond) {
			if tracked.reading.Load() == 1 {
				o.started = true
				break
			}
		}
		start := time.Now()
		o.stopErr = body.stop()
		o.joined = tracked.reading.Load() == 0
		o.quick = time.Since(start) < 5*time.Second
		_, o.readAfterStop = body.Read(make([]byte, 1))
		select { // the pump goroutine itself ends after its Read returned
		case <-ended:
		case <-time.After(5 * time.Second):
			t.Error("the pump's read never returned after stop")
		}
		results <- o
		w.WriteHeader(http.StatusOK)
	}))
	srv.EnableHTTP2 = true
	srv.StartTLS()
	defer srv.Close()
	pr, pw := io.Pipe()
	defer func() { _ = pw.Close() }()
	go func() { _, _ = pw.Write([]byte("abcd")) }() // then stall
	req, err := http.NewRequestWithContext(t.Context(), http.MethodPut, srv.URL, pr)
	if err != nil {
		t.Fatal(err)
	}
	client := srv.Client()
	resp, err := client.Do(req)
	if err != nil {
		t.Fatal(err)
	}
	_ = resp.Body.Close()
	if resp.ProtoMajor != 2 {
		t.Fatalf("protocol %s", resp.Proto)
	}
	o := <-results
	if !o.started {
		t.Fatal("the pump's read never reached the request body")
	}
	if !o.joined || !o.quick {
		t.Fatalf("stop returned before the blocked read ended (joined %v, quick %v)", o.joined, o.quick)
	}
	if !errors.Is(o.readAfterStop, errBodyStopped) {
		t.Fatalf("a read after stop: %v", o.readAfterStop)
	}
	if o.stopErr != nil {
		t.Fatalf("the read stop woke was reported as a body error: %v", o.stopErr)
	}
}

// pumpingBlobs answers each write at once (range) and leaves a goroutine reading the body, as the core client's
// unjoined stdin pump does; it records whether that goroutine was ever told the request had ended.
//
// The goroutine reads only once answered is closed, after the client has the handler's answer: a read is "left over"
// only then. Reading at once raced the handler two ways, each reported as "never stopped" for a handler that did stop:
// a read still waiting for the body when stop came is woken by stop's deadline with "i/o timeout", which the gzip
// decoder keeps as its error for every later read, so the loop spun to its 3 s end (the failure seen in pr_check, at
// 3.07 s); or the goroutine decoded the whole body (the 1 MiB of one byte gzips to about a kilobyte) to EOF before stop.
// The blocked read stop wakes is TestBodyReaderStopJoinsReads' case.
type pumpingBlobs struct {
	*memBlobs
	stopped  chan bool
	answered chan struct{}
}

func (p pumpingBlobs) Write(_ context.Context, _ Digest, _, _ int64, body io.Reader) (BlobState, error) {
	go func() {
		<-p.answered
		buf := make([]byte, 4096)
		deadline := time.Now().Add(3 * time.Second)
		for time.Now().Before(deadline) {
			if _, err := body.Read(buf); errors.Is(err, errBodyStopped) {
				p.stopped <- true
				return
			} else if errors.Is(err, io.EOF) {
				break
			}
		}
		p.stopped <- false
	}()
	return BlobState{}, ErrBlobRange
}

// blobPut stops the body before it answers: the store's leftover reader is told the request ended instead of reading a
// request whose handler returned.
func TestPutStopsTheStoreReadsBeforeAnswering(t *testing.T) {
	store := pumpingBlobs{memBlobs: newMemBlobs(t), stopped: make(chan bool, 64), answered: make(chan struct{})}
	h := newHarness(t, &harnessOpts{grant: Grant{Name: "x"}, store: store})
	h.client.retry = nil // one PUT
	_, _ = h.client.Upload(context.Background(), tempFile(t, bytes.Repeat([]byte("x"), 1<<20)))
	close(store.answered)
	if !<-store.stopped {
		t.Fatal("the store's reader was never stopped by the handler")
	}
}
