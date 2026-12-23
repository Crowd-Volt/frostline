package main

import (
	"bufio"
	"bytes"
	"context"
	"crypto/rand"
	"crypto/subtle"
	"encoding/hex"
	"encoding/json"
	"io"
	"net"
	"net/http"
	"net/url"
	"regexp"
	"slices"
	"sync"
	"sync/atomic"
	"time"
)

// One lost packet stops a TCP connection for a round trip or two, and halves its speed. So a page's pictures come over a few
// connections at once (tiles.go): a loss stops one of them, and the others go on. The page opens them beside its stream (GET /v1/pictures, a WebSocket: those do not
// count against the six connections a browser allows a host). The first carries no tiles: it has the person's input, the
// receipts and the answers, so none of them waits behind a picture.

const (
	packetLimit = 1212 // one segment of a 1280-byte tunnel, with the frame's head
	kindTiles   = 1
	kindWords   = 2
	maxSockets  = 12 // of one page: its eight for pictures, the one for input, and some it has closed that are not gone yet
	maxOfToken  = 72 // of all pages with one token
	maxInput    = 4096
	inputWait   = 20 * time.Second
)

// tileLink is one page: its stream, and the connections it opened beside it.
type tileLink struct {
	server  *server
	ctx     context.Context //nolint:containedctx // the stream's own life: everything here ends with it
	end     context.CancelFunc
	id      string
	auth    string // the Authorization its stream was opened with: the canvas server judged it, and judges each input by it
	host    string // the Host its stream was opened with: its other connections name the same
	stream  net.Conn
	mu      sync.Mutex
	sockets []*socket // the first is the one for talk
	talk    *socket
	heard   chan []byte // receipts
	// what the page says to a device's scene feed: [index, at most hearMost bytes]
	sceneHeard chan []byte
	inputs     chan input
	acted      time.Time // when the person last did something
	answers    map[int64]answer
	wake       chan struct{}
	// when the page last said anything on a connection beside its stream (Unix ns), a pong too; 0 while it never opened one
	spoke atomic.Int64
}

// input is one thing the person did. Run counts up each time the page learned that an input failed: what it sent before it knew
// was meant for a screen that never came.
type input struct {
	Body   json.RawMessage `json:"body"`
	Device string          `json:"device"`
	ID     int64           `json:"id"`
	Run    int64           `json:"run"`
	Done   int64           `json:"done"` // the page has every answer up to here
}

type answer struct {
	Body   json.RawMessage `json:"body,omitempty"`
	ID     int64           `json:"id"`
	Status int             `json:"status"`
}

var deviceName = regexp.MustCompile(`^(-|[A-Za-z0-9][A-Za-z0-9._-]{0,63})$`)

func (t *tileLink) poke() {
	select {
	case t.wake <- struct{}{}:
	default:
	}
}

// pictures serves one more connection of a page that has its stream open. Its first message names the stream, with the token the
// stream was opened with: the canvas server judged that token, and ends the stream when it no longer holds.
func (s *server) pictures(c net.Conn, from *bufio.Reader, request *head) error {
	k, err := upgrade(c, from, request, s.origin)
	if err != nil {
		return err
	}
	asked := time.AfterFunc(headWait, func() { _ = c.Close() })
	raw, err := k.next()
	asked.Stop()
	if err != nil {
		return err
	}
	var hello struct {
		Viewer string `json:"viewer"`
		Token  string `json:"token"`
		Talk   bool   `json:"talk"`
	}
	if json.Unmarshal(raw, &hello) != nil {
		return errSocket
	}
	found, ok := s.viewers.Load(hello.Viewer)
	if !ok {
		return errSocket
	}
	t, _ := found.(*tileLink)
	if subtle.ConstantTimeCompare([]byte("Bearer "+hello.Token), []byte(t.auth)) != 1 || request.fields.Get("Host") != t.host || !t.join(k, hello.Talk) {
		return errSocket
	}
	defer t.leave(k)
	s.trust(c, t.auth)
	k.heard = func() { s.touch(c, t.stream) } // a page at rest still answers pings: its stream is not idle
	k.said = func() { t.spoke.Store(time.Now().UnixNano()) }
	k.said()
	stop := context.AfterFunc(t.ctx, func() { drop(c) })
	defer stop()
	for {
		raw, err := k.next()
		if err != nil {
			return err
		}
		t.hear(raw)
	}
}

