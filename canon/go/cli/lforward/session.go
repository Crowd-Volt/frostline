package lforward

import (
	"context"
	"encoding/json"
	"fmt"
	"io"
	"net"
	"net/netip"
	"os"
	"strings"
	"sync"
	"time"

	"frostline/domain/lazyre"
	"frostline/domain/nextstep"
	"frostline/internal/sampler"
)

// Channel is one stream to the box end of a forward: frames both ways, and what the box end said outside them.
type Channel struct {
	In     io.WriteCloser // frames to the box
	Out    io.Reader      // frames from the box
	Kill   func()         // ends the stream at once, so a blocked read returns
	Wait   func()         // reaps what carries it (a process); may be nil
	Stderr func() string  // the box end's text outside the frames; may be nil
	Exit   func() int     // the process's exit code once it has ended (-1: not known); may be nil
}

// Dialer opens a channel for a forward. The first frame back is the box end's HELLO.
type Dialer func(ctx context.Context, spec Spec) (*Channel, error)

// Timing is the clocks of one daemon; Defaults are the product's.
type Timing struct {
	Steps        []time.Duration // between reconnect attempts; the last repeats
	Ping         time.Duration
	Silence      time.Duration // a channel that says nothing for this long is dead
	Hello        time.Duration // the box end has this long to start
	ReconnectMax time.Duration
	Flush        time.Duration
	Grace        time.Duration // after BYE, before the stream is cut
	Stable       time.Duration // a channel that dropped before it had been up this long does not start a new outage (it keeps backing off)
}

// DefaultTiming keeps an idle relay entry alive, finds a dead channel within a minute, and tries to bring a dropped forward
// back for ten minutes (the box end can need a few seconds to let go of the port).
func DefaultTiming() Timing {
	return Timing{Steps: []time.Duration{time.Second, 2 * time.Second, 3 * time.Second, 5 * time.Second}, Ping: 15 * time.Second,
		Silence: 60 * time.Second, Hello: 30 * time.Second, ReconnectMax: 600 * time.Second, Flush: 500 * time.Millisecond, Grace: 3 * time.Second, Stable: 30 * time.Second}
}

// Config is what a daemon needs.
type Config struct {
	Target  func(ctx context.Context, hostPort string) (net.Conn, error) // nil: dialForward, which gives up after 10 s
	Dial    Dialer
	Clock   func() time.Time // the clock of an outage (Timing.ReconnectMax, Timing.Stable); nil: time.Now
	Store   Store
	Context string
	Device  string
	Spec    Spec
	Timing  Timing
}

// Daemon is the laptop end of one forward. It runs until the box end says BYE (down, removed), its context ends, the token
// is no longer accepted, or reconnecting has failed for too long.
type Daemon struct {
	cfg   Config
	save  func(path string, st *State) error // cfg.Store.Save; a test holds one write here
	st    State
	mu    sync.Mutex
	dirty bool
}

// NewDaemon prepares a daemon; Run starts it.
func NewDaemon(cfg *Config) *Daemon {
	d := &Daemon{cfg: *cfg}
	if d.cfg.Target == nil {
		d.cfg.Target = func(ctx context.Context, hostPort string) (net.Conn, error) {
			return dialForward(ctx, hostPort, 10*time.Second)
		}
	}
	if d.cfg.Clock == nil {
		d.cfg.Clock = time.Now
	}
	d.save = d.cfg.Store.Save
	d.st = State{ID: cfg.Spec.ID, Context: cfg.Context, Device: cfg.Device, Port: cfg.Spec.Port, Name: cfg.Spec.Name, To: cfg.Spec.To, PID: os.Getpid(), Since: Now()}
	return d
}

func (d *Daemon) statePath() string {
	return d.cfg.Store.StatePath(d.cfg.Context, d.cfg.Device, d.cfg.Spec.ID)
}

func (d *Daemon) update(f func(*State)) {
	d.mu.Lock()
	f(&d.st)
	d.dirty = true
	d.mu.Unlock()
}

// flush writes the state file when something changed.
func (d *Daemon) flush() {
	d.mu.Lock()
	snapshot, dirty := d.st, d.dirty
	d.dirty = false
	d.mu.Unlock()
	if dirty {
		_ = d.save(d.statePath(), &snapshot)
	}
}

type endKind int

const (
	endBye   endKind = iota // the forward is over
	endLost                 // the channel died: bring it back
	endFatal                // the box will not have this client any more
)

type ending struct {
	detail string
	kind   endKind
	code   int
	upFor  time.Duration // how long the channel carried before it ended
	wasUp  bool
}

