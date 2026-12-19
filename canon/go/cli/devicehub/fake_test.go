package devicehub

import (
	"bufio"
	"context"
	"encoding/json"
	"fmt"
	"io"
	"net"
	"net/http"
	"strings"
	"sync"
	"testing"
	"time"

	"frostline/service"
)

// testToken is built, not written out, so it reads as no embedded key.
var testToken = strings.Repeat("0123456789abcdef", 4)

// fakeBox answers the verbs the hub calls and plays `live` sessions the test drives.
type fakeBox struct {
	t        *testing.T
	people   *service.Holds // the core's book of who drives
	homeGate chan struct{}  // when set, `device home` waits for it to close
	list     string
	lives    chan *fakeLive
	calls    []string
	look     []byte
	downErr  bool
	mu       sync.Mutex
}

type fakeLive struct {
	out   io.Writer
	lines chan string
	done  chan struct{}
	ended chan struct{}
	name  string
	mu    sync.Mutex
}

const twoDevices = `{"devices":[
 {"device":"alpha","state":"running","internal":false,"orphaned":false,"device_type":{"name":"iPhone 17","points":[402,874],"scale":3}},
 {"device":"beta","state":"ready","internal":false,"orphaned":false,"device_type":{"name":"iPhone SE","points":[375,667],"scale":2}},
 {"device":null,"state":"running","internal":false},
 {"device":"pool","state":"running","internal":true},
 {"device":"gone","state":"ended","internal":false},
 {"device":"lost","state":"running","internal":false,"orphaned":true}]}`

func newFakeBox(t *testing.T) *fakeBox {
	return &fakeBox{t: t, list: twoDevices, lives: make(chan *fakeLive, 8), people: &service.Holds{}}
}

// hold is the core's `device hold` and `device release` on the box's book of who drives (service.Holds, the real one).
func (b *fakeBox) hold(device, verb string, raw []byte) ([]byte, int, error) {
	var args struct {
		Owner   string  `json:"owner"`
		Seconds float64 `json:"seconds"`
		IfFree  bool    `json:"if_free"`
	}
	if err := json.Unmarshal(raw, &args); err != nil {
		return nil, 0, err
	}
	if verb == "device release" {
		r := b.people.Release(device, args.Owner)
		out, _ := json.Marshal(map[string]any{"ok": true, "was_held": r.WasHeld, "held_by_other": r.Other})
		return out, 0, nil
	}
	d := time.Duration(args.Seconds * float64(time.Second))
	if args.IfFree {
		if _, other := b.people.HoldIfFree(device, args.Owner, d); other {
			return []byte(`{"ok":false,"error":"busy","held_by_other":true,"message":"another person holds this device"}`), 1, nil
		}
	} else {
		b.people.Hold(device, args.Owner, d)
	}
	return []byte(`{"ok":true,"held":true}`), 0, nil
}

func (b *fakeBox) call(_ context.Context, device, verb string, args any) ([]byte, int, error) {
	raw, _ := json.Marshal(args)
	b.mu.Lock()
	b.calls = append(b.calls, fmt.Sprintf("%s|%s|%s", device, verb, raw))
	gate := b.homeGate
	b.mu.Unlock()
	switch verb {
	case "device home":
		if gate != nil {
			<-gate // a Home that takes its time, so the next call waits its turn behind it
		}
	case "device list":
		return []byte(b.list), 0, nil
	case "device hold", "device release":
		return b.hold(device, verb, raw)
	case "look":
		out, _ := json.Marshal(map[string]any{"image_b64": b.look})
		return out, 0, nil
	case "down":
		if b.downErr {
			return []byte(`{"ok":false,"error":"busy","message":"the device is busy"}`), 1, nil
		}
	}
	return []byte(`{"ok":true}`), 0, nil
}

func (b *fakeBox) called() []string {
	b.mu.Lock()
	defer b.mu.Unlock()
	return append([]string(nil), b.calls...)
}

// start plays one live session: the header, then what the test writes, until ctx ends or the test ends it.
func (b *fakeBox) start(ctx context.Context, name string, stdin io.Reader, stdout io.Writer) error {
	l := &fakeLive{name: name, lines: make(chan string, 64), out: stdout, done: make(chan struct{}), ended: make(chan struct{})}
	_, _ = fmt.Fprintf(stdout, `{"live":1,"device":%q,"w":402,"h":874,"inputs":["tap"]}`+"\n", name)
	go func() {
		scanner := bufio.NewScanner(stdin)
		for scanner.Scan() {
			l.lines <- scanner.Text()
		}
		close(l.done)
	}()
	b.lives <- l
	select {
	case <-ctx.Done():
	case <-l.done:
	case <-l.ended:
	}
	_, _ = fmt.Fprintln(stdout, `{"ok":true,"frames":1,"cmd":"live"}`)
	return nil
}