func (t *tileLink) join(k *socket, talk bool) bool {
	// the count over a token's pages and the place it gives are one step: two pages at once could both take the last place
	t.server.joining.Lock()
	defer t.server.joining.Unlock()
	all := 0
	t.server.viewers.Range(func(_, v any) bool {
		if o, ok := v.(*tileLink); ok && o.auth == t.auth {
			o.mu.Lock()
			all += len(o.sockets)
			o.mu.Unlock()
		}
		return true
	})
	t.mu.Lock()
	defer t.mu.Unlock()
	if t.ctx.Err() != nil || len(t.sockets) >= maxSockets || all >= maxOfToken {
		return false
	}
	t.sockets = append(t.sockets, k)
	if talk {
		t.talk = k
	}
	t.poke()
	return true
}

func (t *tileLink) leave(k *socket) {
	t.mu.Lock()
	defer t.mu.Unlock()
	t.sockets = slices.DeleteFunc(slices.Clone(t.sockets), func(o *socket) bool { return o == k })
	if t.talk == k {
		t.talk = nil
	}
	t.poke()
}

func (t *tileLink) hear(raw []byte) {
	if len(raw) < 2 {
		return
	}
	switch raw[0] {
	case kindTiles:
		select {
		case t.heard <- raw[1:]:
		default: // the next one says it again
		}
		t.poke()
	case kindScene:
		if len(raw) < 3 || len(raw)-2 > hearMost {
			return
		}
		select {
		case t.sceneHeard <- slices.Clone(raw[1:]):
		default: // the page says it again
		}
		t.poke()
	case kindWords:
		var in input
		if json.Unmarshal(raw[1:], &in) != nil {
			return
		}
		t.mu.Lock()
		if in.ID > 0 {
			t.acted = time.Now()
		}
		for id := range t.answers {
			if id <= in.Done {
				delete(t.answers, id)
			}
		}
		t.mu.Unlock()
		if in.ID > 0 {
			select {
			case t.inputs <- in:
			case <-t.ctx.Done():
			}
		}
	}
}

// relay gives the page's inputs to the canvas server in the order the person made them, each once: the page sends every one on
// two connections, so that a lost packet does not hold it up. It ends with the stream, and with it what was not yet given.
func (t *tileLink) relay(ctx context.Context) {
	waiting := map[int64]input{}
	next, failed := int64(1), int64(-1)
	client := &http.Client{Transport: &http.Transport{IdleConnTimeout: 20 * time.Second,
		DialContext: func(ctx context.Context, _, _ string) (net.Conn, error) { return t.server.dial(ctx) }}} // proven first
	defer client.CloseIdleConnections()
	for {
		select {
		case <-ctx.Done():
			return
		case in := <-t.inputs:
			if in.ID < next || in.ID >= next+window {
				continue
			}
			waiting[in.ID] = in
		}
		for {
			in, ok := waiting[next]
			if !ok {
				break
			}
			delete(waiting, next)
			next++
			a := answer{ID: in.ID, Status: http.StatusFailedDependency}
			if in.Run > failed {
				a = t.post(ctx, client, &in)
			}
			if a.Status >= 300 {
				failed = max(failed, in.Run)
			}
			t.mu.Lock()
			t.answers[a.ID] = a
			t.mu.Unlock()
			t.poke()
		}
	}
}