// Run carries the forward and returns the daemon's exit code: 1 when it never started (the reason is in the .err file),
// else 0.
func (d *Daemon) Run(ctx context.Context) int {
	path := d.statePath()
	if err := ensurePrivateDir(d.cfg.Store.Dir()); err != nil {
		return 1
	}
	lock, err := AcquireLock(lockPath(path))
	if err != nil {
		d.writeErr("exists", fmt.Sprintf("port %d is already forwarded for this device from this machine", d.cfg.Spec.Port), endForward(d.cfg.Context, d.cfg.Spec.Port))
		return 1
	}
	defer func() { _ = lock.Close() }()
	flushCtx, endFlusher := context.WithCancel(ctx)
	flushed := make(chan struct{})
	go func() {
		defer close(flushed)
		sampler.Heartbeat(flushCtx, sampler.WriteBehind, d.cfg.Timing.Flush, d.flush) // write-behind of the state file: the period is the point
	}()
	// The flusher has ended before the end is recorded and before Run returns: a write of its own still going then would put
	// the removed state file back, or write into the store behind the caller.
	stopFlusher := sync.OnceFunc(func() { endFlusher(); <-flushed })
	defer stopFlusher()
	first := true
	reconnect := sampler.Steps(sampler.Retry, d.cfg.Timing.Steps...)
	var downSince time.Time
	for {
		end := d.session(ctx, first)
		if end.kind == endBye || end.kind == endFatal && first {
			stopFlusher()
			if first && end.code != 0 {
				d.finish()
				return end.code
			}
			d.finish()
			return 0
		}
		if end.kind == endFatal {
			d.update(func(s *State) { s.LastError = end.detail })
			break
		}
		if ctx.Err() != nil {
			break
		}
		first = false
		if end.wasUp && end.upFor >= d.cfg.Timing.Stable || downSince.IsZero() { // a channel that had been up for a while has dropped: a new outage starts now
			downSince = d.cfg.Clock()
			reconnect.Reset()
		}
		since := float64(downSince.UnixMilli()/100) / 10
		d.update(func(s *State) {
			s.LastError, s.ReconnectingFrom = "the channel to the box dropped ("+end.detail+"); reconnecting", since
		})
		d.flush()
		if d.cfg.Clock().Sub(downSince) > d.cfg.Timing.ReconnectMax {
			d.update(func(s *State) {
				s.LastError = fmt.Sprintf("gave up reconnecting after %d s", int(d.cfg.Timing.ReconnectMax.Seconds()))
			})
			break
		}
		_ = reconnect.Wait(ctx) // the reconnect delay; ctx ending is checked below
		if ctx.Err() != nil {
			break
		}
	}
	stopFlusher()
	d.finish()
	return 0
}

// finish records the end: a forward that was ever listening leaves a note for `forward status`, and its files go.
func (d *Daemon) finish() {
	d.mu.Lock()
	if d.st.Address != "" {
		d.st.Health, d.st.EndedAt = "ended", Now()
		snapshot := d.st
		d.mu.Unlock()
		_ = d.cfg.Store.Save(d.statePath()[:len(d.statePath())-len(".json")]+".json.ended", &snapshot)
	} else {
		d.mu.Unlock()
	}
	removeAll(d.statePath(), lockPath(d.statePath()))
}

// startError is why a forward did not start, from its own process to the call that started it.
type startError struct {
	Error   string `json:"error"`
	Message string `json:"message"`
	nextstep.Said
	OK bool `json:"ok"`
}

func (d *Daemon) writeErr(kind, message string, next nextstep.Step) {
	data, _ := json.Marshal(&startError{Error: kind, Message: message, Said: next.Said(d.cfg.Device)})
	_ = writePrivate(strings.TrimSuffix(d.statePath(), ".json")+".err", data)
}

// hello is the box end's first frame.
type hello struct {
	Address         string `json:"address"`
	Session         string `json:"session"`
	LocalhostWhy    string `json:"localhost_why"`
	NameWhy         string `json:"name_why"`
	Note            string `json:"note"`
	Message         string `json:"message"`
	Error           string `json:"error"`
	Next            string `json:"next"`
	Hint            string `json:"hint"`
	Armed           bool   `json:"armed"`
	LocalhostMapped bool   `json:"localhost_mapped"`
	NameMapped      bool   `json:"name_mapped"`
}

// takenText is the box end's own words for a port its previous channel still holds; it is the one thing matched by text, and it
// only decides whether to try again. A refused token is told by the front's exit code (ExitTokenRefused), never by its wording.
var takenText = lazyre.New(`(?i)already forwards port|already held by`)

