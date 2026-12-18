package devicehub

import (
	"bufio"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"sync"
	"time"

	"frostline/internal/sampler"
)

// Limits of one live session.
const (
	maxQueuedInputs = 32
	maxRecordLine   = 64 << 10
	maxFrameBytes   = 16 << 20
	lingerAfterLast = 30 * time.Second
	// maxBarren is how many live calls in a row may end without a frame before the session ends: a call that ends on
	// its own (the app went to the background, the device was busy) is started again while someone watches.
	maxBarren = 4
)

// liveStart starts `live` on one device: lines written to stdin are its inputs, its records come out of stdout, and the
// call returns when the session ends (stdin closed, the device gone, ctx done).
type liveStart func(ctx context.Context, name string, stdin io.Reader, stdout io.Writer) error

// frame is one JPEG of the screen. gen counts what viewers must write: a new frame, the newest again once the screen has
// rested restResend (which repairs a paint that came out of order), and the newest again every idleResend while nothing
// changes (so T3 Code's 15 s read timeout never fires on a still screen).
type frame struct {
	presented time.Time
	jpeg      []byte
	seq       uint64
	gen       uint64
	w, h      int
}

// session is one device's live call, shared by its viewers: the newest frame, a channel closed when a newer one comes,
// and a queue of input lines. A viewer never queues frames, so a slow one skips them.
type session struct {
	cancel  context.CancelFunc
	inputs  chan []byte
	changed chan struct{}
	ended   chan struct{}
	linger  *time.Timer
	rest    *time.Timer
	trace   func(string, ...any)
	stdin   *io.PipeWriter // the running call's stdin; nil between calls
	endedBy string         // why the running call's reply says it ended
	why     string
	name    string
	sent    []time.Time // send times of touches awaiting their first frame, oldest first, for --trace
	last    frame
	frames  uint64 // frames published over every call, to tell a call that showed something from one that did not
	viewers int
	streams int
	mu      sync.Mutex
}

// sessions holds the running live sessions by device name.
type sessions struct {
	start   liveStart
	trace   func(string, ...any)
	now     func() time.Time
	running map[string]*session
	linger  time.Duration
	retry   time.Duration // the first pause before a live call that ended on its own is started again
	runs    sync.WaitGroup
	mu      sync.Mutex
}

func newSessions(start liveStart, trace func(string, ...any)) *sessions {
	return &sessions{start: start, trace: trace, now: time.Now, running: map[string]*session{}, linger: lingerAfterLast,
		retry: time.Second}
}

// join returns the device's session, starting it when none runs, with one more viewer; leave gives the viewer back.
func (m *sessions) join(ctx context.Context, name string) (s *session, leave func()) {
	m.mu.Lock()
	defer m.mu.Unlock()
	s = m.running[name]
	if s == nil {
		s = m.open(ctx, name) // with this viewer counted before its first call can end
		m.running[name] = s
	} else {
		s.mu.Lock()
		s.viewers++
		if s.linger != nil {
			s.linger.Stop()
			s.linger = nil
		}
		s.mu.Unlock()
	}
	var once sync.Once
	return s, func() { once.Do(func() { m.leave(s) }) }
}

func (m *sessions) leave(s *session) {
	m.mu.Lock()
	defer m.mu.Unlock()
	s.mu.Lock()
	defer s.mu.Unlock()
	s.viewers--
	if s.viewers == 0 && s.linger == nil {
		s.linger = time.AfterFunc(m.linger, func() { m.endIdle(s) })
	}
}

// endIdle ends a session that has had no viewer since its linger timer started.
func (m *sessions) endIdle(s *session) {
	m.mu.Lock()
	s.mu.Lock()
	idle := s.viewers == 0
	if idle && m.running[s.name] == s {
		delete(m.running, s.name)
	}
	s.mu.Unlock()
	m.mu.Unlock()
	if idle {
		s.stop()
	}
}

// open starts the session with its first viewer. Its context is the hub's, not the first viewer's request: the session outlives
// that request.
func (m *sessions) open(ctx context.Context, name string) *session {
	ctx, cancel := context.WithCancel(context.WithoutCancel(ctx))
	s := &session{name: name, cancel: cancel, inputs: make(chan []byte, maxQueuedInputs), viewers: 1,
		changed: make(chan struct{}), ended: make(chan struct{}), trace: m.trace}
	go sampler.Heartbeat(ctx, sampler.Keepalive, idleResend, s.again)
	m.runs.Add(1)
	go func() {
		defer m.runs.Done()
		m.run(ctx, s)
	}()
	return s
}