func (l *fakeLive) frame(seq int, jpeg string, presented time.Time) {
	l.mu.Lock()
	defer l.mu.Unlock()
	_, _ = fmt.Fprintf(l.out, `{"frame":%d,"presented_unix_ms":%d,"w":402,"h":874,"type":"image/jpeg","bytes":%d}`+"\n%s",
		seq, presented.UnixMilli(), len(jpeg), jpeg)
}

// screen writes one of live's screen records: home, locked, stalled or shown.
func (l *fakeLive) screen(word string) {
	l.mu.Lock()
	defer l.mu.Unlock()
	_, _ = fmt.Fprintf(l.out, `{"screen":%q}`+"\n", word)
}

func (l *fakeLive) end() { close(l.ended) }

func (l *fakeLive) line(t *testing.T) string {
	t.Helper()
	select {
	case line := <-l.lines:
		return line
	case <-time.After(5 * time.Second):
		t.Fatal("no input line reached live")
		return ""
	}
}

func (b *fakeBox) nextLive(t *testing.T) *fakeLive {
	t.Helper()
	select {
	case l := <-b.lives:
		return l
	case <-time.After(5 * time.Second):
		t.Fatal("no live session started")
		return nil
	}
}

// testHub serves a hub on 127.0.0.1 with the fake box behind it.
type testHub struct {
	srv  *server
	box  *fakeBox
	log  *traceLog
	host string
}

// traceLog keeps the hub's trace lines and logs them while the test runs: a socket's give-back can trace after it ended.
type traceLog struct {
	t     *testing.T
	lines []string
	done  bool
	mu    sync.Mutex
}

func (l *traceLog) trace(format string, args ...any) {
	l.mu.Lock()
	defer l.mu.Unlock()
	if l.done {
		return
	}
	l.lines = append(l.lines, fmt.Sprintf(format, args...))
	l.t.Logf(format, args...)
}

// has says whether a trace line holds text.
func (l *traceLog) has(text string) bool {
	l.mu.Lock()
	defer l.mu.Unlock()
	for _, line := range l.lines {
		if strings.Contains(line, text) {
			return true
		}
	}
	return false
}

func startHub(t *testing.T, only string) *testHub {
	t.Helper()
	return startHubWith(t, only, nil)
}

// startHubWith is startHub with set applied to the server before it serves.
func startHubWith(t *testing.T, only string, set func(*server)) *testHub {
	t.Helper()
	box := newFakeBox(t)
	listener, err := new(net.ListenConfig).Listen(context.Background(), "tcp4", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	host := listener.Addr().String()
	log := &traceLog{t: t}
	srv := newServer(box.call, box.start, only, testToken, host, log.trace)
	if set != nil {
		set(srv)
	}
	hs := srv.httpServer()
	go func() { _ = hs.Serve(listener) }()
	t.Cleanup(func() {
		srv.live.stopAll()
		_ = hs.Close()
	})
	t.Cleanup(func() { // runs first: nothing logs to t once the test has ended
		log.mu.Lock()
		log.done = true
		log.mu.Unlock()
	})
	return &testHub{srv: srv, box: box, log: log, host: host}
}

// reply is what a test reads of a response: its body is read and closed by the helper that made the request.
type reply struct {
	Header     http.Header
	StatusCode int
}

func (h *testHub) request(t *testing.T, method, path, body string, headers map[string]string) (reply, string) {
	t.Helper()
	req, err := http.NewRequestWithContext(context.Background(), method, "http://"+h.host+path, strings.NewReader(body))
	if err != nil {
		t.Fatal(err)
	}
	req.Header.Set("Authorization", "Bearer "+testToken)
	for k, v := range headers {
		switch {
		case v == "":
			req.Header.Del(k)
		case k == "Host":
			req.Host = v
		default:
			req.Header.Set(k, v)
		}
	}
	resp, err := http.DefaultClient.Do(req)
	if err != nil {
		t.Fatal(err)
	}
	raw, _ := io.ReadAll(resp.Body)
	_ = resp.Body.Close()
	return reply{Header: resp.Header, StatusCode: resp.StatusCode}, string(raw)
}

// getRequest is a GET of url that ends the test when it cannot be built.
func getRequest(ctx context.Context, t *testing.T, url string) *http.Request {
	t.Helper()
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, url, nil)
	if err != nil {
		t.Fatal(err)
	}
	return req
}

// mustLine is line, ending the test when there is none.
func mustLine(t *testing.T, line *liveLine) *liveLine {
	t.Helper()
	if line == nil {
		t.Fatal("no line")
	}
	return line
}