// Exit codes of the front's `forward agent` when the box refuses the call for a reason the daemon must not retry.
const (
	ExitTokenRefused = 77 // the token is not accepted (revoked, expired, unknown)
	ExitOutsideScope = 78 // the token is accepted but has no forward permission
)

// session runs one channel to the box end.
func (d *Daemon) session(ctx context.Context, first bool) ending {
	ch, err := d.cfg.Dial(ctx, d.cfg.Spec)
	if err != nil {
		return d.startFailed(first, "unreachable", err.Error(), nextstep.Step{})
	}
	mux := NewMux(ch.Out, ch.In)
	over := make(chan struct{})
	var cutOnce sync.Once
	cut := func() { cutOnce.Do(func() { ch.Kill() }) }
	defer func() {
		close(over)
		cut()
		if ch.Wait != nil {
			go ch.Wait()
		}
	}()
	go func() { // stopping: say BYE, then cut the stream if the box end is slow to hang up or has stopped reading
		select {
		case <-ctx.Done():
			t := time.NewTimer(d.cfg.Timing.Grace) // armed first: a write to a box that is not reading must not hold the stop
			defer t.Stop()
			go func() { _ = mux.Send(FrameBye, 0, []byte("{}")) }()
			select {
			case <-t.C:
				cut()
			case <-over:
			}
		case <-over:
		}
	}()
	startup := time.AfterFunc(d.cfg.Timing.Hello, cut)
	frame, err := mux.Recv()
	for err == nil && frame.Type == FrameEvent {
		frame, err = mux.Recv()
	}
	startup.Stop()
	if err != nil || (frame.Type != FrameHello && frame.Type != FrameBye) {
		text, code := "", -1
		cut()
		if ch.Stderr != nil {
			text = ch.Stderr()
		}
		if ch.Exit != nil {
			code = ch.Exit()
		}
		return d.noHello(first, text, code)
	}
	var hi hello
	_ = json.Unmarshal(frame.Payload, &hi)
	hi.LocalhostWhy, hi.NameWhy, hi.Note, hi.Message, hi.Error = Clean(hi.LocalhostWhy), Clean(hi.NameWhy), Clean(hi.Note), Clean(hi.Message), Clean(hi.Error)
	if frame.Type == FrameHello {
		if _, perr := netip.ParseAddr(hi.Address); perr != nil { // the box names the address the device reaches: it is an IP, or nothing we show
			return d.startFailed(first, "no-forward", "the box sent an address that is not an IP address", nextstep.Step{})
		}
	}
	if frame.Type == FrameBye {
		kind := "no-forward"
		if hi.Error == "permission" { // a private device without its key, a device that is up for another member
			kind = notAllowed
		}
		return d.startFailed(first, kind, firstNonEmpty(hi.Message, hi.Error, "the box ended the forward before it started"),
			nextstep.Said{Next: Clean(hi.Next), Hint: Clean(hi.Hint)}.Step())
	}
	d.mu.Lock()
	changed := d.st.Session != "" && hi.Session != d.st.Session
	d.mu.Unlock()
	if changed { // a new session on the box: this forward belonged to the old one
		return ending{kind: endBye}
	}
	d.update(func(s *State) {
		s.Address, s.Session, s.Armed = hi.Address, hi.Session, hi.Armed
		s.Reach, s.LocalhostMapped, s.LocalhostWhy = fmt.Sprintf("%s:%d", hi.Address, d.cfg.Spec.Port), hi.LocalhostMapped, hi.LocalhostWhy
		if hi.LocalhostMapped {
			s.Reach = fmt.Sprintf("localhost:%d", d.cfg.Spec.Port)
		}
		s.NameMapped, s.NameWhy, s.BoxNote = hi.NameMapped, hi.NameWhy, hi.Note
		if !first {
			s.Reconnects++
			s.LastReconnect, s.LastError, s.ReconnectingFrom = Now(), "", 0
		}
	})
	d.flush()
	up := d.cfg.Clock()
	end := d.carry(ctx, mux, cut, over)
	end.upFor = d.cfg.Clock().Sub(up)
	return end
}