// run keeps the device's live call going while the session lasts. A call that ends on its own is started again after a
// growing pause while someone watches, and viewers keep the newest frame meanwhile: `live` ends when the app goes to the
// background (`device home`) and cannot read the screen, and the viewer should see the app again once it comes back. The
// session ends when it is stopped, when a call ends with nobody watching, or after maxBarren calls in a row with no frame.
func (m *sessions) run(ctx context.Context, s *session) {
	retry := sampler.Doubling(sampler.Retry, m.retry, 10*m.retry)
	barren := 0
	why := ""
	for {
		before := s.published()
		why = m.call(ctx, s)
		if s.published() > before {
			barren = 0
			retry.Reset()
		} else {
			barren++
		}
		if ctx.Err() != nil || barren >= maxBarren || !s.watched() {
			break
		}
		s.trace("%s on %s; starting it again", why, s.name)
		if retry.Wait(ctx) != nil {
			break
		}
	}
	m.mu.Lock()
	if m.running[s.name] == s {
		delete(m.running, s.name)
	}
	m.mu.Unlock()
	s.mu.Lock()
	if s.rest != nil {
		s.rest.Stop()
	}
	s.mu.Unlock()
	why = "the session on " + s.name + " ended (" + why + ")"
	s.finish(why)
	s.trace("%s", why)
	s.cancel()
}

// call runs one live call to its end and says why it ended.
func (m *sessions) call(ctx context.Context, s *session) string {
	ctx, cancel := context.WithCancel(ctx)
	defer cancel()
	stdinR, stdinW := io.Pipe()
	stdoutR, stdoutW := io.Pipe()
	s.mu.Lock()
	s.stdin = stdinW
	s.endedBy = ""
	s.mu.Unlock()
	go s.write(ctx, stdinW)
	read := make(chan error, 1)
	go func() { read <- s.read(stdoutR, m.now) }()
	err := m.start(ctx, s.name, stdinR, stdoutW)
	_ = stdinR.Close() // a line written after the call returned fails instead of blocking
	_ = stdoutW.Close()
	readErr := <-read
	s.mu.Lock()
	s.stdin = nil
	endedBy := s.endedBy
	s.mu.Unlock()
	switch {
	case err != nil:
		return "live ended: " + err.Error()
	case readErr != nil:
		return "live ended: " + readErr.Error()
	case endedBy != "":
		return "live ended: " + endedBy
	}
	return "live ended"
}

// write copies queued input lines to one call's stdin, one at a time, until that call ends. A line the call did not take
// is lost with it.
func (s *session) write(ctx context.Context, stdin *io.PipeWriter) {
	defer func() { _ = stdin.Close() }()
	for {
		select {
		case <-ctx.Done():
			return
		case line := <-s.inputs:
			if _, err := stdin.Write(line); err != nil {
				return
			}
		}
	}
}

// liveRecord is the head of one record on live's stdout.
type liveRecord struct {
	Live      *int     `json:"live"`
	Frame     *uint64  `json:"frame"`
	Presented *float64 `json:"presented_unix_ms"`
	Input     *int     `json:"input"`
	OK        *bool    `json:"ok"`
	Kind      string   `json:"kind"`
	Type      string   `json:"type"`
	Ended     string   `json:"ended"`
	W         int      `json:"w"`
	H         int      `json:"h"`
	Bytes     int      `json:"bytes"`
}

// read parses live's records: frames become the session's newest frame, everything else is skipped.
func (s *session) read(stdout io.Reader, now func() time.Time) error {
	r := bufio.NewReaderSize(stdout, 64<<10)
	for {
		line, err := readLine(r)
		if errors.Is(err, io.EOF) {
			return nil
		}
		if err != nil {
			_, _ = io.Copy(io.Discard, r)
			return err
		}
		var head liveRecord
		if json.Unmarshal(line, &head) != nil {
			continue // the reply's last lines, or a record this hub does not know
		}
		var body []byte
		if head.Bytes > 0 {
			if head.Bytes > maxFrameBytes {
				_, _ = io.Copy(io.Discard, r)
				return fmt.Errorf("a record of %d bytes is over the hub's limit", head.Bytes)
			}
			body = make([]byte, head.Bytes)
			if _, err := io.ReadFull(r, body); err != nil {
				return fmt.Errorf("read a frame: %w", err)
			}
		}
		switch {
		case head.Live != nil && head.W > 0 && head.H > 0:
			s.mu.Lock()
			s.last.w, s.last.h = head.W, head.H
			s.mu.Unlock()
		case head.Frame != nil && head.Type == "image/jpeg" && len(body) > 0:
			presented := now()
			if head.Presented != nil {
				presented = time.UnixMilli(int64(*head.Presented))
			}
			s.publish(&frame{jpeg: body, seq: *head.Frame, w: head.W, h: head.H, presented: presented}, now())
		case head.Input != nil && head.OK != nil && !*head.OK:
			s.trace("input %d (%s) was refused by the device", *head.Input, head.Kind)
		case head.Ended != "":
			s.mu.Lock()
			s.endedBy = head.Ended
			s.mu.Unlock()
		}
	}
}