// post gives one input to the canvas server, which judges it like any request; one it cannot take yet is given again for a while.
func (t *tileLink) post(ctx context.Context, client *http.Client, in *input) answer {
	if !deviceName.MatchString(in.Device) || len(in.Body) > maxInput {
		return answer{ID: in.ID, Status: 400}
	}
	ctx, stop := context.WithTimeout(ctx, inputWait)
	defer stop()
	for {
		request, err := http.NewRequestWithContext(ctx, http.MethodPost, "http://canvas/v1/d/"+url.PathEscape(in.Device)+"/input", bytes.NewReader(in.Body))
		if err != nil {
			return answer{ID: in.ID, Status: 400}
		}
		request.Host = t.server.upstreamHost
		request.Header.Set("Authorization", t.auth)
		request.Header.Set("Content-Type", "application/json")
		reply, err := client.Do(request)
		if err != nil {
			return answer{ID: in.ID, Status: 502}
		}
		body, err := io.ReadAll(io.LimitReader(reply.Body, 4096))
		_ = reply.Body.Close()
		if err != nil || !json.Valid(body) {
			body = nil
		}
		if reply.StatusCode != http.StatusTooManyRequests && reply.StatusCode != http.StatusServiceUnavailable {
			return answer{ID: in.ID, Status: reply.StatusCode, Body: body}
		}
		select {
		case <-time.After(60 * time.Millisecond):
		case <-ctx.Done():
			return answer{ID: in.ID, Status: reply.StatusCode, Body: body}
		}
	}
}

// pings is how often the edge pings each connection of a page; a browser answers by itself, also in a tab nobody looks at.
func (s *server) pings() time.Duration {
	if s.ping > 0 {
		return s.ping
	}
	return pingEvery
}

// endSilent ends the pages of a token that opened connections beside their stream and then answered none of three pings on any
// of them. Their browser's path went without a word (a phone that moved from Wi-Fi to cellular): until the kernel gives up on it
// (goneAfter) its stream holds one of the streams the canvas server allows the token, and a share link allows only a few. It is
// called when a page asks for a new stream with the same token, so that one gets in. A page that never opened such a connection
// is never ended here: its network may allow none, and then the edge cannot tell its silence from a path that went.
func (s *server) endSilent(auth string, now time.Time) {
	if auth == "" {
		return
	}
	s.viewers.Range(func(_, v any) bool {
		t, ok := v.(*tileLink)
		if !ok || subtle.ConstantTimeCompare([]byte(t.auth), []byte(auth)) != 1 {
			return true
		}
		if at := t.spoke.Load(); at != 0 && now.Sub(time.Unix(0, at)) > 3*s.pings() {
			t.end()
		}
		return true
	})
}

// page serves one page until its stream ends.
func (s *server) page(ctx context.Context, c net.Conn, v *viewer, l *link, out *chunks, request *head) error {
	raw := make([]byte, 18)
	if _, err := rand.Read(raw); err != nil {
		return err
	}
	ctx, end := context.WithCancel(ctx)
	defer end()
	t := &tileLink{server: s, ctx: ctx, end: end, id: hex.EncodeToString(raw), auth: request.fields.Get("Authorization"), host: request.fields.Get("Host"), stream: c,
		heard: make(chan []byte, 64), sceneHeard: make(chan []byte, 64), inputs: make(chan input, 16), answers: map[int64]answer{}, wake: v.wake}
	s.viewers.Store(t.id, t)
	defer s.viewers.Delete(t.id)
	go t.relay(ctx)
	type levelWords struct {
		Head []byte `json:"head"`
		Span int    `json:"span"`
	}
	hello := struct { //nolint:govet // wire key order
		Source string       `json:"source"`
		Viewer string       `json:"viewer"`
		Cell   int          `json:"cell"`
		Lanes  int          `json:"lanes"` // connections with pictures the page opens beside this stream
		Levels []levelWords `json:"levels"`
	}{Source: "edge", Viewer: t.id, Cell: cellSize, Lanes: s.lanes}
	for _, d := range details() {
		hello.Levels = append(hello.Levels, levelWords{d.head, d.span})
	}
	line, err := json.Marshal(hello)
	if err != nil {
		return err
	}
	if err := out.write(append(line, '\n'), nil); err != nil {
		return err
	}
	now := time.Now()
	w := &sender{t: t, v: v, l: l, out: out, seen: newReceipts(now), said: now, logged: now}
	for ctx.Err() == nil {
		wait, err := w.turn(time.Now())
		if err != nil {
			return err
		}
		timer := time.NewTimer(wait)
		select {
		case <-v.wake:
		case <-timer.C:
		case <-ctx.Done():
		}
		timer.Stop()
	}
	return nil
}