func (d *Daemon) noHello(first bool, text string, code int) ending {
	line := lastLine(text)
	switch {
	case code == ExitTokenRefused || code == ExitOutsideScope:
		if first {
			return d.startFailed(true, "unauthorized", line, nextstep.Words("ask the box's admin for a token with the forward permission"))
		}
		return ending{kind: endFatal, detail: "the box no longer accepts this context's token: " + line}
	case text == "":
		if first {
			return d.startFailed(true, "no-forward", "the box did not start a forward (no answer)",
				nextstep.Words("the box needs a kit that has net forward: update it there; a person decides this"))
		}
		return ending{kind: endLost, detail: "no answer from the box"}
	case !first && takenText.MatchString(text): // the old box end has not let go of the port yet
		return ending{kind: endLost, detail: clip(line, 160)}
	case !first:
		return ending{kind: endBye, detail: line}
	}
	return d.startFailed(true, "no-forward", "the box did not start a forward ("+clip(line, 200)+")", nextstep.Step{})
}

func (d *Daemon) startFailed(first bool, kind, message string, next nextstep.Step) ending {
	message = Clean(message)
	if !first {
		return ending{kind: endLost, detail: clip(message, 160)}
	}
	d.writeErr(kind, message, next)
	return ending{kind: endBye, code: 1, detail: message}
}

func firstNonEmpty(values ...string) string {
	for _, v := range values {
		if v != "" {
			return v
		}
	}
	return ""
}

func lastLine(text string) string {
	lines := strings.Split(strings.TrimSpace(text), "\n")
	return Clean(clip(strings.TrimSpace(lines[len(lines)-1]), 240))
}

// event is a box-end notice carried in an EVENT frame.
type event struct {
	LastRefused string `json:"why"`
	Event       string `json:"event"`
	Session     string `json:"session"`
	UID         int    `json:"uid"`
	Count       int    `json:"count"`
	MaxOpen     int    `json:"max_open"`
	PerSecond   int    `json:"per_second"`
	Mapped      bool   `json:"mapped"`
}

// carry is the read loop of one live channel: the box end opens connections and sends their bytes.
func (d *Daemon) carry(ctx context.Context, mux *Mux, cut func(), over <-chan struct{}) ending {
	var (
		lock    sync.Mutex
		pipes   = map[uint32]*Pipe{}
		dialing = map[uint32]bool{}
		budget  = NewBudget(QueueCap, OpenRate, OpenBurst)
		closed  bool
	)
	done := func(p *Pipe) {
		lock.Lock()
		delete(pipes, p.ID)
		n := len(pipes)
		lock.Unlock()
		d.update(func(s *State) { s.BytesToDevice += p.Got.Load(); s.BytesFromDevice += p.Sent.Load(); s.Open = n })
	}
	closeAll := func() {
		lock.Lock()
		closed = true
		left := make([]*Pipe, 0, len(pipes))
		for _, p := range pipes {
			left = append(left, p)
		}
		lock.Unlock()
		for _, p := range left {
			p.Close()
		}
	}
	go d.pinger(ctx, mux, cut, over)
	connect := func(cid uint32) {
		fail := func(err error, boxReason string) { // the box is told the reason in general terms, never what or where the target is
			lock.Lock()
			delete(dialing, cid)
			lock.Unlock()
			d.update(func(s *State) {
				s.Failed++
				s.LastError, s.TargetHealth, s.TargetCheckedAt = "connect to "+d.cfg.Spec.To+": "+Clean(err.Error()), "unreachable", Now()
			})
			_ = mux.Send(FrameFail, cid, []byte(boxReason))
		}
		if !Loopback(d.cfg.Spec.To) { // the daemon's own check: it never carries a connection off this machine
			fail(fmt.Errorf("%s is not on this machine's loopback", d.cfg.Spec.To), "not allowed")
			return
		}
		conn, err := d.cfg.Target(ctx, d.cfg.Spec.To)
		if err != nil {
			fail(err, "target unreachable")
			return
		}
		p := NewPipe(mux, cid, conn, budget, done)
		lock.Lock()
		delete(dialing, cid)
		if closed { // the channel died while this connection was being made: nobody will carry it
			lock.Unlock()
			_ = conn.Close()
			return
		}
		pipes[cid] = p
		n := len(pipes)
		lock.Unlock()
		d.update(func(s *State) {
			s.Connections++
			s.Open, s.TargetHealth, s.TargetCheckedAt = n, "reachable", Now()
			if strings.HasPrefix(s.LastError, "connect to ") {
				s.LastError = ""
			}
		})
		if mux.Send(FrameOpened, cid, nil) != nil {
			p.Close()
			return
		}
		p.Start()
	}
	for {
		frame, err := mux.Recv()
		if err != nil {
			closeAll()
			if ctx.Err() != nil {
				return ending{kind: endBye}
			}
			return ending{kind: endLost, detail: "the channel to the box closed", wasUp: true}
		}
		switch frame.Type {
		case FrameOpen:
			var want struct {
				ID string `json:"id"`
			}
			if json.Unmarshal(frame.Payload, &want) != nil || want.ID != d.cfg.Spec.ID { // the box names a forward, never a target
				_ = mux.Send(FrameFail, frame.Conn, []byte("unknown forward"))
				continue
			}
			lock.Lock()
			why := ""
			switch {
			case len(pipes)+len(dialing) >= MaxOpen:
				why = fmt.Sprintf("too many open connections (%d)", MaxOpen)
			case dialing[frame.Conn] || pipes[frame.Conn] != nil:
				why = "connection already open"
			case !budget.MayOpen():
				why = fmt.Sprintf("too many new connections per second (%d)", OpenRate)
			default:
				dialing[frame.Conn] = true
			}
			lock.Unlock()
			if why != "" { // the box end has the same limits; this end does not rely on it
				d.update(func(s *State) { s.Limited++; s.LastError = "limit: " + why })
				_ = mux.Send(FrameFail, frame.Conn, []byte(why))
				continue
			}
			go connect(frame.Conn)
		case FrameData, FrameEOF, FrameClose:
			lock.Lock()
			p := pipes[frame.Conn]
			lock.Unlock()
			switch {
			case p == nil:
			case frame.Type == FrameClose:
				p.Close()
			default:
				p.Feed(frame.Payload, frame.Type == FrameEOF)
			}
		case FrameEvent:
			if d.event(frame.Payload) {
				closeAll()
				return ending{kind: endBye}
			}
		case FrameBye:
			closeAll()
			var bye struct {
				Reason string `json:"reason"`
			}
			_ = json.Unmarshal(frame.Payload, &bye)
			if bye.Reason == "client-gone" || bye.Reason == "client-silent" {
				return ending{kind: endLost, detail: bye.Reason, wasUp: true}
			}
			return ending{kind: endBye}
		}
	}
}