func readLine(r *bufio.Reader) ([]byte, error) {
	var line []byte
	for {
		part, more, err := r.ReadLine()
		if err != nil {
			return nil, err
		}
		line = append(line, part...)
		if len(line) > maxRecordLine {
			return nil, errors.New("a record line is over the hub's limit")
		}
		if !more {
			return line, nil
		}
	}
}

// publish makes f the newest frame and wakes every viewer; once the screen rests, they write it again.
func (s *session) publish(f *frame, now time.Time) {
	s.mu.Lock()
	defer s.mu.Unlock()
	f.gen = s.last.gen
	s.last = *f
	s.frames++
	s.wake()
	if s.rest != nil {
		s.rest.Stop()
	}
	s.rest = time.AfterFunc(restResend, s.again)
	for len(s.sent) > 0 && !f.presented.Before(s.sent[0]) {
		s.trace("touch to first frame presented after it: %d ms", now.Sub(s.sent[0]).Milliseconds())
		s.sent = s.sent[1:]
	}
}

// again has every viewer write the newest frame again.
func (s *session) again() {
	s.mu.Lock()
	defer s.mu.Unlock()
	if len(s.last.jpeg) > 0 {
		s.wake()
	}
}

// wake bumps the generation and wakes every viewer; s.mu is held.
func (s *session) wake() {
	s.last.gen++
	close(s.changed)
	s.changed = make(chan struct{})
}

// published counts the frames published so far.
func (s *session) published() uint64 {
	s.mu.Lock()
	defer s.mu.Unlock()
	return s.frames
}

// watched says whether a viewer is attached.
func (s *session) watched() bool {
	s.mu.Lock()
	defer s.mu.Unlock()
	return s.viewers > 0
}

// newest is the newest frame, a channel closed when a newer one comes, and whether the session has ended.
func (s *session) newest() (frame, <-chan struct{}, bool) {
	s.mu.Lock()
	defer s.mu.Unlock()
	select {
	case <-s.ended:
		return s.last, s.changed, true
	default:
	}
	return s.last, s.changed, false
}

// send queues one input line; false when the queue is full or the session has ended. A touch's time is kept for --trace.
func (s *session) send(line []byte, touch bool, now time.Time) bool {
	select {
	case <-s.ended:
		return false
	default:
	}
	select {
	case s.inputs <- line:
		if touch {
			s.mu.Lock()
			if len(s.sent) < maxQueuedInputs {
				s.sent = append(s.sent, now)
			}
			s.mu.Unlock()
		}
		return true
	default:
		return false
	}
}

// addStream counts one more picture stream, refused past limit.
func (s *session) addStream(limit int) bool {
	s.mu.Lock()
	defer s.mu.Unlock()
	if s.streams >= limit {
		return false
	}
	s.streams++
	return true
}

func (s *session) dropStream() {
	s.mu.Lock()
	s.streams--
	s.mu.Unlock()
}

func (s *session) finish(why string) {
	s.mu.Lock()
	defer s.mu.Unlock()
	select {
	case <-s.ended:
		return
	default:
	}
	s.why = why
	close(s.ended)
}

func (s *session) stop() {
	s.mu.Lock()
	if s.rest != nil {
		s.rest.Stop()
	}
	stdin := s.stdin
	s.mu.Unlock()
	s.cancel()
	if stdin != nil {
		_ = stdin.Close()
	}
}

// stopAll ends every session, when the hub ends, and waits until each has finished.
func (m *sessions) stopAll() {
	m.mu.Lock()
	all := make([]*session, 0, len(m.running))
	for _, s := range m.running {
		all = append(all, s)
	}
	m.running = map[string]*session{}
	m.mu.Unlock()
	for _, s := range all {
		s.stop()
	}
	m.runs.Wait()
}
