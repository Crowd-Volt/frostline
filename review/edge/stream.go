package main

import (
	"bufio"
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"io"
	"net"
	"net/http/httputil"
	"net/url"
	"strings"
	"sync"
	"time"
)

const (
	maxLine  = 1 << 20
	maxBody  = 16 << 20
	talkMost = 4 << 20 // records that wait for the page: past this the server is not read
	talkRoom = 4 << 10 // unsent bytes under which a call or status record goes out
)

// record is one record of the stream: its line as it came, and its picture.
type record struct {
	Device  string `json:"device"`
	Source  string `json:"source"`
	Session string `json:"session,omitempty"`
	Live    *int   `json:"live,omitempty"` // a status: the device's live session started or ended
	Bytes   int    `json:"bytes,omitempty"`
	// a picture's: when the device rendered it (media.go). Kept as it came, so no value of it stops the stream
	Media json.RawMessage `json:"media,omitempty"`
	line  []byte
	body  []byte
	at    time.Time
}

// viewer is one browser's stream: the newest picture of each device, and every other record in order.
type viewer struct {
	mu       sync.Mutex
	wake     chan struct{}
	devices  map[string]*screen
	sessions map[string]string // which device session a name is, as the server said last
	order    []string
	talk     []*record
	talking  int // the bytes of talk
	// scene records for the sender's loop (feedwire.go): they never count as talk, so one device's large scene holds up no
	// other device's pictures
	scenes      map[string][]*record
	sceneBytes  int
	sceneBroken map[string]bool
}

func (v *viewer) put(r *record) {
	v.mu.Lock()
	switch {
	case sceneRecord(r):
		v.putScene(r)
	case r.Source == "frames" && r.body != nil:
		s := v.devices[r.Device]
		if s == nil {
			s = &screen{}
			v.devices[r.Device] = s
			v.order = append(v.order, r.Device)
		}
		s.next = r
	default:
		if r.Source == "status" && r.Live != nil { // what comes next may be another device with this name: nothing kept is its
			if s := v.devices[r.Device]; s != nil {
				s.next, s.ended = nil, true
			}
			delete(v.sceneBroken, r.Device) // a new session's scene starts afresh, with its own scene record
			v.sessions[r.Device] = r.Session
		}
		v.talk = append(v.talk, r)
		v.talking += len(r.line) + len(r.body)
	}
	v.mu.Unlock()
	select {
	case v.wake <- struct{}{}:
	default:
	}
}

// behind waits while the page has more records to take than talkMost: the server's own queue then says so, and is cut there.
func (v *viewer) behind(ctx context.Context) {
	for ctx.Err() == nil {
		v.mu.Lock()
		full := v.talking > talkMost
		v.mu.Unlock()
		if !full {
			return
		}
		time.Sleep(20 * time.Millisecond)
	}
}

// said takes what may go to the page now off the records that wait: at most about size bytes.
func (v *viewer) said(size int) (talk []*record, left bool) {
	for size > 0 && len(v.talk) > 0 {
		n := len(v.talk[0].line) + len(v.talk[0].body)
		size, v.talking = size-n, v.talking-n
		talk, v.talk = append(talk, v.talk[0]), v.talk[1:]
	}
	return talk, len(v.talk) > 0
}

// read takes the server's records as fast as they come, pictures always: only the newest is kept.
func (v *viewer) read(ctx context.Context, r io.Reader) error {
	in := bufio.NewReaderSize(httputil.NewChunkedReader(r), 256<<10)
	for {
		v.behind(ctx)
		line, err := in.ReadBytes('\n')
		if err != nil {
			return err
		}
		if len(line) > maxLine {
			return fmt.Errorf("a record line of %d bytes", len(line))
		}
		rec := &record{line: line, at: time.Now()}
		if err := json.Unmarshal(line, rec); err != nil {
			return fmt.Errorf("a record that is none: %w", err)
		}
		if rec.Bytes < 0 || rec.Bytes > maxBody {
			return fmt.Errorf("a record of %d bytes", rec.Bytes)
		}
		if rec.Bytes > 0 {
			rec.body = make([]byte, rec.Bytes)
			if _, err := io.ReadFull(in, rec.body); err != nil {
				return err
			}
		}
		v.put(rec)
	}
}

// screen is what came of one device and was not taken yet.
type screen struct {
	next  *record
	ended bool // the device session before it has ended
}

// takesTiles says whether a request is a page's that has its pictures from here, and whether it asks for nothing but what one is
// sent: pictures, calls and the scene. Any other stream goes through as it is.
func takesTiles(request string) (tiles, known bool) {
	path := strings.Fields(request)
	if len(path) < 2 {
		return false, true
	}
	u, err := url.ParseRequestURI(path[1])
	if err != nil || u.Query().Get("tiles") != "1" {
		return false, true
	}
	for _, d := range strings.Split(u.Query().Get("d"), ",") {
		_, kinds, _ := strings.Cut(d, ":")
		for _, kind := range strings.FieldsFunc(kinds, func(r rune) bool { return r == '+' || r == ' ' }) {
			if kind != "frames" && kind != "calls" && kind != "scene" {
				return true, false
			}
		}
	}
	return true, true
}

// stream serves one page's stream until either side ends.
func (s *server) stream(ctx context.Context, c net.Conn, from io.Reader, up net.Conn, back io.Reader, request *head) error {
	ctx, stop := context.WithCancel(ctx)
	defer stop()
	go func() { <-ctx.Done(); _ = up.Close(); drop(c) }()
	go func() { _, _ = io.Copy(io.Discard, from); stop() }() // the browser went
	v := &viewer{wake: make(chan struct{}, 1), devices: map[string]*screen{}, sessions: map[string]string{}}
	go func() {
		_ = v.read(ctx, back)
		stop()
	}()
	return s.page(ctx, c, v, newLink(c), &chunks{w: c}, request)
}

// chunks writes records as one chunk each.
type chunks struct {
	w   io.Writer
	buf bytes.Buffer
}

func (c *chunks) write(line, body []byte) error {
	c.buf.Reset()
	fmt.Fprintf(&c.buf, "%x\r\n", len(line)+len(body))
	c.buf.Write(line)
	c.buf.Write(body)
	c.buf.WriteString("\r\n")
	_, err := c.w.Write(c.buf.Bytes())
	return err
}