// event applies a notice and reports whether the box moved to another session (this forward is over).
func (d *Daemon) event(payload []byte) bool {
	var ev event
	if json.Unmarshal(payload, &ev) != nil {
		return false
	}
	ev.LastRefused, ev.Event, ev.Session = Clean(ev.LastRefused), Clean(ev.Event), Clean(ev.Session)
	other := false
	d.update(func(s *State) {
		switch ev.Event {
		case "limit":
			s.LimitedOnBox = ev.Count
			s.LastError = fmt.Sprintf("limit on the box: %s (at most %d open, %d new per second)", ev.LastRefused, ev.MaxOpen, ev.PerSecond)
		case "refused":
			s.Refused++
			s.LastRefused = &Refused{Why: ev.LastRefused, UID: ev.UID, At: Now()}
		case "session":
			if s.Session != "" && ev.Session != s.Session {
				other = true
				return
			}
			s.Session, s.Armed = ev.Session, false
		case "name":
			s.NameMapped, s.NameWhy = ev.Mapped, ev.LastRefused
		case "localhost":
			s.LocalhostMapped, s.LocalhostWhy = ev.Mapped, ev.LastRefused
			if ev.Mapped {
				s.Reach = fmt.Sprintf("localhost:%d", d.cfg.Spec.Port)
			}
		}
	})
	return other
}

// pinger keeps an idle relay entry alive and ends a channel that has gone silent, so the read loop returns and the channel is
// replaced. Silence is checked before the ping is written and the write is bounded: a box that has stopped reading would
// otherwise hold the write, and with it the check, forever.
func (d *Daemon) pinger(parent context.Context, mux *Mux, cut func(), over <-chan struct{}) {
	ctx, stop := context.WithCancel(parent)
	defer stop()
	go func() {
		select {
		case <-over:
			stop()
		case <-ctx.Done():
		}
	}()
	sampler.Heartbeat(ctx, sampler.Keepalive, d.cfg.Timing.Ping, func() {
		if mux.Silence() > d.cfg.Timing.Silence {
			d.update(func(s *State) { s.LastError = "the box stopped answering" })
			cut()
			stop()
			return
		}
		sent := make(chan error, 1)
		go func() { sent <- mux.Send(FramePing, 0, []byte("k")) }()
		writeCtx, endWrite := context.WithTimeout(ctx, d.cfg.Timing.Silence)
		defer endWrite()
		select {
		case err := <-sent:
			if err != nil {
				cut()
				stop()
			}
		case <-writeCtx.Done():
			if ctx.Err() == nil { // not the session ending: the write did not finish
				d.update(func(s *State) { s.LastError = "the box stopped reading" })
				cut()
				stop()
			}
		}
	})
}
